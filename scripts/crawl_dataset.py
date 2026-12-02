"""数据集采集：按类别种子做「雪球式」搜索，记录各音源返回的候选，为排序模型准备数据。

思路：
  1. 每个类别从一批种子歌名出发，用歌名搜索所有音源，记录全部原始候选（一条记录 = 一个歌名查询 + 它的所有候选）。
  2. 候选里「标题和当前查询不是同一首歌」的条目，筛掉噪声后，作为下一轮的查询（雪球）。
  3. 候选按归一化标题分组（同名歌曲），组内再按歌手拆成「录音」；在同一个录音内用「跨音源时长一致 + 无版本标记」
     自动产出银标签（只是弱监督，不是真值，需要人工抽检）。同名不同歌手的歌不能混在一起比时长，否则成员一多就会偶然凑出一致。

防漂移：每个类别在 dataset_seeds.py 里声明允许的文字（如粤语类只允许汉字标题），不符的候选只记录、不进入雪球；
查询本身在 <2 个音源里搜到本曲（模糊匹配出的垃圾查询）时不从它扩展（--min-own-sources）。
采集后可用 python -m scripts.analyze_dataset <文件> 体检（漂移路径、过大的同名组、银标签覆盖率、音源失败率）。

用法：
    python -m scripts.crawl_dataset --list-categories
    python -m scripts.crawl_dataset --categories kids_cn,pop_classic --per-category 400
    python -m scripts.crawl_dataset --categories kids_cn --per-category 20      # 先小规模试跑
    python -m scripts.crawl_dataset --resume                                    # 断点续爬（默认就是续爬）

输出（默认 dataset/）：
    raw/<类别>.jsonl   每行一个查询及其全部候选、分组、银标签
    state.json         每个类别的待搜队列、各歌手已入队数量（支持断点续爬）

注意：只存元数据（标题/歌手/专辑/时长/来源/标签），不存音频，也不存带签名的播放链接。
每个音源有独立的最小请求间隔（默认 1 秒 + 随机抖动），请不要调得太激进，这些都是非官方接口。
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import random
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from music_mcp.sources import manager

try:  # python -m scripts.crawl_dataset
    from scripts.dataset_seeds import CATEGORIES
except ImportError:  # python scripts/crawl_dataset.py
    from dataset_seeds import CATEGORIES  # type: ignore

SCHEMA_VERSION = 2

# ---------------------------------------------------------------------------
# 标题归一化
# ---------------------------------------------------------------------------

_BRACKETS = re.compile(r"[\(\[（【《<].*?[\)\]）】》>]")
_ANNOTATION_CUT = re.compile(r"\s*[-—–]\s*(?=[\u4e00-\u9fff《「『])")  # 「怒放的生命-《北京青年》…」「xx (Live)-精彩音乐汇」


def core_title(title: str) -> str:
    """去掉 HTML、括号后缀、「-注释」后缀，得到歌曲本名（保留原大小写，用于展示和作为查询）。"""
    t = re.sub(r"<[^>]+>", "", title or "")
    t = _BRACKETS.sub(" ", t)
    parts = _ANNOTATION_CUT.split(t, maxsplit=1)
    t = parts[0] if parts and parts[0].strip() else t
    return re.sub(r"\s+", " ", t).strip()


def title_key(title: str) -> str:
    """去重用的键：小写，只保留汉字/字母/数字。"""
    # 汉字、日文假名、韩文、字母、数字都保留（否则《アイドル》这类标题会归一化成空串）
    return re.sub(r"[^\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7afa-z0-9]", "", core_title(title).lower())


def script_counts(text: str) -> Counter:
    counts: Counter = Counter()
    for ch in text or "":
        o = ord(ch)
        if 0x4E00 <= o <= 0x9FFF:
            counts["cjk"] += 1
        elif 0x3040 <= o <= 0x30FF:
            counts["kana"] += 1
        elif 0xAC00 <= o <= 0xD7AF:
            counts["hangul"] += 1
        elif ch.isascii() and ch.isalpha():
            counts["latin"] += 1
    return counts


def script_of(text: str) -> str:
    """标题的主要文字：cjk（汉字）/ kana（假名）/ hangul（韩文）/ latin（字母）/ other。"""
    counts = script_counts(text)
    return counts.most_common(1)[0][0] if counts else "other"


def script_matches(text: str, allowed_scripts: Optional[Tuple[str, ...]]) -> bool:
    """校验文本是否符合类别允许的文字；cjk 类禁止夹带日文假名或韩文。"""
    if not allowed_scripts:
        return True
    counts = script_counts(text)
    if not counts:
        return "other" in allowed_scripts
    dom = counts.most_common(1)[0][0]
    if dom not in allowed_scripts:
        return False
    if "kana" in counts and "kana" not in allowed_scripts:
        return False
    if "hangul" in counts and "hangul" not in allowed_scripts:
        return False
    return True


def first_artist(artist: str) -> str:
    a = re.sub(r"<[^>]+>", "", artist or "")
    return re.split(r"[/、,&，]+", a)[0].strip().lower()


# ---------------------------------------------------------------------------
# 版本标记与噪声
# ---------------------------------------------------------------------------

MARKER_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("live", r"live|现场|演唱会|音乐会"),
    ("dj", r"dj|remix|混音|慢摇|舞曲版|电音"),
    ("accompaniment", r"伴奏|消音|karaoke|卡拉ok|ktv"),
    ("instrumental", r"纯音乐|器乐|instrumental|钢琴|吉他|二胡|古筝|琵琶|笛子|箫|小提琴|萨克斯|尤克里里|八音盒|演奏"),
    ("cover", r"翻唱|cover|女声版|男声版|戏腔|改编"),
    ("speed_pitch", r"加速|降调|升调|变速|0\.[89]x|1\.[25]x"),
    ("dance", r"广场舞|吉特巴|恰恰|伦巴|慢三|慢四|拉丁"),
    ("ai", r"ai生成|ai二创|ai翻唱"),
    ("medley", r"串烧|合集|联唱|大全"),
    ("clip", r"铃声|片段|高潮版|试听|前奏"),
    ("radio", r"电台|主播|广播剧|朗诵|有声|播客|直播"),
)
_MARKER_RES = [(name, re.compile(pat, re.IGNORECASE)) for name, pat in MARKER_PATTERNS]

# 搜索结果里这些条目不适合作为下一轮的查询
_NOISE_RE = re.compile(r"[+|：:]|http|电台|主播|直播|伴奏|串烧|合集|dj|remix|铃声|广播剧|朗诵|教程|教学|翻唱|cover|片段|fm\b", re.IGNORECASE)
_STORY_RE = re.compile(r"喜马拉雅|蜻蜓fm|有声书|睡前故事|哄睡|评书|相声|故事会|儿童故事", re.IGNORECASE)


def infer_dynamic_category(title: str, artist: str = "", album: str = "", extra: Optional[dict] = None) -> Optional[str]:
    """根据标题/歌手/专辑/标签推断跨类归属，用于动态路由而不丢弃有效条目。"""
    tags = ""
    if isinstance(extra, dict):
        gt = extra.get("genre_tags")
        if isinstance(gt, list):
            tags = " ".join(str(x) for x in gt)
    blob = f"{title} {artist} {album} {tags}"
    if _STORY_RE.search(blob):
        return "story_audiobook"
    counts = script_counts(title)
    if counts.get("kana"):
        return "jp_anime"
    if counts.get("hangul"):
        return "kpop"
    if counts and counts.most_common(1)[0][0] == "latin":
        return "en_pop"
    if "粤语" in tags:
        return "cantonese"
    if "儿歌" in tags or "童谣" in tags:
        return "kids_cn"
    return None


def version_markers(title: str, album: str, artist: str, extra: Optional[dict] = None) -> List[str]:
    tags = ""
    if isinstance(extra, dict):
        vt = extra.get("version_tags")
        if isinstance(vt, list):
            tags = " ".join(str(x) for x in vt)
    text = f"{re.sub(r'<[^>]+>', '', title or '')} {album or ''} {re.sub(r'<[^>]+>', '', artist or '')} {tags}"
    return sorted({name for name, rx in _MARKER_RES if rx.search(text)})


def looks_noisy(title: str, artist: str = "") -> bool:
    raw = re.sub(r"<[^>]+>", "", title or "")
    core = core_title(title)
    if not core or len(core) < 2 or len(core) > 40:
        return True
    if re.fullmatch(r"[\d\s.\-_]+", core):
        return True
    if _NOISE_RE.search(raw) or _NOISE_RE.search(artist or ""):
        return True
    return False


# ---------------------------------------------------------------------------
# 银标签：跨音源时长一致 + 无版本标记 → 大概率是原版录音室版
# ---------------------------------------------------------------------------

DURATION_TOLERANCE = 6  # 秒


def _is_restricted(m: Dict[str, Any]) -> bool:
    ex = m.get("extra") or {}
    return ex.get("privilege") == 10 or ex.get("payplay") == 1


def silver_for_group(members: List[Dict[str, Any]]) -> Dict[str, Any]:
    """members 是同一首歌的候选（含 source/duration/markers/i）。返回银标签（弱监督，非真值）。

    付费原版（privilege=10 / payplay=1）虽然不可直接免费播放，但其秒级时长准确，可作为锚点参与一致度支持。
    """
    clean = [m for m in members if not m["markers"]]
    free_clean = [m for m in clean if not _is_restricted(m)] or clean
    best: Optional[Dict[str, Any]] = None
    best_support = 0
    for m in free_clean:
        if m["duration"] <= 0:
            continue
        agree = {
            o["source"] for o in clean
            if o is not m and o["source"] != m["source"] and o["duration"] > 0
            and abs(o["duration"] - m["duration"]) <= DURATION_TOLERANCE
        }
        if len(agree) > best_support:
            best, best_support = m, len(agree)
    if best is None:
        return {"best": None, "confidence": None, "support": 0, "clean_members": len(clean)}
    return {
        "best": best["i"],
        "confidence": "high" if best_support >= 2 else "medium",
        "support": best_support,
        "clean_members": len(clean),
    }


# ---------------------------------------------------------------------------
# 分组：标题级（同名歌曲）→ 录音级（同名同歌手，才可能是同一个录音）
# ---------------------------------------------------------------------------


def group_candidates(cands: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把候选按归一化标题分组；组内再按主要歌手拆成「录音」，银标签只在同一录音内比较时长。

    同名不同歌手的歌（原版、翻唱、重名的别的歌）混在一起比较时长，会因为成员多而偶然凑出「跨音源一致」，
    所以银标签必须限定在同一个（标题，歌手）内。
    """
    by_key: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for c in cands:
        if c["key"]:
            by_key[c["key"]].append(c)
    groups = []
    for key, members in by_key.items():
        by_artist: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for m in members:
            by_artist[first_artist(m["artist"])].append(m)
        recordings = [
            {
                "artist": artist,
                "members": [m["i"] for m in ms],
                "n_sources": len({m["source"] for m in ms}),
                "silver": silver_for_group(ms),
            }
            for artist, ms in by_artist.items()
        ]
        recordings.sort(key=lambda r: (-r["n_sources"], -len(r["members"])))
        groups.append({
            "key": key,
            "title": core_title(members[0]["title"]),
            "members": [m["i"] for m in members],
            "n_sources": len({m["source"] for m in members}),
            "n_artists": len(by_artist),
            "recordings": recordings,
        })
    groups.sort(key=lambda g: (-g["n_sources"], -len(g["members"])))
    return groups


