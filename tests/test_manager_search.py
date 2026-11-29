import asyncio

from music_mcp.models import Song
from music_mcp.sources import SourceManager


class _Fake:
    def __init__(self, name, n):
        self.name, self.n = name, n

    async def search(self, query, limit=10):
        # 模拟咪咕：不管请求多少条，固定返回 self.n 条
        return [Song(self.name, self.name, f"{self.name}{i}", f"t{i}", "a") for i in range(self.n)]


def _manager(**counts):
    m = SourceManager(enabled=["kuwo"])
    m.sources = {name: _Fake(name, n) for name, n in counts.items()}
    return m


def test_greedy_source_does_not_starve_later_sources():
    # 咪咕固定返回 20 条，排在酷狗前面；酷狗不应被挤掉
    m = _manager(kuwo=8, netease=8, migu=20, kugou=8)
    songs = asyncio.run(m.search("晴天", limit=32))
    by = {}
    for s in songs:
        by[s.source] = by.get(s.source, 0) + 1
    assert by.get("kugou") == 8
    assert by["migu"] == 8                      # 被截断到每源配额
    assert len(songs) == 32


def test_round_robin_gives_each_source_a_top_slot():
    m = _manager(kuwo=5, netease=5, migu=5, kugou=5)
    songs = asyncio.run(m.search("x", limit=4))
    assert sorted(s.source for s in songs) == ["kugou", "kuwo", "migu", "netease"]
