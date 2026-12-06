from music_mcp.models import Song
from music_mcp.ranking import filter_and_rank_songs, song_is_exact_artist


def _make_song(
    title: str,
    artist: str = "周杰伦",
    album: str = "叶惠美",
    duration: int = 269,
    source: str = "kuwo",
    song_id: str = "1",
) -> Song:
    return Song(
        source=source,
        source_name=source,
        song_id=song_id,
        title=title,
        artist=artist,
        album=album,
        duration=duration,
    )


def test_prefers_original_and_rejects_dj_or_instrumental():
    songs = [
        _make_song("晴天 (DJ加快版)", artist="DJ小鱼", album="", duration=210, song_id="dj"),
        _make_song("晴天 (伴奏)", artist="周杰伦", album="", duration=269, song_id="inst"),
        _make_song("晴天 (Live)", artist="周杰伦", album="演唱会", duration=280, song_id="live"),
        _make_song("晴天", artist="周杰伦", album="叶惠美", duration=269, song_id="orig"),
    ]
    ranked = filter_and_rank_songs(songs, "周杰伦 晴天")
    ids = [s.song_id for s in ranked]
    assert ids == ["orig"]


def test_respects_explicit_live_request():
    songs = [
        _make_song("晴天", artist="周杰伦", album="叶惠美", duration=269, song_id="orig"),
        _make_song("晴天 (Live)", artist="周杰伦", album="演唱会", duration=280, song_id="live"),
    ]
    ranked = filter_and_rank_songs(songs, "晴天 Live")
    assert [s.song_id for s in ranked] == ["live", "orig"]


def test_respects_explicit_instrumental_request():
    songs = [
        _make_song("晴天 (伴奏)", artist="周杰伦", album="", duration=269, song_id="inst"),
        _make_song("晴天", artist="周杰伦", album="叶惠美", duration=269, song_id="orig"),
    ]
    ranked = filter_and_rank_songs(songs, "晴天 伴奏")
    assert any(s.song_id == "inst" for s in ranked)


def test_falls_back_to_live_when_no_studio_version():
    songs = [
        _make_song("某老歌 (DJ版)", duration=200, song_id="dj"),
        _make_song("某老歌 (Live)", duration=240, song_id="live"),
    ]
    ranked = filter_and_rank_songs(songs, "某老歌")
    assert [s.song_id for s in ranked] == ["live"]


def test_instrument_in_query_prefers_instrument_version():
    songs = [
        _make_song("沧海一声笑", artist="许冠杰", album="沧海一声笑", duration=175, source="netease", song_id="orig"),
        _make_song("沧海一声笑（二胡超酷版）", artist="叶小丹", album="超好听的二胡版名曲", duration=245, source="kuwo", song_id="erhu"),
        _make_song("沧海一声笑 (古筝版)", artist="沐九儿", album="古筝曲", duration=321, source="kuwo", song_id="guzheng"),
    ]
    ranked = filter_and_rank_songs(songs, "沧海一声笑 二胡")
    ids = [s.song_id for s in ranked]
    assert ids[0] == "erhu"
    assert "guzheng" not in ids  # 用户要二胡，不应推荐古筝版


def test_instrument_version_not_preferred_without_request():
    songs = [
        _make_song("沧海一声笑（二胡超酷版）", artist="叶小丹", album="二胡名曲", duration=245, source="kuwo", song_id="erhu"),
        _make_song("沧海一声笑", artist="许冠杰", album="沧海一声笑", duration=175, source="netease", song_id="orig"),
    ]
    ranked = filter_and_rank_songs(songs, "沧海一声笑")
    assert ranked[0].song_id == "orig"


def test_instrument_request_tolerates_generic_album_tag():
    songs = [
        _make_song("沧海一声笑 (二胡)", artist="胡贰弦", album="二胡之魂|解压轻音乐", duration=257, source="netease", song_id="erhu2"),
        _make_song("沧海一声笑", artist="许冠杰", album="沧海一声笑", duration=175, source="netease", song_id="orig"),
    ]
    ranked = filter_and_rank_songs(songs, "沧海一声笑 二胡")
    assert [s.song_id for s in ranked][0] == "erhu2"


