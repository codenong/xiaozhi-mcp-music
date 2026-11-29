"""酷狗取链实测：搜索关键词，逐首尝试取链并验证，判断哪些歌免费可播、是否是完整歌曲。

用法：
    python -m scripts.probe_kugou 晴天 [最多探测几首，默认10]
    python -m scripts.probe_kugou 晴天 10 --raw     # 额外打印第1条搜索结果的原始字段

输出里每首歌会给出：
  - 取链结果（✔ 有地址 / ✘ 无地址及原因）
  - 实际文件大小、Content-Type，以及按「大小 ÷ 搜索结果时长」估算的码率
    （完整 128k 歌曲约 100~140kbps；明显偏低多半是试听片段；标称时长不足 30 秒的是短片段）
  - 搜索结果里与权限/付费相关的字段（Privilege / PayType 等），用于判断能否提前识别付费曲
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any, Dict, List, Optional

import httpx

from music_mcp.sources.base import SourceError
from music_mcp.sources.kugou import KugouSource

# 搜索结果里与权限/大小/时长相关的字段，名字里带这些词的都打印出来
FIELD_HINTS = ("privilege", "pay", "auth", "size", "duration", "hash", "price", "fail", "block")


def estimate_kbps(total_bytes: Optional[int], duration: int) -> Optional[int]:
    """按文件大小和搜索结果时长估算码率（kbps）；缺任何一个返回 None。"""
    if not total_bytes or not duration or duration <= 0:
        return None
    return round(total_bytes * 8 / duration / 1000)


def interesting_fields(item: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in item.items():
        if any(h in k.lower() for h in FIELD_HINTS) and not isinstance(v, (dict, list)):
            out[k] = v
    return out


async def raw_search(src: KugouSource, query: str, n: int) -> List[Dict[str, Any]]:
    """与 KugouSource.search 相同的请求，但保留原始字段。"""
    params = {
        "keyword": query, "page": "1", "pagesize": str(n), "userid": "-1",
        "clientver": "2000", "platform": "WebFilter", "tag": "em",
        "filter": "2", "iscorrection": "1", "privilege_filter": "0",
    }
    resp = await src._client.get(src.SEARCH_URL, params=params)
    resp.raise_for_status()
    return (((resp.json() or {}).get("data") or {}).get("lists")) or []


async def head_info(url: str) -> Dict[str, Any]:
    async with httpx.AsyncClient(timeout=8, follow_redirects=True) as c:
        r = await c.get(url, headers={"Range": "bytes=0-1"})
    total = r.headers.get("content-range", "").rsplit("/", 1)[-1] or r.headers.get("content-length", "")
    return {
        "status": r.status_code,
        "ctype": r.headers.get("content-type", "?"),
        "total": int(total) if str(total).isdigit() else None,
    }


async def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    show_raw = "--raw" in sys.argv
    query = args[0] if args else "晴天"
    n = int(args[1]) if len(args) > 1 else 10

    src = KugouSource()
    try:
        raw_items = await raw_search(src, query, n)
        songs = await src.search(query, limit=n, include_restricted=True)  # 探测时不过滤，才能验证规则
    except Exception as exc:
        print(f"搜索失败: {exc}")
        return
    raw_by_hash = {str(it.get("FileHash", "")): it for it in raw_items}
    print(f"搜索「{query}」得到 {len(songs)} 首（原始 {len(raw_items)} 条）")

    if show_raw and raw_items:
        print("\n== 第1条顶层字段 ==")
        print(", ".join(raw_items[0].keys()))
        print("\n== 第1条原始 JSON（截断 2500 字符）==")
        print(json.dumps(raw_items[0], ensure_ascii=False)[:2500])
        print()

    ok = full = 0
    stats: Dict[Any, List[int]] = {}  # Privilege -> [成功数, 失败数]
    for i, s in enumerate(songs, 1):
        meta = interesting_fields(raw_by_hash.get(s.song_id, {}))
        priv = raw_by_hash.get(s.song_id, {}).get("Privilege")
        stat = stats.setdefault(priv, [0, 0])
        dur = f"{s.duration // 60}:{s.duration % 60:02d}" if s.duration else "--:--"
        head = f"{i:>2}. {s.title} - {s.artist} | 时长={dur}"
        try:
            play = await src.get_play_url(s)
        except SourceError as exc:
            stat[1] += 1
            print(f"{head}\n      ✘ {exc} | {meta}")
            await asyncio.sleep(0.5)
            continue
        ok += 1
        stat[0] += 1
        try:
            info = await head_info(play.url)
        except Exception as exc:
            print(f"{head}\n      ✔ 有地址但验证失败: {exc}\n      {play.url[:110]}")
            await asyncio.sleep(0.5)
            continue
        kbps = estimate_kbps(info["total"], s.duration)
        if s.duration and s.duration < 30:
            verdict = f"时长仅 {s.duration} 秒，是短片段（不是完整歌曲）"
        elif kbps and kbps >= 90:
            verdict = "完整歌曲"
            full += 1
        else:
            verdict = "疑似试听片段" if kbps else "无法判断"
        print(
            f"{head}\n      ✔ HTTP {info['status']} {info['ctype']} {info['total']} bytes"
            f" ≈{kbps}kbps → {verdict} | {meta}\n      {play.url[:110]}"
        )
        await asyncio.sleep(0.5)
    print(f"\n有取链地址 {ok}/{len(songs)} 首，其中估算为完整歌曲 {full} 首")
    print("Privilege 与取链结果对照（验证「Privilege=10 取不到」规则）：")
    for priv, (good, bad) in sorted(stats.items(), key=lambda kv: str(kv[0])):
        print(f"  Privilege={priv}: ✔ {good} 首 / ✘ {bad} 首")


if __name__ == "__main__":
    asyncio.run(main())
