'''
tests/test_store.py
Author: maymeridian
Description: Tests for the data folder (store.py) when something goes wrong: a file emptied by a
             power cut, a voice merged into another, and a folder deleted while it is in use.
'''

import json

import numpy as np
import pytest
from fastapi.testclient import TestClient

from echo_voice import sources
from echo_voice import store as store_module
from echo_voice.scoring import SCORING
from echo_voice.server import create_app
from echo_voice.store import InUse, Store

EMPTIED = b"\0" * 200  # what a power cut can leave of a file that was being written


def saved_line(store: Store, voice_id: str, name: str = "A line.") -> dict:
    """A line of the voice, saved without analysing any audio."""
    clip = type("Clip", (), {})()
    clip.y = np.zeros(1600, dtype=np.float32)
    clip.duration, clip.median_f0, clip.formant_ceiling = 0.1, 120.0, 5000.0
    clip.median_formants = np.full(3, np.nan)
    return store.add_target(name, clip, ["A", "line."], word_times=[], voice_id=voice_id)


@pytest.fixture
def store(tmp_path, monkeypatch):
    """A store on a fresh folder, whose lines need no gender reading."""
    monkeypatch.setattr(store_module.gender, "score", lambda clip: None)
    return Store(tmp_path)


def test_files_emptied_by_a_power_cut_do_not_stop_echo_opening(store, tmp_path):
    """With a line's, a take's and a voice's file emptied, Echo still opens: the line is left
    out, the take before is the latest, and the voice keeps its other line under a new name."""
    # 1. A voice with two lines, and two takes on the first.
    voice_id = store.new_voice("Harbour Tales")["id"]
    good, bad = saved_line(store, voice_id), saved_line(store, voice_id)
    takes = tmp_path / "targets" / good["id"] / "takes"
    for take_id in ("20261201-100000-000000-aaaa", "20261201-100000-000001-bbbb"):
        take = {"id": take_id, "created": take_id, "overall": 50, "components": []}
        (takes / f"{take_id}.json").write_text(json.dumps(take | {"scoring": SCORING}), "utf-8")

    # 2. Empty a file of each kind.
    (takes / "20261201-100000-000001-bbbb.json").write_bytes(EMPTIED)
    (tmp_path / "targets" / bad["id"] / "meta.json").write_bytes(EMPTIED)
    (tmp_path / "voices" / voice_id / "meta.json").write_bytes(EMPTIED)

    # 3. The server starts, and its page of the voice still opens.
    client = TestClient(create_app(tmp_path))
    assert [(v["id"], v["name"]) for v in client.get("/api/voices").json()] == [
        (voice_id, "Recovered voice")
    ]
    lines = client.get(f"/api/voices/{voice_id}").json()["lines"]
    assert [line["id"] for line in lines] == [good["id"]]
    assert store.last_take(good["id"])["id"] == "20261201-100000-000000-aaaa"


def test_a_ready_recording_whose_lines_were_lost_is_processed_again(store, tmp_path, monkeypatch):
    """A ready recording whose lines.json was emptied is queued again at the next start; one
    with nothing left to find them in is not."""
    # 1. Two ready recordings with an emptied lines.json; only one still has its audio.
    lost, folder = store.new_source("Lost lines", status="ready")
    (folder / sources.LINES).write_bytes(EMPTIED)
    (folder / sources.AUDIO).write_bytes(b"audio")
    gone, folder = store.new_source("Lost altogether", status="ready")
    (folder / sources.LINES).write_bytes(EMPTIED)

    # 2. Start the server without starting any job.
    monkeypatch.setattr("echo_voice.server.MAX_JOBS", 0)
    create_app(tmp_path)
    after = {m["id"]: m["status"] for m in store.list_sources()}
    assert after == {lost["id"]: "queued", gone["id"]: "ready"}


def test_what_a_voice_had_when_it_was_merged_goes_along(store, tmp_path):
    """Lines, recordings and voice checks added to a link's voice before it joined its
    channel's voice are on that voice's page afterwards, also after two merges in a row."""
    # 1. A voice merged into a second, which is merged into a third.
    first, second, third = (store.new_voice(name)["id"] for name in ("New", "Newer", "Channel"))
    line = saved_line(store, first)
    recording, _ = store.new_source("Another video", status="failed")
    store.update_source(recording["id"], voice_id=second)
    check = store.add_check(first, {"average": 50, "low": 40, "high": 60})
    store.update_voice(first, merged_into=second)
    store.update_voice(second, merged_into=third)

    # 2. Everything is the third's now, asked for by either id.
    client = TestClient(create_app(tmp_path))
    for voice_id in (first, third):
        page = client.get(f"/api/voices/{voice_id}").json()
        assert page["id"] == third
        assert [entry["id"] for entry in page["lines"]] == [line["id"]]
        assert [entry["id"] for entry in page["recordings"]] == [recording["id"]]
    assert store.target_meta(line["id"])["voice_id"] == third
    assert store.source_meta(recording["id"])["voice_id"] == third
    assert [c["id"] for c in store.list_checks(third)] == [check["id"]]


def test_a_line_in_use_is_deleted_whole_or_not_at_all(store, tmp_path, monkeypatch):
    """Deleting a line while its clip is open is refused with nothing lost, and works once it
    is closed; what a stopped run was still deleting goes at the next start."""
    monkeypatch.setattr(store_module.time, "sleep", lambda seconds: None)
    line = saved_line(store, store.new_voice("V")["id"])
    folder = tmp_path / "targets" / line["id"]
    before = sorted(p.name for p in folder.rglob("*"))

    # 1. Open elsewhere: Windows refuses, and every file is still there.
    if store_module.sys.platform == "win32":
        client = TestClient(create_app(tmp_path))
        with open(folder / "target.wav", "rb"):
            with pytest.raises(InUse):
                store.delete_target(line["id"])
            answer = client.delete(f"/api/targets/{line['id']}")
            assert answer.status_code == 409 and "still in use" in answer.json()["detail"]
        assert sorted(p.name for p in folder.rglob("*")) == before

    # 2. Closed: it goes, and leaves nothing behind.
    store.delete_target(line["id"])
    assert not folder.exists() and not list((tmp_path / "trash").iterdir())

    # 3. Left over from a run that stopped part-way.
    (tmp_path / "trash" / "leftover").mkdir()
    create_app(tmp_path)
    assert not (tmp_path / "trash").exists()