# ---------------------------------------------------------------------------
# 记录构建与下一轮种子选择（纯函数，便于离线测试）
# ---------------------------------------------------------------------------


def _small_extra(extra: Any) -> Dict[str, Any]:
    """只保留小体积的 extra（版本标签、酷狗权限等），并去掉任何形似链接的字段。"""
    if not isinstance(extra, dict):
        return {}
    out = {k: v for k, v in extra.items() if not (isinstance(v, str) and v.startswith("http"))}
    try:
        return out if len(json.dumps(out, ensure_ascii=False)) <= 400 else {}
    except (TypeError, ValueError):
        return {}


def candidate_dict(i: int, song: Any) -> Dict[str, Any]:
    extra = _small_extra(getattr(song, "extra", None))
    title = re.sub(r"<[^>]+>", "", song.title or "")
    artist = re.sub(r"<[^>]+>", "", song.artist or "")
    return {
        "i": i,
        "source": song.source,
        "song_id": song.song_id,
        "title": title,
        "artist": artist,
        "album": song.album or "",
        "duration": int(song.duration or 0),
        "extra": extra,
        "key": title_key(title),
        "markers": version_markers(title, song.album or "", artist, extra),
    }


def build_entry(
    *, category: str, query: str, depth: int, parent: str,
    per_source: Dict[str, Dict[str, Any]], songs: List[Any],
) -> Dict[str, Any]:
    cands = [candidate_dict(i, s) for i, s in enumerate(songs)]
    groups = group_candidates(cands)
    return {
        "v": SCHEMA_VERSION,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "category": category,
        "depth": depth,
        "parent": parent,
        "query": query,
        "key": title_key(query),
        "script": script_of(query),
        "sources": per_source,
        "candidates": cands,
        "groups": groups,
    }


