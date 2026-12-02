import asyncio
from unittest.mock import AsyncMock

from music_mcp.models import Song
from music_mcp.sources.base import SourceError
from music_mcp.sources.qq import QQSource


def test_qq_search_filters_payplay_by_default():
    src = QQSource()
    fake_items = [
        {
            "mid": "001",
            "title": "晴天",
            "subtitle": "",
            "singer": [{"name": "周杰伦"}],
            "album": {"name": "叶惠美", "mid": "alb001"},
            "interval": 269,
            "pay": {"pay_play": 1},
            "language": 0,
            "genre": 1,
        },
        {
            "mid": "002",
            "title": "晴天",
            "subtitle": "Live",
            "singer": [{"name": "某人"}],
            "album": {"name": "现场", "mid": "alb002"},
            "interval": 250,
            "pay": {"pay_play": 0},
        },
    ]
    src.raw_search = AsyncMock(return_value=fake_items)

    free_only = asyncio.run(src.search("晴天"))
    assert [s.song_id for s in free_only] == ["002"]
    assert free_only[0].title == "晴天 (Live)"
    assert free_only[0].duration == 250

    with_vip = asyncio.run(src.search("晴天", include_restricted=True))
    assert [s.song_id for s in with_vip] == ["001", "002"]
    assert with_vip[0].extra["payplay"] == 1
    assert with_vip[0].extra["genre"] == 1


def test_qq_get_play_url_success_and_vip_error():
    src = QQSource()

    class _Resp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    song = Song(source="qq", source_name="QQ音乐", song_id="002", title="晴天", artist="某人")

    src._client.post = AsyncMock(
        return_value=_Resp(
            {
                "req_0": {
                    "data": {
                        "sip": ["https://ws.stream.qqmusic.qq.com/"],
                        "midurlinfo": [{"purl": "C400002.m4a?vkey=abc"}],
                    }
                }
            }
        )
    )
    play = asyncio.run(src.get_play_url(song))
    assert play.url == "https://ws.stream.qqmusic.qq.com/C400002.m4a?vkey=abc"
    assert play.mime_type == "audio/mp4"

    src._client.post = AsyncMock(
        return_value=_Resp({"req_0": {"data": {"midurlinfo": [{"purl": ""}]}}})
    )
    try:
        asyncio.run(src.get_play_url(song))
        assert False, "expected SourceError"
    except SourceError:
        pass
