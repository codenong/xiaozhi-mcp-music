import asyncio

import pytest

import music_mcp.app as app
from music_mcp.models import PlayResult, Song
from music_mcp.ranking import classify_tier, filter_and_rank_songs


def S(title, artist, song_id, source="kuwo", album="-", duration=240):
    return Song(
        source=source, source_name=source, song_id=song_id,
        title=title, artist=artist, album=album, duration=duration,
    )


# 取自真实日志的候选
ORIG = S("晴天", "周杰伦", "orig", "migu", "叶惠美", 0)
LIVE1 = S("晴天 (Live)", "周杰伦", "live1", "migu", "周杰伦 2004 无与伦比 演唱会 Live CD", 0)
LIVE2 = S("晴天 (Live)", "周杰伦", "live2", "migu", "周杰伦地表最强世界巡回演唱会", 0)
PIANO = S("晴天 (钢琴版) [原唱: 周杰伦]", "纪钧瀚 (Bryan Chi)", "piano", "netease", "钢琴放松轻听 流行轻音乐 华语经典", 238)
COVER1 = S("晴天", "吴雨霏", "cover1", "kuwo")
COVER2 = S("晴天 (原唱 周杰伦)", "RyaVocal", "cover2", "netease")
COVER3 = S("晴天 (女声版)", "GYBeat", "cover3", "netease", "晴天 (女声版)", 268)
KTV = S("晴天 (KTV版伴奏)", "周杰伦", "ktv", "kuwo", "-", 269)
OTHER = S("花海", "周杰伦", "other", "kuwo")
ALL = [ORIG, LIVE1, LIVE2, PIANO, COVER1, COVER2, COVER3, KTV, OTHER]


def _tiers():
    ranked = filter_and_rank_songs(ALL, "晴天", target_artist="周杰伦", include_soft=True)
    out = {"original": [], "instrumental": [], "cover": []}
    for s in ranked:
        out[classify_tier(s, "周杰伦")].append(s.song_id)
    return out


def test_live_by_original_artist_is_original_tier_after_studio():
    t = _tiers()
    assert t["original"][0] == "orig"
    assert set(t["original"]) == {"orig", "live1", "live2"}


def test_instrumental_tier_keeps_piano_version():
    assert _tiers()["instrumental"] == ["piano"]


def test_cover_tier_and_junk_excluded():
    t = _tiers()
    assert set(t["cover"]) == {"cover1", "cover2", "cover3"}
    flat = sum(t.values(), [])
    assert "ktv" not in flat and "other" not in flat  # 伴奏、歌名无关的不应出现


# ---------- play_song 回退流程 ----------

@pytest.fixture
def patched(monkeypatch):
    state = {"playable": set()}

    async def fake_search(q, limit, source):
        return list(ALL)

    async def fake_resolve(song, force_refresh=False):
        if song.song_id in state["playable"]:
            return PlayResult(url=f"https://x/{song.song_id}.mp3"), False
        return PlayResult(url=""), False

    async def ok(url):
        return True

    monkeypatch.setattr(app, "_cached_search", fake_search)
    monkeypatch.setattr(app, "_cached_resolve", fake_resolve)
    monkeypatch.setattr(app, "_verify_url", ok)
    monkeypatch.setattr(app.settings, "auto_play_local", False)
    return state


def _text(res):
    return "\n".join(c.get("text", "") for c in res["content"])


def test_plays_original_first(patched):
    patched["playable"] = {"orig", "piano", "cover1"}
    res = asyncio.run(app._play_song({"query": "晴天", "artist": "周杰伦"}))
    assert res["structuredContent"]["song"]["song_id"] == "orig"


def test_live_by_original_played_when_studio_unavailable(patched):
    patched["playable"] = {"live1", "piano"}
    res = asyncio.run(app._play_song({"query": "晴天", "artist": "周杰伦"}))
    assert res["structuredContent"]["song"]["song_id"] == "live1"


def test_original_unavailable_offers_instrumental_not_autoplay(patched):
    patched["playable"] = {"piano", "cover1"}
    res = asyncio.run(app._play_song({"query": "晴天", "artist": "周杰伦"}))
    sc = res["structuredContent"]
    assert sc["playing"] is False and sc["need_instrumental_confirm"] is True
    text = _text(res)
    assert "曲子" in text and 'version="器乐"' in text
    assert "cover1" in text  # 翻唱版本信息已备好，供用户拒绝曲子后选择


def test_instrumental_mode_plays_piano(patched):
    patched["playable"] = {"piano"}
    res = asyncio.run(app._play_song({"query": "晴天", "artist": "周杰伦", "version": "器乐"}))
    assert res["structuredContent"]["song"]["song_id"] == "piano"


def test_instrumental_unavailable_lists_covers_for_user_to_choose(patched):
    patched["playable"] = {"cover1"}
    res = asyncio.run(app._play_song({"query": "晴天", "artist": "周杰伦", "version": "器乐"}))
    sc = res["structuredContent"]
    assert sc["playing"] is False and sc["need_cover_confirm"] is True
    text = _text(res)
    assert "song_id=cover1" in text and "source=kuwo" in text


def test_allow_cover_plays_in_tier_order(patched):
    patched["playable"] = {"cover1", "cover3"}
    res = asyncio.run(app._play_song({"query": "晴天", "artist": "周杰伦", "allow_cover": True}))
    assert res["structuredContent"]["song"]["song_id"] in {"cover1", "cover3"}
