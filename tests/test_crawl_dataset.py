"""scripts/crawl_dataset.py 的离线测试（全部使用假音源，不联网）。"""

import asyncio
import importlib.util
import json
import re
import sys
import types
from pathlib import Path

import pytest

from music_mcp.models import Song

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT), str(ROOT / "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


crawl = _load("crawl_dataset_under_test", "scripts/crawl_dataset.py")
seeds_mod = _load("dataset_seeds_under_test", "scripts/dataset_seeds.py")


def S(source, sid, title, artist, dur, album="专辑", extra=None):
    return Song(source=source, source_name=source, song_id=sid, title=title, artist=artist, album=album,
                duration=dur, extra=extra or {})


# ---------- 标题归一化 ----------

def test_core_title_and_key():
    assert crawl.core_title("怒放的生命 (吉特巴)") == "怒放的生命"
    assert crawl.core_title("怒放的生命-《北京青年》电视剧插曲") == "怒放的生命"
    assert crawl.core_title("怒放的生命 (Live)-精彩音乐汇") == "怒放的生命"
    assert crawl.core_title("<em>汪峰</em>的歌") == "汪峰的歌"
    assert crawl.core_title("Do-Re-Mi") == "Do-Re-Mi"                      # 英文连字符不能被截断
    assert crawl.title_key("北京 北京") == crawl.title_key("北京北京") == "北京北京"
    assert crawl.title_key("Twinkle, Twinkle Little Star!") == "twinkletwinklelittlestar"
    assert crawl.title_key("アイドル") == "アイドル" and crawl.title_key("夜に駆ける") == "夜に駆ける"   # 日文不能被丢光


def test_version_markers_cover_real_cases():
    assert "dance" in crawl.version_markers("怒放的生命 (吉特巴)", "", "汪峰")
    assert "accompaniment" in crawl.version_markers("北京北京 (伴奏)", "", "汪峰")
    assert "live" in crawl.version_markers("晴天", "周杰伦地表最强世界巡回演唱会", "周杰伦")
    assert "radio" in crawl.version_markers("汪峰：给你一颗勇敢的心", "", "酷我音乐专栏电台")
    assert crawl.version_markers("晴天", "叶惠美", "周杰伦") == []         # 干净的原版
    assert crawl.version_markers("晴天", "", "x", {"version_tags": ["纯音乐"]}) == ["instrumental"]


def test_looks_noisy():
    for bad in ("汪峰为女儿庆生：汪峰为小女儿醒醒庆祝3岁生日", "怒放的生命+一起摇摆 (Live)", "某某 (自制版伴奏)", "12345", "a",
                "免费DJ版儿歌串烧-两只老虎|蜗牛与黄鹂乌"):
        assert crawl.looks_noisy(bad), bad
    assert crawl.looks_noisy("正常歌名", "艾玛电台主播")
    for ok in ("晴天", "Twinkle Twinkle Little Star", "怒放的生命 (Live)"):
        assert not crawl.looks_noisy(ok), ok


# ---------- 银标签 ----------

def _members(rows):
    return [{"i": i, "source": s, "duration": d, "markers": m} for i, (s, d, m) in enumerate(rows)]


def test_silver_picks_clean_version_with_cross_source_duration_agreement():
    # 《北京北京》：网易云 5:57、酷狗 5:57、酷我 5:56 一致；Live 版 7:22 不一致且带标记
    ms = _members([("netease", 357, []), ("kugou", 357, []), ("kuwo", 356, []), ("netease", 442, ["live"])])
    sv = crawl.silver_for_group(ms)
    assert sv["confidence"] == "high" and sv["support"] == 2 and sv["best"] in (0, 1, 2)


def test_silver_none_when_no_agreement_or_unknown_duration():
    assert crawl.silver_for_group(_members([("migu", 0, []), ("kuwo", 240, [])]))["best"] is None
    assert crawl.silver_for_group(_members([("kuwo", 240, ["dj"]), ("netease", 240, ["dj"])]))["best"] is None
    assert crawl.silver_for_group(_members([("kuwo", 240, []), ("netease", 300, [])]))["best"] is None


def test_silver_medium_confidence_with_two_sources():
    sv = crawl.silver_for_group(_members([("kuwo", 240, []), ("netease", 243, [])]))
    assert sv["confidence"] == "medium" and sv["support"] == 1


# ---------- 雪球选种 ----------

def _cand(source, title, artist="周杰伦"):
    return {"source": source, "title": title, "artist": artist, "key": crawl.title_key(title)}


def test_pick_next_titles_rules():
    cands = [
        _cand("kuwo", "晴天"), _cand("netease", "晴天 (Live)"),                    # 与查询同一首歌 → 排除
        _cand("kuwo", "星晴"), _cand("netease", "星晴"),                           # 两个音源 → 入选
        _cand("kuwo", "花海"),                                                    # 只出现一次 → 排除
        _cand("kuwo", "稻香"), _cand("kuwo", "稻香 (Live)"),                       # 同源出现 2 次 → 入选
        _cand("netease", "某电台节目", "艾玛电台主播"), _cand("kuwo", "某电台节目", "艾玛电台主播"),   # 噪声 → 排除
        _cand("kuwo", "已搜过"), _cand("netease", "已搜过"),                       # 已出现过 → 排除
    ]
    out = crawl.pick_next_titles(cands, crawl.title_key("晴天"), {crawl.title_key("已搜过")}, {}, k=10, per_artist_cap=12)
    assert [t for t, _, _ in out] == ["星晴", "稻香"]


def test_pick_next_titles_artist_cap_and_k():
    cands = []
    for t in ("甲歌", "乙歌", "丙歌"):
        cands += [_cand("kuwo", t, "同一歌手"), _cand("netease", t, "同一歌手")]
    assert len(crawl.pick_next_titles(cands, "x", set(), {}, k=10, per_artist_cap=2)) == 2   # 歌手上限
    assert len(crawl.pick_next_titles(cands, "x", set(), {"同一歌手": 2}, k=10, per_artist_cap=2)) == 0
    assert len(crawl.pick_next_titles(cands, "x", set(), {}, k=1, per_artist_cap=12)) == 1


# ---------- 端到端（假音源） ----------

WORLD = {
    "晴天": {
        "kuwo": [S("kuwo", "1", "晴天", "周杰伦", 269), S("kuwo", "2", "晴天 (Live)", "周杰伦", 280),
                 S("kuwo", "3", "星晴", "周杰伦", 260), S("kuwo", "4", "花海", "周杰伦", 270)],
        "netease": [S("netease", "1", "晴天", "周杰伦", 268), S("netease", "2", "星晴", "周杰伦", 261),
                    S("netease", "3", "某节目 (电台)", "主播", 600)],
        "migu": [S("migu", "1", "晴天", "周杰伦", 0, extra={"content_id": "C1", "version_tags": []}),
                 S("migu", "2", "晴天娃娃", "江语晨", 230)],
    },
    "星晴": {
        "kuwo": [S("kuwo", "5", "星晴", "周杰伦", 260), S("kuwo", "6", "龙卷风", "周杰伦", 250)],
        "netease": [S("netease", "5", "星晴", "周杰伦", 261), S("netease", "6", "龙卷风", "周杰伦", 251)],
        "migu": [],
    },
    "龙卷风": {
        "kuwo": [S("kuwo", "7", "龙卷风", "周杰伦", 250)],
        "netease": [], "migu": [],
    },
}


class FakeSource:
    def __init__(self, name, calls, fail=False, accepts_restricted=False):
        self.name, self.calls, self.fail = name, calls, fail
        self.restricted_seen = []
        if accepts_restricted:
            async def search(query, limit=20, include_restricted=False):
                self.restricted_seen.append(include_restricted)
                return await self._search(query, limit)
            self.search = search

    async def _search(self, query, limit):
        self.calls.append((self.name, query))
        if self.fail:
            raise RuntimeError("boom")
        return WORLD.get(query, {}).get(self.name, [])

    async def search(self, query, limit=20):
        return await self._search(query, limit)


def _setup(monkeypatch, fail=False):
    calls = []
    sources = {n: FakeSource(n, calls, fail=fail, accepts_restricted=(n == "migu")) for n in ("kuwo", "netease", "migu")}
    monkeypatch.setattr(crawl, "manager", types.SimpleNamespace(names=list(sources), sources=sources))
    monkeypatch.setattr(crawl, "CATEGORIES", {"t": {"name": "测试", "seeds": ["晴天"]}})
    return calls, sources


def _args(tmp_path, **kw):
    argv = ["--out", str(tmp_path), "--min-interval", "0", "--quiet", "--categories", "t"]
    for k, v in kw.items():
        argv += [f"--{k.replace('_', '-')}", str(v)]
    return crawl.build_parser().parse_args(argv)


def _lines(tmp_path):
    f = tmp_path / "raw" / "t.jsonl"
    return [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []


def test_crawl_snowballs_and_records_everything(tmp_path, monkeypatch):
    calls, sources = _setup(monkeypatch)
    counts = asyncio.run(crawl.run(_args(tmp_path, per_category=3)))
    recs = _lines(tmp_path)
    assert counts == {"t": 3} and [r["query"] for r in recs] == ["晴天", "星晴", "龙卷风"]
    first = recs[0]
    assert first["depth"] == 0 and recs[1]["parent"] == "晴天" and recs[1]["depth"] == 1
    assert len(first["candidates"]) == 9 and set(first["sources"]) == {"kuwo", "netease", "migu"}
    assert all(first["sources"][s]["error"] is None for s in first["sources"])
    # 分组与银标签：晴天 在 3 个音源，酷我/网易云时长一致 → 有银标签；Live 版带标记
    g = next(g for g in first["groups"] if g["key"] == "晴天")
    assert g["n_sources"] == 3 and g["silver"]["confidence"] == "medium" and g["silver"]["best"] in (0, 4)
    live = next(c for c in first["candidates"] if c["title"] == "晴天 (Live)")
    assert live["markers"] == ["live"]
    # 声明了 include_restricted 的音源会被要求保留付费曲
    assert sources["migu"].restricted_seen and all(sources["migu"].restricted_seen)
    # 不存任何链接
    assert "http" not in (tmp_path / "raw" / "t.jsonl").read_text(encoding="utf-8")


def test_crawl_respects_quota_and_resumes_without_repeating(tmp_path, monkeypatch):
    calls, _ = _setup(monkeypatch)
    asyncio.run(crawl.run(_args(tmp_path, per_category=2)))
    assert [r["query"] for r in _lines(tmp_path)] == ["晴天", "星晴"]
    first_calls = len(calls)
    # 续爬：目标提高到 3，只会继续搜下一个，不会重新搜 晴天/星晴
    asyncio.run(crawl.run(_args(tmp_path, per_category=3)))
    recs = _lines(tmp_path)
    assert [r["query"] for r in recs] == ["晴天", "星晴", "龙卷风"]
    assert {q for _, q in calls[first_calls:]} == {"龙卷风"}
    # 状态文件丢失也不会重复采集（从 JSONL 重建）
    (tmp_path / "state.json").unlink()
    asyncio.run(crawl.run(_args(tmp_path, per_category=10)))
    assert [r["query"] for r in _lines(tmp_path)].count("晴天") == 1


def test_queue_exhausted_is_reported(tmp_path, monkeypatch, capsys):
    _setup(monkeypatch)
    asyncio.run(crawl.run(_args(tmp_path, per_category=50)))
    assert len(_lines(tmp_path)) == 3            # 雪球自然耗尽
    assert "队列已空" in capsys.readouterr().out


def test_max_depth_limits_snowball(tmp_path, monkeypatch):
    _setup(monkeypatch)
    asyncio.run(crawl.run(_args(tmp_path, per_category=50, max_depth=0)))
    assert [r["query"] for r in _lines(tmp_path)] == ["晴天"]


def test_all_sources_failing_aborts_and_keeps_seed(tmp_path, monkeypatch):
    _setup(monkeypatch, fail=True)
    with pytest.raises(crawl.AllSourcesFailed):
        asyncio.run(crawl.run(_args(tmp_path, per_category=5, max_consecutive_failures=3)))
    assert _lines(tmp_path) == []                # 失败不写空记录
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert state["cats"]["t"]["frontier"][0][0] == "晴天"   # 种子没有丢


def test_partial_source_failure_is_recorded(tmp_path, monkeypatch):
    calls, sources = _setup(monkeypatch)
    sources["netease"].fail = True
    asyncio.run(crawl.run(_args(tmp_path, per_category=1)))
    rec = _lines(tmp_path)[0]
    assert rec["sources"]["netease"]["error"].startswith("RuntimeError")
    assert rec["sources"]["kuwo"]["error"] is None


def test_cli_list_categories_and_unknown_category(capsys):
    assert crawl.main(["--list-categories"]) == 0
    assert "kids_cn" in capsys.readouterr().out
    assert crawl.main(["--categories", "不存在"]) == 2


# ---------- 种子表 ----------

def test_seed_table_is_sane():
    cats = seeds_mod.CATEGORIES
    assert len(cats) >= 15
    keys = []
    for name, c in cats.items():
        assert c["name"] and len(c["seeds"]) >= 8, name
        keys += [crawl.title_key(t) for t in c["seeds"]]
    assert all(keys) and len(keys) == len(set(keys)), "种子在类别之间不能重复（重复会浪费配额）"
    for must in ("kids_cn", "kids_en", "cartoon_cn", "lullaby"):   # 设备面向儿童，这些类别必须有
        assert must in cats
