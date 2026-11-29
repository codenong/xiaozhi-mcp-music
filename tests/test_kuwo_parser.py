"""酷我音源解析测试：模拟接口返回的 Python 字面量格式。"""

from __future__ import annotations

import asyncio

import pytest

from music_mcp.sources.kuwo import KuwoSource, _clean_escapes


BS = chr(92)

# 酷我真实返回：u0026 被转成 4 个反斜杠 + u0026
FAKE_RESPONSE = (
    "{'abslist':[{'MUSICRID':'MUSIC_123',"
    f"'NAME':'{BS*4}u0026青花瓷{BS*4}u0026',"
    f"'ARTIST':'周杰伦{BS*4}u0026那英',"
    "'ALBUM':'我很忙',"
    "'DURATION':'290',"
    "'PICPATH':'https://x/1.jpg'}]}"
)


def test_clean_escapes():
    assert _clean_escapes(f"周杰伦{BS*2}u0026那英") == "周杰伦&那英"
    assert _clean_escapes({"a": [f"x{BS}&y"]}) == {"a": ["x&y"]}


@pytest.mark.asyncio
async def test_search_parses_literal_response(monkeypatch):
    source = KuwoSource()

    async def fake_get(url, params):
        class Resp:
            content = FAKE_RESPONSE.encode("utf-8")

            def raise_for_status(self):
                pass

        return Resp()

    monkeypatch.setattr(source._client, "get", fake_get)
    songs = await source.search("青花瓷", limit=1)
    assert len(songs) == 1
    song = songs[0]
    assert song.song_id == "MUSIC_123"
    assert song.title == "&青花瓷&"
    assert song.artist == "周杰伦&那英"
    assert song.duration == 290


# 取自真实搜索结果：NAME 去掉了括号后缀，SONGNAME 才是完整标题
REAL_ITEMS = [
    ("MUSIC_257198867", "北京北京 (DJ小C版)", "北京北京"),
    ("MUSIC_152821929", "北京北京 (伴奏)", "北京北京"),
    ("MUSIC_257339357", "北京北京 (Live)", "北京北京"),
    ("MUSIC_493474912", "北京北京 (合唱版伴奏)", "北京北京"),
    ("MUSIC_900000001", "北京北京", "北京北京"),  # 真正的原版：两个字段一致
]


@pytest.mark.asyncio
async def test_title_uses_full_songname_not_stripped_name(monkeypatch):
    source = KuwoSource()
    body = "{'abslist':[" + ",".join(
        f"{{'MUSICRID':'{rid}','NAME':'{name}','SONGNAME':'{songname}','ARTIST':'汪峰','ALBUM':'','DURATION':'300'}}"
        for rid, songname, name in REAL_ITEMS
    ) + "]}"

    async def fake_get(url, params):
        class Resp:
            content = body.encode("utf-8")

            def raise_for_status(self):
                pass

        return Resp()

    monkeypatch.setattr(source._client, "get", fake_get)
    songs = await source.search("北京北京", limit=10)
    assert [s.title for s in songs] == [x[1] for x in REAL_ITEMS]


def test_accompaniment_and_dj_from_kuwo_are_filtered_by_ranking():
    from music_mcp.models import Song
    from music_mcp.ranking import filter_and_rank_songs

    songs = [
        Song("kuwo", "酷我", rid, title, "汪峰", duration=300) for rid, title, _ in REAL_ITEMS
    ]
    ranked = filter_and_rank_songs(songs, "北京北京", target_artist="汪峰")
    ids = [s.song_id for s in ranked]
    assert "MUSIC_152821929" not in ids      # (伴奏)
    assert "MUSIC_493474912" not in ids      # (合唱版伴奏)
    assert "MUSIC_257198867" not in ids      # (DJ小C版)
    assert ids[0] == "MUSIC_900000001"       # 原版排第一
