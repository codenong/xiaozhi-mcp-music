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
        _cand("kuwo", "稻香"), _cand("kuwo", "稻香 (Live)"),                       # 仅同源出现 → 排除（防止单源模糊匹配漂移）
        _cand("netease", "某电台节目", "艾玛电台主播"), _cand("kuwo", "某电台节目", "艾玛电台主播"),   # 噪声 → 排除
        _cand("kuwo", "已搜过"), _cand("netease", "已搜过"),                       # 已出现过 → 排除
    ]
    out = crawl.pick_next_titles(cands, crawl.title_key("晴天"), {crawl.title_key("已搜过")}, {}, k=10, per_artist_cap=12)
    assert [t for t, _, _ in out] == ["星晴"]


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
    def __init__(self, name, calls, fail=False, accepts_restricted=False, world=None):
        self.name, self.calls, self.fail = name, calls, fail
        self.world = WORLD if world is None else world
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
        return self.world.get(query, {}).get(self.name, [])

    async def search(self, query, limit=20):
        return await self._search(query, limit)


def _setup(monkeypatch, fail=False, world=None, scripts=None, seeds=("晴天",)):
    calls = []
    sources = {n: FakeSource(n, calls, fail=fail, accepts_restricted=(n == "migu"), world=world)
               for n in ("kuwo", "netease", "migu")}
    monkeypatch.setattr(crawl, "manager", types.SimpleNamespace(names=list(sources), sources=sources))
    monkeypatch.setattr(crawl, "CATEGORIES", {"t": {"name": "测试", "seeds": list(seeds), "scripts": scripts}})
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
    assert g["n_sources"] == 3 and g["n_artists"] == 1
    rec = g["recordings"][0]                       # 录音 = 同标题 + 同歌手
    assert rec["artist"] == "周杰伦" and rec["silver"]["confidence"] == "medium" and rec["silver"]["best"] in (0, 4)
    assert first["v"] == 2 and first["script"] == "cjk" and first["weak"] is False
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



# ---------- 回归：类别漂移（粤语类被带到英文棒球歌） ----------

def test_script_of():
    assert crawl.script_of("海阔天空") == "cjk"
    assert crawl.script_of("Centerfield") == "latin"
    assert crawl.script_of("アイドル") == "kana"
    assert crawl.script_of("소원을 말해봐") == "hangul"
    assert crawl.script_of("12345") == "other"


def test_pick_next_titles_script_gate():
    cands = [_cand("kuwo", "Centerfield", "John Fogerty"), _cand("kugou", "Centerfield", "John Fogerty"),
             _cand("kuwo", "富士山下", "陈奕迅"), _cand("netease", "富士山下", "陈奕迅")]
    free = crawl.pick_next_titles(cands, "x", set(), {}, k=10, per_artist_cap=12)
    gated = crawl.pick_next_titles(cands, "x", set(), {}, k=10, per_artist_cap=12, allowed_scripts=("cjk",))
    assert {t for t, _, _ in free} == {"Centerfield", "富士山下"}
    assert [t for t, _, _ in gated] == ["富士山下"]                       # 英文歌不进入粤语类的雪球


def test_crawl_does_not_drift_into_other_language(tmp_path, monkeypatch):
    world = {"红日": {"kuwo": [S("kuwo", "1", "红日", "李克勤", 250), S("kuwo", "2", "Centerfield", "John Fogerty", 230)],
                      "netease": [S("netease", "1", "红日", "李克勤", 251), S("netease", "2", "Centerfield", "John Fogerty", 231)],
                      "migu": []}}
    calls, _ = _setup(monkeypatch, world=world, scripts=("cjk",), seeds=("红日",))
    asyncio.run(crawl.run(_args(tmp_path, per_category=10)))
    assert [r["query"] for r in _lines(tmp_path)] == ["红日"]            # Centerfield 虽然在两个音源出现，也不会被搜
    assert "Centerfield" not in {q for _, q in calls}
    rec = _lines(tmp_path)[0]
    assert any(c["title"] == "Centerfield" for c in rec["candidates"])    # 但仍作为候选被记录（可当难负样本）


