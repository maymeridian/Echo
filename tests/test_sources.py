'''
tests/test_sources.py
Author: maymeridian
Description: Tests for long recordings split into lines (sources.py), and the voices they make.
             - Splitting a transcript's words into lines, and padding each line's span.
             - The background job on real speech, who says each line, and the lines it suggests.
             - Naming a voice from a link, and cutting a line that starts mid-sentence.
'''

import json
import threading
import time
from itertools import groupby
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
from synth import ARCTIC, SR, TWO_PEOPLE, compilation

from echo_voice import diarize, identity, sources, speakers
from echo_voice.store import Store


def words(*spec):
    """(text, start, end) triples as a recogniser's words."""
    return [{"text": t, "start": a, "end": b, "p": 0.9} for t, a, b in spec]


def texts(lines):
    """Each line's words joined back into its text."""
    return [" ".join(w["text"] for w in line) for line in lines]


def by(people, said):
    """The words `said`, each with the person who says it."""
    return [w | {"who": person} for w, person in zip(said, people, strict=True)]


def one_person(seconds):
    """Who speaks when in a recording of this many seconds in which one person never stops."""
    chances = np.zeros((int(seconds * speakers.FRAMES), diarize.PEOPLE), dtype=np.float32)
    chances[:, 0] = 1.0
    return speakers.Speech([(0, chances)], [{0: 0}], np.eye(1, identity.SIZE))


# --- SPLITTING WORDS INTO LINES ---


def test_lines_end_at_sentences_and_pauses():
    """A line ends where a sentence does, or at a long pause within one."""
    lines = sources.split_lines(
        words(
            ("Can", 0.0, 0.2),
            ("you", 0.2, 0.4),
            ("hear", 0.4, 0.6),
            ("me?", 0.6, 0.9),
            ("Well,", 1.1, 1.4),
            ("you", 1.5, 1.6),
            ("see,", 1.6, 1.9),  # a pause ends a line mid-sentence
            ("it", 2.8, 2.9),
            ("was", 2.9, 3.1),
            ("late.", 3.1, 3.5),
        )
    )
    assert texts(lines) == ["Can you hear me?", "Well, you see,", "it was late."]


def test_a_one_word_sentence_runs_on_into_the_next():
    """A sentence of one word joins the one after it rather than standing alone."""
    lines = sources.split_lines(
        words(("Ready?", 0.0, 0.5), ("Here.", 0.6, 1.0), ("Now", 3.0, 3.3), ("go.", 3.3, 3.8))
    )
    assert texts(lines) == ["Ready? Here.", "Now go."]


def test_a_long_sentence_is_split_at_a_comma_near_the_middle():
    """A sentence too long for one line is split at a comma near its middle, not one far off."""
    spec = [(f"w{i}", 0.5 * i, 0.5 * i + 0.4) for i in range(28)]  # 14 s with no full stop
    spec[13] = ("comma,", 6.5, 6.9)
    spec[3] = ("early,", 1.5, 1.9)  # too far from the middle to be chosen
    lines = sources.split_lines(words(*spec))
    assert len(lines) == 2 and lines[0][-1]["text"] == "comma,"
    assert all(line[-1]["end"] - line[0]["start"] <= sources.MAX_LINE for line in lines)


def test_a_line_ends_where_another_person_starts():
    """One line never has words by two people in it, even with no pause or full stop between."""
    said = words(
        ("So", 0.0, 0.2),
        ("we", 0.2, 0.4),
        ("went", 0.4, 0.7),
        ("straight", 0.7, 1.1),
        ("home", 1.1, 1.4),
    )
    assert texts(sources.split_lines(by((0, 0, 0, 1, 1), said))) == ["So we went", "straight home"]
    assert texts(sources.split_lines(by((0,) * 5, said))) == ["So we went straight home"]


def test_mumbles_too_short_to_practise_are_left_out():
    """A line too short to practise, such as "Hm.", is left out, and the line after it still
    starts no earlier than halfway between the two."""
    said = words(("Hm.", 1.4, 1.7), ("I", 2.0, 2.2), ("see", 2.2, 2.5), ("now.", 2.5, 3.0))
    lines = sources.split_lines(by((0,) * 4, said))
    rows = sources.measure(np.zeros(4 * SR, dtype=np.float32), lines, one_person(4))
    assert [(r["text"], r["start"]) for r in rows] == [("I see now.", 1.85)]


