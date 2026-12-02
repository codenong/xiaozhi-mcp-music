"""QQ 音乐探测脚本：查看搜索原始字段与取链情况。

用法：
    python -m scripts.probe_qq "晴天" 5 --raw
"""

from __future__ import annotations

import asyncio
import json
import sys

from music_mcp.sources.base import SourceError
from music_mcp.sources.qq import QQSource


async def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    show_raw = "--raw" in sys.argv
    query = args[0] if args else "晴天"
    n = int(args[1]) if len(args) > 1 else 5

    src = QQSource()
    raw_items = await src.raw_search(query, limit=n)
    songs = await src.search(query, limit=n, include_restricted=True)
    print(f"搜索「{query}」得到 {len(songs)} 首（原始 {len(raw_items)} 条）")

    if show_raw:
        if raw_items:
            print("\n== 第1条顶层字段 ==")
            print(", ".join(raw_items[0].keys()))
            print("\n== 第1条原始 JSON ==")
            print(json.dumps(raw_items[0], ensure_ascii=False, indent=2)[:4000])
            print()
        elif src.last_raw_response:
            print("\n== 接口原始返回（调试） ==")
            print(json.dumps(src.last_raw_response, ensure_ascii=False, indent=2)[:1500])
            print()

    for i, s in enumerate(songs, 1):
        dur = f"{s.duration // 60}:{s.duration % 60:02d}" if s.duration else "--:--"
        payplay = (s.extra or {}).get("payplay")
        try:
            play = await src.get_play_url(s)
            print(f"{i:>2}. ✔ {s.title} - {s.artist} | 专辑={s.album or '-'} | 时长={dur} | payplay={payplay}\n      {play.url[:110]}")
        except SourceError as exc:
            print(f"{i:>2}. ✘ {s.title} - {s.artist} | 专辑={s.album or '-'} | 时长={dur} | payplay={payplay} | {exc}")
        await asyncio.sleep(0.3)


if __name__ == "__main__":
    asyncio.run(main())