def test_without_script_gate_it_would_drift(tmp_path, monkeypatch):
    world = {"红日": {"kuwo": [S("kuwo", "1", "红日", "李克勤", 250), S("kuwo", "2", "Centerfield", "John Fogerty", 230)],
                      "netease": [S("netease", "1", "红日", "李克勤", 251), S("netease", "2", "Centerfield", "John Fogerty", 231)],
                      "migu": []}}
    calls, _ = _setup(monkeypatch, world=world, scripts=None, seeds=("红日",))
    asyncio.run(crawl.run(_args(tmp_path, per_category=10, min_own_sources=1)))
    assert "Centerfield" in {q for _, q in calls}                         # 对照：不设约束就会漂移


def test_weak_query_is_not_expanded(tmp_path, monkeypatch):
    # 「乱码歌」在各音源都搜不到本曲（只有模糊匹配出的别的歌）→ 不从它扩展
    world = {"乱码歌": {"kuwo": [S("kuwo", "1", "别的歌甲", "某人", 200), S("kuwo", "2", "别的歌乙", "某人", 200)],
                        "netease": [S("netease", "1", "别的歌甲", "某人", 200), S("netease", "2", "别的歌乙", "某人", 200)],
                        "migu": []}}
    calls, _ = _setup(monkeypatch, world=world, seeds=("乱码歌",))
    asyncio.run(crawl.run(_args(tmp_path, per_category=10)))
    recs = _lines(tmp_path)
    assert [r["query"] for r in recs] == ["乱码歌"] and recs[0]["weak"] is True


# ---------- 回归：银标签不能把同名不同歌手的歌混在一起比较 ----------

def test_silver_is_computed_per_recording_not_per_title():
    # 38 个同名的 Centerfield，来自不同歌手/合辑，时长各不相同但总有几对恰好接近：
    # 按标题混合比较会偶然凑出「跨音源一致 → high」；按（标题，歌手）分组就不会
    sources = ["kuwo", "netease", "kugou", "migu"]
    cands = []
    for i in range(38):
        cands.append({"i": i, "source": sources[i % 4], "song_id": str(i), "title": "Centerfield",
                      "artist": f"歌手{i}", "album": "", "duration": 300 + (i * 5) % 17, "extra": {},
                      "key": "centerfield", "markers": []})
    # 旧做法（整组一起比）：确实会得到 high
    assert crawl.silver_for_group(cands)["confidence"] == "high"
    groups = crawl.group_candidates(cands)
    assert len(groups) == 1 and groups[0]["n_artists"] == 38
    assert all(r["silver"]["best"] is None for r in groups[0]["recordings"])   # 新做法：每个录音只有 1 个音源，没有银标签


def test_silver_still_works_for_a_real_recording_among_noise():
    cands = [
        {"i": 0, "source": "netease", "title": "北京北京", "artist": "汪峰", "duration": 357, "extra": {}, "key": "北京北京", "markers": []},
        {"i": 1, "source": "kugou", "title": "北京北京", "artist": "汪峰", "duration": 357, "extra": {}, "key": "北京北京", "markers": []},
        {"i": 2, "source": "kuwo", "title": "北京北京", "artist": "汪峰", "duration": 356, "extra": {}, "key": "北京北京", "markers": []},
        {"i": 3, "source": "kuwo", "title": "北京北京", "artist": "某翻唱歌手", "duration": 250, "extra": {}, "key": "北京北京", "markers": []},
    ]
    g = crawl.group_candidates(cands)[0]
    top = g["recordings"][0]
    assert top["artist"] == "汪峰" and top["silver"]["confidence"] == "high" and top["n_sources"] == 3


# ---------- 数据集体检脚本 ----------

analyze = _load("analyze_dataset_under_test", "scripts/analyze_dataset.py")


def _v1_record(query, parent, depth, songs, category="cantonese"):
    cands = [crawl.candidate_dict(i, s) for i, s in enumerate(songs)]
    return {"v": 1, "category": category, "depth": depth, "parent": parent, "query": query, "key": crawl.title_key(query),
            "sources": {"kuwo": {"n": 1, "ms": 5, "error": None}, "kugou": {"n": 1, "ms": 5, "error": "Timeout: x"}},
            "candidates": cands, "groups": []}


