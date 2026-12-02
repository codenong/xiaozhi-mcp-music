"""咪咕音乐音源（实验性）。

搜索走咪咕 App 公开接口（pd.musicapp.migu.cn）。
取链走 App 端老接口 listenSong.do：免费曲目会 302 重定向到真实音频地址（Location），
会员/受限曲目返回 200 + JSON 错误信息（如"暂不提供试听地址"），无法匿名取得，会被如实报错。
不实现登录、解密或绕过权益判定。
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Dict, List
from urllib.parse import urljoin, urlparse

import httpx

from music_mcp.config import settings
from music_mcp.models import PlayResult, Song
from music_mcp.utils import clean_text

from .base import MusicSource, SourceError

logger = logging.getLogger("music_mcp.sources.migu")


# 咪咕 tags 里只有这些是可靠的"版本标记"，映射为排序可识别的关键词。
# 注意不能把整串 tags 交给排序：原版常带 "KTV金曲""抖音""快手"等，会触发过滤规则误伤。
VERSION_TAG_MARKERS: Dict[str, str] = {
    "DJ版": "dj版",
    "Live版": "live版",
    "翻唱": "翻唱",
    "纯音乐": "纯音乐",
    "原声吉他": "吉他版",
    "伴奏": "伴奏",
    "AI生成歌曲": "ai生成",
    "AI二创歌曲": "ai生成",
}


_NOISY_MIGU_TAG_PREFIXES = ("每日播放", "每周新增", "累积", "竞品", "测试", "运营推荐")
_NOISY_MIGU_TAGS = {"抖音", "快手", "KTV金曲"}


def _version_tags(item: Dict[str, Any]) -> List[str]:
    tags = item.get("tags") or []
    if not isinstance(tags, list):
        return []
    found = {VERSION_TAG_MARKERS[t] for t in tags if isinstance(t, str) and t in VERSION_TAG_MARKERS}
    return sorted(found)


def _genre_tags(item: Dict[str, Any]) -> List[str]:
    tags = item.get("tags") or []
    if not isinstance(tags, list):
        return []
    out: List[str] = []
    for t in tags:
        if not isinstance(t, str):
            continue
        t = t.strip()
        if not t or t in VERSION_TAG_MARKERS or t in _NOISY_MIGU_TAGS:
            continue
        if any(t.startswith(p) for p in _NOISY_MIGU_TAG_PREFIXES):
            continue
        out.append(t)
    return out[:12]


class MiguSource(MusicSource):
    name = "migu"
    display_name = "咪咕音乐"

    SEARCH_URL = "https://pd.musicapp.migu.cn/MIGUM2.0/v1.0/content/search_all.do"
    LISTEN_SONG_URL = "https://app.pd.nf.migu.cn/MIGUM2.0/v1.0/content/sub/listenSong.do"
    # 音质档位：PQ=标准(128k) → HQ=高品；音箱/小设备优先标准音质，失败再升档
    TONE_ORDER = ("PQ", "HQ")
    # 已确认取不到免费地址的曲目，短期内不再重复请求
    UNAVAILABLE_TTL = 6 * 3600

    def __init__(self) -> None:
        self._unavailable: Dict[str, float] = {}
        self._client = httpx.AsyncClient(
            timeout=settings.source_timeout,
            follow_redirects=True,
            proxy=settings.http_proxy,
            headers={
                "User-Agent": settings.user_agent,
                "Referer": "https://app.migu.cn/",
                "channel": "1000007",
                "Accept": "application/json, text/plain, */*",
            },
        )

    async def search(self, query: str, limit: int = 10) -> List[Song]:
        params = {
            "ua": "Android_migu",
            "version": "5.1",
            "text": query,
            "pageNo": "1",
            "pageSize": str(limit),
            "searchSwitch": '{"song":1,"album":0,"singer":0,"tagSong":0,"mvSong":0,"songlist":0,"bestShow":1}',
        }
        try:
            resp = await self._client.get(self.SEARCH_URL, params=params)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            raise SourceError(f"咪咕搜索失败: {exc}") from exc

        items = (((data or {}).get("songResultData") or {}).get("result")) or []
        songs: List[Song] = []
        for item in items:
            cid = str(item.get("copyrightId", "") or "")
            content_id = clean_text(item.get("contentId", "") or "")
            title = str(item.get("name", "") or "").strip()
            title = clean_text(title)
            if not (content_id or cid) or not title:
                continue
            singer = item.get("singers") or []
            if isinstance(singer, list):
                singer = " / ".join(clean_text(s.get("name", "") or "") for s in singer if isinstance(s, dict))
            singer = str(singer or "未知歌手")
            imgs = item.get("imgItems") or []
            cover = ""
            if isinstance(imgs, list) and imgs and isinstance(imgs[0], dict):
                cover = clean_text(imgs[0].get("img", "") or "")
            album = item.get("albums") or []
            if isinstance(album, list) and album and isinstance(album[0], dict):
                album = clean_text(album[0].get("name", "") or "")
            else:
                album = ""
            songs.append(
                Song(
                    source=self.name,
                    source_name=self.display_name,
                    # listenSong.do 取链只需 contentId；缺失时退回 copyrightId
                    song_id=content_id or cid,
                    title=title,
                    artist=singer,
                    album=album,
                    cover_url=cover,
                    extra={"content_id": content_id, "copyright_id": cid, "version_tags": _version_tags(item), "genre_tags": _genre_tags(item)},
                )
            )
        return songs

    async def get_play_url(self, song: Song) -> PlayResult:
        content_id = str(song.extra.get("content_id", "") or song.song_id or "")
        copyright_id = str(song.extra.get("copyright_id", "") or "0")
        if not content_id:
            raise SourceError("咪咕缺少 contentId，无法取链")

        key = content_id
        expires = self._unavailable.get(key)
        if expires and expires > time.monotonic():
            raise SourceError("咪咕该歌曲暂无免费地址（会员/受限，已缓存判断）")

        last_info = ""
        for tone in self.TONE_ORDER:
            url, info = await self._listen_song(content_id, copyright_id, tone)
            if url:
                return PlayResult(url=url, mime_type="audio/mpeg", note=f"咪咕 listenSong {tone}")
            last_info = info or last_info

        self._unavailable[key] = time.monotonic() + self.UNAVAILABLE_TTL
        raise SourceError(f"咪咕该歌曲暂无免费地址（会员/受限）：{last_info or '无返回'}")

    async def _listen_song(self, content_id: str, copyright_id: str, tone: str):
        """请求 listenSong.do，返回 (音频地址, 失败说明)。免费曲目 302 的 Location 即真实地址。"""
        params = {
            "toneFlag": tone,
            "netType": "00",
            "userId": "15548614588710179085069",
            "ua": "Android_migu",
            "version": "5.1",
            "copyrightId": copyright_id,
            "contentId": content_id,
            "resourceType": "2",
            "channel": "0",
        }
        try:
            async with self._client.stream(
                "GET",
                self.LISTEN_SONG_URL,
                params=params,
                headers={"Referer": "http://music.migu.cn/"},
                follow_redirects=False,
            ) as resp:
                status = resp.status_code
                if status in (301, 302, 303, 307, 308):
                    location = resp.headers.get("location") or resp.headers.get("Location") or ""
                    if not location:
                        return "", f"{tone}: 重定向无 Location"
                    location = urljoin(self.LISTEN_SONG_URL, location)
                    # 不可用时可能重定向到错误页而不是音频
                    if urlparse(location).path.rstrip("/").endswith("/404"):
                        return "", f"{tone}: 重定向到 404"
                    return location, ""
                ctype = (resp.headers.get("content-type") or "").lower()
                if status == 200 and ctype.startswith("audio/"):
                    return str(resp.url), ""  # 直接返回音频流，用请求地址本身播放
                body = (await resp.aread())[:300].decode("utf-8", "ignore")
        except Exception as exc:
            raise SourceError(f"咪咕解析播放地址失败: {exc}") from exc

        info = body
        try:
            data = json.loads(body)
            info = str(data.get("info") or data.get("msg") or data.get("code") or body)
        except Exception:
            pass
        return "", f"{tone}: HTTP {status} {info}".strip()
