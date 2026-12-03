import asyncio
import json
from unittest.mock import AsyncMock, patch

from music_mcp import app as mcp_app
from music_mcp.local_library import LocalLibraryClient, _parse_version_tags
from music_mcp.models import PlayResult, Song


def test_parse_version_tags():
    assert _parse_version_tags("original, live") == ["original", "live"]
    assert _parse_version_tags(["original"]) == ["original"]
    assert _parse_version_tags(None) == []


def test_local_library_hits_short_circuit_remote_search():
    local_song = Song(
        source="local_lib",
        source_name="本地曲库",
        song_id="42",
        title="晴天",
        artist="周杰伦",
        album="叶惠美",
        duration=269,
        extra={"play_url": "http://127.0.0.1:8090/audio/42.mp3", "version_tags": ["original"]},
    )

    async def _run():
        with (
            patch.object(mcp_app.local_library, "search_songs", AsyncMock(return_value=[local_song])),
            patch.object(mcp_app.settings, "local_library_url", "http://127.0.0.1:8090"),
            patch.object(mcp_app, "_cached_search", AsyncMock()) as mock_remote,
            patch.object(mcp_app, "_verify_url", AsyncMock(return_value=True)),
        ):
            res = await mcp_app._play_song({"query": "晴天", "artist": "周杰伦"})
            mock_remote.assert_not_called()
            assert res["structuredContent"]["play_url"] == "http://127.0.0.1:8090/audio/42.mp3"
            assert res["structuredContent"]["source"] == "本地曲库"

    asyncio.run(_run())


def test_remote_success_returns_cache_song_id_and_upload_url():
    remote_song = Song(
        source="netease",
        source_name="网易云音乐",
        song_id="186016",
        title="晴天",
        artist="周杰伦",
        album="叶惠美",
        duration=269,
    )

    async def _run():
        ingest_resp = {
            "song_id": "99",
            "need_upload": True,
            "upload_url": "http://127.0.0.1:8090/api/songs/99/upload",
            "play_url": "",
        }
        with (
            patch.object(mcp_app.settings, "local_library_url", "http://127.0.0.1:8090"),
            patch.object(mcp_app.local_library, "search_songs", AsyncMock(return_value=[])),
            patch.object(mcp_app.local_library, "ingest_song", AsyncMock(return_value=ingest_resp)) as mock_ingest,
            patch.object(mcp_app, "_cached_search", AsyncMock(return_value=[remote_song])),
            patch.object(
                mcp_app,
                "_cached_resolve",
                AsyncMock(return_value=(PlayResult(url="https://example.com/186016.mp3", mime_type="audio/mpeg"), False)),
            ),
            patch.object(mcp_app, "_verify_url", AsyncMock(return_value=True)),
        ):
            res = await mcp_app._play_song({"query": "晴天", "artist": "周杰伦"})
            sc = res["structuredContent"]
            txt = json.loads(res["content"][0]["text"])
            assert sc["play_url"] == "https://example.com/186016.mp3"
            assert sc["cache_song_id"] == "99"
            assert sc["need_upload"] is True
            assert sc["upload_url"] == "http://127.0.0.1:8090/api/songs/99/upload"
            assert txt["cache_song_id"] == "99"
            assert txt["upload_url"] == "http://127.0.0.1:8090/api/songs/99/upload"
            mock_ingest.assert_awaited_once()

    asyncio.run(_run())


def test_remote_switches_to_local_url_if_already_uploaded():
    remote_song = Song(
        source="netease",
        source_name="网易云音乐",
        song_id="186016",
        title="晴天",
        artist="周杰伦",
        album="叶惠美",
        duration=269,
    )

    async def _run():
        ingest_resp = {
            "song_id": "99",
            "need_upload": False,
            "upload_url": "",
            "play_url": "http://127.0.0.1:8090/audio/99.mp3",
        }
        with (
            patch.object(mcp_app.settings, "local_library_url", "http://127.0.0.1:8090"),
            patch.object(mcp_app.local_library, "search_songs", AsyncMock(return_value=[])),
            patch.object(mcp_app.local_library, "ingest_song", AsyncMock(return_value=ingest_resp)),
            patch.object(mcp_app, "_cached_search", AsyncMock(return_value=[remote_song])),
            patch.object(
                mcp_app,
                "_cached_resolve",
                AsyncMock(return_value=(PlayResult(url="https://example.com/186016.mp3", mime_type="audio/mpeg"), False)),
            ),
            patch.object(mcp_app, "_verify_url", AsyncMock(return_value=True)),
        ):
            res = await mcp_app._play_song({"query": "晴天", "artist": "周杰伦"})
            assert res["structuredContent"]["play_url"] == "http://127.0.0.1:8090/audio/99.mp3"
            assert res["structuredContent"]["need_upload"] is False

    asyncio.run(_run())


