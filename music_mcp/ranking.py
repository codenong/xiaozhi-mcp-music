from __future__ import annotations

import re
from typing import Iterable

from music_mcp.models import Song

# 时长（秒）短于此值的多为铃声/前奏/试听片段，直接丢弃（时长未知=0 不受影响）
MIN_SONG_SECONDS = 30

# 底线拦截词：即使在合集查询或兜底模式下也不应播放的非歌曲内容
MINIMAL_REJECT_TAGS: tuple[str, ...] = (
    "伴奏",
    "纯伴奏",
    "和声伴奏",
    "消音",
    "卡拉ok",
    "ktv",
    "铃声",
    "试听",
    "直播",
    "播客",
    "电台",
)

HARD_REJECT_TAGS: tuple[str, ...] = (
    "伴奏",
    "纯伴奏",
    "和声伴奏",
    "消音",
    "卡拉ok",
    "ktv",
    "铃声",
    "高潮版",
    "片段",
    "试听",
    "dj",
    "remix",
    "变速",
    "加快",
    "0.8x",
    "0.9x",
    "1.2x",
    "慢摇",
    "电音版",
    "夜店版",
    "广场舞",
    "喊麦",
    "ai翻唱",
    "鬼畜",
    "直播",
    "弹唱",
    "播客",
    "电台",
    "翻唱主播",
    "3d",
    "环绕",
    "立体声",
    "升调",
    "降调",
    "slowed",
    "reverb",
    "sped up",
    "8d",
)

# 电台/栏目/晚会类专辑特征：命中时降入 fallback_pool，避免压过正式录音室/官方Live
PROGRAM_ALBUM_TAGS: tuple[str, ...] = (
    "时刻",
    "节目",
    "晚会",
    "盛典",
    "颁奖",
    "访谈",
    "有声",
)
_RADIO_DATE_RE = re.compile(r"(?:19|20)\d{6}")
# 权威广播电台 / 央视音乐频道 / 专业广播合唱与交响乐团：通常使用正版录音室母带，不应被“电台/节目”误杀
_AUTHORITATIVE_MEDIA_RE = re.compile(
    r"中央.{0,6}(?:人民)?广播电台|中央广播电视总台|cctv|央视|音乐频道|中国之声|文艺之声|少年广播合唱团|广播合唱团|爱乐乐团|交响乐团",
    re.IGNORECASE,
)

SOFT_PENALTY_TAGS: tuple[str, ...] = (
    "live",
    "现场",
    "演唱会",
    "翻唱",
    "cover",
    "钢琴版",
    "吉他版",
    "纯音乐",
    "二胡",
    "古筝",
    "琵琶",
    "笛子",
    "箫",
    "小提琴",
    "萨克斯",
    "尤克里里",
    "钢琴",
    "吉他",
    "器乐",
    "乐器",
    "轻音乐",
    "八音盒",
    "ai生成",
    "串烧",
    "合集",
    "女声版",
    "男声版",
    "戏腔",
    "影视版",
    "广播剧",
    "朗诵",
)

# 同义标签组：用户请求其中任意一个，整组都视为已请求
TAG_GROUPS: tuple[tuple[str, ...], ...] = (
    ("live", "现场", "演唱会"),
    ("翻唱", "cover"),
    ("钢琴版", "钢琴", "吉他版", "吉他"),
    ("纯音乐", "器乐", "乐器", "轻音乐"),
    ("女声版", "男声版"),
)


# 具体乐器词；用户请求其中任意一个时，专辑名里的泛器乐标签（如"轻音乐"）也不应扣分
INSTRUMENT_TAGS: tuple[str, ...] = (
    "二胡", "古筝", "琵琶", "笛子", "箫", "小提琴", "萨克斯", "尤克里里",
    "钢琴", "吉他", "钢琴版", "吉他版",
)
GENERIC_INSTRUMENTAL_TAGS: tuple[str, ...] = ("纯音乐", "器乐", "乐器", "轻音乐", "八音盒")


def _expand_groups(requested: set[str]) -> set[str]:
    expanded = set(requested)
    if requested.intersection(INSTRUMENT_TAGS):
        expanded.update(GENERIC_INSTRUMENTAL_TAGS)
    for group in TAG_GROUPS:
        if requested.intersection(group):
            expanded.update(group)
    return expanded


SOURCE_WEIGHTS: dict[str, float] = {
    "local_lib": 100.0,
    "kuwo": 20.0,
    "netease": 18.0,
    "migu": 12.0,  # 实测免费曲目可稳定取链（见 scripts/probe_migu.py），上调一档
    "qq": 15.0,
    "kugou": 5.0,
}

