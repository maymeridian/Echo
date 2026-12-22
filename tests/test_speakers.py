'''
tests/test_speakers.py
Author: maymeridian
Description: Telling the people in a recording apart (diarize.py, speakers.py), and working out
             whose voice a recording is for (autopick.py).
             - With the real models, on CMU ARCTIC clips by a man (bdl) and a woman (slt).
             - With made-up chances and voices, for the rules that follow them.
'''

import json

import numpy as np
import pytest
from synth import SR, compilation, voice

from echo_voice import autopick, diarize, identity, sources, speakers
from echo_voice.scoring import CHECK_LINES
from echo_voice.store import Store

BDL, SLT = "bdl_arctic_a0001", "slt_arctic_a0001"


def chances(*people, seconds=10.0):
    """How likely each of eight people is to be speaking, for a session of this length:
    `people` are lists of the (start, end) seconds in which each is."""
    out = np.zeros((int(seconds * speakers.FRAMES), diarize.PEOPLE), dtype=np.float32)
    for number, spans in enumerate(people):
        for start, end in spans:
            out[int(start * speakers.FRAMES) : int(end * speakers.FRAMES), number] = 1.0
    return out


def speech(*people, seconds=10.0):
    """Who speaks when in a recording of one session, as `chances` takes them."""
    names = {number: number for number in range(len(people))}
    voices = np.eye(len(people), identity.SIZE)
    return speakers.Speech([(0, chances(*people, seconds=seconds))], [names], voices)


# --- WITH THE MODELS ---


@pytest.mark.parametrize("clips", [(SLT,) * 3 + (BDL,) * 4, (SLT, BDL) * 4], ids=["runs", "turns"])
@pytest.mark.parametrize("loud", [0.2, 1.0, 1.9])
def test_two_people_in_clean_lines_are_told_apart_however_loud(clips, loud):
    """Separate lines with silence between them, as in a game's voice lines. Loud ones once came
    out as one person's."""
    y = compilation(clips=clips) * np.float32(loud)
    told = speakers.tell_apart(y, diarize.activity(y))
    assert len(told.voices) == 2
    people, at = [], 0.0
    for name in clips:
        length = len(compilation(clips=(name,), gap=0.0)) / SR
        people.append(int(told.during(at, at + length).mean(axis=0).argmax()))
        at += length + 1.2
    first = people[0]
    assert people == [first if name == clips[0] else 1 - first for name in clips]


def test_people_keep_their_numbers_through_a_long_recording():
    """Over a minute and a half the model starts afresh, and both people are still two people."""
    y = compilation(clips=(BDL, SLT) * 14)
    sessions = diarize.activity(y)
    assert len(sessions) == 2 and sum(len(c) for _, c in sessions) == len(y) // 160
    assert len(speakers.tell_apart(y, sessions).voices) == 2


def test_a_recording_without_speech_has_nobody_in_it():
    """Silence, and a recording too short to hear, have no people and no lines."""
    for y in (np.zeros(3 * SR, dtype=np.float32), np.zeros(100, dtype=np.float32)):
        told = speakers.tell_apart(y, diarize.activity(y))
        assert told.voices.shape == (0, identity.SIZE)
    assert speakers.who_said([], told) == []


# --- WHO SAID WHAT ---


def test_words_go_to_whoever_speaks_during_them():
    """Each word is by the person speaking during it, and one no one speaks in is nobody's."""
    told = speech([(0.0, 2.0)], [(2.0, 4.0)])
    said = [
        {"text": text, "start": start, "end": start + 0.5}
        for text, start in (("Are", 0.5), ("you?", 1.2), ("Quite", 2.2), ("sure.", 3.0))
    ]
    assert speakers.who_said(said, told) == [0, 0, 1, 1]


def test_a_flicker_in_mid_sentence_does_not_change_the_person():
    """A tenth of a second of somebody else inside a sentence takes no word away from it."""
    told = speech([(0.0, 1.0), (1.1, 3.0)], [(1.0, 1.1)])
    said = [
        {"text": text, "start": start, "end": start + 0.3}
        for text, start in (("so", 0.5), ("we", 0.8), ("went", 1.1), ("home", 1.4))
    ]
    said[1]["end"], said[2]["start"] = 1.0, 1.0
    assert speakers.who_said(said, told) == [0, 0, 0, 0]


def test_a_line_says_how_much_anyone_else_is_heard_in_it():
    """How clearly a line's person is heard, and how much somebody else is at the same time. A
    person hardly heard in it isn't taken to say it."""
    told = speech([(0.0, 2.0)], [(1.0, 2.0)])
    line = [{"text": "Both.", "start": 0.0, "end": 2.0}]
    assert speakers.heard_in(line, 0, told) == {"speaker": 0, "heard": 1.0, "overlap": 0.5}
    late = [{"text": "Late.", "start": 1.9, "end": 2.9}]
    assert speakers.heard_in(late, 0, told)["speaker"] is None


# --- WHO IS WHO ---


