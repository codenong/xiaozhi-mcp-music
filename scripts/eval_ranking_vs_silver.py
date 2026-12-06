"""统计当前 ranking.py 规则与数据集银标签的一致性及分歧分布（不联网）。

用法：
    python -m scripts.eval_ranking_vs_silver
    python -m scripts.eval_ranking_vs_silver --raw-dir dataset/raw --examples 15
    python -m scripts.eval_ranking_vs_silver --high-only
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from music_mcp.models import Song
from music_mcp.ranking import filter_and_rank_songs

try:
    from scripts.crawl_dataset import DURATION_TOLERANCE, first_artist, group_candidates
except ImportError:
    from crawl_dataset import DURATION_TOLERANCE, first_artist, group_candidates  # type: ignore

# 无单一原唱、线上通常不传 target_artist 的类别
NO_FIXED_ARTIST_CATS = {
    "kids_cn",
    "kids_en",
    "cartoon_cn",
    "lullaby",
    "story_audiobook",
    "folk_traditional",
    "instrumental",
}


def _to_song(c: Dict[str, Any]) -> Song:
    return Song(
        source=c.get("source", ""),
        source_name=c.get("source", ""),
        song_id=str(c.get("song_id", "") or c.get("i", "")),
        title=c.get("title", ""),
        artist=c.get("artist", ""),
        album=c.get("album", ""),
        duration=int(c.get("duration") or 0),
        extra=c.get("extra") or {},
    )


def _pick_silver_target(rec: Dict[str, Any], high_only: bool = False) -> Optional[Tuple[Dict[str, Any], str]]:
    """从记录里挑出与查询最匹配的银标签录音：(候选 dict, confidence)。"""
    qkey = rec.get("key", "")
    cands = rec.get("candidates") or []
    by_idx = {c["i"]: c for c in cands if "i" in c}
    groups = rec.get("groups") or group_candidates(cands)

    # 优先选 key 与 query 相同的同名组，否则选跨源最多的组
    target_groups = [g for g in groups if g.get("key") == qkey] or groups
    best_cand = None
    best_conf = None
    best_rank = (-1, -1)  # (conf_score, n_sources)
    for g in target_groups:
        for rc in g.get("recordings") or []:
            sv = rc.get("silver") or {}
            idx = sv.get("best")
            conf = sv.get("confidence")
            if idx is None or idx not in by_idx:
                continue
            if high_only and conf != "high":
                continue
            conf_score = 2 if conf == "high" else 1
            rank = (conf_score, int(rc.get("n_sources", 0)))
            if rank > best_rank:
                best_rank = rank
                best_cand = by_idx[idx]
                best_conf = str(conf)
    if best_cand is None:
        return None
    return best_cand, best_conf or "medium"


def _same_recording(top_cand: Dict[str, Any], silver_cand: Dict[str, Any]) -> bool:
    if top_cand.get("i") == silver_cand.get("i"):
        return True
    if top_cand.get("key") != silver_cand.get("key"):
        return False
    if first_artist(top_cand.get("artist", "")) != first_artist(silver_cand.get("artist", "")):
        return False
    if top_cand.get("markers"):
        return False
    d1, d2 = int(top_cand.get("duration") or 0), int(silver_cand.get("duration") or 0)
    if d1 > 0 and d2 > 0 and abs(d1 - d2) > DURATION_TOLERANCE:
        return False
    return True


def _classify_mismatch(top_cand: Optional[Dict[str, Any]], silver_cand: Dict[str, Any]) -> str:
    if top_cand is None:
        return "ranked_empty"
    if top_cand.get("markers"):
        return f"picked_marked({','.join(top_cand['markers'])})"
    if top_cand.get("key") != silver_cand.get("key"):
        return "wrong_title"
    if first_artist(top_cand.get("artist", "")) != first_artist(silver_cand.get("artist", "")):
        return "wrong_artist"
    if int(top_cand.get("duration") or 0) <= 0:
        return "unknown_duration"
    return "duration_diff"


def evaluate_files(paths: List[Path], high_only: bool = False, max_examples: int = 12) -> None:
    overall = Counter()
    reasons = Counter()
    by_cat: Dict[str, Counter] = defaultdict(Counter)
    examples: List[Tuple[str, str, Dict[str, Any], Optional[Dict[str, Any]], str]] = []

    for p in sorted(paths):
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            cat = rec.get("category", p.stem)
            picked = _pick_silver_target(rec, high_only=high_only)
            if picked is None:
                overall["no_silver"] += 1
                continue
            silver_cand, conf = picked
            cands = rec.get("candidates") or []
            songs = [_to_song(c) for c in cands]
            # 建立 (source, song_id) -> raw dict 映射
            by_sid = {(c.get("source", ""), str(c.get("song_id", "") or c.get("i", ""))): c for c in cands}

            target_artist = "" if cat in NO_FIXED_ARTIST_CATS else first_artist(silver_cand.get("artist", ""))
            ranked = filter_and_rank_songs(songs, rec.get("query", ""), target_artist=target_artist)
            top_cand = by_sid.get((ranked[0].source, ranked[0].song_id)) if ranked else None

            overall["evaluated"] += 1
            overall[f"conf_{conf}"] += 1
            by_cat[cat]["evaluated"] += 1

            if top_cand is not None and _same_recording(top_cand, silver_cand):
                overall["match"] += 1
                by_cat[cat]["match"] += 1
            else:
                reason = _classify_mismatch(top_cand, silver_cand)
                overall["mismatch"] += 1
                by_cat[cat]["mismatch"] += 1
                reasons[reason] += 1
                if len(examples) < max_examples:
                    examples.append((cat, rec.get("query", ""), silver_cand, top_cand, reason))

    ev = overall["evaluated"]
    match_pct = (overall["match"] / ev * 100) if ev else 0.0
    print(f"=== ranking.py vs 银标签评估汇总 ===")
    print(
        f"可评估查询: {ev}（high={overall['conf_high']}, medium={overall['conf_medium']}；"
        f"无银标签跳过: {overall['no_silver']}）"
    )
    print(f"Top-1 一致: {overall['match']}/{ev} ({match_pct:.1f}%) | 分歧: {overall['mismatch']} ({100 - match_pct:.1f}%)")

    if reasons:
        print("\n=== 分歧原因分布 ===")
        for r, cnt in reasons.most_common():
            print(f"  {r:<28} {cnt:>4} ({cnt / max(1, overall['mismatch']) * 100:.1f}%)")

    print("\n=== 各类别 Top-1 一致率 ===")
    for cat in sorted(by_cat):
        st = by_cat[cat]
        ce = st["evaluated"]
        cm = st["match"]
        mode = "无歌手" if cat in NO_FIXED_ARTIST_CATS else "锁歌手"
        print(f"  {cat:<18} [{mode}] {cm:>3}/{ce:<3} ({cm / max(1, ce) * 100:5.1f}%) | 分歧 {st['mismatch']}")

    if examples:
        print(f"\n=== 分歧样本示例（前 {len(examples)} 条） ===")
        for cat, q, sv, top, reason in examples:
            top_desc = (
                f"{top.get('title')} - {top.get('artist')} [{top.get('source')}, {top.get('duration')}s]"
                if top
                else "无结果"
            )
            sv_desc = f"{sv.get('title')} - {sv.get('artist')} [{sv.get('source')}, {sv.get('duration')}s]"
            print(f"  [{cat}] 「{q}」({reason})")
            print(f"     ranking #1: {top_desc}")
            print(f"     silver    : {sv_desc}")


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="统计当前 ranking.py 与银标签的一致率与分歧分布")
    p.add_argument("--raw-dir", default="dataset/raw", help="原始数据集目录，默认 dataset/raw")
    p.add_argument("--high-only", action="store_true", help="仅评估 high 置信度银标签")
    p.add_argument("--examples", type=int, default=12, help="打印分歧示例条数，默认 12")
    args = p.parse_args(argv)

    raw_dir = Path(args.raw_dir)
    paths = sorted(raw_dir.glob("*.jsonl"))
    if not paths:
        print(f"未找到任何 .jsonl 文件: {raw_dir}", file=sys.stderr)
        return 1
    evaluate_files(paths, high_only=args.high_only, max_examples=args.examples)
    return 0


if __name__ == "__main__":
    sys.exit(main())