def test_version_bonus_requires_title_or_artist_keyword():
    # 标题/歌手都与查询无关，只是专辑名带"二胡"，不应拿到版本加分而压过相关歌曲
    songs = [
        _make_song("豫北叙事曲", artist="王国潼", album="二胡演奏家", duration=240, source="kuwo", song_id="irrelevant"),
        _make_song("沧海一声笑", artist="许冠杰", album="", duration=0, source="migu", song_id="relevant"),
    ]
    ranked = filter_and_rank_songs(songs, "沧海一声笑 二胡")
    assert [s.song_id for s in ranked][0] == "relevant"


def test_version_bonus_allows_artist_keyword():
    songs = [
        _make_song("夜曲 (钢琴版)", artist="周杰伦", album="", duration=0, source="migu", song_id="artist_hit"),
        _make_song("无关 (钢琴版)", artist="某某", album="", duration=0, source="migu", song_id="no_hit"),
    ]
    ranked = filter_and_rank_songs(songs, "周杰伦 钢琴")
    assert [s.song_id for s in ranked][0] == "artist_hit"


def test_artist_and_title_in_query_not_filtered_out():
    # 回归：查询里带歌手名/版本词时，相关性过滤不应把所有结果都删掉
    songs = [
        _make_song("晴天", artist="周杰伦", song_id="a"),
        _make_song("布拉格广场", artist="周杰伦", song_id="b"),
    ]
    for q in ("周杰伦 晴天", "周杰伦晴天", "晴天 周杰伦"):
        assert [s.song_id for s in filter_and_rank_songs(songs, q)][:1] == ["a"], q


def test_irrelevant_title_by_same_artist_still_filtered():
    songs = [
        _make_song("人间", artist="王菲", song_id="c"),
        _make_song("如愿", artist="王菲", song_id="d"),
    ]
    assert [s.song_id for s in filter_and_rank_songs(songs, "王菲 如愿")] == ["d"]


def test_very_short_clips_are_dropped():
    songs = [
        _make_song("青花瓷", artist="宋雅琳", duration=22, source="kugou", song_id="clip"),
        _make_song("青花瓷", artist="周杰伦", duration=239, source="kuwo", song_id="full"),
    ]
    assert [s.song_id for s in filter_and_rank_songs(songs, "青花瓷")] == ["full"]


def test_unknown_duration_is_not_treated_as_clip():
    songs = [_make_song("青花瓷", artist="周杰伦", duration=0, source="migu", song_id="migu")]
    assert [s.song_id for s in filter_and_rank_songs(songs, "青花瓷")] == ["migu"]


def test_rejects_slowed_reverb_and_8d_versions():
    songs = [
        _make_song("Lost Diamond (slowed + reverb)", artist="BNB", album="-", duration=212, song_id="slowed"),
        _make_song("Lost Diamond (Super Slowed + Reverb 8D)", artist="shubham", album="-", duration=158, song_id="8d"),
        _make_song("Lost Diamond", artist="BNB", album="Lost Diamond", duration=170, song_id="orig"),
    ]
    ranked = filter_and_rank_songs(songs, "Lost Diamond", target_artist="BNB")
    assert [s.song_id for s in ranked] == ["orig"]


def test_semicolon_multi_artist_not_treated_as_exact_artist():
    collab = _make_song("We Don't Talk Anymore", artist="Dreams;Selena Gomez;Charlie Puth", song_id="c")
    solo = _make_song("We Don't Talk Anymore", artist="Charlie Puth", song_id="s")
    assert song_is_exact_artist(collab, "Charlie Puth") is False
    assert song_is_exact_artist(solo, "Charlie Puth") is True


def test_authoritative_broadcaster_and_cctv_are_not_rejected_and_rank_high():
    songs = [
        _make_song("海阔天空", artist="艾玛电台主播", album="情感电台", duration=200, song_id="podcast"),
        _make_song("海阔天空", artist="路人甲", album="-", duration=260, song_id="amateur"),
        _make_song("海阔天空", artist="CCTV音乐频道", album="CCTV音乐频道", duration=320, song_id="cctv"),
        _make_song("采蘑菇的小姑娘", artist="中央人民广播电台少年广播合唱团", album="经典儿歌", duration=140, song_id="choir"),
    ]
    ranked = filter_and_rank_songs(songs, "海阔天空")
    ids = [s.song_id for s in ranked]
    assert "podcast" not in ids
    assert ids[0] == "cctv"

    ranked_kids = filter_and_rank_songs(songs, "采蘑菇的小姑娘")
    assert any(s.song_id == "choir" for s in ranked_kids)