def pick_next_titles(
    cands: List[Dict[str, Any]], qkey: str, seen: set, artist_counts: Dict[str, int],
    k: int, per_artist_cap: int, allowed_scripts: Optional[Tuple[str, ...]] = None,
    discovered: Optional[Dict[str, List[str]]] = None,
) -> List[Tuple[str, str, str]]:
    """从当前查询的候选里挑下一轮的查询：标题与当前查询不是同一首歌、不是噪声、没出现过、文字属于本类别，
    且在 ≥2 个音源出现（防止单源模糊匹配带偏雪球）。越界但跨源稳定的条目可写入 discovered 动态分类池。"""
    stat: Dict[str, Dict[str, Any]] = {}
    routed_stat: Dict[str, Dict[str, Any]] = {}
    for c in cands:
        key = c["key"]
        if not key or key == qkey or key in seen:
            continue
        core = core_title(c["title"])
        dyn_cat = infer_dynamic_category(core, c.get("artist", ""), c.get("album", ""), c.get("extra"))
        if _STORY_RE.search(f"{c.get('title', '')} {c.get('artist', '')} {c.get('album', '')}"):
            if discovered is not None and dyn_cat:
                rs = routed_stat.setdefault(key, {"sources": set(), "title": core, "cat": dyn_cat})
                rs["sources"].add(c["source"])
            continue
        if looks_noisy(c["title"], c["artist"]):
            continue
        if allowed_scripts and not script_matches(core, allowed_scripts):
            if discovered is not None and dyn_cat:
                rs = routed_stat.setdefault(key, {"sources": set(), "title": core, "cat": dyn_cat})
                rs["sources"].add(c["source"])
            continue  # 防漂移：不属于本类别文字的标题不进入本类雪球（仍会作为候选被记录）
        s = stat.setdefault(key, {"sources": set(), "n": 0, "artists": Counter(), "title": core})
        s["sources"].add(c["source"])
        s["n"] += 1
        s["artists"][first_artist(c["artist"])] += 1
    if discovered is not None:
        for rs in routed_stat.values():
            if len(rs["sources"]) >= 2:
                bucket = discovered.setdefault(rs["cat"], [])
                if rs["title"] and rs["title"] not in bucket and len(bucket) < 200:
                    bucket.append(rs["title"])
    ranked = sorted(stat.items(), key=lambda kv: (len(kv[1]["sources"]), kv[1]["n"]), reverse=True)
    out: List[Tuple[str, str, str]] = []
    used: Counter = Counter()
    for key, s in ranked:
        if len(s["sources"]) < 2:
            continue
        artist = s["artists"].most_common(1)[0][0] if s["artists"] else ""
        if artist and artist_counts.get(artist, 0) + used[artist] >= per_artist_cap:
            continue
        out.append((s["title"], key, artist))
        used[artist] += 1
        if len(out) >= k:
            break
    return out


