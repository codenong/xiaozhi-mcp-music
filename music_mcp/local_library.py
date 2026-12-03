"""高并发 Go 本地音乐库客户端：最高优先级搜歌、异步入库与纠错删歌。"""

from __future__ import annotations

import logging
from typing import Any, List, Optional

import httpx

from music_mcp.config import settings
from music_mcp.models import Song

logger = logging.getLogger("music_mcp.local_library")


def _parse_version_tags(raw: Any) -> List[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str):
        return [p.strip() for p in raw.replace(";", ",").split(",") if p.strip()]
    return []


class LocalLibraryClient:
    """对接 Go 本地音乐库 HTTP API（失败自动降级，不影响第三方音源）。"""

    @property
    def base_url(self) -> Optional[str]:
        return settings.local_library_url

    @property
    def enabled(self) -> bool:
        return bool(settings.local_library_enabled and self.base_url)

    async def search_songs(
        self,
        query: str,
        artist: str = "",
        version: str = "",
        limit: int = 10,
    ) -> List[Song]:
        if not self.enabled or not (query or artist):
            return []
        params = {
            "q": query,
            "artist": artist,
            "version": version,
            "limit": max(1, min(limit, 50)),
        }
        try:
            async with httpx.AsyncClient(timeout=settings.local_library_timeout) as client:
                resp = await client.get(f"{self.base_url}/api/songs", params=params)
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            logger.warning("[local_lib] 搜索失败（已降级第三方音源）: %s", exc)
            return []

        items = data if isinstance(data, list) else (data.get("songs") or data.get("data") or [])
        songs: List[Song] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            play_url = str(item.get("play_url") or "").strip()
            song_id = str(item.get("id") or "").strip()
            if not play_url or not song_id:
                continue
            duration_raw = item.get("duration")
            try:
                duration = int(duration_raw) if duration_raw is not None else None
            except (TypeError, ValueError):
                duration = None
            songs.append(
                Song(
                    source="local_lib",
                    source_name="本地曲库",
                    song_id=song_id,
                    title=str(item.get("title") or "").strip(),
                    artist=str(item.get("artist") or "").strip(),
                    album=str(item.get("album") or "").strip(),
                    duration=duration,
                    extra={
                        "play_url": play_url,
                        "version_tags": _parse_version_tags(item.get("version_tags")),
                        "origin_source": str(item.get("source") or ""),
                        "origin_source_id": str(item.get("source_id") or ""),
                    },
                )
            )
        logger.info("[local_lib] 搜索「%s」(artist=%s) 命中 %d 首", query, artist or "-", len(songs))
        return songs

    async def ingest_song(
        self,
        song: Song,
        play_url: str,
        version_tags: str = "original",
    ) -> Optional[dict]:
        """向 Go 本地曲库登记歌曲元信息，获取 song_id 与 upload_url 供客户端分布式下载后上传。"""
        source = (song.source or "").strip()
        source_id = (song.song_id or "").strip()
        if not self.enabled or source == "local_lib" or not play_url or not source or not source_id:
            return None
        payload = {
            "title": song.title,
            "artist": song.artist,
            "album": song.album,
            "duration": int(song.duration or 0),
            "version_tags": version_tags,
            "source": source,
            "source_id": source_id,
            "url": play_url,
        }
        try:
            timeout = min(float(settings.local_library_timeout), 2.0)
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(f"{self.base_url}/api/ingest", json=payload)
                resp.raise_for_status()
                if not resp.content:
                    return None
                data = resp.json()
        except Exception as exc:
            logger.debug("[local_lib] 登记入库失败（忽略，不影响播放）: %s", exc)
            return None

        if not isinstance(data, dict):
            return None
        song_id = str(data.get("song_id") or data.get("id") or "").strip()
        if not song_id:
            return None
        need_upload = bool(data.get("need_upload", True))
        upload_url = str(data.get("upload_url") or f"{self.base_url}/api/songs/{song_id}/upload").strip()
        cached_play_url = str(data.get("play_url") or "").strip()
        logger.debug(
            "[local_lib] 登记入库成功: %s - %s → song_id=%s need_upload=%s",
            song.title,
            song.artist,
            song_id,
            need_upload,
        )
        return {
            "song_id": song_id,
            "need_upload": need_upload,
            "upload_url": upload_url,
            "play_url": cached_play_url,
        }

    async def delete_song(self, song_id: str) -> bool:
        if not self.enabled or not song_id:
            return False
        try:
            async with httpx.AsyncClient(timeout=settings.local_library_timeout) as client:
                resp = await client.delete(f"{self.base_url}/api/songs/{song_id}")
                if resp.status_code == 404:
                    return False
                resp.raise_for_status()
            logger.info("[local_lib] 已删除本地缓存歌曲 id=%s", song_id)
            return True
        except Exception as exc:
            logger.warning("[local_lib] 删除歌曲 id=%s 失败: %s", song_id, exc)
            return False

    async def health(self) -> Optional[dict]:
        if not self.enabled:
            return None
        try:
            async with httpx.AsyncClient(timeout=settings.local_library_timeout) as client:
                resp = await client.get(f"{self.base_url}/health")
                resp.raise_for_status()
                data = resp.json()
            return {"ok": True, "name": "本地曲库", "detail": data}
        except Exception as exc:
            return {"ok": False, "name": "本地曲库", "error": str(exc)}


local_library = LocalLibraryClient()
