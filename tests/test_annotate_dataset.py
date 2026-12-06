import json
from pathlib import Path

from scripts import annotate_dataset as ann


def test_build_annotation_tasks_and_resume(tmp_path: Path):
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    rec_kids = {
        "category": "kids_cn",
        "query": "小星星",
        "key": "小星星",
        "candidates": [
            {"i": 0, "source": "kuwo", "song_id": "k1", "title": "小星星", "artist": "儿歌多多", "album": "经典儿歌", "duration": 120, "extra": {}, "key": "小星星", "markers": []},
            {"i": 1, "source": "netease", "song_id": "n1", "title": "小星星", "artist": "贝乐虎", "album": "儿歌", "duration": 130, "extra": {}, "key": "小星星", "markers": []},
        ],
    }
    (raw_dir / "kids_cn.jsonl").write_text(json.dumps(rec_kids, ensure_ascii=False) + "\n", encoding="utf-8")

    out_path = tmp_path / "gold" / "annotations.jsonl"
    tasks = ann.build_annotation_tasks(raw_dir, done=set(), target=10)
    assert len(tasks) == 1
    assert tasks[0]["bucket"] == "no_artist"
    assert tasks[0]["target_artist"] == ""

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"category": "kids_cn", "query": "小星星", "positives": [0]}, ensure_ascii=False) + "\n", encoding="utf-8")
    done = ann._load_done_keys(out_path)
    tasks2 = ann.build_annotation_tasks(raw_dir, done=done, target=10)
    assert tasks2 == []