# ---------------------------------------------------------------------------
# 搜索（带按音源限速）
# ---------------------------------------------------------------------------


class Throttle:
    """每个音源一个最小请求间隔（含随机抖动），不同音源之间并行。"""

    def __init__(
        self,
        min_interval: float,
        jitter: float = 0.4,
        per_source_min: Optional[Dict[str, float]] = None,
    ) -> None:
        self.min_interval = min_interval
        self.jitter = jitter
        self.per_source_min = per_source_min or {}
        self._next: Dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def wait(self, name: str) -> None:
        interval = max(self.min_interval, self.per_source_min.get(name, 0.0)) if self.min_interval > 0 else 0.0
        async with self._lock:
            now = time.monotonic()
            start = max(now, self._next.get(name, 0.0))
            self._next[name] = start + interval + random.uniform(0, self.jitter) * (1 if interval else 0)
        delay = start - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)


async def _search_source(name: str, query: str, limit: int, throttle: Throttle, timeout: float):
    src = manager.sources[name]
    await throttle.wait(name)
    t0 = time.monotonic()
    try:
        kwargs: Dict[str, Any] = {"limit": limit}
        if "include_restricted" in inspect.signature(src.search).parameters:
            kwargs["include_restricted"] = True  # 酷狗：保留付费曲，记录 Privilege 字段
        songs = await asyncio.wait_for(src.search(query, **kwargs), timeout=timeout)
        return name, list(songs), {"n": len(songs), "ms": int((time.monotonic() - t0) * 1000), "error": None}
    except Exception as exc:  # 音源失败也要记录，缺失的候选往往就是它造成的
        return name, [], {"n": 0, "ms": int((time.monotonic() - t0) * 1000), "error": f"{type(exc).__name__}: {exc}"[:200]}


