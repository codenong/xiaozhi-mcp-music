"""QQ 音乐音源。

搜索优先走 QQ 音乐桌面端统一网关 u.y.qq.com/cgi-bin/musicu.fcg（DoSearchForQQMusicDesktop），
若返回空则自动回退到 c.y.qq.com/soso/fcgi-bin/client_search_cp。
默认过滤 payplay=1 的 VIP 曲目（传入 include_restricted=True 可保留，供数据集采集与探测脚本使用）。
"""

from __future__ import annotations

import logging
import random
import time
from typing import Any, Dict, List

import httpx

from music_mcp.config import settings
from music_mcp.models import PlayResult, Song
from music_mcp.utils import clean_text

from .base import MusicSource, SourceError

logger = logging.getLogger("music_mcp.sources.qq")


def _gen_search_id() -> str:
    return str(random.randint(10**16, 9 * 10**16))


class QQSource(MusicSource):
    name = "qq"
    display_name = "QQ音乐"

    API_URL = "https://u.y.qq.com/cgi-bin/musicu.fcg"
    FALLBACK_SEARCH_URL = "https://c.y.qq.com/soso/fcgi-bin/client_search_cp"
    DEFAULT_SIP = "https://ws.stream.qqmusic.qq.com/"

    def __init__(self) -> None:
        self._client = httpx.AsyncClient(
            timeout=settings.source_timeout,
            follow_redirects=True,
            proxy=settings.http_proxy,
            headers={
                "User-Agent": settings.user_agent,
                "Referer": "https://y.qq.com/",
                "Origin": "https://y.qq.com",
                "Accept": "application/json, text/plain, */*",
            },
        )
        self.last_raw_response: Dict[str, Any] = {}

    async def raw_search(self, query: str, limit: int = 10) -> List[Dict[str, Any]]:
        n = max(1, min(limit, 50))
        payload = {
            "comm": {
                "ct": 24,
                "cv": 4747474,
                "format": "json",
                "inCharset": "utf-8",
                "outCharset": "utf-8",
                "platform": "yqq.json",
                "needNewCode": 1,
                "uin": 0,
            },
            "req_0": {
                "method": "DoSearchForQQMusicDesktop",
                "module": "music.search.SearchCgiService",
                "param": {
                    "remoteplace": "txt.mqq.all",
                    "searchid": _gen_search_id(),
                    "search_type": 0,
                    "query": query,
                    "page_num": 1,
                    "num_per_page": n,
                    "grp": 1,
                },
            },
        }
        ts = int(time.time() * 1000)
        try:
            resp = await self._client.post(
                f"{self.API_URL}?_webcgikey=DoSearchForQQMusicDesktop&_={ts}",
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
            self.last_raw_response = data if isinstance(data, dict) else {}
        except Exception as exc:
            raise SourceError(f"QQ音乐搜索失败: {exc}") from exc

        req0 = (data or {}).get("req_0") or {}
        if req0.get("code") not in (0, None):
            raise SourceError(f"QQ音乐搜索返回异常 code={req0.get('code')}")
        items = ((((req0.get("data") or {}).get("body") or {}).get("song") or {}).get("list")) or []
        if items:
            return items

        # 若 musicu.fcg 返回空列表，自动回退 client_search_cp
        try:
            fb = await self._client.get(
                self.FALLBACK_SEARCH_URL,
                params={
                    "w": query,
                    "p": "1",
                    "n": str(n),
                    "cr": "1",
                    "new_json": "1",
                    "format": "json",
                    "inCharset": "utf8",
                    "outCharset": "utf-8",
                },
            )
            fb.raise_for_status()
            fb_data = fb.json()
            if isinstance(fb_data, dict):
                self.last_raw_response = fb_data
            return (((fb_data or {}).get("data") or {}).get("song") or {}).get("list") or []
        except Exception:
            return items

    async def search(self, query: str, limit: int = 10, include_restricted: bool = False) -> List[Song]:
        items = await self.raw_search(query, limit=limit)
        songs: List[Song] = []
        restricted = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("mid", "") or item.get("songmid", "") or "").strip()
            raw_title = clean_text(str(item.get("title", "") or item.get("name", "") or item.get("songname", "") or "").strip())
            subtitle = clean_text(str(item.get("subtitle", "") or "").strip())
            if subtitle and subtitle.lower() not in raw_title.lower():
                title = f"{raw_title} ({subtitle})" if raw_title else ""
            else:
                title = raw_title
            if not mid or not title:
                continue

            pay = item.get("pay") if isinstance(item.get("pay"), dict) else {}
            try:
                payplay = int(pay.get("pay_play", pay.get("payplay", 0)) or 0)
            except (TypeError, ValueError):
                payplay = 0
            if payplay == 1 and not include_restricted:
                restricted += 1
                continue

            singers = item.get("singer") or []
            if isinstance(singers, list):
                artist = " / ".join(clean_text(s.get("name", "") or "") for s in singers if isinstance(s, dict) and s.get("name"))
            else:
                artist = ""
            artist = artist or "未知歌手"

            album_info = item.get("album") if isinstance(item.get("album"), dict) else {}
            album = clean_text(str(album_info.get("name", "") or item.get("albumname", "") or "").strip())
            album_mid = str(album_info.get("mid", "") or item.get("albummid", "") or "").strip()
            cover_url = f"https://y.gtimg.cn/music/photo_new/T002R300x300M000{album_mid}.jpg" if album_mid else ""

            try:
                duration = int(item.get("interval", 0) or 0)
            except (TypeError, ValueError):
                duration = 0

            extra: Dict[str, Any] = {"payplay": payplay}
            if item.get("language") is not None:
                extra["language"] = item.get("language")
            if item.get("genre") is not None:
                extra["genre"] = item.get("genre")

            songs.append(
                Song(
                    source=self.name,
                    source_name=self.display_name,
                    song_id=mid,
                    title=title,
                    artist=artist,
                    album=album,
                    duration=duration,
                    cover_url=cover_url,
                    extra=extra,
                )
            )
        if restricted:
            logger.info("[qq] 搜索「%s」过滤掉 %d 首付费/VIP歌曲（payplay=1）", query, restricted)
        return songs

    async def get_play_url(self, song: Song) -> PlayResult:
        payload = {
            "comm": {"uin": "0", "format": "json", "ct": 24, "cv": 4747474},
            "req_0": {
                "module": "vkey.GetVkeyServer",
                "method": "CgiGetVkey",
                "param": {
                    "guid": "1429839143",
                    "songmid": [song.song_id],
                    "songtype": [0],
                    "uin": "0",
                    "loginflag": 1,
                    "platform": "20",
                },
            },
        }
        try:
            resp = await self._client.post(self.API_URL, json=payload)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            raise SourceError(f"QQ音乐解析播放地址失败: {exc}") from exc

        vkey_data = ((data or {}).get("req_0") or {}).get("data") or {}
        midurlinfo = vkey_data.get("midurlinfo") or []
        purl = ""
        if isinstance(midurlinfo, list) and midurlinfo and isinstance(midurlinfo[0], dict):
            purl = str(midurlinfo[0].get("purl", "") or "").strip()
        if not purl:
            raise SourceError("QQ音乐该歌曲不可用（可能为 VIP/无版权歌曲）")

        sip_list = vkey_data.get("sip") or []
        sip = str(sip_list[0]).strip() if isinstance(sip_list, list) and sip_list else self.DEFAULT_SIP
        if not sip:
            sip = self.DEFAULT_SIP
        url = f"{sip}{purl}" if not purl.startswith("http") else purl
        mime_type = "audio/mp4" if ".m4a" in purl.lower() else "audio/mpeg"
        return PlayResult(url=url, mime_type=mime_type, note="QQ音乐")