def test_spans_pad_the_words_without_overlapping():
    """Each line's span is padded around its words; where pads would overlap, they meet halfway."""
    lines = sources.split_lines(
        words(("One", 0.1, 0.5), ("two.", 0.5, 1.0), ("Three", 1.3, 1.7), ("four.", 1.7, 2.2))
    )
    (a1, b1), (a2, b2) = sources.spans(lines, duration=2.3)
    # Halfway between 1.0 and 1.3 s, and no further out than the file's two ends.
    assert a1 == 0.0 and b1 == pytest.approx(1.15) and a2 == pytest.approx(1.15) and b2 == 2.3


def test_flags():
    """A line is flagged for whatever its measures say is wrong with it."""
    row = {"voiced": 0.5, "confidence": 0.9, "speaker": 0, "overlap": 0.0}
    assert sources.flags(row) == []
    assert sources.flags(row | {"voiced": 0.1}) == ["whispered"]
    assert sources.flags(row | {"overlap": 0.3, "confidence": 0.7}) == ["unclear", "talked over"]
    assert sources.flags(row | {"speaker": None}) == ["unsure who"]


# --- READING A FILE, AND THE JOB ---


def test_any_file_is_decoded_to_16k_mono(tmp_path):
    """Any file, here a 44.1 kHz stereo MP3, is decoded to 16 kHz mono."""
    t = np.arange(int(2.0 * 44100)) / 44100
    left, right = 0.5 * np.sin(2 * np.pi * 440 * t), np.zeros_like(t)
    path = tmp_path / "stereo.mp3"
    sf.write(path, np.stack([left, right], axis=1), 44100, format="MP3")
    seconds = sources.decode(path, tmp_path / "out.flac")
    y, sr = sf.read(tmp_path / "out.flac")
    assert sr == SR and y.ndim == 1 and seconds == pytest.approx(2.0, abs=0.1)
    # The two channels averaged: a tone peaking at 0.5 and silence give about 0.25.
    assert 0.2 < np.max(np.abs(y[SR // 2 : SR])) < 0.3


def test_unreadable_files_are_reported(tmp_path):
    """A file that isn't audio raises a SourceError saying it couldn't be read."""
    path = tmp_path / "notes.txt"
    path.write_text("not audio")
    with pytest.raises(sources.SourceError, match="Couldn't read"):
        sources.decode(path, tmp_path / "out.flac")


def test_the_job_finds_each_line_and_who_says_it(tmp_path):
    """The job splits a compilation into its lines, and says which are by bdl and which by slt.
    Either could be meant, so whose voice it is waits to be chosen, and no line is picked."""
    # 1. Run the job on four lines by bdl and one by slt.
    path = tmp_path / "lines.wav"
    sf.write(path, compilation(), SR, subtype="PCM_16")
    store = Store(tmp_path / "data")
    meta, folder = store.new_source("Compilation", file=str(path))
    assert sources.run(folder) == 0

    # 2. The lines it found: one for each clip.
    meta = store.source_meta(meta["id"])
    assert meta["status"] == "ready" and meta["count"] == 5
    rows = json.loads((folder / sources.LINES).read_text("utf-8"))
    # ARCTIC a0001 is "Author of the danger trail, Philip Steels, etc."
    assert rows[0]["text"].startswith("Author of the Danger Trail, Philip Steels")
    assert [r["speaker"] for r in rows] == [0] * 4 + [1]  # slt's line is the last
    assert all(r["voiced"] > 0.4 and not r["flags"] for r in rows)

    # 3. Whose voice it is.
    assert meta["choose"] and meta.get("speaker") is None and not store.list_targets()
    assert len(json.loads((folder / sources.PEOPLE).read_text("utf-8"))) == 2

    # 4. The file is left where it was, and the job is over.
    assert path.is_file()  # a file on this computer is read, not moved
    assert not sources.job_running(folder)


def test_a_failed_job_says_why(tmp_path):
    """A job on half a second of silence fails, and says the recording is under a second."""
    path = tmp_path / "empty.wav"
    sf.write(path, np.zeros(SR // 2, dtype=np.float32), SR)
    store = Store(tmp_path / "data")
    meta, folder = store.new_source("Too short", file=str(path))
    assert sources.run(folder) == 1
    meta = store.source_meta(meta["id"])
    assert meta["status"] == "failed" and "under a second" in meta["error"]


def test_an_upload_that_does_not_read_is_not_kept(tmp_path):
    """An uploaded file that isn't audio is deleted when its job fails, so it can't be tried
    again; a file on this computer is left alone."""
    store = Store(tmp_path / "data")
    meta, folder = store.new_source("Not audio")
    (folder / "upload.mp3").write_bytes(b"not audio" * 1000)
    assert sources.run(folder) == 1
    meta = store.source_meta(meta["id"])
    assert meta["status"] == "failed" and "Couldn't read that file" in meta["error"]
    assert not list(folder.glob("upload.*")) and not sources.can_retry(folder, meta)

    mine = tmp_path / "mine.mp3"
    mine.write_bytes(b"not audio" * 1000)
    _, folder = store.new_source("Mine", file=str(mine))
    assert sources.run(folder) == 1 and mine.is_file()


# --- SUGGESTIONS, THE VOICE AT A GLANCE, AND OLDER LINES ---


def row(text, start, end, voiced=0.5, confidence=0.9, flags=(), pitch=200, speaker=0, overlap=0.0):
    """A line as the job saves it: clear, voiced and by person 0 alone unless told otherwise."""
    return {
        "text": text,
        "start": start,
        "end": end,
        "voiced": voiced,
        "confidence": confidence,
        "flags": list(flags),
        "pitch": pitch,
        "speaker": speaker,
        "heard": 0.9,
        "overlap": overlap,
    }


def older(line):
    """The line as versions before 1.3 saved it: with how alike its voice is to most of the
    recording's, and not how clearly anybody is heard in it."""
    return {k: v for k, v in line.items() if k not in ("heard", "overlap")} | {"same_voice": 0.8}


def test_suggested_lines_are_clean_mid_length_and_clearly_voiced():
    """Suggestions are clean lines of a middling length, the more clearly voiced first."""
    rows = [
        row("Hm, yes.", 0, 1.2),  # too few words
        row("Can you hear me now, my dear?", 2, 5.5),  # ideal
        row("This one rambles on and on for a very long while indeed.", 6, 15),  # too long
        row("Whispered words are hard to score.", 16, 19, voiced=0.1, flags=["whispered"]),
        row("A breathier line of decent length.", 20, 23.5, voiced=0.3),
        row("Another clear line to start with.", 24, 27, voiced=0.55),
    ]
    picks = sources.suggest(rows)
    assert set(picks) == {1, 4, 5} and picks[-1] == 4  # the breathy one ranks last


def test_suggested_lines_are_the_persons_own_and_not_talked_over():
    """Suggestions are by the people asked for, and the more somebody else is heard in a line
    the lower it ranks. A line that may be anyone's is nobody's."""
    rows = [
        row("One of the lines by the first.", 0, 3.5, overlap=0.08),
        row("Another of the lines by the first.", 4, 7.5),
        row("This is a line by the second.", 8, 11.5, speaker=1),
        row("Nobody knows who says this line.", 12, 15.5, speaker=None, flags=["unsure who"]),
        row("The first and the second at once.", 16, 19.5, overlap=0.4, flags=["talked over"]),
    ]
    assert sources.suggest(rows) == [1, 0] and sources.suggest(rows, who={1}) == [2]
    assert set(sources.suggest(rows, who={0, 1})) == {0, 1, 2} and not sources.suggest(rows, who=())


def test_lines_split_by_an_earlier_version_still_count():
    """A line from before 1.3 that was too short to judge counts as the voice's, unless it was
    said to be another's; so does every line from before people were told apart at all."""
    rows = [older(row(f"This is line number {i}.", 4 * i, 4 * i + 3.5)) for i in range(4)]
    rows[1] |= {"speaker": None}
    rows[2] |= {"speaker": None, "flags": ["other voice"]}
    rows[3] |= {"speaker": 1, "flags": ["other voice"]}
    assert set(sources.suggest(rows)) == {0, 1} and set(sources.suggest(rows, who={1})) == {1, 3}
    for line in rows:
        del line["speaker"]
    assert set(sources.suggest(rows)) == {0, 1} and not sources.people(rows)


def test_the_voice_at_a_glance():
    """The summary gives the voice's pitch, range, speaking rate and voicing, from lines with
    nothing wrong with them."""
    rows = [row(f"line number {i} here", 4 * i, 4 * i + 3, pitch=180 + 5 * i) for i in range(10)]
    rows.append(row("two people at the same time", 50, 53, pitch=100, flags=["talked over"]))
    s = sources.summary(rows)
    assert s["pitch"] == 202 and s["low"] < s["pitch"] < s["high"]  # the last one doesn't count
    # Four words in each 3 s line, less the padding around its words.
    assert s["rate"] == pytest.approx(4 / (3 - sources.LEAD - sources.TAIL), abs=0.1)
    assert s["voiced"] == 0.5


def test_a_line_saved_before_lines_kept_their_recording_is_linked_to_it(tmp_path):
    """A line saved before lines kept their recording is linked to it by its name on migration."""
    store = Store(tmp_path / "data")
    meta, folder = store.new_source("Lighthouse", status="ready")
    rows = [
        row("Can you hear me?", 13.0, 14.8),
        row("the hills ran up clear above the vegetation, in spires of naked rock", 23.46, 32.0),
    ]
    (folder / sources.LINES).write_text(json.dumps(rows), "utf-8")
    line_dir = store.root / "abc123"
    line_dir.mkdir()
    # How the page named a line then: the recording, and the text cut at 50 characters.
    old = {
        "id": "abc123",
        "name": "Lighthouse: the hills ran up clear above the vegetation, in…",
        "created": "2026-11-15T21:42:17-05:00",
    }
    (line_dir / "meta.json").write_text(json.dumps(old), "utf-8")
    store.migrate()
    linked = store.target_meta("abc123")
    assert (linked["source"], linked["line_start"]) == (meta["id"], 23.46)
    assert linked["voice_id"] == store.source_meta(meta["id"])["voice_id"]


def test_suggestions_keep_to_the_voices_usual_pitch():
    """Suggestions leave out lines an octave below or above the voice's usual pitch."""
    rows = [row(f"a clear line number {i}", 4 * i, 4 * i + 3.5, pitch=190 + i) for i in range(8)]
    rows.append(row("the same words in creaky voice", 40, 43.5, pitch=98))  # an octave down
    rows.append(row("a squeal an octave up somewhere", 44, 47.5, pitch=400))
    picked = [rows[i]["text"] for _, i in sources.rank(rows)]
    assert len(picked) == 8 and not any("creaky" in t or "squeal" in t for t in picked)


# --- THE PEOPLE IN A RECORDING ---


def test_each_person_in_a_recording_is_found():
    """Two people in one recording are told apart and numbered by how much they say, and lines
    can be suggested for either."""
    rows, voices = sources.find_lines(compilation(clips=TWO_PEOPLE))
    bdl, slt = sources.people(rows)
    assert len(voices) == 2 and (bdl["speaker"], slt["speaker"]) == (0, 1)
    # bdl's a0002 can come out as two lines, one after the other.
    assert [k for k, _ in groupby(r["speaker"] for r in rows)] == [0, 1, 0, 1, 0, 1, 0]
    assert (bdl["lines"], slt["lines"]) == (len(rows) - 3, 3)
    assert bdl["share"] > 0.5 > slt["share"] and bdl["share"] + slt["share"] == pytest.approx(1)
    assert slt["pitch"] > bdl["pitch"] * 1.3  # a woman and a man
    # The lines to know each by, and the ones to practise, are their own.
    for person in (bdl, slt):
        own = {person["speaker"]}
        assert 1 <= len(person["samples"]) <= sources.SAMPLES
        assert {rows[i]["speaker"] for i in person["samples"]} == own
        assert {rows[i]["speaker"] for i in sources.suggest(rows, who=own)} == own


def test_people_in_an_older_recording_are_told_apart_without_moving_its_lines(tmp_path):
    """A recording split by an earlier version, which took slt for bdl, is told apart again on
    request: its lines keep their times and words, and none is transcribed again."""
    # 1. The recording as the earlier version left it.
    store = Store(tmp_path / "data")
    meta, folder = store.new_source("Old", file=str(tmp_path / "gone.wav"))
    store.update_source(meta["id"], again=True)
    sf.write(folder / sources.AUDIO, compilation(gap=1.0), SR)
    rows, start = [], 0.0
    for name in ("bdl_arctic_a0001", "bdl_arctic_a0002") * 2 + ("slt_arctic_a0001",):
        end = start + sf.info(ARCTIC / f"{name}.wav").duration
        rows.append(older(row(f"This is {name}.", round(start, 2), round(end, 2))))
        start = end + 1.0
    (folder / sources.LINES).write_text(json.dumps(rows), "utf-8")

    # 2. Told apart again.
    assert sources.run(folder) == 0
    again = json.loads((folder / sources.LINES).read_text("utf-8"))
    for key in ("start", "end", "text"):
        assert [r[key] for r in again] == [r[key] for r in rows]
    assert [r["speaker"] for r in again] == [0, 0, 0, 0, 1]
    assert all("overlap" in r for r in again)
    meta = store.source_meta(meta["id"])
    assert "again" not in meta and meta["choose"]


def test_an_upload_given_a_link_is_still_read_from_the_upload(tmp_path, monkeypatch):
    """A link added before the job has read the upload used to be downloaded in its place."""
    store = Store(tmp_path / "data")
    meta, folder = store.new_source("Mine", link="https://example.com/v")
    sf.write(folder / "upload.wav", np.zeros(2 * SR, dtype=np.float32), SR)
    monkeypatch.setattr(sources, "find_lines", lambda y, report: ([], np.zeros((0, identity.SIZE))))
    assert sources.run(folder) == 0
    assert store.source_meta(meta["id"])["duration"] == 2.0
    assert not list(folder.glob("upload.*"))


def test_a_change_the_server_makes_while_the_job_runs_is_kept(tmp_path, monkeypatch):
    """A link added while the job is still working survives the job's own writes to meta.json,
    which used to write its whole copy over it."""
    # 1. A recording whose audio and lines are found already, so the job only has to pick.
    store = Store(tmp_path / "data")
    meta, folder = store.new_source("Two voices", file=str(tmp_path / "gone.wav"))
    sf.write(folder / sources.AUDIO, np.zeros(2 * SR, dtype=np.float32), SR)
    rows = [row("One.", 0.0, 1.0), row("Two.", 1.0, 2.0, speaker=1)]
    (folder / sources.LINES).write_text(json.dumps(rows), "utf-8")

    # 2. The server adds a link part-way through the job.
    def server_adds_a_link(*args):
        """Stands in for the page adding a link while the job works out whose voice it is."""
        store.update_source(meta["id"], link="https://example.com/v")
        return {"choose": True}

    monkeypatch.setattr("echo_voice.autopick.whose", server_adds_a_link)

    # 3. The job finishes, and the link is still there.
    assert sources.run(folder) == 0
    after = store.source_meta(meta["id"])
    assert after["status"] == "ready" and after["choose"]
    assert after["link"] == "https://example.com/v"


def test_choosing_a_person_settles_the_voices_other_recordings(tmp_path, monkeypatch):
    """Recordings of one voice wait for a choice. Once it is made in one of them, whoever in
    another clearly sounds like the voice's lines is chosen there too. Where nobody does, the
    page still asks."""
    # 1. Three recordings of two people each. The voice's lines sound like the first person of
    #    the first and the second of the second; the third has two strangers.
    store = Store(tmp_path / "data")
    voice = store.new_voice("Brad")["id"]
    brad, sally, tom = np.eye(3, identity.SIZE)
    monkeypatch.setattr("echo_voice.autopick._sound_of", lambda store, voice_id: brad)
    folders = []
    for name, voices in (("A", (brad, sally)), ("B", (sally, brad)), ("C", (sally, tom))):
        meta, folder = store.new_source(name, status="ready")
        store.update_source(meta["id"], voice_id=voice, choose=True)
        sf.write(folder / sources.AUDIO, np.zeros(2 * SR, dtype=np.float32), SR)
        rows = [row("One.", 0.0, 1.0), row("Two.", 1.0, 2.0, speaker=1)]
        sources._keep(folder, rows, np.stack(voices))
        folders.append(folder)

    # 2. The person is chosen in the first, whose job then runs.
    store.update_source(folders[0].name, speaker=0, choose=False)
    assert sources.run(folders[0]) == 0
    first, second, third = (store.source_meta(folder.name) for folder in folders)
    assert first["speaker"] == 0 and not first["choose"]
    assert second["speaker"] == 1 and second["matched"] and not second["choose"]
    assert third["choose"] and third.get("speaker") is None


# --- NAMING A VOICE ---


def test_titles_become_voice_names():
    """A video's title is cut down to a voice's name: tags, brackets, emoji and the rest go."""
    long_title = "The lighthouse keeper's story (extended cut) [4K][HD][subtitles]"
    assert sources.clean_title(long_title) == "The lighthouse keeper's story"
    assert sources.clean_title("Ellie - All Voice Lines | The Last of Us Part II") == "Ellie"
    assert sources.clean_title("🔥 Voice lines #shorts") == "Voice lines"


def test_a_links_voice_is_named_after_its_channel_and_a_second_video_joins_it(tmp_path):
    """A link's voice takes its channel's name, and a later video from that channel joins it."""
    store = Store(tmp_path / "data")

    def pasted(channel, title):
        """Paste a link to a video: a voice waiting for a name, then named as the job names it."""
        voice = store.update_voice(store.new_voice("New voice")["id"], name_pending=True)
        meta, folder = store.new_source(
            sources.clean_title(title),
            link="https://example.com/v",
            status="downloading",
        )
        meta = store.update_source(meta["id"], voice_id=voice["id"], channel=channel, title=title)
        sources._name_voice(folder, meta)
        return voice, meta

    # 1. The first video from a channel names its voice after the channel.
    first, meta = pasted("Harbour Tales", "The lighthouse keeper's story (extended cut) [4K]")
    named = store.voice_meta(first["id"])
    assert named["name"] == "Harbour Tales" and named["named_from"] == "channel"
    assert meta["voice_id"] == first["id"]

    # 2. The next joins the channel's voice, rather than making a second "Harbour Tales".
    second, meta = pasted("Harbour Tales", "Another story [4K]")
    assert meta["voice_id"] == first["id"] and meta["joined"]
    assert store.voice_meta(second["id"])["merged_into"] == first["id"]
    assert [v["name"] for v in store.list_voices()] == ["Harbour Tales"]

    # 3. With no channel known, the voice is named from the title.
    third, meta = pasted(None, "Ellie - All Voice Lines | The Last of Us Part II")
    named = store.voice_meta(third["id"])
    assert named["name"] == "Ellie" and named["named_from"] == "title"


# --- CUTTING A LINE FROM A RECORDING ---


def test_a_line_that_starts_mid_sentence_is_widened_or_left_out(tmp_path, monkeypatch):
    """The recording's transcript can miss a sentence's first words. The cut, read by itself,
    shows it."""
    from synth import voice

    from echo_voice import autopick

    # 1. A recording of the synthetic voice, and three of its lines as the transcript has them.
    store = Store(tmp_path)
    owner = store.new_voice("Someone")
    meta, folder = store.new_source("a recording", status="ready")
    store.update_source(meta["id"], voice_id=owner["id"])
    sf.write(folder / sources.AUDIO, np.tile(voice(), 6), SR, format="FLAC")

    def recorded(text, start, end):
        """A line of the recording, clear and the voice's own."""
        return {
            "text": text,
            "start": start,
            "end": end,
            "flags": [],
            "pitch": 120,
            "voiced": 0.6,
            "confidence": 0.9,
            "speaker": 0,
            "heard": 0.9,
            "overlap": 0.0,
        }

    rows = [
        recorded("So there is that.", 0.2, 1.4),
        # "Most of the" was missed, 0.5 s before it.
        recorded("Boats came back before dark.", 3.0, 5.5),
        recorded("Than me, at least.", 5.5, 7.6),  # the same breath: no room to look back
    ]
    (folder / sources.LINES).write_text(json.dumps(rows), "utf-8")
    recording = store.source_meta(meta["id"])

    # 2. Stand-ins for cleaning, the recogniser, analysis and saving: a cut is heard by its
    # length, so only the cutting itself is tested.
    monkeypatch.setattr(autopick.clean, "vocals", lambda y: y)

    def heard(y):
        """The words a recogniser would hear in a cut of `y`, known by its length."""
        seconds = len(y) / SR
        said = {
            2.5: "the boats came back before dark.",  # the cut as the recording gave it
            3.3: "Most of the boats came back before dark.",  # looked 0.8 s further back
            1.2: "So there is that.",
        }.get(round(seconds, 1), "then me, at least.")
        return [
            {"text": w, "start": i * 0.2, "end": i * 0.2 + 0.2} for i, w in enumerate(said.split())
        ]

    def analyzed(y):
        """What adding a line reads from analyze(), without analysing anything."""
        fields = {"y": y, "duration": len(y) / SR, "median_f0": 120.0, "formant_ceiling": 5000.0}
        return type("V", (), fields)()

    def add_target(name, cleaned, words, original, **more):
        """The line Store.add_target would save, without saving it."""
        return {
            "id": f"line{len(words)}",
            "name": name,
            "words": words,
            "seconds": len(original) / SR,
            **more,
        }

    monkeypatch.setattr(autopick.line, "transcribe_timed", heard)
    monkeypatch.setattr(autopick, "analyze", analyzed)
    monkeypatch.setattr(store, "add_target", add_target)
    monkeypatch.setattr(store, "tick_line", lambda *a: None)

    # 3. A line that starts where its sentence does is cut as the recording says.
    whole = autopick.add_from_recording(store, recording, rows[0], want=5)
    assert whole["name"] == "So there is that." and whole["seconds"] == pytest.approx(1.2, abs=0.01)

    # 4. One that starts mid-sentence is widened back to the sentence's start, and named as it
    # is heard.
    widened = autopick.add_from_recording(store, recording, rows[1], want=5)
    assert widened["words"][:3] == ["Most", "of", "the"]
    assert widened["seconds"] == pytest.approx(3.3, abs=0.01)
    assert widened["name"].startswith("Most of the boats") and widened["line_start"] == 3.0

    # 5. With no room to look back, auto-pick leaves it out and remembers, so it isn't
    # suggested again.
    assert autopick.add_from_recording(store, recording, rows[2], want=5) is None
    assert store.source_meta(meta["id"])["skipped"] == [5.5]
    monkeypatch.setattr(autopick.sources, "rank", lambda rows, who: [(3.0, 2), (2.0, 0)])
    assert [s["text"] for s in autopick.suggestions(store, owner["id"])] == ["So there is that."]

    # 6. Picked by hand it is still added, as heard.
    by_hand = autopick.add_from_recording(store, recording, rows[2])
    assert by_hand["name"] == "then me, at least." and by_hand["auto"] is False


def test_two_jobs_picking_for_one_voice_add_each_line_once(tmp_path, monkeypatch):
    """Two recordings of one voice that finish together pick from both, and still give it five
    different lines; a line picked by hand that it already has isn't added again."""
    from echo_voice import autopick

    # 1. A voice with two ready recordings of six lines each.
    store = Store(tmp_path)
    owner = store.new_voice("Someone")["id"]
    for name in ("first", "second"):
        meta, folder = store.new_source(name, status="ready")
        store.update_source(meta["id"], voice_id=owner)
        rows = [row(f"This is line {i}.", 4.0 * i, 4.0 * i + 3) for i in range(6)]
        (folder / sources.LINES).write_text(json.dumps(rows), "utf-8")

    # 2. Stand-ins for cutting a line, which takes a moment, and for its gender reading.
    def cut(store, recording, line):
        """The line as heard, after a pause in which the other job cuts it too."""
        time.sleep(0.05)
        y = np.zeros(1600, dtype=np.float32)
        clip = SimpleNamespace(y=y, duration=0.1, median_f0=200.0, formant_ceiling=5000.0)
        said = [{"text": w, "start": 0.0, "end": 0.1} for w in line["text"].split()]
        return y, clip, said, True

    monkeypatch.setattr(autopick, "_cut", cut)
    monkeypatch.setattr("echo_voice.gender.score", lambda clip: None)

    # 3. Both jobs pick at once, each with a store of its own as a separate process has.
    jobs = [threading.Thread(target=autopick.pick, args=(Store(tmp_path), owner)) for _ in "ab"]
    for job in jobs:
        job.start()
    for job in jobs:
        job.join()
    lines = [(t["source"], t["line_start"]) for t in store.list_targets()]
    assert len(lines) == len(set(lines)) == autopick.CHECK_LINES

    # 4. One of them again, picked by hand.
    have = store.list_targets()[0]
    recording = store.source_meta(have["source"])
    line = next(r for r in rows if r["start"] == have["line_start"])
    assert autopick.add_from_recording(store, recording, line)["id"] == have["id"]
    assert len(store.list_targets()) == autopick.CHECK_LINES