# 合集 / 金曲 / 歌单类泛查询关键词：命中时切到宽松模式，避免把“十大金曲”过滤成 0 条
COLLECTION_QUERY_KEYWORDS: tuple[str, ...] = (
    "十大",
    "金曲",
    "经典",
    "热门",
    "热歌",
    "精选",
    "歌单",
    "合集",
    "串烧",
    "怀旧",
    "排行",
    "排行榜",
    "代表作",
    "top",
)

COLLECTION_EXEMPT_TAGS: set[str] = {
    "串烧",
    "合集",
    "live",
    "现场",
    "演唱会",
    "dj",
    "remix",
}


def _is_collection_query(query_lower: str) -> bool:
    return any(kw in query_lower for kw in COLLECTION_QUERY_KEYWORDS)


def _strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text or "")


def _extract_core_title(title: str) -> str:
    cleaned = re.sub(r"[\(\[（【].*?[\)\]）】]", "", _strip_html(title))
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def _requested_tags(query_lower: str, tags: Iterable[str]) -> set[str]:
    return {tag for tag in tags if tag in query_lower}


# 大模型有时会把"类别"当成歌手填进 artist（如《采蘑菇的小姑娘》填"儿歌"）。这些词不是歌手，不能用来锁定原唱。
GENRE_LABELS: frozenset[str] = frozenset({
    "儿歌", "童谣", "儿童歌曲", "儿童歌", "少儿", "少儿歌曲", "幼儿歌曲", "民歌", "红歌", "戏曲",
    "流行", "流行歌曲", "流行音乐", "经典", "经典老歌", "老歌", "怀旧", "怀旧金曲", "金曲",
    "纯音乐", "轻音乐", "器乐", "钢琴曲", "古典", "古风", "摇滚", "民谣", "说唱", "嘻哈", "电音", "舞曲", "dj",
    "群星", "佚名", "未知", "不详", "不明", "原唱", "歌手", "各种艺术家", "various artists", "unknown",
})


def is_genre_label(artist: str) -> bool:
    """artist 是否只由类别词构成（如"儿歌"、"儿歌 童谣"），而不是真实的歌手/团体名。"""
    text = _strip_html(artist or "").strip().lower()
    if text in GENRE_LABELS:  # 整串就是一个类别词（含 "various artists" 这种带空格的）
        return True
    parts = [p for p in re.split(r"[\s/、,&，;；+]+", text) if p]
    return bool(parts) and all(p in GENRE_LABELS for p in parts)


def _artist_parts(artist: str) -> list[str]:
    cleaned = re.sub(r"[\(\[（【].*?[\)\]）】]", "", _strip_html(artist))
    return [p.strip().lower() for p in re.split(r"[/、,&;；]+", cleaned) if p.strip()]


def _artist_part_equals(part: str, target: str) -> bool:
    if part == target:
        return True
    # 中文名防前缀误匹配（如 "王菲" 不应命中 "王菲菲" / "王菲儿"）
    pat = rf"(?<![\u4e00-\u9fffa-z0-9]){re.escape(target)}(?![\u4e00-\u9fffa-z0-9])"
    return bool(re.search(pat, part))


def song_is_exact_artist(song: Song, target_artist: str) -> bool:
    """判断歌曲歌手是否为纯粹的目标原唱（非主播拼盘/合唱蹭名）。"""
    t = (target_artist or "").strip().lower()
    if not t:
        return False
    parts = _artist_parts(song.artist or "")
    return len(parts) == 1 and _artist_part_equals(parts[0], t)


def song_matches_artist(song: Song, target_artist: str) -> bool:
    """判断歌曲歌手是否命中目标歌手（过滤含直播/弹唱等杂质歌手名）。"""
    t = (target_artist or "").strip().lower()
    a = _strip_html(song.artist or "").strip().lower()
    if not t or not a:
        return False
    if any(bad in a for bad in ("直播", "弹唱", "翻唱", "cover", "dj", "播客", "电台")):
        return False
    parts = _artist_parts(song.artist or "")
    if any(_artist_part_equals(p, t) for p in parts):
        return True
    t_parts = [p for p in re.split(r"[\s/、,&，]+", t) if len(p) >= 2]
    return bool(t_parts and any(_artist_part_equals(p, tp) for p in parts for tp in t_parts))


