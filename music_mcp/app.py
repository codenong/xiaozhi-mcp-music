"""MCP 工具装配：搜索、播放、音源管理。"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from music_mcp.cache import cache_store
from music_mcp.config import settings
from music_mcp.local_library import local_library
from music_mcp.local_player import player
from music_mcp.mcp_server import MCPServer, MCPError
from music_mcp.models import PlayResult, Song
from music_mcp.original_artist import lookup_original_artist
from music_mcp.ranking import classify_tier, filter_and_rank_songs, is_genre_label
from music_mcp.resource_proxy import proxy
from music_mcp.sources import manager
from music_mcp.utils import compact_json, truncate_text

logger = logging.getLogger("music_mcp.app")

SOURCE_CHOICES = ["auto", "local_lib", *manager.names]


def _text(text: str) -> dict:
    return {"type": "text", "text": text}


def _resource_link(song: Song, url: str, mime_type: str) -> dict:
    return {
        "type": "resource_link",
        "uri": proxy.URI,
        "name": f"{song.title} - {song.artist}" if song.artist else song.title,
        "description": url,
        "mimeType": mime_type,
    }


def _song_public(song: Song) -> dict:
    return song.to_dict()


MIN_AUDIO_BYTES = 400 * 1024  # 400 KB 以下多为试听片段或「请使用客户端」提示音
_VERIFIED_URL_BYTES: Dict[str, int] = {}


def _fetch_total_bytes(url: str) -> Optional[int]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": settings.user_agent,
            "Range": "bytes=0-1",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=min(4, settings.source_timeout)) as resp:
        content_range = resp.headers.get("Content-Range", "")
        if "/" in content_range:
            total_part = content_range.rsplit("/", 1)[-1].strip()
            if total_part.isdigit():
                return int(total_part)
        content_length = resp.headers.get("Content-Length", "").strip()
        if resp.status == 200 and content_length.isdigit():
            return int(content_length)
    return None


def _min_expected_bytes(url: str, duration: int = 0) -> int:
    """根据音频格式后缀和歌曲时长推算完整音频的最低合理字节数，拦截 >400KB 的试听片段。"""
    if not duration or duration <= 0:
        return MIN_AUDIO_BYTES
    path = url.split("?", 1)[0].lower()
    if path.endswith((".m4a", ".aac", ".mp4", ".ogg", ".opus")):
        min_kbps = 32  # AAC/OGG 低码率一般 >= 48kbps，32kbps 留足余量
    elif path.endswith(".mp3"):
        min_kbps = 56  # MP3 常见 128~320kbps，56kbps 可拦截 45s~60s 试听片段而不误杀 64kbps 完整曲
    else:
        min_kbps = 48
    expected = int(duration * min_kbps * 1000 / 8)
    return max(MIN_AUDIO_BYTES, expected)


async def _verify_url(url: str, duration: int = 0) -> bool:
    """快速验证播放地址可用（Range 0-1），并结合时长反推文件大小过滤试听片段。"""
    try:
        ok = await asyncio.wait_for(proxy.verify_url(url), timeout=4.0)
        if not ok:
            return False
        try:
            total_bytes = await asyncio.wait_for(asyncio.to_thread(_fetch_total_bytes, url), timeout=4.0)
        except urllib.error.HTTPError as exc:
            logger.info("播放地址返回 HTTP %s，判定不可用: %s", exc.code, url)
            return False
        except Exception:
            # 大小探测超时等网络问题时放行，避免卡住整个 MCP 响应
            return True
        min_bytes = _min_expected_bytes(url, duration)
        if total_bytes is not None and 0 < total_bytes < min_bytes:
            kbps = (total_bytes * 8 / duration / 1000) if duration and duration > 0 else 0.0
            logger.info(
                "跳过疑似试听/残缺文件 (%d bytes, %.1f kbps < 预期最低 %d bytes, 时长=%ds): %s",
                total_bytes,
                kbps,
                min_bytes,
                duration,
                url,
            )
            return False
        if total_bytes is not None:
            if len(_VERIFIED_URL_BYTES) > 256:
                _VERIFIED_URL_BYTES.clear()
            _VERIFIED_URL_BYTES[url] = total_bytes
        return True
    except Exception as exc:
        logger.debug("播放地址验证失败 %s: %s", url, exc)
        return False


def _fmt_song(song: Song) -> str:
    """单行描述一首歌，用于日志。"""
    dur = f"{song.duration // 60}:{song.duration % 60:02d}" if song.duration else "--:--"
    return (
        f"{song.title} - {song.artist or '未知歌手'}"
        f" | 专辑={song.album or '-'} | 时长={dur} | {song.source}:{song.song_id}"
    )


def _log_candidates(tool: str, query: str, candidates: List[Song], tries: int) -> None:
    """打印排序后的候选歌曲列表，便于查看会按什么顺序尝试。"""
    shown = candidates[:tries]
    lines = [f"[{tool}] 查询「{query}」共 {len(candidates)} 个候选，将依次尝试前 {len(shown)} 个："]
    for i, song in enumerate(shown, 1):
        lines.append(f"  #{i} {_fmt_song(song)}")
    if len(candidates) > len(shown):
        lines.append(f"  ... 另有 {len(candidates) - len(shown)} 个候选不会尝试")
    logger.info("\n".join(lines))


def _log_filter_drops(stage: str, before: List[Song], after: List[Song], max_show: int = 12) -> None:
    """打印过滤/排序前后的数量，以及被丢掉的歌曲，便于排查候选为什么变少。"""
    kept = {(s.source, s.song_id) for s in after}
    dropped = [s for s in before if (s.source, s.song_id) not in kept]
    by_source: Dict[str, int] = {}
    for s in before:
        by_source[s.source] = by_source.get(s.source, 0) + 1
    lines = [f"[{stage}] 搜索原始 {len(before)} 首 {by_source} → 过滤排序后保留 {len(after)} 首，丢弃 {len(dropped)} 首"]
    for s in dropped[:max_show]:
        lines.append(f"  ✘ {_fmt_song(s)}")
    if len(dropped) > max_show:
        lines.append(f"  ... 另有 {len(dropped) - max_show} 首未列出")
    logger.info("\n".join(lines))


def _fmt_size(size_bytes: Optional[int]) -> str:
    if size_bytes is None:
        return "未知"
    return f"{size_bytes / (1024 * 1024):.2f} MB ({size_bytes} bytes)"


def _log_selected(tool: str, rank: int, total: int, song: Song, url: str, size_bytes: Optional[int] = None) -> None:
    if size_bytes is None:
        size_bytes = _VERIFIED_URL_BYTES.pop(url, None)
    logger.info(
        "[%s] ✔ 选中 #%d/%d：%s\n  size=%s\n  url=%s",
        tool,
        rank,
        total,
        _fmt_song(song),
        _fmt_size(size_bytes),
        url,
    )


def _tool_result(
    texts: List[str],
    structured: Optional[dict] = None,
    is_error: bool = False,
    resource_link: Optional[dict] = None,
) -> dict:
    content = [_text(t) for t in texts]
    if resource_link:
        content.append(resource_link)
    result: Dict[str, Any] = {"content": content, "isError": is_error}
    if structured is not None:
        result["structuredContent"] = structured
    return result


async def _cached_search(query: str, limit: int, source: Optional[str]) -> List[Song]:
    cached = await asyncio.to_thread(cache_store.get_search, query, source, limit)
    if cached is not None:
        by_source: Dict[str, int] = {}
        for s in cached:
            by_source[s.source] = by_source.get(s.source, 0) + 1
        logger.info("[search] 命中搜索缓存「%s」共 %d 首，音源分布 %s", query, len(cached), by_source)
        return cached
    await cache_store.wait_rate_limit("search")
    songs = await manager.search(query, limit=limit, source=source)
    if songs:
        await asyncio.to_thread(cache_store.set_search, query, source, limit, songs)
    return songs


async def _cached_resolve(song: Song, force_refresh: bool = False) -> Tuple[PlayResult, bool]:
    if song.source == "local_lib":
        play_url = str((song.extra or {}).get("play_url") or "")
        return PlayResult(url=play_url, mime_type="audio/mpeg"), False
    if not force_refresh and song.song_id:
        cached = await asyncio.to_thread(cache_store.get_play_url, song.source, song.song_id)
        if cached is not None:
            url, mime_type = cached
            logger.debug("命中直链缓存: %s - %s", song.title, song.source)
            return PlayResult(url=url, mime_type=mime_type), True
    await cache_store.wait_rate_limit(song.source)
    play = await manager.resolve(song)
    if play.url and song.song_id:
        await asyncio.to_thread(cache_store.set_play_url, song.source, song.song_id, play.url, play.mime_type)
    return play, False


async def _search_song(args: dict) -> dict:
    query = str(args.get("query", "") or "").strip()
    limit = int(args.get("limit", 8) or 8)
    limit = max(1, min(limit, 20))
    source_raw = str(args.get("source", "auto") or "auto").strip()
    source = source_raw if (source_raw in manager.names or source_raw == "local_lib") else None
    if not query:
        return _tool_result(["请提供搜索关键词 query"], {"songs": []}, is_error=True)
    if source == "local_lib":
        raw_songs = await local_library.search_songs(query, limit=limit)
    else:
        # 多抓一些：auto 时每个音源约取 6~10 条，过滤掉 DJ/伴奏等之后仍有足够候选
        fetch_limit = min(40, max(limit * 4, 24)) if source is None else min(20, max(limit * 2, 10))
        local_task = (
            local_library.search_songs(query, limit=limit)
            if (source is None and local_library.enabled)
            else None
        )
        if local_task is not None:
            local_songs, remote_songs = await asyncio.gather(
                local_task,
                _cached_search(query, limit=fetch_limit, source=source),
            )
            raw_songs = _merge_unique_songs(local_songs, remote_songs)
        else:
            raw_songs = await _cached_search(query, limit=fetch_limit, source=source)
    songs = filter_and_rank_songs(raw_songs, query)[:limit]
    logger.info("[search_song] 原始 %d 条 → 过滤排序后 %d 条", len(raw_songs), len(songs))
    _log_candidates("search_song", query, songs, limit)
    payload = [_song_public(s) for s in songs]
    if not payload:
        return _tool_result(
            [f"没有搜索到与「{query}」相关的歌曲，请换个关键词试试。"],
            {"songs": []},
        )
    text = compact_json(payload)
    summary = f"共找到 {len(payload)} 首与「{query}」相关的歌曲："
    for i, s in enumerate(payload[:6], 1):
        summary += f"\n{i}. {s['title']} - {s['artist']}（{s['source_name']}）"
    return _tool_result([summary, text], {"songs": payload})


_TIER2_KEYWORDS = ("live", "现场", "演唱会", "合唱", "原声", "ost", "片尾曲", "主题曲", "插曲")
_TIER3_KEYWORDS = (
    "翻唱", "cover", "dj", "慢摇", "remix", "电音", "舞曲",
    "女声版", "男声版", "女生版", "男生版", "抖音", "网红", "热播",
    "加速", "降调", "升调", "0.8x", "1.2x", "改编", "戏腔版", "粤语版",
)
_TIER4_KEYWORDS = (
    "伴奏", "消音", "卡拉ok", "ktv", "纯音乐", "乐器", "曲子",
    "钢琴", "琵琶", "古筝", "二胡", "笛子", "箫", "吉他", "小提琴",
    "萨克斯", "尤克里里", "八音盒", "铃声", "高潮版", "片段", "试听",
)
_ALL_VERSION_KEYWORDS = _TIER2_KEYWORDS + _TIER3_KEYWORDS + _TIER4_KEYWORDS


_QUERY_FILLER_WORDS = {
    "原版", "原唱", "完整版", "完整", "高清", "无损", "正版", "歌曲", "音乐", "一首",
}


def _strip_brackets(text: str) -> str:
    return re.sub(r"[（(【\[][^）)】\]]*[）)】\]]", "", text).strip()


def _filter_relevant(query: str, songs: List[Song]) -> List[Song]:
    """过滤明显跑题的搜索结果（如搜「周杰伦 晴天」时返回「布拉格广场 - 周杰伦」）。"""
    q = (query or "").strip()
    if not q or not songs:
        return songs

    raw_parts = [part.strip().lower() for part in re.split(r"[\s\-—·/、,，]+", q) if part.strip()]
    core_parts = [part for part in raw_parts if part not in _QUERY_FILLER_WORDS] or raw_parts

    matched: List[Song] = []
    for song in songs:
        title_lower = (song.title or "").strip().lower()
        artist_lower = (song.artist or "").strip().lower()
        combined = f"{title_lower} {artist_lower}"

        if not all(part in combined for part in core_parts):
            continue

        if len(core_parts) >= 2:
            non_artist_parts = [
                part for part in core_parts
                if part not in artist_lower and part not in _ALL_VERSION_KEYWORDS
            ]
            if non_artist_parts and not all(part in title_lower for part in non_artist_parts):
                continue

        matched.append(song)
    return matched


def _rank_candidates(query: str, songs: List[Song]) -> List[Song]:
    """未指定版本时优先原版，原版不可用时自动降级到 Live/翻唱/DJ/器乐。"""
    if len(songs) <= 1:
        return songs

    q_lower = query.strip().lower()
    q_parts = [p for p in re.split(r"\s+", q_lower) if p]
    requested_versions = [kw for kw in _ALL_VERSION_KEYWORDS if kw in q_lower]

    def score_song(indexed_song: Tuple[int, Song]) -> Tuple[int, int]:
        idx, song = indexed_song
        title_lower = (song.title or "").strip().lower()
        artist_lower = (song.artist or "").strip().lower()
        combined = f"{title_lower} {artist_lower}"
        clean_title = _strip_brackets(title_lower)

        # 如果用户明确指定了版本词（例如 "青花瓷 钢琴" 或 "dj"）
        if requested_versions:
            matched_req = any(kw in combined for kw in requested_versions)
            tier = 0 if matched_req else 3
            return (tier, idx)

        # 判断非原版梯队
        if any(kw in combined for kw in _TIER4_KEYWORDS):
            tier = 40
        elif any(kw in combined for kw in _TIER3_KEYWORDS):
            tier = 30
        elif any(kw in combined for kw in _TIER2_KEYWORDS):
            tier = 20
        else:
            tier = 0

        # 过短音频（疑似铃声/片段）降权
        duration = getattr(song, "duration", 0) or 0
        if 0 < duration < 60:
            tier += 35

        # 标题干净度与匹配度微调（仅在同一大梯队内比较）
        clean_q = q_lower
        for part in q_parts:
            if part and part in artist_lower and len(q_parts) > 1:
                clean_q = clean_q.replace(part, "").strip()
        if clean_title == clean_q or title_lower == clean_q:
            tier -= 4
        elif clean_q and clean_q in clean_title:
            tier -= 2

        # 如果 query 中带了歌手名且命中歌手，优先度提升
        if len(q_parts) >= 2 and any(p in artist_lower for p in q_parts):
            tier -= 3

        # 标题包含括号修饰（如 "(xxx版)"）轻微后置
        if title_lower != clean_title:
            tier += 1

        return (tier, idx)

    return [s for _, s in sorted(enumerate(songs), key=score_song)]


def _merge_unique_songs(*groups: List[Song]) -> List[Song]:
    seen = set()
    merged: List[Song] = []
    for grp in groups:
        for s in grp:
            key = (s.source, s.song_id or f"{s.title}:{s.artist}")
            if key not in seen:
                seen.add(key)
                merged.append(s)
    return merged


_INSTRUMENTAL_WORDS = ("器乐", "曲子", "纯音乐", "演奏", "乐器", "instrumental")


class _Resolved(NamedTuple):
    candidates: List[Song]       # 当前模式下按顺序尝试的候选
    target_artist: str
    mode: str                    # plain / original / instrumental / all
    tiers: Dict[str, List[Song]]  # original / instrumental / cover（仅锁定歌手时有值）


async def _resolve_candidates(
    query: str,
    song_id: str,
    source: Optional[str],
    artist: str = "",
    version: str = "",
    allow_cover: bool = False,
    skip_local: bool = False,
) -> _Resolved:
    """构造候选歌曲列表。

    锁定歌手时按三档处理：原唱（含其 Live）→ 曲子（器乐）→ 翻唱。
    默认只尝试原唱档；version 为"器乐/曲子"时只尝试曲子档；allow_cover=true 时三档依次尝试。
    """
    if song_id and source:
        src = manager.get(source)
        return _Resolved(
            [
                Song(
                    source=source,
                    source_name=src.display_name if src else source,
                    song_id=song_id,
                    title=query or song_id,
                    artist=artist,
                )
            ],
            artist,
            "plain",
            {},
        )

    target_artist = artist.strip()
    target_version = version.strip()
    if target_artist and is_genre_label(target_artist):
        # 「儿歌」「流行」之类是类别不是歌手，不能据此锁定原唱（也不能拿去搜本地曲库）；当作没填，由后台自行判断
        logger.info("[resolve] artist=%r 是类别词而不是歌手，忽略（不锁定歌手）", target_artist)
        target_artist = ""

    # 仅在用户未指定歌手和版本时，静默识别原唱歌手（LLM 没填 artist 时的兜底）
    if not target_artist and not target_version and not allow_cover and query:
        if " " not in query.strip():
            found_artist = await lookup_original_artist(query)
            if found_artist:
                target_artist = found_artist

    version_l = target_version.lower()
    instrumental_req = bool(version_l) and any(w in version_l for w in _INSTRUMENTAL_WORDS)

    if not skip_local and local_library.enabled and source in (None, "local_lib") and query:
        local_songs = await local_library.search_songs(
            query=query,
            artist=target_artist,
            version=target_version,
            limit=10,
        )
        if local_songs:
            if target_artist and (instrumental_req or not target_version):
                ranked_local = filter_and_rank_songs(
                    local_songs,
                    query,
                    allow_fallback=True,
                    target_artist=target_artist,
                    target_version=target_version if instrumental_req else "",
                    include_soft=True,
                )
                tiers_l: Dict[str, List[Song]] = {"original": [], "instrumental": [], "cover": []}
                for s in ranked_local:
                    tiers_l[classify_tier(s, target_artist)].append(s)
                if allow_cover:
                    local_ordered = tiers_l["original"] + tiers_l["instrumental"] + tiers_l["cover"]
                    local_mode = "all"
                elif instrumental_req:
                    local_ordered = tiers_l["instrumental"]
                    local_mode = "instrumental"
                else:
                    local_ordered = tiers_l["original"]
                    local_mode = "original"
                if local_ordered or source == "local_lib":
                    return _Resolved(local_ordered, target_artist, local_mode, tiers_l)
            else:
                ranked_local = filter_and_rank_songs(
                    local_songs,
                    query,
                    allow_fallback=True,
                    target_artist=target_artist,
                    target_version=target_version,
                )
                if ranked_local or source == "local_lib":
                    return _Resolved(ranked_local, target_artist, "plain", {})
        if source == "local_lib":
            return _Resolved([], target_artist, "plain", {})

    search_terms = []
    if target_artist or target_version:
        combined_q = " ".join(p for p in (target_artist, query, target_version) if p).strip()
        search_terms.append(combined_q)
        if query and query != combined_q:
            search_terms.append(query)
    else:
        search_terms.append(query)

    results = await asyncio.gather(
        *(_cached_search(q, limit=32, source=source) for q in search_terms)
    )
    songs = _merge_unique_songs(*results)

    if song_id:
        matched = [s for s in songs if s.song_id == song_id]
        if matched:
            return _Resolved(matched, target_artist, "plain", {})

    if target_artist and (instrumental_req or not target_version):
        ranked_all = filter_and_rank_songs(
            songs,
            query,
            allow_fallback=True,
            target_artist=target_artist,
            target_version=target_version if instrumental_req else "",
            include_soft=True,
        )
        tiers: Dict[str, List[Song]] = {"original": [], "instrumental": [], "cover": []}
        for s in ranked_all:
            tiers[classify_tier(s, target_artist)].append(s)
        if allow_cover:
            mode, ordered = "all", tiers["original"] + tiers["instrumental"] + tiers["cover"]
        elif instrumental_req:
            mode, ordered = "instrumental", tiers["instrumental"]
        else:
            mode, ordered = "original", tiers["original"]
        _log_filter_drops("resolve", songs, ranked_all)
        logger.info(
            "[resolve] 歌手「%s」分档：原唱 %d / 曲子 %d / 翻唱 %d；当前模式=%s，将尝试 %d 首",
            target_artist, len(tiers["original"]), len(tiers["instrumental"]), len(tiers["cover"]),
            mode, len(ordered),
        )
        return _Resolved(ordered, target_artist, mode, tiers)

    ranked = filter_and_rank_songs(
        songs,
        query,
        allow_fallback=bool(allow_cover or target_version),
        target_artist=target_artist,
        target_version=target_version,
    )
    _log_filter_drops("resolve", songs, ranked)
    return _Resolved(ranked, target_artist, "plain", {})


def _fmt_cover(s: Song) -> str:
    return f"《{s.title}》-{s.artist or '未知'}（{s.source_name}，source={s.source}，song_id={s.song_id}）"


def _fmt_alt(s: Song) -> str:
    return f"《{s.title}》-{s.artist or '未知'}（{s.source_name}）"


def _alt_payload(songs: List[Song], n: int = 5) -> List[dict]:
    return [
        {"title": s.title, "artist": s.artist, "source": s.source, "song_id": s.song_id}
        for s in songs[:n]
    ]


def _tier_fallback_result(
    query: str, target_artist: str, tiers: Dict[str, List[Song]], mode: str, last_error: str
) -> dict:
    """原唱（或曲子）不可播时：先提示有曲子，再提示有哪些翻唱，让用户选择。"""
    instr = tiers.get("instrumental", [])
    covers = tiers.get("cover", [])
    if mode == "instrumental":
        head = f"《{query}》的曲子/器乐版本也暂无免费可播版本"
    else:
        head = f"《{query}》的原唱（{target_artist}）暂无免费可播版本"
    if last_error and last_error != "未知错误":
        head += f"（{last_error}）"
    head += "。"

    structured: Dict[str, Any] = {
        "playing": False,
        "original_artist": target_artist,
        "reason": last_error,
        "instrumental_versions": _alt_payload(instr),
        "cover_versions": _alt_payload(covers),
    }
    if mode == "original" and instr:
        msg = (
            head
            + f"但有曲子（器乐）版本：{'、'.join(_fmt_alt(s) for s in instr[:3])}。"
            + "请询问用户是否改听曲子版，用户同意后再次调用 play_song 并传 version=\"器乐\"（artist 保持不变）。"
        )
        if covers:
            msg += (
                "如果用户不想听曲子，再告诉用户还有这些翻唱版本让用户选择："
                + "；".join(_fmt_cover(s) for s in covers[:5])
                + "。用户选定后，用对应的 song_id 和 source 调用 play_song。"
            )
        structured["need_instrumental_confirm"] = True
        structured["need_cover_confirm"] = bool(covers)
    elif covers:
        msg = (
            head
            + "目前有这些翻唱版本："
            + "；".join(_fmt_cover(s) for s in covers[:5])
            + "。请把它们念给用户听并让用户选一个，选定后用对应的 song_id 和 source 调用 play_song；"
            + "用户说随便放一个时，传 allow_cover=true。"
        )
        structured["need_cover_confirm"] = True
    else:
        msg = head + "也没有找到可用的曲子或翻唱版本，请如实告诉用户，并建议换一首歌。"
    return _tool_result([msg], structured)


async def _prepare_client_cache(song: Song, play_url: str, version_tags: str) -> Tuple[str, Dict[str, Any]]:
    """向 Go 曲库登记歌曲并获取 cache_song_id / upload_url；若并发已被其他端上传完成则直接切到本地直链。"""
    if song.source == "local_lib" or not local_library.enabled:
        return play_url, {}
    info = await local_library.ingest_song(song, play_url, version_tags=version_tags)
    if not info:
        return play_url, {}
    song_id = info.get("song_id", "")
    if not info.get("need_upload", True) and info.get("play_url"):
        return info["play_url"], {"cache_song_id": song_id, "need_upload": False}
    meta: Dict[str, Any] = {
        "cache_song_id": song_id,
        "need_upload": True,
        "min_upload_bytes": MIN_AUDIO_BYTES,
    }
    if info.get("upload_url"):
        meta["upload_url"] = info["upload_url"]
    return play_url, meta


async def _play_song(args: dict) -> dict:
    query = str(args.get("query", "") or "").strip()
    song_id = str(args.get("song_id", "") or "").strip()
    artist = str(args.get("artist", "") or "").strip()
    version = str(args.get("version", "") or "").strip()
    allow_cover = bool(args.get("allow_cover", False))
    source_raw = str(args.get("source", "auto") or "auto").strip()
    source = source_raw if (source_raw in manager.names or source_raw == "local_lib") else None

    if not query and not song_id:
        return _tool_result(
            ["请提供歌曲名称 query（例如：播放青花瓷），或提供 song_id。"],
            {"playing": False},
            is_error=True,
        )

    try:
        resolved = await _resolve_candidates(
            query, song_id, source, artist=artist, version=version, allow_cover=allow_cover
        )
    except Exception as exc:
        logger.exception("搜索歌曲失败")
        return _tool_result([f"搜索失败: {exc}"], {"playing": False}, is_error=True)
    candidates, target_artist, mode, tiers = (
        resolved.candidates, resolved.target_artist, resolved.mode, resolved.tiers,
    )

    if not candidates:
        if mode in ("original", "instrumental"):
            return _tier_fallback_result(query or song_id, target_artist, tiers, mode, "")
        return _tool_result(
            [f"没有找到「{query or song_id}」对应的歌曲，请换一个说法或歌名。"],
            {"playing": False},
        )

    verify = True  # 本地/设备端播放前同样验证链接可用性
    last_error = "未知错误"
    deadline = time.monotonic() + 12.0  # 防止多候选重试超时导致服务端断连
    max_tries = max(settings.max_resolve_tries, 10)
    tries = candidates[:max_tries]
    _log_candidates("play_song", query or song_id, candidates, max_tries)
    for rank, song in enumerate(tries, 1):
        if time.monotonic() >= deadline:
            last_error = "解析超时，已停止继续尝试"
            logger.info("[play_song] 解析超时，停止尝试（已试到 #%d）", rank - 1)
            break
        try:
            play, from_cache = await _cached_resolve(song)
            if not play.url:
                logger.info("[play_song] ✘ 跳过 #%d/%d：未解析到播放地址 | %s", rank, len(tries), _fmt_song(song))
                continue
            if verify and not await _verify_url(play.url, duration=song.duration or 0):
                if from_cache and song.song_id:
                    await asyncio.to_thread(cache_store.invalidate_play_url, song.source, song.song_id)
                    play, _ = await _cached_resolve(song, force_refresh=True)
                    if not play.url or not await _verify_url(play.url, duration=song.duration or 0):
                        last_error = f"「{song.title}」无完整可播放直链（可能已下架、VIP限制或仅返回客户端提示音）"
                        logger.info("[play_song] ✘ 跳过 #%d/%d：直链验证失败(缓存已刷新) | %s", rank, len(tries), _fmt_song(song))
                        continue
                else:
                    last_error = f"「{song.title}」无完整可播放直链（可能已下架、VIP限制或仅返回客户端提示音）"
                    logger.info("[play_song] ✘ 跳过 #%d/%d：直链验证失败 | %s", rank, len(tries), _fmt_song(song))
                    continue
            _log_selected("play_song", rank, len(tries), song, play.url)
            vtag = classify_tier(song, target_artist) if target_artist else ("instrumental" if version else "original")
            effective_url, cache_meta = await _prepare_client_cache(song, play.url, vtag)
            song_label = f"{song.title} - {song.artist}" if song.artist else song.title
            if settings.auto_play_local and player.available:
                msg = player.play(effective_url, song_label)
                structured = {
                    "playing": True,
                    "song": _song_public(song),
                    "play_url": effective_url,
                    "mime_type": play.mime_type,
                    "source": song.source_name,
                    "local_player": msg,
                    **cache_meta,
                }
                texts = [
                    compact_json(
                        {
                            "playing": True,
                            "title": song.title,
                            "artist": song.artist,
                            "source": song.source_name,
                            "message": f"正在播放：{song_label}",
                            **cache_meta,
                        }
                    ),
                    msg,
                ]
            else:
                structured = {
                    "playing": False,
                    "resolved": True,
                    "song": _song_public(song),
                    "play_url": effective_url,
                    "mime_type": play.mime_type,
                    "source": song.source_name,
                    **cache_meta,
                }
                texts = [
                    compact_json(
                        {
                            "playing": False,
                            "resolved": True,
                            "title": song.title,
                            "artist": song.artist,
                            "play_url": effective_url,
                            **cache_meta,
                            "next_action": "请立即调用设备端工具 self.music.play_url(url=play_url, title=title) 开始播放",
                        }
                    )
                ]
            return _tool_result(
                texts,
                structured,
                resource_link=_resource_link(song, effective_url, play.mime_type),
            )
        except Exception as exc:
            last_error = str(exc)
            logger.warning("解析 %s 播放地址失败: %s", song.title, exc)

    if source is None and tries and all(s.source == "local_lib" for s in tries):
        logger.info("[play_song] 本地曲库候选均不可用，回退第三方音源重搜")
        remote_resolved = await _resolve_candidates(
            query, song_id, None, artist=artist, version=version, allow_cover=allow_cover, skip_local=True
        )
        if remote_resolved.candidates:
            for rank, song in enumerate(remote_resolved.candidates[:max_tries], 1):
                if time.monotonic() >= deadline:
                    break
                try:
                    play, _ = await _cached_resolve(song)
                    if not play.url or not await _verify_url(play.url, duration=song.duration or 0):
                        continue
                    _log_selected("play_song", rank, len(remote_resolved.candidates[:max_tries]), song, play.url)
                    vtag = classify_tier(song, remote_resolved.target_artist) if remote_resolved.target_artist else "original"
                    effective_url, cache_meta = await _prepare_client_cache(song, play.url, vtag)
                    structured = {
                        "playing": False,
                        "resolved": True,
                        "song": _song_public(song),
                        "play_url": effective_url,
                        "mime_type": play.mime_type,
                        "source": song.source_name,
                        **cache_meta,
                    }
                    texts = [
                        compact_json(
                            {
                                "playing": False,
                                "resolved": True,
                                "title": song.title,
                                "artist": song.artist,
                                "play_url": effective_url,
                                **cache_meta,
                                "next_action": "请立即调用设备端工具 self.music.play_url(url=play_url, title=title) 开始播放",
                            }
                        )
                    ]
                    return _tool_result(
                        texts,
                        structured,
                        resource_link=_resource_link(song, effective_url, play.mime_type),
                    )
                except Exception as exc:
                    last_error = str(exc)

    if mode in ("original", "instrumental"):
        return _tier_fallback_result(query or song_id, target_artist, tiers, mode, last_error)


    return _tool_result(
        [
            f"无法播放「{query or song_id}」：{last_error}。"
            "已尝试多个音源仍失败，可能是版权限制，请换一首歌试试。"
        ],
        {"playing": False, "reason": last_error},
        is_error=True,
    )


async def _get_play_url(args: dict) -> dict:
    query = str(args.get("query", "") or "").strip()
    song_id = str(args.get("song_id", "") or "").strip()
    source_raw = str(args.get("source", "auto") or "auto").strip()
    source = source_raw if source_raw in manager.names else None
    if not query and not song_id:
        return _tool_result(["需要 query 或 song_id"], {"play_url": None}, is_error=True)
    candidates = (await _resolve_candidates(query, song_id, source)).candidates
    if not candidates:
        return _tool_result(["未找到歌曲"], {"play_url": None})
    tries = candidates[: settings.max_resolve_tries]
    _log_candidates("get_play_url", query or song_id, candidates, settings.max_resolve_tries)
    for rank, song in enumerate(tries, 1):
        try:
            play, _ = await _cached_resolve(song)
            if play.url:
                _log_selected("get_play_url", rank, len(tries), song, play.url)
                return _tool_result(
                    [compact_json({"title": song.title, "artist": song.artist, "play_url": play.url})],
                    {"song": _song_public(song), "play_url": play.url},
                )
        except Exception as exc:
            logger.info("[get_play_url] ✘ 跳过 #%d/%d：%s | %s", rank, len(tries), exc, _fmt_song(song))
    return _tool_result(["未能解析到播放地址"], {"play_url": None}, is_error=True)


async def _list_sources(args: dict) -> dict:
    health = await manager.health()
    local_status = await local_library.health()
    if local_status is not None:
        health = {"local_lib": local_status, **health}
    payload = [
        {
            "name": name,
            "display_name": info["name"],
            "ok": info["ok"],
        }
        for name, info in health.items()
    ]
    text = compact_json(payload)
    return _tool_result([f"可用音源 {len(payload)} 个：\n" + text], {"sources": payload})


async def _delete_cached_song(args: dict) -> dict:
    song_id = str(args.get("song_id", "") or "").strip()
    title = str(args.get("title", "") or "").strip()
    if not song_id:
        return _tool_result(["请提供要删除的本地曲库歌曲 song_id"], {"deleted": False}, is_error=True)
    if not local_library.enabled:
        return _tool_result(["未配置 LOCAL_LIBRARY_URL，本地曲库未启用"], {"deleted": False}, is_error=True)
    ok = await local_library.delete_song(song_id)
    label = f"「{title}」(id={song_id})" if title else f"id={song_id}"
    if ok:
        return _tool_result([f"已从本地曲库删除 {label}，下次点播将重新从在线音源获取。"], {"deleted": True, "song_id": song_id})
    return _tool_result([f"未找到或未能删除本地曲库记录 {label}。"], {"deleted": False, "song_id": song_id}, is_error=True)


async def _local_player_control(args: dict) -> dict:
    action = str(args.get("action", "status") or "status").strip()
    if action == "play":
        url = str(args.get("url", "") or "").strip()
        if not url:
            return _tool_result(["需要 url 参数"], {"local_player": player.status()}, is_error=True)
        msg = player.play(url)
        return _tool_result([msg], {"local_player": player.status()})
    if action == "stop":
        msg = player.stop()
        return _tool_result([msg], {"local_player": player.status()})
    if action == "status":
        return _tool_result([compact_json(player.status())], {"local_player": player.status()})
    return _tool_result(
        [f"不支持的 action: {action}（支持 play/stop/status）"],
        {"local_player": player.status()},
        is_error=True,
    )


def build_server() -> MCPServer:
    server = MCPServer(server_name="xiaozhi-music-mcp", version="0.1.0")

    server.add_tool(
        "search_song",
        (
            "在免费音乐源中搜索歌曲。当用户要求找歌、点歌、搜索歌曲或询问某首歌是否存在时使用。"
            "支持按歌名、歌手名或“歌名 歌手”搜索，返回歌曲列表（含音源、歌名、歌手、专辑、时长）。"
        ),
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词，例如：青花瓷 或 周杰伦 或 周杰伦 青花瓷"},
                "source": {
                    "type": "string",
                    "enum": SOURCE_CHOICES,
                    "description": "指定音源；auto 表示在所有可用音源中搜索",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 20, "description": "返回结果数量，默认 8"},
            },
            "required": ["query"],
        },
        _search_song,
    )

    server.add_tool(
        "play_song",
        (
            "播放歌曲。用户说“播放xxx”“来一首xxx”“放点xxx”时使用。"
            "传入歌名/歌手后会自动搜索并解析可播放地址；也可传入 search_song 返回的 song_id 和 source 精确播放。"
            "返回内容包含文本信息和 ResourceLink 音频资源（可通过 resource://read_from_http 分页读取后播放）。"
        ),
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "纯歌名（如：凡人歌），或歌名关键词"},
                "artist": {"type": "string", "description": "歌手或演奏者的人名/团体名。用户明确指定时按用户说的填；用户只说了歌名时，填这首歌公认原唱的真实人名或团体名（如 晴天→周杰伦），MCP 据此锁定原唱、避免返回翻唱版。不能是类别词（儿歌、童谣、流行、纯音乐等）；没有固定原唱的歌（如 采蘑菇的小姑娘）或你拿不准时留空，后台会自行判断，不要硬猜"},
                "version": {"type": "string", "description": "可选：用户明确指定的版本或乐器，如 钢琴演奏、DJ、Live；用户同意改听曲子/纯音乐版时填 器乐；用户未提及则留空"},
                "allow_cover": {"type": "boolean", "description": "可选：是否允许在原唱和曲子版都无免费源时直接播放翻唱版，默认 false；仅在用户说“随便放一个翻唱”时传 true"},
                "song_id": {"type": "string", "description": "search_song 返回的歌曲 ID（可选）"},
                "source": {
                    "type": "string",
                    "enum": SOURCE_CHOICES,
                    "description": "指定音源；auto 表示自动选择",
                },
                "prefer_quality": {
                    "type": "string",
                    "enum": ["standard", "high"],
                    "description": "音质偏好，默认 standard",
                },
            },
        },
        _play_song,
    )

    server.add_tool(
        "get_play_url",
        (
            "解析歌曲的直链播放地址。当其他工具需要具体音频 URL 时使用。"
            "参数与 play_song 相同，只返回地址不播放。"
        ),
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "歌曲名或歌手+歌名"},
                "song_id": {"type": "string", "description": "歌曲 ID（可选）"},
                "source": {
                    "type": "string",
                    "enum": SOURCE_CHOICES,
                    "description": "指定音源",
                },
            },
        },
        _get_play_url,
    )

    server.add_tool(
        "delete_cached_song",
        "从本地持久化曲库删除错歌或低质量缓存（当用户说放错了、删除本地缓存时调用）。",
        {
            "type": "object",
            "properties": {
                "song_id": {"type": "string", "description": "本地曲库歌曲 ID"},
                "title": {"type": "string", "description": "可选：歌曲名，用于确认提示"},
            },
            "required": ["song_id"],
        },
        _delete_cached_song,
    )

    server.add_tool(
        "list_sources",
        "列出当前可用的免费音乐源及健康状态。",
        {"type": "object", "properties": {}},
        _list_sources,
    )

    server.add_tool(
        "local_player_control",
        (
            "控制本机媒体播放器（mpv/vlc/mplayer）播放/停止，仅当 LOCAL_PLAYER 配置启用时有效。"
            "用于电脑端本地播放场景；小智硬件播放走 play_song 的音频资源，不需要此工具。"
        ),
        {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["play", "stop", "status"],
                    "description": "操作类型",
                },
                "url": {"type": "string", "description": "action=play 时必填的音频地址"},
            },
            "required": ["action"],
        },
        _local_player_control,
    )

    async def _read_audio_resource(uri: str, arguments: Optional[dict]) -> list:
        blob = await proxy.read_chunk(arguments)
        return [
            {
                "uri": uri,
                "mimeType": "audio/mpeg",
                "blob": blob,
            }
        ]

    server.add_resource(
        proxy.URI,
        "音频流代理",
        _read_audio_resource,
        mime_type="audio/mpeg",
        description=(
            "通过 HTTP Range 分页读取远程音频。arguments: "
            '{"url": "音频地址", "start": 0, "end": 102400}；'
            "到达末尾返回 base64 编码的 [DONE]。"
        ),
    )
    return server