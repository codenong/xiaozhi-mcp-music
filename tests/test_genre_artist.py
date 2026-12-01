"""artist 是类别词（儿歌/童谣/流行…）而不是歌手时，不应锁定原唱。"""

import asyncio
import types

import pytest

import music_mcp.app as app
from music_mcp.models import Song
from music_mcp.ranking import is_genre_label


def _song(title, artist, sid, source="netease", album="-", duration=200):
    return Song(source=source, source_name=source, song_id=sid, title=title, artist=artist, album=album, duration=duration)


def test_is_genre_label():
    for bad in ("儿歌", "童谣", "流行", "纯音乐", "儿歌 童谣", "儿歌/童谣", "群星", "Various Artists"):
        assert is_genre_label(bad), bad
    for good in ("周杰伦", "汪峰", "儿歌多多", "中央人民广播电台少年广播合唱团", "周杰伦/儿歌", ""):
        assert not is_genre_label(good), good


@pytest.fixture
def env(monkeypatch):
    state = {"searches": [], "local_calls": []}

    async def fake_search(q, limit, source):
        state["searches"].append(q)
        return [_song("采蘑菇的小姑娘", "中央人民广播电台少年广播合唱团", "choir"), _song("晴天", "周杰伦", "orig")]

    async def no_lookup(query):
        return ""

    class FakeLocal:
        enabled = True

        async def search_songs(self, query="", artist="", version="", limit=10):
            state["local_calls"].append({"query": query, "artist": artist})
            return []

    monkeypatch.setattr(app, "_cached_search", fake_search)
    monkeypatch.setattr(app, "lookup_original_artist", no_lookup)
    monkeypatch.setattr(app, "local_library", FakeLocal())
    return state


def test_genre_artist_is_not_locked_nor_used_in_search(env):
    res = asyncio.run(app._resolve_candidates("采蘑菇的小姑娘", "", None, artist="儿歌"))
    assert res.target_artist == "" and res.mode == "plain"
    assert env["searches"] == ["采蘑菇的小姑娘"]          # 没有拼成「儿歌 采蘑菇的小姑娘」


def test_genre_artist_is_not_sent_to_local_library(env):
    asyncio.run(app._resolve_candidates("采蘑菇的小姑娘", "", None, artist="儿歌"))
    assert env["local_calls"] and all(c["artist"] == "" for c in env["local_calls"])


def test_real_artist_is_still_locked(env):
    res = asyncio.run(app._resolve_candidates("晴天", "", None, artist="周杰伦"))
    assert res.target_artist == "周杰伦" and res.mode == "original"
    assert env["local_calls"][0]["artist"] == "周杰伦"
    assert "周杰伦 晴天" in env["searches"]


def test_play_song_schema_explains_artist_rule():
    desc = app.build_server()._tools["play_song"]["inputSchema"]["properties"]["artist"]["description"]
    assert "类别词" in desc and "留空" in desc


@pytest.mark.xfail(strict=True, reason="已知缺陷：硬过滤词「电台」会匹配歌手名，误杀「中央人民广播电台少年广播合唱团」；修复后去掉此标记")
def test_choir_with_dianti_in_artist_name_is_not_dropped(env):
    res = asyncio.run(app._resolve_candidates("采蘑菇的小姑娘", "", None, artist="儿歌"))
    assert "choir" in [s.song_id for s in res.candidates]
