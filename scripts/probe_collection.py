"""合集类查询实测：各音源的搜索结果里有没有「十大金曲/合集/串烧」类条目？rank 又怎么处理它们？

用法：
    python -m scripts.probe_collection "汪峰 十大金曲" --artist 汪峰
    python -m scripts.probe_collection "周杰伦 经典串烧" --artist 周杰伦 --limit 30
    python -m scripts.probe_collection "汪峰 十大金曲" --artist 汪峰 --all    # 同时列出每个音源的全部结果

输出：
  1. 每个音源返回多少条，其中多少条「像合集」（标题/专辑带合集词，或时长超过 10 分钟，或标题含多首歌名用 + 连接）
  2. 每条疑似合集：在该音源结果中的位置（应用每个音源只抓前 8 条，位置靠后的根本不会进入候选）、
     rank 后是被丢弃（并给出原因）还是保留，以及保留后的名次
  3. 汇总结论
"""

from __future__ import annotations

import asyncio
import sys
from typing import Dict, List, Optional, Tuple

from music_mcp import ranking as R
from music_mcp.models import Song
from music_mcp.sources import manager

# 应用实际每个音源抓取的条数（search_song: fetch_limit=32 → 每源 8）
APP_PER_SOURCE = 8

TITLE_MARKERS = (
    "十大", "金曲", "经典", "精选", "合集", "串烧", "联唱", "大全", "热歌", "排行", "歌单",
    "精华", "最佳", "连播", "全集", "medley", "top", "hits", "best of", "greatest",
)
LONG_SECONDS = 600


def collection_reasons(song: Song) -> List[str]:
    text = f"{song.title} {song.album}".lower()
    reasons = [f"含「{m}」" for m in TITLE_MARKERS if m in text]
    if song.duration and song.duration > LONG_SECONDS:
        reasons.append(f"时长 {song.duration // 60} 分钟")
    if (song.title or "").count("+") >= 2:
        reasons.append("标题含多首歌名(+)")
    return reasons


def explain_drop(song: Song, query: str) -> str:
    q = query.lower()
    meta = f"{song.title} {song.album} {song.artist} {R._marker_text(song)}".lower()
    if song.duration and 0 < song.duration < R.MIN_SONG_SECONDS:
        return f"时长不足 {R.MIN_SONG_SECONDS} 秒"
    requested = R._requested_tags(q, R.HARD_REJECT_TAGS)
    if R._is_collection_query(q):
        requested = requested | R.COLLECTION_EXEMPT_TAGS
    hits = [t for t in R.HARD_REJECT_TAGS if t in meta and t not in requested]
    if hits:
        return f"命中硬过滤词 {hits}"
    return "标题与歌手不含查询关键词（相关性过滤）"


def fmt(song: Song) -> str:
    d = f"{song.duration // 60}:{song.duration % 60:02d}" if song.duration else "--:--"
    return f"{song.title} - {song.artist} | 专辑={song.album or '-'} | {d} | {song.source}:{song.song_id}"


async def fetch(name: str, query: str, limit: int) -> List[Song]:
    src = manager.sources[name]
    try:
        return await src.search(query, limit=limit)
    except Exception as exc:
        print(f"[{name}] 搜索失败: {exc}")
        return []


async def main() -> None:
    argv = sys.argv[1:]
    show_all = "--all" in argv
    artist = ""
    limit = 20
    rest: List[str] = []
    it = iter(argv)
    for a in it:
        if a == "--artist":
            artist = next(it, "")
        elif a == "--limit":
            limit = int(next(it, "20"))
        elif not a.startswith("--"):
            rest.append(a)
    query = rest[0] if rest else "汪峰 十大金曲"

    print(f"查询「{query}」 目标歌手「{artist or '无'}」 每源请求 {limit} 条；合集模式命中={R._is_collection_query(query.lower())}\n")

    by_source: Dict[str, List[Song]] = {}
    for name in manager.names:
        by_source[name] = await fetch(name, query, limit)
        await asyncio.sleep(0.5)

    all_songs = [s for name in manager.names for s in by_source[name]]
    ranked = R.filter_and_rank_songs(
        all_songs, query, allow_fallback=True, target_artist=artist, include_soft=True
    )
    rank_pos = {(s.source, s.song_id): i for i, s in enumerate(ranked, 1)}

    total_cmp = kept = out_of_reach = 0
    best_rank: Optional[Tuple[int, Song]] = None
    for name in manager.names:
        songs = by_source[name]
        likes = [(i, s, collection_reasons(s)) for i, s in enumerate(songs, 1) if collection_reasons(s)]
        print(f"=== {name}：返回 {len(songs)} 条，疑似合集 {len(likes)} 条 ===")
        if show_all:
            for i, s in enumerate(songs, 1):
                print(f"  {i:>2}. {fmt(s)}")
        for i, s, why in likes:
            total_cmp += 1
            reach = "✔应用会抓到" if i <= APP_PER_SOURCE else f"✘应用只取前{APP_PER_SOURCE}条，抓不到"
            if i > APP_PER_SOURCE:
                out_of_reach += 1
            pos = rank_pos.get((s.source, s.song_id))
            if pos is None:
                status = f"被丢弃：{explain_drop(s, query)}"
            else:
                kept += 1
                status = f"保留，rank 后第 {pos}/{len(ranked)} 名，档={R.classify_tier(s, artist) if artist else '-'}"
                if i <= APP_PER_SOURCE and (best_rank is None or pos < best_rank[0]):
                    best_rank = (pos, s)
            print(f"  [{i}] {fmt(s)}\n       特征: {'、'.join(why)} | {reach} | {status}")
        if not likes and not show_all:
            print("  （无疑似合集条目；加 --all 查看全部结果）")
        print()

    print("=" * 60)
    print(f"汇总：共 {len(all_songs)} 条结果，疑似合集 {total_cmp} 条；其中")
    print(f"  - 位置靠后、应用抓不到：{out_of_reach} 条")
    print(f"  - rank 后被丢弃：{total_cmp - kept} 条")
    print(f"  - rank 后保留：{kept} 条", end="")
    if best_rank:
        print(f"；应用能抓到的最靠前一条排第 {best_rank[0]}：{fmt(best_rank[1])}")
    else:
        print()
    if total_cmp == 0:
        print("\n结论：搜索结果里没有合集类条目——问题在「搜不到」，不在 rank。")


if __name__ == "__main__":
    asyncio.run(main())