def test_people_are_matched_across_sessions_by_voice(monkeypatch):
    """The same voice under other numbers in the next session is the same person; a person who
    hardly speaks joins the most similar one; two people of one session are never one."""
    # 1. Two sessions of 20 s. Each second of sound holds its speaker's number.
    first = chances([(0, 8)], [(9, 18)], seconds=20)
    second = chances([(0, 9)], [(10, 11)], [(12, 19)], seconds=20)
    y = np.zeros(40 * SR, dtype=np.float32)
    for start, end, who in ((0, 8, 1), (9, 18, 2), (20, 29, 2), (30, 31, 1), (32, 39, 3)):
        y[start * SR : end * SR] = who
    monkeypatch.setattr(identity, "embed", lambda clip: np.eye(identity.SIZE)[int(clip.max())])

    # 2. Voices 2 and 1 come back under other numbers, and voice 3 is new.
    told = speakers.tell_apart(y, [(0, first), (2000, second)])
    assert len(told.voices) == 3
    assert told.names[1][0] == told.names[0][1] and told.names[1][1] == told.names[0][0]
    assert told.names[1][2] not in told.names[0].values()


def test_a_number_that_two_voices_share_is_split(monkeypatch):
    """Turns under one number by two voices become two people, each heard only in their own
    turns; one brief odd turn does not make another person."""
    spans = [(0, 4), (5, 9), (10, 14), (15, 19)]
    y = np.zeros(20 * SR, dtype=np.float32)
    monkeypatch.setattr(identity, "embed", lambda clip: np.eye(identity.SIZE)[int(clip.max())])
    for (start, end), who in zip(spans, (1, 2, 1, 2)):
        y[start * SR : end * SR] = who
    told = speakers.tell_apart(y, [(0, chances(spans, seconds=20))])
    heard = [told.during(start + 1, end - 1).mean(axis=0).tolist() for start, end in spans]
    assert len(told.voices) == 2 and heard[0] == heard[2] and heard[1] == heard[3]
    assert sorted(heard[0]) == [0.0, 0.0, 1.0] and heard[0] != heard[1]

    y[5 * SR : 9 * SR], y[15 * SR : 19 * SR] = 1, 1
    y[int(6.5 * SR) : 9 * SR], y[17 * SR : 19 * SR] = 0, 0
    y[17 * SR : 19 * SR] = 2
    odd = [(0, 4), (5, 6.5), (10, 14), (17, 19)]
    assert len(speakers.tell_apart(y, [(0, chances(odd, seconds=20))]).voices) == 1


# --- WHOSE VOICE ---


def rows(*lines):
    """Lines as the job saves them: a count and a length in seconds for each person."""
    out, at = [], 0.0
    for person, (count, seconds) in enumerate(lines):
        for _ in range(count):
            text = f"A line that person {person} says here."
            line = {"text": text, "start": at, "end": at + seconds, "flags": [], "pitch": 200}
            line |= {"voiced": 0.6, "confidence": 0.9, "heard": 0.9, "overlap": 0.0}
            out.append(line | {"speaker": person})
            at += seconds + 1
    return out


@pytest.fixture
def recording(tmp_path):
    """A store, and a recording in it with a voice of its own."""
    store = Store(tmp_path)
    meta, _ = store.new_source("A video", status="ready")
    return store, store.update_source(meta["id"], voice_id=store.new_voice("Someone")["id"])


@pytest.mark.parametrize(
    "lines, answer",
    [
        ([], {"speaker": 0}),
        ([(6, 3)], {"speaker": 0}),  # one person
        ([(20, 3), (1, 3)], {"speaker": 0}),  # somebody else says a single line
        ([(6, 3), (2, 3)], {"choose": True}),  # a quarter of the talking
        ([(60, 3), (CHECK_LINES, 3)], {"choose": True}),  # little, but enough to practise
    ],
)
def test_the_page_asks_whose_voice_it_is_only_when_it_could_be_either(recording, lines, answer):
    """With one person in it, or others who hardly speak, a recording's voice is settled."""
    store, meta = recording
    voices = np.eye(len(lines), identity.SIZE)
    assert autopick.whose(store, meta, rows(*lines), voices) == answer


def test_a_voice_with_lines_finds_its_person_in_a_new_recording(recording, monkeypatch):
    """Somebody whose lines the voice has is recognised by their sound, however little they
    speak. If two people sound like them, or nobody does, the page asks."""
    store, meta = recording
    lines, voices = rows((6, 3), (2, 3)), np.eye(2, identity.SIZE)
    for sound, answer in (
        ([0.1, 0.9], {"speaker": 1, "matched": True}),
        ([0.65, 0.7], {"choose": True}),
        ([0.2, 0.1], {"choose": True}),
    ):
        known = np.zeros(identity.SIZE)
        known[:2] = sound
        monkeypatch.setattr(autopick, "_sound_of", lambda store, voice_id, known=known: known)
        assert autopick.whose(store, meta, lines, voices) == answer


def test_lines_picked_for_somebody_else_go_unless_practised(recording):
    """Once a voice is known to be another person's, the lines Echo picked for the first go;
    ones picked by hand, practised, or by the new person stay."""
    from echo_voice.analysis import analyze

    store, meta = recording
    lines = rows((4, 3), (1, 3))
    (store.source_dir(meta["id"]) / sources.LINES).write_text(json.dumps(lines), "utf-8")
    clip = analyze(voice())
    added = [
        store.add_target(
            line["text"],
            clip,
            ["ah"],
            clip.y,
            source=meta["id"],
            line_start=line["start"],
            voice_id=meta["voice_id"],
            auto=i != 1,  # the second was picked by hand
        )["id"]
        for i, line in enumerate(lines)
    ]
    drills = store.list_drills
    store.list_drills = lambda target: [{}] if target == added[2] else drills(target)
    autopick.drop_others(store, meta | {"speaker": 1}, lines)
    assert {t["id"] for t in store.list_targets()} == {added[1], added[2], added[4]}