async def search_all(query: str, limit: int, throttle: Throttle, timeout: float = 15.0):
    results = await asyncio.gather(*(_search_source(n, query, limit, throttle, timeout) for n in manager.names))
    songs: List[Any] = []
    per_source: Dict[str, Dict[str, Any]] = {}
    for name, ss, meta in results:
        songs.extend(ss)
        per_source[name] = meta
    return songs, per_source


# ---------------------------------------------------------------------------
# 采集主循环（支持断点续爬）
# ---------------------------------------------------------------------------


class AllSourcesFailed(RuntimeError):
    pass


def load_state(path: Path) -> Dict[str, Any]:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return {"cats": {}, "seen": []}


def save_state(path: Path, state: Dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)  # 原子替换，中途中断不会损坏状态


def scan_existing(raw_dir: Path) -> Tuple[set, Dict[str, int]]:
    """从已有 JSONL 重建已搜过的标题和每类条数（状态文件丢失时也不会重复采集）。"""
    seen: set = set()
    counts: Dict[str, int] = defaultdict(int)
    for f in raw_dir.glob("*.jsonl"):
        if f.name.endswith(".v2.jsonl"):  # 旧版 --upgrade 曾把产物写在 raw/ 里，不能重复计数
            continue
        for line in f.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            seen.add(rec.get("key", ""))
            counts[rec.get("category", f.stem)] += 1
    return seen, counts


def entry_is_weak(rec: Dict[str, Any], min_own_sources: int) -> bool:
    """查询本身在 <min_own_sources 个音源里搜到本曲 → 弱查询（旧数据没有 weak 字段，一律按候选重算）。"""
    return len({c["source"] for c in rec["candidates"] if c["key"] == rec["key"]}) < min_own_sources