def test_delete_cached_song_tool():
    async def _run():
        with (
            patch.object(mcp_app.settings, "local_library_url", "http://127.0.0.1:8090"),
            patch.object(mcp_app.local_library, "delete_song", AsyncMock(return_value=True)) as mock_del,
        ):
            res = await mcp_app._delete_cached_song({"song_id": "42", "title": "晴天"})
            assert res["structuredContent"]["deleted"] is True
            mock_del.assert_awaited_once_with("42")

    asyncio.run(_run())


def test_ingest_skips_when_source_or_source_id_missing():
    client = LocalLibraryClient()
    bad_song = Song(source="netease", source_name="网易云音乐", song_id="", title="晴天", artist="周杰伦")
    async def _run():
        with patch.object(mcp_app.settings, "local_library_url", "http://127.0.0.1:8090"):
            res = await client.ingest_song(bad_song, "https://example.com/a.mp3")
            assert res is None
    asyncio.run(_run())


def test_verify_url_rejects_preview_clip_by_duration_and_format():
    # 4:53 (293s) MP3 只有 721,023 bytes (~19.7 kbps) -> 应判定为试听片段并跳过
    url_mp3 = "http://m802.music.126.net/test/clip.mp3"
    async def _run():
        with (
            patch.object(mcp_app.proxy, "verify_url", AsyncMock(return_value=True)),
            patch.object(mcp_app, "_fetch_total_bytes", return_value=721023),
        ):
            assert await mcp_app._verify_url(url_mp3, duration=293) is False
        with (
            patch.object(mcp_app.proxy, "verify_url", AsyncMock(return_value=True)),
            patch.object(mcp_app, "_fetch_total_bytes", return_value=4688000),
        ):
            assert await mcp_app._verify_url(url_mp3, duration=293) is True
        # m4a (AAC) 允许更低码率阈值 (32kbps)
        with (
            patch.object(mcp_app.proxy, "verify_url", AsyncMock(return_value=True)),
            patch.object(mcp_app, "_fetch_total_bytes", return_value=1400000),
        ):
            assert await mcp_app._verify_url("http://aqqmusic.tc.qq.com/C400abc.m4a?vkey=1", duration=240) is True
    asyncio.run(_run())


def test_local_library_disabled_returns_remote_url_even_when_url_configured():
    remote_song = Song(
        source="netease",
        source_name="网易云音乐",
        song_id="186016",
        title="晴天",
        artist="周杰伦",
        album="叶惠美",
        duration=269,
    )

    async def _run():
        with (
            patch.object(mcp_app.settings, "local_library_enabled", False),
            patch.object(mcp_app.settings, "local_library_url", "http://127.0.0.1:8090"),
            patch.object(mcp_app.local_library, "search_songs", AsyncMock()) as mock_local_search,
            patch.object(mcp_app.local_library, "ingest_song", AsyncMock()) as mock_ingest,
            patch.object(mcp_app, "_cached_search", AsyncMock(return_value=[remote_song])),
            patch.object(
                mcp_app,
                "_cached_resolve",
                AsyncMock(return_value=(PlayResult(url="https://example.com/186016.mp3", mime_type="audio/mpeg"), False)),
            ),
            patch.object(mcp_app, "_verify_url", AsyncMock(return_value=True)),
        ):
            res = await mcp_app._play_song({"query": "晴天", "artist": "周杰伦"})
            mock_local_search.assert_not_called()
            mock_ingest.assert_not_called()
            sc = res["structuredContent"]
            assert sc["play_url"] == "https://example.com/186016.mp3"
            assert "cache_song_id" not in sc
            assert "upload_url" not in sc

    asyncio.run(_run())