def _marker_text(song: Song) -> str:
    """音源提供的可靠版本标记（如咪咕 tags 白名单），并入版本判断。"""
    extra = getattr(song, "extra", None) or {}
    tags = extra.get("version_tags") if isinstance(extra, dict) else None
    return " ".join(t for t in tags if isinstance(t, str)).lower() if tags else ""


def filter_and_rank_songs(
    songs: list[Song],
    query: str,
    allow_fallback: bool = True,
    target_artist: str = "",
    target_version: str = "",
    include_soft: bool = False,
) -> list[Song]:
    """根据查询意图过滤低质量/非原版结果并跨音源重排。

    include_soft=True 时，Live/翻唱/器乐等"软降权"版本不再被丢弃，而是排在后面一并返回，
    由调用方用 classify_tier 分档使用。
    """
    if not songs:
        return []

    effective_q = f"{query} {target_artist} {target_version}".strip()
    q_lower = effective_q.lower()
    if not q_lower:
        return list(songs)
    core_query_lower = (query or "").lower().strip()
    target_version_l = (target_version or "").strip().lower()

    tokens = [t for t in re.split(r"[\s\-—/]+", q_lower) if t]
    collection_mode = _is_collection_query(q_lower)
    requested_hard = _requested_tags(q_lower, HARD_REJECT_TAGS)
    requested_soft = _expand_groups(_requested_tags(q_lower, SOFT_PENALTY_TAGS))
    if collection_mode:
        requested_hard |= COLLECTION_EXEMPT_TAGS
        requested_soft |= COLLECTION_EXEMPT_TAGS

    requested_all = requested_hard | requested_soft
    # 去掉版本词后剩下的才是"关键词"（歌名/歌手），如「沧海一声笑 二胡」→ 沧海一声笑
    keyword_text = q_lower
    for tag in sorted(requested_all, key=len, reverse=True):
        keyword_text = keyword_text.replace(tag, " ")
    if collection_mode:
        for kw in sorted(COLLECTION_QUERY_KEYWORDS, key=len, reverse=True):
            keyword_text = keyword_text.replace(kw, " ")
    keyword_tokens = [t for t in re.split(r"[\s\-—/]+", keyword_text) if t]

    scored: list[tuple[float, Song]] = []
    fallback_pool: list[tuple[float, Song]] = []
    minimal_pool: list[tuple[float, Song]] = []

    for song in songs:
        title_l = _strip_html(song.title or "").lower()
        artist_l = _strip_html(song.artist or "").lower()
        album_l = _strip_html(song.album or "").lower()
        meta_text = f"{title_l} {album_l} {artist_l} {_marker_text(song)}"

        if song.duration and 0 < song.duration < MIN_SONG_SECONDS:
            continue

        if not any(tag in meta_text and tag not in requested_hard for tag in MINIMAL_REJECT_TAGS):
            minimal_pool.append((SOURCE_WEIGHTS.get(song.source, 0.0), song))

        is_auth_media = bool(_AUTHORITATIVE_MEDIA_RE.search(meta_text))
        eff_requested_hard = requested_hard | {"电台"} if is_auth_media else requested_hard
        if any(tag in meta_text and tag not in eff_requested_hard for tag in HARD_REJECT_TAGS):
            continue

        # 过滤歌名完全不相关的干扰项（例如搜 "王菲 如愿" 时混入的 "人间 - 王菲"）
        # 查询里的版本词（live/二胡等）、合集泛词（十大/金曲等）和歌手名不参与"歌名相关性"判断；
        # 其余关键词必须出现在标题或歌手里（兼容 "周杰伦晴天" 这种无空格写法）
        if core_query_lower and core_query_lower not in title_l:
            relevance_text = core_query_lower
            for tag in sorted(requested_all, key=len, reverse=True):
                relevance_text = relevance_text.replace(tag, " ")
            if collection_mode:
                for kw in sorted(COLLECTION_QUERY_KEYWORDS, key=len, reverse=True):
                    relevance_text = relevance_text.replace(kw, " ")
            if target_artist:
                relevance_text = relevance_text.replace(target_artist.strip().lower(), " ")
            q_toks = [t for t in re.split(r"[\s\-—/]+", relevance_text) if t]
            haystacks = (title_l, artist_l, f"{artist_l}{title_l}", f"{title_l}{artist_l}")
            if q_toks and not all(any(tok in h for h in haystacks) for tok in q_toks):
                continue

        score = SOURCE_WEIGHTS.get(song.source, 0.0)

        core_title = _extract_core_title(song.title or "")
        if core_title:
            if core_title == core_query_lower or core_title == q_lower:
                score += 55.0
            elif core_title in q_lower or (core_query_lower and core_query_lower in core_title):
                score += 38.0
            elif any(tok in core_title for tok in tokens):
                score += 15.0

        # 标题包含括号修饰但用户未要求特殊版本时轻微扣分
        if title_l != core_title and not (requested_hard or requested_soft or target_version_l or collection_mode):
            score -= 6.0

        # 明确目标歌手强锁定（用户指定或 MCP 静默查到的原唱）
        if target_artist:
            if song_is_exact_artist(song, target_artist):
                score += 80.0
            elif song_matches_artist(song, target_artist):
                score += 20.0
            else:
                score -= 60.0
        else:
            artist_tokens = [tok for tok in tokens if tok not in core_title]
            if artist_tokens and any(tok in artist_l for tok in artist_tokens):
                score += 30.0

        # 用户指定版本词额外加分（如 "钢琴演奏" / "Live" / "DJ"）
        if target_version_l and (target_version_l in meta_text or target_version_l in artist_l):
            score += 45.0

        # 正式专辑加分
        if (song.album or "").strip():
            score += 5.0

        # 权威电台 / CCTV 音乐频道 / 专业乐团通常采用正版录音室音源，给予质量加分
        if is_auth_media:
            score += 25.0

        # 时长合理性校验：优先 3~6 分钟完整曲目；合集模式不惩罚 >600s 的长串烧/合集
        if song.duration is not None and song.duration > 0:
            if collection_mode and song.duration > 420:
                score += 10.0
            elif 180 <= song.duration <= 360:
                score += 18.0
            elif (150 <= song.duration < 180) or (360 < song.duration <= 420):
                score += 10.0
            elif 90 <= song.duration < 150:
                score -= 12.0
            elif song.duration < 90 or song.duration > 600:
                score -= 35.0
        else:
            score -= 12.0

        # 用户明确要求某种版本（Live/伴奏等）时，命中该版本的歌曲优先；
        # 但标题和歌手都不含任何查询关键词的歌曲（如只是专辑名带"二胡"）不吃这个加分
        if requested_all and any(tag in meta_text for tag in requested_all):
            if keyword_tokens and not any(tok in title_l or tok in artist_l for tok in keyword_tokens):
                pass
            else:
                score += 40.0

        is_program_album = (not is_auth_media) and bool(
            _RADIO_DATE_RE.search(album_l)
            or any(tag in album_l and tag not in q_lower for tag in PROGRAM_ALBUM_TAGS)
        )
        hit_soft = is_program_album or any(
            tag in meta_text and tag not in requested_soft for tag in SOFT_PENALTY_TAGS
        )
        if hit_soft:
            fallback_pool.append((score - 50.0, song))
        else:
            scored.append((score, song))

    if include_soft:
        merged = scored + fallback_pool
        merged.sort(key=lambda item: item[0], reverse=True)
        return [song for _, song in merged]

    scored.sort(key=lambda item: item[0], reverse=True)
    if scored or not allow_fallback:
        return [song for _, song in scored]

    fallback_pool.sort(key=lambda item: item[0], reverse=True)
    if fallback_pool:
        return [song for _, song in fallback_pool]

    # 终极保底：平台返回了有效结果但全被严格规则洗掉时，返回未命中底线拦截词的候选
    if minimal_pool:
        minimal_pool.sort(key=lambda item: item[0], reverse=True)
        return [song for _, song in minimal_pool]

    return []


# 器乐/曲子标签：命中即归为"曲子"档（无论演奏者是谁）
INSTRUMENTAL_TAGS: tuple[str, ...] = (
    "纯音乐", "器乐", "乐器", "轻音乐", "演奏", "instrumental", "八音盒",
    "钢琴", "吉他", "二胡", "古筝", "琵琶", "笛子", "箫", "小提琴", "萨克斯", "尤克里里",
)


def classify_tier(song: Song, target_artist: str) -> str:
    """把候选歌曲分档：original（目标歌手本人，含其 Live）/ instrumental（曲子）/ cover（其他人翻唱）。"""
    meta = _strip_html(
        f"{song.title or ''} {song.album or ''} {song.artist or ''} {_marker_text(song)}"
    ).lower()
    if any(tag in meta for tag in INSTRUMENTAL_TAGS):
        return "instrumental"
    if song_matches_artist(song, target_artist):
        return "original"
    return "cover"
