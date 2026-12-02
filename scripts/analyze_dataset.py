"""数据集体检：看每类数据的健康状况（漂移、噪声、银标签覆盖率、音源质量）。

用法：
    python -m scripts.analyze_dataset dataset/raw/cantonese.jsonl
    python -m scripts.analyze_dataset dataset/raw/cantonese.jsonl --chains 20   # 多打印一些漂移路径
    python -m scripts.analyze_dataset dataset/raw/cantonese.jsonl --upgrade     # 重算为 v2，写到 dataset/v2/cantonese.jsonl
    python -m scripts.analyze_dataset dataset/raw/cantonese.jsonl --upgrade --prune   # 同时剔除漂移条目及其后代

v1 → v2 的区别：银标签从「按标题分组」改为「按（标题，歌手）的录音分组」，并补上 script / weak 字段。
--upgrade 不会改动原文件，输出写到与 raw/ 平级的 v2/ 目录（不能放在 raw/ 里，否则采集器会重复计数）。
--prune 按新规则「重放」一遍：文字不属于本类别的查询、以及从它或从弱查询扩展出来的所有后代都剔除（种子永远保留）。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from scripts.crawl_dataset import first_artist, group_candidates, script_matches, script_of
    from scripts.dataset_seeds import CATEGORIES
except ImportError:  # python scripts/analyze_dataset.py
    from crawl_dataset import first_artist, group_candidates, script_matches, script_of  # type: ignore
    from dataset_seeds import CATEGORIES  # type: ignore

OVERSIZED_GROUP = 12   # 同名歌曲成员数超过它，多半是重名的不同歌/大量翻唱，银标签不可信


def load(path: Path) -> List[Dict[str, Any]]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def chain_of(rec: Dict[str, Any], by_query: Dict[str, Dict[str, Any]], limit: int = 12) -> List[str]:
    """从种子一路走到该查询的路径（用 parent 回溯）。"""
    path = [rec["query"]]
    cur = rec
    seen = {rec["query"]}
    while cur.get("parent") and len(path) < limit:
        parent = by_query.get(cur["parent"])
        path.append(cur["parent"])
        if parent is None or cur["parent"] in seen:
            break
        seen.add(cur["parent"])
        cur = parent
    return list(reversed(path))


def analyze(records: List[Dict[str, Any]], category: str = "") -> Dict[str, Any]:
    cat = category or (records[0].get("category", "") if records else "")
    allowed = (CATEGORIES.get(cat) or {}).get("scripts")
    by_query = {r["query"]: r for r in records}

    depth = Counter(r.get("depth", 0) for r in records)
    off_script = []
    for r in records:
        if allowed and not script_matches(r["query"], allowed):
            off_script.append(r)

    src_stats: Dict[str, Dict[str, float]] = {}
    for r in records:
        for name, m in (r.get("sources") or {}).items():
            st = src_stats.setdefault(name, {"calls": 0, "n": 0, "err": 0, "restricted": 0, "cands": 0})
            st["calls"] += 1
            st["n"] += m.get("n", 0)
            st["err"] += 1 if m.get("error") else 0
    for r in records:
        for c in r["candidates"]:
            st = src_stats.get(c["source"])
            if st is not None:
                st["cands"] += 1
                ex = c.get("extra") or {}
                if ex.get("privilege") == 10 or ex.get("payplay") == 1:
                    st["restricted"] += 1

    sizes = Counter()
    oversized = []
    rec_total = rec_multi = rec_silver = 0
    conf = Counter()
    artists: Counter = Counter()
    n_cands = 0
    weak = 0
    for r in records:
        n_cands += len(r["candidates"])
        weak += 1 if r.get("weak") else 0
        for c in r["candidates"]:
            artists[first_artist(c["artist"])] += 1
        for g in group_candidates(r["candidates"]):    # 一律重新分组，v1/v2 通用
            size = len(g["members"])
            sizes["1" if size == 1 else "2" if size == 2 else "3-5" if size <= 5 else "6-12" if size <= 12 else ">12"] += 1
            if size > OVERSIZED_GROUP:
                oversized.append((r["query"], g["title"], size, g["n_artists"]))
            for rc in g["recordings"]:
                rec_total += 1
                if rc["n_sources"] >= 2:
                    rec_multi += 1
                    if rc["silver"]["best"] is not None:
                        rec_silver += 1
                        conf[rc["silver"]["confidence"]] += 1
    top5 = sum(v for _, v in artists.most_common(5))
    return {
        "category": cat, "entries": len(records), "candidates": n_cands,
        "avg_candidates": round(n_cands / len(records), 1) if records else 0,
        "depth": dict(sorted(depth.items())), "allowed_scripts": allowed,
        "off_script": off_script, "by_query": by_query,
        "sources": src_stats, "group_sizes": dict(sizes), "oversized": sorted(oversized, key=lambda x: -x[2])[:5],
        "recordings": rec_total, "recordings_multi_source": rec_multi, "recordings_with_silver": rec_silver,
        "silver_confidence": dict(conf), "top_artists": artists.most_common(8),
        "top5_artist_share": round(top5 / n_cands, 3) if n_cands else 0, "weak": weak,
    }


def print_report(rep: Dict[str, Any], chains: int = 8) -> None:
    n = rep["entries"]
    print(f"类别 {rep['category'] or '?'}：{n} 条查询，{rep['candidates']} 个候选（平均 {rep['avg_candidates']}/条），弱查询 {rep['weak']}")
    print(f"层数分布：{rep['depth']}")
    off = rep["off_script"]
    if rep["allowed_scripts"]:
        print(f"\n[漂移] 允许文字 {rep['allowed_scripts']}；不符的查询 {len(off)}/{n} 条（{(len(off)/n*100 if n else 0):.1f}%）")
        for r in off[:chains]:
            print("   路径：" + " → ".join(chain_of(r, rep["by_query"])) + f"   [{r.get('script') or script_of(r['query'])}]")
    else:
        print("\n[漂移] 该类别不限制文字，未检查")
    print("\n[音源]")
    for name, st in rep["sources"].items():
        calls = max(st["calls"], 1)
        extra = f"，付费曲占 {st['restricted'] / st['cands'] * 100:.0f}%" if st["restricted"] else ""
        print(f"   {name:<8} 平均返回 {st['n'] / calls:.1f} 条，失败率 {st['err'] / calls * 100:.1f}%{extra}")
    print(f"\n[分组] 同名歌曲组大小：{rep['group_sizes']}")
    for q, title, size, na in rep["oversized"]:
        print(f"   组过大：「{title}」{size} 个成员、{na} 个不同歌手（查询「{q}」）→ 多半是重名/大量翻唱，银标签不可信")
    multi = rep["recordings_multi_source"]
    print(f"\n[银标签] 录音（标题+歌手）共 {rep['recordings']} 个，其中 ≥2 个音源出现的 {multi} 个，"
          f"拿到银标签 {rep['recordings_with_silver']} 个（{(rep['recordings_with_silver']/multi*100 if multi else 0):.0f}%），置信度 {rep['silver_confidence']}")
    print(f"\n[集中度] 前 5 位歌手占候选 {rep['top5_artist_share'] * 100:.1f}%：{rep['top_artists'][:5]}")


def upgrade(records: List[Dict[str, Any]], min_own_sources: int = 2) -> List[Dict[str, Any]]:
    out = []
    for r in records:
        r = dict(r)
        r["v"] = 2
        r["groups"] = group_candidates(r["candidates"])
        r["script"] = r.get("script") or script_of(r["query"])
        own = len({c["source"] for c in r["candidates"] if c["key"] == r["key"]})
        r["weak"] = own < min_own_sources
        out.append(r)
    return out


def prune(records: List[Dict[str, Any]], category: str, min_own_sources: int = 2):
    """按新规则重放：剔除 ① 文字不属于本类别的查询 ② 父查询是弱查询的 ③ 祖先已被剔除的。种子永远保留。
    返回 (保留的记录, [(被剔除的记录, 原因)])，保留记录的相对顺序不变。"""
    allowed = (CATEGORIES.get(category) or {}).get("scripts")
    by_query = {r["query"]: r for r in records}
    keep: Dict[str, bool] = {}
    reasons: Dict[str, str] = {}

    def weak(r: Dict[str, Any]) -> bool:
        return len({c["source"] for c in r["candidates"] if c["key"] == r["key"]}) < min_own_sources

    def decide(r: Dict[str, Any], stack: tuple = ()) -> bool:
        q = r["query"]
        if q in keep:
            return keep[q]
        if q in stack:
            keep[q], reasons[q] = False, "父子关系成环"
            return False
        ok, why = True, ""
        if r.get("depth", 0) > 0 and r.get("parent"):
            parent = by_query.get(r["parent"])
            if parent is None:
                ok, why = False, "父查询缺失"
            elif not decide(parent, stack + (q,)):
                ok, why = False, "祖先已被剔除"
            elif weak(parent):
                ok, why = False, "父查询是弱查询（不应从它扩展）"
        if ok and r.get("depth", 0) > 0 and allowed and (r.get("script") or script_of(r["query"])) not in allowed:
            ok, why = False, "文字不属于本类别"
        keep[q] = ok
        if not ok:
            reasons[q] = why
        return ok

    kept = [r for r in records if decide(r)]
    dropped = [(r, reasons[r["query"]]) for r in records if not keep[r["query"]]]
    return kept, dropped


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="数据集体检")
    ap.add_argument("file")
    ap.add_argument("--chains", type=int, default=8, help="最多打印几条漂移路径")
    ap.add_argument("--upgrade", action="store_true", help="把旧格式重算为 v2，写到与 raw/ 平级的 v2/ 目录（原文件不动）")
    ap.add_argument("--prune", action="store_true", help="配合 --upgrade：剔除漂移条目及其后代、弱查询的后代")
    ap.add_argument("--out-dir", default=None, help="升级产物目录，默认 <raw 的上级目录>/v2")
    args = ap.parse_args(argv)
    path = Path(args.file)
    records = load(path)
    if not records:
        print("文件为空或无法解析", file=sys.stderr)
        return 1
    if args.upgrade:
        out_dir = Path(args.out_dir) if args.out_dir else path.resolve().parent.parent / "v2"
        out_dir.mkdir(parents=True, exist_ok=True)
        dst = out_dir / path.name
        kept = records
        if args.prune:
            kept, dropped = prune(records, path.stem)
            why = Counter(w for _, w in dropped)
            print(f"剔除 {len(dropped)}/{len(records)} 条：{dict(why)}；保留 {len(kept)} 条")
            for r, w in dropped[:5]:
                print(f"   例：「{r['query']}」（depth={r.get('depth', 0)}，来自「{r.get('parent', '')}」）— {w}")
        with dst.open("w", encoding="utf-8") as f:
            for r in upgrade(kept):
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        print(f"已写入 {len(kept)} 条 → {dst}（原文件未改动）")
        return 0
    print_report(analyze(records, path.stem), args.chains)
    return 0


if __name__ == "__main__":
    sys.exit(main())
