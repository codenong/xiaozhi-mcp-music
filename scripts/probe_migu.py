"""咪咕取链实测：搜索关键词，逐首尝试 listenSong.do，打印哪些歌免费可播。

用法：python scripts/probe_migu.py 晴天 [最多探测几首，默认10]
"""

from __future__ import annotations

import asyncio
import sys

import httpx

from music_mcp.sources.base import SourceError
from music_mcp.sources.migu import MiguSource


async def main() -> None:
    query = sys.argv[1] if len(sys.argv) > 1 else "晴天"
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 10
    src = MiguSource()
    songs = await src.search(query, limit=n)
    print(f"搜索「{query}」得到 {len(songs)} 首")
    ok = 0
    for i, s in enumerate(songs, 1):
        try:
            play = await src.get_play_url(s)
        except SourceError as exc:
            print(f"{i:>2}. ✘ {s.title} - {s.artist} | contentId={s.song_id} | {exc}")
            await asyncio.sleep(0.5)
            continue
        size = "?"
        try:
            async with httpx.AsyncClient(timeout=8, follow_redirects=True) as c:
                r = await c.get(play.url, headers={"Range": "bytes=0-1"})
                total = r.headers.get("content-range", "").rsplit("/", 1)[-1] or r.headers.get("content-length", "?")
                size = f"{total} bytes, {r.headers.get('content-type', '?')}, HTTP {r.status_code}"
        except Exception as exc:
            size = f"验证失败: {exc}"
        ok += 1
        print(f"{i:>2}. ✔ {s.title} - {s.artist} | {play.note} | {size}\n      {play.url[:110]}")
        print(s)
        await asyncio.sleep(0.5)
    print(f"\n免费可取链 {ok}/{len(songs)} 首")


if __name__ == "__main__":
    asyncio.run(main())