def entry_main_artist(rec: Dict[str, Any]) -> str:
    """该查询本曲的主要歌手（本曲各录音里出现音源最多的那个）。"""
    for g in group_candidates(rec["candidates"]):
        if g["key"] == rec["key"] and g["recordings"]:
            return g["recordings"][0]["artist"]
    return ""


def rebuild_frontier(path: Path, cat: str, seen: set, artists: Dict[str, int], args: argparse.Namespace) -> List[List[Any]]:
    """从已有 JSONL 重建待搜队列（离线，不联网）：对每个已采集的非弱查询重新挑选还没搜过的子查询。
    状态文件丢失、或剔除漂移条目之后，靠它接着滚雪球，而不是只能从种子重来。"""
    if not path.exists():
        return []
    recs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            recs.append(json.loads(line))
        except ValueError:
            continue
    for rec in recs:                       # 已经搜过的子查询占用歌手配额
        if rec.get("depth", 0) > 0:
            a = entry_main_artist(rec)
            if a:
                artists[a] = artists.get(a, 0) + 1
    allowed = CATEGORIES[cat].get("scripts")  # type: ignore[assignment]
    out: List[List[Any]] = []
    for rec in recs:
        if rec.get("depth", 0) >= args.max_depth or entry_is_weak(rec, args.min_own_sources):
            continue
        for t, k, artist in pick_next_titles(rec["candidates"], rec["key"], seen, artists, args.expand,
                                             args.per_artist_cap, allowed):
            seen.add(k)
            out.append([t, rec.get("depth", 0) + 1, rec["query"]])
            artists[artist] = artists.get(artist, 0) + 1
    return out


async def crawl_category(cat: str, args: argparse.Namespace, state: Dict[str, Any], throttle: Throttle,
                         raw_dir: Path, state_path: Path, seen: set, counts: Dict[str, int]) -> None:
    seeds = list(CATEGORIES[cat]["seeds"])  # type: ignore[arg-type]
    cs = state["cats"].setdefault(cat, {"frontier": None, "artists": {}})
    if cs["frontier"] is None:
        cs["frontier"] = []
        for s in seeds:
            k = title_key(s)
            if k and k not in seen:
                seen.add(k)
                cs["frontier"].append([s, 0, ""])
        # 状态文件不存在但已有数据：从已有记录重建队列，雪球才能接着滚
        cs["frontier"] += rebuild_frontier(raw_dir / f"{cat}.jsonl", cat, seen, cs["artists"], args)
    out_path = raw_dir / f"{cat}.jsonl"
    fails = 0
    allowed = CATEGORIES[cat].get("scripts")  # type: ignore[assignment]
    discovered = state.setdefault("discovered", {})
    while cs["frontier"] and counts[cat] < args.per_category:
        title, depth, parent = cs["frontier"].pop(0)
        if depth > 0 and allowed and not script_matches(title, allowed):
            continue
        songs, per_source = await search_all(title, args.limit, throttle, args.timeout)
        if all(m["error"] for m in per_source.values()):
            fails += 1
            cs["frontier"].insert(0, [title, depth, parent])  # 放回队首，别丢种子
            if fails >= args.max_consecutive_failures:
                save_state(state_path, state)
                raise AllSourcesFailed(f"连续 {fails} 次所有音源都失败（网络或限流？），已保存进度，稍后用同样的命令续爬")
            continue
        fails = 0
        entry = build_entry(category=cat, query=title, depth=depth, parent=parent, per_source=per_source, songs=songs)
        entry["weak"] = len({c["source"] for c in entry["candidates"] if c["key"] == entry["key"]}) < args.min_own_sources
        with out_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        counts[cat] += 1

        added = 0
        # 搜不到本曲（模糊匹配出的垃圾查询）就不要从它继续扩展
        if depth < args.max_depth and not entry["weak"]:
            allowed = CATEGORIES[cat].get("scripts")  # type: ignore[assignment]
            for t, k, artist in pick_next_titles(entry["candidates"], entry["key"], seen, cs["artists"],
                                                 args.expand, args.per_artist_cap, allowed, discovered):
                seen.add(k)
                cs["frontier"].append([t, depth + 1, title])
                cs["artists"][artist] = cs["artists"].get(artist, 0) + 1
                added += 1
        if not args.quiet:
            print(f"[{cat}] {counts[cat]}/{args.per_category} depth={depth} 「{title}」→ "
                  f"{len(entry['candidates'])} 候选 / {len(entry['groups'])} 组，新增待搜 {added}，队列 {len(cs['frontier'])}")
        if counts[cat] % args.save_every == 0:
            save_state(state_path, state)
    save_state(state_path, state)
    if not cs["frontier"] and counts[cat] < args.per_category:
        print(f"[{cat}] 队列已空，仅采集 {counts[cat]}/{args.per_category} 条（种子不足或扩展被过滤规则限制）")