def test_analyze_finds_drift_chain_and_oversized_groups(tmp_path):
    recs = [
        _v1_record("红日", "", 0, [S("kuwo", "1", "红日", "李克勤", 250)]),
        _v1_record("富士山下", "红日", 1, [S("kuwo", "2", "富士山下", "陈奕迅", 260)]),
        _v1_record("Centerfield", "富士山下", 2,
                   [S("kugou", str(i), "Centerfield", f"歌手{i}", 300 + i, extra={"privilege": 10 if i % 2 else 8}) for i in range(20)]),
    ]
    rep = analyze.analyze(recs, "cantonese")
    assert [r["query"] for r in rep["off_script"]] == ["Centerfield"]
    assert analyze.chain_of(rep["off_script"][0], rep["by_query"]) == ["红日", "富士山下", "Centerfield"]
    assert rep["oversized"][0][:3] == ("Centerfield", "Centerfield", 20)
    assert rep["sources"]["kugou"]["err"] == 3 and rep["sources"]["kugou"]["restricted"] == 10
    assert rep["recordings_with_silver"] == 0
    analyze.print_report(rep)                                           # 不应抛异常


def _write(path, recs):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n", encoding="utf-8")


def test_analyze_upgrade_v1_to_v2_writes_to_sibling_dir_not_raw(tmp_path, capsys):
    path = tmp_path / "raw" / "cantonese.jsonl"
    _write(path, [_v1_record("红日", "", 0, [S("kuwo", "1", "红日", "李克勤", 250), S("netease", "1", "红日", "李克勤", 251)])])
    assert analyze.main([str(path)]) == 0 and "类别 cantonese" in capsys.readouterr().out
    assert analyze.main([str(path), "--upgrade"]) == 0
    dst = tmp_path / "v2" / "cantonese.jsonl"                       # 与 raw/ 平级，不在 raw/ 里
    up = [json.loads(l) for l in dst.read_text(encoding="utf-8").splitlines()]
    assert up[0]["v"] == 2 and up[0]["script"] == "cjk" and up[0]["weak"] is False
    assert up[0]["groups"][0]["recordings"][0]["silver"]["confidence"] == "medium"
    assert json.loads(path.read_text(encoding="utf-8").splitlines()[0])["v"] == 1     # 原文件不被改动
    assert list((tmp_path / "raw").glob("*.v2.jsonl")) == [] and len(list((tmp_path / "raw").glob("*.jsonl"))) == 1


# ---------- 剔除漂移条目及其后代 ----------

def _two(q, src_pairs, parent="", depth=0, artist="某人"):
    """构造一条记录：src_pairs 里的音源都搜到了标题 q（弱查询 = 只有一个音源搜到）。"""
    songs = [S(src, str(i), q, artist, 240) for i, src in enumerate(src_pairs)]
    return _v1_record(q, parent, depth, songs)


def test_prune_removes_drifted_entries_and_all_descendants():
    recs = [
        _two("红日", ["kuwo", "netease"]),                                       # 种子
        _two("富士山下", ["kuwo", "netease"], "红日", 1),                          # 正常
        _two("Centerfield", ["kuwo", "netease"], "富士山下", 2),                   # 文字不符 → 剔除
        _two("岁月如歌", ["kuwo", "netease"], "Centerfield", 3),                   # 后代（文字合格但来路不干净）→ 剔除
        _two("乱码歌", ["kuwo"], "", 0),                                          # 弱种子：保留本身
        _two("它的孩子", ["kuwo", "netease"], "乱码歌", 1),                         # 弱查询的后代 → 剔除
        _two("孤儿歌", ["kuwo", "netease"], "不存在的父亲", 1),                      # 父查询缺失 → 剔除
    ]
    kept, dropped = analyze.prune(recs, "cantonese")
    assert [r["query"] for r in kept] == ["红日", "富士山下", "乱码歌"]
    why = {r["query"]: w for r, w in dropped}
    assert why == {"Centerfield": "文字不属于本类别", "岁月如歌": "祖先已被剔除",
                   "它的孩子": "父查询是弱查询（不应从它扩展）", "孤儿歌": "父查询缺失"}


def test_prune_keeps_order_and_is_noop_on_clean_data():
    recs = [_two("红日", ["kuwo", "netease"]), _two("富士山下", ["kuwo", "netease"], "红日", 1)]
    kept, dropped = analyze.prune(recs, "cantonese")
    assert kept == recs and dropped == []


