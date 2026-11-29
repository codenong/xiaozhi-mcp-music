import asyncio

import pytest

from music_mcp.models import Song
from music_mcp.sources.base import SourceError
from music_mcp.sources.migu import MiguSource


class _Resp:
    def __init__(self, status=200, headers=None, body=b"", url="https://app.pd.nf.migu.cn/x"):
        self.status_code = status
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self._body = body
        self.url = url

    async def aread(self):
        return self._body


class _Stream:
    def __init__(self, resp):
        self._resp = resp

    async def __aenter__(self):
        return self._resp

    async def __aexit__(self, *a):
        return False


class _Client:
    """按 toneFlag 返回预设响应，并记录请求参数。"""

    def __init__(self, by_tone):
        self.by_tone = by_tone
        self.calls = []

    def stream(self, method, url, params=None, headers=None, follow_redirects=None):
        self.calls.append({"params": params, "follow_redirects": follow_redirects, "headers": headers})
        return _Stream(self.by_tone[params["toneFlag"]])


def _src(by_tone):
    src = MiguSource()
    src._client = _Client(by_tone)
    return src


def _song(extra=None, song_id="600907000009534419"):
    return Song(source="migu", source_name="咪咕音乐", song_id=song_id, title="t", artist="a", extra=extra or {})


AUDIO = "http://freetyst.nf.migu.cn/public/abc/song.mp3?Key=x&Tim=1"
VIP = _Resp(200, {"content-type": "application/json"}, '{"code":"200002","info":"暂不提供试听地址"}'.encode())


def test_free_song_uses_302_location_and_pq_first():
    src = _src({"PQ": _Resp(302, {"Location": AUDIO}), "HQ": VIP})
    play = asyncio.run(src.get_play_url(_song({"content_id": "C1", "copyright_id": "R1"})))
    assert play.url == AUDIO
    call = src._client.calls[0]
    assert call["follow_redirects"] is False          # 必须读 Location，不能自动跟随
    assert call["params"]["toneFlag"] == "PQ"
    assert call["params"]["contentId"] == "C1" and call["params"]["copyrightId"] == "R1"
    assert len(src._client.calls) == 1                # PQ 成功就不再请求 HQ


def test_falls_back_to_hq_when_pq_unavailable():
    src = _src({"PQ": VIP, "HQ": _Resp(302, {"Location": AUDIO})})
    play = asyncio.run(src.get_play_url(_song({"content_id": "C1"})))
    assert play.url == AUDIO
    assert [c["params"]["toneFlag"] for c in src._client.calls] == ["PQ", "HQ"]


def test_vip_song_raises_clear_error_and_is_cached():
    src = _src({"PQ": VIP, "HQ": VIP})
    with pytest.raises(SourceError) as e:
        asyncio.run(src.get_play_url(_song({"content_id": "C1"})))
    assert "暂不提供试听地址" in str(e.value)
    n = len(src._client.calls)
    with pytest.raises(SourceError):
        asyncio.run(src.get_play_url(_song({"content_id": "C1"})))
    assert len(src._client.calls) == n                # 第二次直接命中"不可用"缓存，不再请求


def test_redirect_to_404_is_unavailable():
    src = _src({"PQ": _Resp(302, {"Location": "http://music.migu.cn/404"}), "HQ": VIP})
    with pytest.raises(SourceError):
        asyncio.run(src.get_play_url(_song({"content_id": "C1"})))


def test_missing_extra_falls_back_to_song_id_as_content_id():
    # 用户从列表选歌后只带 song_id+source 时 extra 为空：song_id 本身就是 contentId
    src = _src({"PQ": _Resp(302, {"Location": AUDIO}), "HQ": VIP})
    asyncio.run(src.get_play_url(_song({}, song_id="600907000009534419")))
    assert src._client.calls[0]["params"]["contentId"] == "600907000009534419"
    assert src._client.calls[0]["params"]["copyrightId"] == "0"


def test_search_uses_content_id_as_song_id():
    class _J:
        def raise_for_status(self): ...
        def json(self):
            return {"songResultData": {"result": [{
                "copyrightId": "R9", "contentId": "C9", "name": "晴天",
                "singers": [{"name": "周杰伦"}], "albums": [{"name": "叶惠美"}],
            }]}}

    class _C:
        async def get(self, *a, **k):
            return _J()

    src = MiguSource()
    src._client = _C()
    songs = asyncio.run(src.search("晴天", limit=5))
    assert songs[0].song_id == "C9"
    assert songs[0].extra == {"content_id": "C9", "copyright_id": "R9", "version_tags": []}


def test_search_keeps_only_whitelisted_version_tags():
    class _J:
        def raise_for_status(self): ...
        def json(self):
            return {"songResultData": {"result": [
                # 周杰伦原版：标签里有 KTV金曲/抖音，不能被当成版本标记
                {"copyrightId": "R1", "contentId": "C1", "name": "晴天", "singers": [{"name": "周杰伦"}],
                 "tags": ["KTV金曲", "抖音", "快手", "录音室版", "原唱"]},
                {"copyrightId": "R2", "contentId": "C2", "name": "晴天", "singers": [{"name": "叫啥好呢"}],
                 "tags": ["纯音乐", "原创", "国风"]},
                {"copyrightId": "R3", "contentId": "C3", "name": "晴天", "singers": [{"name": "姜姜大王"}],
                 "tags": ["乡村", "AI生成歌曲"]},
                {"copyrightId": "R4", "contentId": "C4", "name": "晴天(DJ版)", "singers": [{"name": "DJ小鑫"}],
                 "tags": ["翻唱", "DJ版"]},
            ]}}

    class _C:
        async def get(self, *a, **k):
            return _J()

    src = MiguSource()
    src._client = _C()
    songs = asyncio.run(src.search("晴天", limit=5))
    tags = {s.song_id: s.extra["version_tags"] for s in songs}
    assert tags["C1"] == []
    assert tags["C2"] == ["纯音乐"]
    assert tags["C3"] == ["ai生成"]
    assert tags["C4"] == ["dj版", "翻唱"]