async def run(args: argparse.Namespace) -> Dict[str, int]:
    out = Path(args.out)
    raw_dir = out / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    state_path = out / "state.json"
    state = load_state(state_path)
    seen, counts = scan_existing(raw_dir)
    seen |= set(state.get("seen", []))
    throttle = Throttle(args.min_interval, per_source_min={"netease": getattr(args, "netease_interval", 12.0)})
    cats = args.categories or list(CATEGORIES)
    try:
        for cat in cats:
            await crawl_category(cat, args, state, throttle, raw_dir, state_path, seen, counts)
    finally:
        state["seen"] = sorted(seen)
        save_state(state_path, state)
    return dict(counts)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="按类别种子雪球式采集音乐搜索候选，为排序模型准备数据")
    p.add_argument("--categories", type=lambda s: [x for x in s.split(",") if x], default=None, help="逗号分隔；默认全部")
    p.add_argument("--per-category", type=int, default=400, help="每类目标条数（一条 = 一个歌名查询及其全部候选），默认 400")
    p.add_argument("--limit", type=int, default=20, help="每个音源每次请求的条数，默认 20")
    p.add_argument("--max-depth", type=int, default=6, help="雪球最大层数，默认 6")
    p.add_argument("--expand", type=int, default=6, help="每个查询最多扩展出几个新查询，默认 6")
    p.add_argument("--min-own-sources", type=int, default=2,
                   help="查询本身至少在几个音源里搜到才允许从它扩展（防止从模糊匹配的垃圾查询继续滚雪球），默认 2；1 表示不限制")
    p.add_argument("--per-artist-cap", type=int, default=12, help="每个歌手每类最多入队几首，防止被大歌手占满，默认 12")
    p.add_argument("--min-interval", type=float, default=5.0, help="每个音源的最小请求间隔（秒），默认 5.0")
    p.add_argument("--netease-interval", type=float, default=12.0, help="网易云单独最小请求间隔（秒），防止 code=405 限流，默认 12.0")
    p.add_argument("--timeout", type=float, default=15.0, help="单次搜索超时（秒）")
    p.add_argument("--max-consecutive-failures", type=int, default=5, help="连续全部音源失败多少次就中止，默认 5")
    p.add_argument("--save-every", type=int, default=10, help="每多少条保存一次状态")
    p.add_argument("--out", default="dataset", help="输出目录，默认 dataset/")
    p.add_argument("--list-categories", action="store_true", help="列出类别和种子数后退出")
    p.add_argument("--quiet", action="store_true")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.list_categories:
        for cat, c in CATEGORIES.items():
            print(f"{cat:<18} {len(c['seeds']):>3} 首种子  {c['name']}")  # type: ignore[arg-type]
        return 0
    unknown = [c for c in (args.categories or []) if c not in CATEGORIES]
    if unknown:
        print(f"未知类别: {unknown}；可用类别见 --list-categories", file=sys.stderr)
        return 2
    try:
        counts = asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\n已中断，进度已保存；用同样的命令可续爬")
        return 130
    except AllSourcesFailed as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 1
    print("完成：" + "，".join(f"{k}={v}" for k, v in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
