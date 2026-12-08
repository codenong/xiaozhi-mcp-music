"""交互式金标标注工具：抽取无歌手类别及规则分歧样本，快速点选 Top-K 正确答案。

用法：
    python -m scripts.annotate_dataset
    python -m scripts.annotate_dataset --target 300 --mode mixed
    python -m scripts.annotate_dataset --categories kids_cn,cartoon_cn --target 100
    python -m scripts.annotate_dataset --stats
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

_CAT_ALIASES: Dict[str, str] = {
    "pop": "pop_classic",
    "yue": "cantonese",
    "canton": "cantonese",
    "old": "oldies_cn",
    "rock": "rock_folk",
    "kids": "kids_cn",
    "story": "story_audiobook",
    "ost": "ost_cn",
    "gf": "guofeng",
    "jp": "jp_anime",
    "en": "en_pop",
    "inst": "instrumental",
    "folk": "folk_traditional",
    "red": "red_songs",
    "tw": "taiwanese",
}


def parse_annotation_input(raw: str, num_opts: int) -> Optional[Dict[str, Any]]:
    """解析输入：如 '2 4 @pop' / '1' / '0' / 'w'。格式非法返回 None。"""
    tokens = [t for t in raw.strip().replace(",", " ").split() if t]
    if not tokens:
        return None
    corrected_cat: Optional[str] = None
    nums: List[int] = []
    for tok in tokens:
        tl = tok.lower()
        if tl.startswith("@") and len(tl) > 1:
            alias = tl[1:]
            corrected_cat = _CAT_ALIASES.get(alias, alias)
        elif tl in ("w", "wrong"):
            corrected_cat = "wrong_category"
        elif tl.isdigit():
            nums.append(int(tl))
        else:
            return None
    if not nums and not corrected_cat:
        return None
    if nums == [0]:
        return {"indices": [], "corrected_category": corrected_cat, "has_choice": True}
    if nums and all(1 <= n <= num_opts for n in nums):
        return {"indices": nums, "corrected_category": corrected_cat, "has_choice": True}
    if not nums and corrected_cat:
        return {"indices": [], "corrected_category": corrected_cat, "has_choice": False}
    return None

from music_mcp.ranking import filter_and_rank_songs

try:
    from scripts.crawl_dataset import first_artist
    from scripts.eval_ranking_vs_silver import (
        NO_FIXED_ARTIST_CATS,
        _pick_silver_target,
        _same_recording,
        _to_song,
    )
except ImportError:
    from crawl_dataset import first_artist  # type: ignore
    from eval_ranking_vs_silver import (  # type: ignore
        NO_FIXED_ARTIST_CATS,
        _pick_silver_target,
        _same_recording,
        _to_song,
    )


def _fmt_dur(sec: int) -> str:
    return f"{sec // 60}:{sec % 60:02d}" if sec and sec > 0 else "--:--"


def _load_done_keys(out_path: Path) -> Set[Tuple[str, str]]:
    done: Set[Tuple[str, str]] = set()
    if not out_path.exists():
        return done
    for line in out_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            q = str(rec.get("query", ""))
            done.add((str(rec.get("category", "")), q))
            if rec.get("orig_category"):
                done.add((str(rec.get("orig_category", "")), q))
        except ValueError:
            continue
    return done


def build_annotation_tasks(
    raw_dir: Path,
    done: Set[Tuple[str, str]],
    categories: Optional[List[str]] = None,
    mode: str = "mixed",
    target: int = 300,
    top_k: int = 5,
    seed: int = 42,
) -> List[Dict[str, Any]]:
    """从 raw_dir 抽取待标注样本：优先无歌手类别与锁歌手分歧样本。"""
    rng = random.Random(seed)
    paths = sorted(raw_dir.glob("*.jsonl"))
    if categories:
        cat_set = set(categories)
        paths = [p for p in paths if p.stem in cat_set]

    no_artist_pool: List[Dict[str, Any]] = []
    disagree_pool: List[Dict[str, Any]] = []
    agree_pool: List[Dict[str, Any]] = []

    for p in paths:
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            cat = rec.get("category", p.stem)
            query = rec.get("query", "")
            if not query or (cat, query) in done:
                continue
            cands = rec.get("candidates") or []
            if not cands:
                continue

            picked = _pick_silver_target(rec, high_only=False)
            silver_cand = picked[0] if picked else None
            is_no_artist = cat in NO_FIXED_ARTIST_CATS
            target_artist = "" if is_no_artist or not silver_cand else first_artist(silver_cand.get("artist", ""))

            songs = [_to_song(c) for c in cands]
            by_sid = {(c.get("source", ""), str(c.get("song_id", "") or c.get("i", ""))): c for c in cands}
            ranked = filter_and_rank_songs(songs, query, target_artist=target_artist)

            shown: List[Dict[str, Any]] = []
            seen_idx: Set[int] = set()
            for s in ranked[:top_k]:
                c = by_sid.get((s.source, s.song_id))
                if c and c.get("i") not in seen_idx:
                    shown.append(c)
                    seen_idx.add(c["i"])
            if silver_cand and silver_cand.get("i") not in seen_idx:
                shown.append(silver_cand)
                seen_idx.add(silver_cand["i"])

            if not shown:
                continue

            top_cand = by_sid.get((ranked[0].source, ranked[0].song_id)) if ranked else None
            is_match = bool(top_cand and silver_cand and _same_recording(top_cand, silver_cand))

            task = {
                "category": cat,
                "query": query,
                "target_artist": target_artist,
                "silver_idx": silver_cand.get("i") if silver_cand else None,
                "ranking_top_idx": top_cand.get("i") if top_cand else None,
                "options": shown,
                "bucket": "no_artist" if is_no_artist else ("agree" if is_match else "disagree"),
            }
            if is_no_artist:
                no_artist_pool.append(task)
            elif not is_match:
                disagree_pool.append(task)
            else:
                agree_pool.append(task)

    rng.shuffle(no_artist_pool)
    rng.shuffle(disagree_pool)
    rng.shuffle(agree_pool)

    if mode == "no-artist":
        selected = no_artist_pool[:target]
    elif mode == "disagreement":
        selected = (disagree_pool + no_artist_pool)[:target]
    elif mode == "all":
        combined = no_artist_pool + disagree_pool + agree_pool
        rng.shuffle(combined)
        selected = combined[:target]
    else:  # mixed: ~60% 无歌手类别 + ~40% 锁歌手分歧样本
        n_no = min(len(no_artist_pool), int(target * 0.6))
        n_dis = min(len(disagree_pool), target - n_no)
        selected = no_artist_pool[:n_no] + disagree_pool[:n_dis]
        if len(selected) < target:
            rest = no_artist_pool[n_no:] + disagree_pool[n_dis:] + agree_pool
            selected.extend(rest[: target - len(selected)])
        rng.shuffle(selected)

    return selected


def print_stats(out_path: Path) -> None:
    if not out_path.exists():
        print(f"暂无标注文件: {out_path}")
        return
    total = 0
    by_cat: Counter = Counter()
    all_bad = 0
    ranking_hit = 0
    silver_hit = 0
    for line in out_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        total += 1
        by_cat[rec.get("category", "?")] += 1
        pos = set(rec.get("positives") or [])
        if not pos:
            all_bad += 1
        if rec.get("ranking_top_idx") in pos:
            ranking_hit += 1
        if rec.get("silver_idx") in pos:
            silver_hit += 1
    print(f"已标注: {total} 条（全不合格 {all_bad}）")
    if total:
        print(f"  ranking #1 命中金标: {ranking_hit}/{total} ({ranking_hit / total * 100:.1f}%)")
        print(f"  silver     命中金标: {silver_hit}/{total} ({silver_hit / total * 100:.1f}%)")
    print("各类别数量:", dict(by_cat.most_common()))


def run_interactive(tasks: List[Dict[str, Any]], out_path: Path) -> int:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if not tasks:
        print("没有待标注的新样本。")
        print_stats(out_path)
        return 0

    print(f"共抽取 {len(tasks)} 条待标注样本，结果将实时保存到 {out_path}")
    print("操作说明：输入编号（如 1，多选用空格分隔如 2 4）| 加 @类别 可顺手纠偏（如 2 4 @pop）| 0=都不行 | w=分类错误 | 回车/s=跳过 | q=保存退出\n")

    annotated = 0
    for idx, task in enumerate(tasks, 1):
        mode_tag = f"锁歌手:{task['target_artist']}" if task["target_artist"] else "无歌手"
        print(f"[{idx}/{len(tasks)}] [{task['category']} | {mode_tag}] 「{task['query']}」")
        opts = task["options"]
        for n, c in enumerate(opts, 1):
            tags = []
            if c.get("i") == task.get("ranking_top_idx"):
                tags.append("ranking#1")
            if c.get("i") == task.get("silver_idx"):
                tags.append("silver")
            if c.get("markers"):
                tags.append(",".join(c["markers"]))
            tag_str = f"  [{', '.join(tags)}]" if tags else ""
            print(
                f"  {n}. {c.get('title', '')} - {c.get('artist', '')} | "
                f"专辑={c.get('album') or '-'} | 时长={_fmt_dur(int(c.get('duration') or 0))} | "
                f"{c.get('source', '')}{tag_str}"
            )

        corrected_cat: Optional[str] = None
        while True:
            try:
                raw = input("选择> ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                raw = "q"
            if raw == "q":
                print("\n已退出并保存进度。")
                print_stats(out_path)
                return 0
            if raw in ("", "s"):
                print("  -> 已跳过\n")
                break
            if raw == "n":
                raw = "0"
            parsed = parse_annotation_input(raw, len(opts))
            if parsed is not None:
                positives = [opts[n - 1]["i"] for n in parsed["indices"]]
                corrected_cat = parsed["corrected_category"]
                break
            print(f"  输入无效，请输入 1~{len(opts)}（可附 @类别 如 2 4 @pop）、0、w、s 或 q")

        if raw in ("", "s"):
            continue

        record = {
            "category": corrected_cat if corrected_cat and corrected_cat != "wrong_category" else task["category"],
            "orig_category": task["category"],
            "corrected_category": corrected_cat,
            "query": task["query"],
            "target_artist": task["target_artist"],
            "bucket": task["bucket"],
            "ranking_top_idx": task["ranking_top_idx"],
            "silver_idx": task["silver_idx"],
            "shown_indices": [c["i"] for c in opts],
            "positives": positives,
        }
        with out_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        annotated += 1
        print(f"  -> 已记录（累计本次 +{annotated}）\n")

    print("本轮全部标注完成！")
    print_stats(out_path)
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="交互式金标标注工具")
    p.add_argument("--raw-dir", default="dataset/raw", help="原始数据目录，默认 dataset/raw")
    p.add_argument("--out", default="dataset/gold/annotations.jsonl", help="标注输出路径")
    p.add_argument("--categories", type=lambda s: [x for x in s.split(",") if x], default=None, help="逗号分隔类别")
    p.add_argument("--mode", choices=["mixed", "no-artist", "disagreement", "all"], default="mixed", help="抽样模式")
    p.add_argument("--target", type=int, default=300, help="本次抽取条数，默认 300")
    p.add_argument("--top-k", type=int, default=5, help="每条展示 ranking 前 K 个候选，默认 5")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--stats", action="store_true", help="仅查看已标注统计")
    args = p.parse_args(argv)

    out_path = Path(args.out)
    if args.stats:
        print_stats(out_path)
        return 0

    done = _load_done_keys(out_path)
    tasks = build_annotation_tasks(
        Path(args.raw_dir),
        done=done,
        categories=args.categories,
        mode=args.mode,
        target=args.target,
        top_k=args.top_k,
        seed=args.seed,
    )
    return run_interactive(tasks, out_path)


if __name__ == "__main__":
    sys.exit(main())