def test_cli_prune_summary_and_output(tmp_path, capsys):
    path = tmp_path / "raw" / "cantonese.jsonl"
    _write(path, [_two("红日", ["kuwo", "netease"]), _two("Centerfield", ["kuwo", "netease"], "红日", 1)])
    assert analyze.main([str(path), "--upgrade", "--prune"]) == 0
    out = capsys.readouterr().out
    assert "剔除 1/2 条" in out and "文字不属于本类别" in out
    kept = [json.loads(l)["query"] for l in (tmp_path / "v2" / "cantonese.jsonl").read_text(encoding="utf-8").splitlines()]
    assert kept == ["红日"]
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2        # 原文件不动


# ---------- 采集器：不重复计数、状态丢失后能续爬 ----------

def test_scan_existing_ignores_legacy_v2_files(tmp_path):
    raw = tmp_path / "raw"
    _write(raw / "t.jsonl", [{"category": "t", "key": "晴天"}])
    _write(raw / "t.v2.jsonl", [{"category": "t", "key": "晴天"}, {"category": "t", "key": "星晴"}])   # 旧版 --upgrade 的产物
    seen, counts = crawl.scan_existing(raw)
    assert counts == {"t": 1} and seen == {"晴天"}


def test_lost_state_still_continues_the_snowball(tmp_path, monkeypatch):
    calls, _ = _setup(monkeypatch)
    asyncio.run(crawl.run(_args(tmp_path, per_category=1)))
    assert [r["query"] for r in _lines(tmp_path)] == ["晴天"]
    (tmp_path / "state.json").unlink()                                  # 状态丢失
    n = len(calls)
    asyncio.run(crawl.run(_args(tmp_path, per_category=3)))
    assert [r["query"] for r in _lines(tmp_path)] == ["晴天", "星晴", "龙卷风"]    # 队列从已有记录重建，雪球照常往下滚
    assert "晴天" not in {q for _, q in calls[n:]}                        # 且不重复搜已经搜过的


def test_rebuild_frontier_respects_script_gate_and_weak(tmp_path, monkeypatch):
    world = {"红日": {"kuwo": [S("kuwo", "1", "红日", "李克勤", 250), S("kuwo", "2", "Centerfield", "John", 230)],
                      "netease": [S("netease", "1", "红日", "李克勤", 251), S("netease", "2", "Centerfield", "John", 231)],
                      "migu": []}}
    _setup(monkeypatch, world=world, scripts=("cjk",), seeds=("红日",))
    asyncio.run(crawl.run(_args(tmp_path, per_category=1)))
    (tmp_path / "state.json").unlink()
    args = _args(tmp_path, per_category=5)
    seen, _ = crawl.scan_existing(tmp_path / "raw")
    fr = crawl.rebuild_frontier(tmp_path / "raw" / "t.jsonl", "t", seen, {}, args)
    assert fr == []                                                      # Centerfield 文字不符，不会被重新排进队列


def test_script_matches_blocks_kana_in_cjk():
    assert crawl.script_matches("紅蓮の弓矢", ("cjk",)) is False
    assert crawl.script_matches("富士山下", ("cjk",)) is True
    assert crawl.script_matches("紅蓮の弓矢", ("cjk", "kana", "latin")) is True


def test_dynamic_category_routing_captures_story_and_jp():
    discovered = {}
    cands = [
        {"source": "kuwo", "title": "紅蓮の弓矢", "artist": "Linked Horizon", "album": "", "key": "紅蓮の弓矢"},
        {"source": "netease", "title": "紅蓮の弓矢", "artist": "Linked Horizon", "album": "", "key": "紅蓮の弓矢"},
        {"source": "kuwo", "title": "睡前故事", "artist": "喜马拉雅", "album": "儿童故事", "key": "睡前故事"},
        {"source": "netease", "title": "睡前故事", "artist": "喜马拉雅", "album": "儿童故事", "key": "睡前故事"},
    ]
    out = crawl.pick_next_titles(cands, "q", set(), {}, k=10, per_artist_cap=12, allowed_scripts=("cjk",), discovered=discovered)
    assert out == []
    assert "jp_anime" in discovered and "story_audiobook" in discovered


def test_paid_track_acts_as_duration_anchor_for_free_silver():
    ms = [
        {"i": 0, "source": "kuwo", "duration": 239, "markers": [], "extra": {}},
        {"i": 1, "source": "qq", "duration": 239, "markers": [], "extra": {"payplay": 1}},
    ]
    sv = crawl.silver_for_group(ms)
    assert sv["best"] == 0 and sv["confidence"] == "medium" and sv["support"] == 1
