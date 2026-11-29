import asyncio

from music_mcp.sources.kugou import KugouSource


def _item(name, singer, privilege, fhash):
    return {"FileHash": fhash, "SongName": name, "SingerName": singer, "AlbumName": "",
            "Duration": 200, "ImgUrl": "", "Privilege": privilege}


# 取自真实探测结果：Privilege 与取链成功与否的对应关系
ITEMS = [
    _item("晴天", "周杰伦", 10, "h1"),
    _item("晴天", "蓝心羽", 0, "h2"),
    _item("晴天", "Jerry音乐站", 10, "h3"),
    _item("晴天 (温柔女声版)", "吉拉朵", 0, "h4"),
    _item("晴天 (女声独唱版)", "梅菜扣肉肉", 8, "h5"),
    _item("晴天 (DJ版)", "ProdbyMend", 8, "h6"),
    _item("晴天 (Live)", "周杰伦", 10, "h7"),
    _item("晴天", "欧阳耀莹", 10, "h8"),
    _item("晴天 (DJ降调0.9x版)", "Missy", 8, "h9"),
    _item("晴天", "吉拉朵", 0, "h10"),
]


class _Resp:
    def raise_for_status(self): ...
    def json(self):
        return {"data": {"lists": ITEMS}}


class _Client:
    async def get(self, *a, **k):
        return _Resp()


def _src():
    src = KugouSource()
    src._client = _Client()
    return src


def test_restricted_privilege_filtered_by_default():
    songs = asyncio.run(_src().search("晴天", limit=10))
    assert [s.song_id for s in songs] == ["h2", "h4", "h5", "h6", "h9", "h10"]
    assert all(s.extra["privilege"] in (0, 8) for s in songs)


def test_include_restricted_keeps_everything_for_probing():
    songs = asyncio.run(_src().search("晴天", limit=10, include_restricted=True))
    assert len(songs) == 10
