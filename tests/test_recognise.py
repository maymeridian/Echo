'''
tests/test_recognise.py
Author: maymeridian
Description: Tests for the speech recogniser (recognise.py): the words of real clips, when they
             are said, and long recordings heard a piece at a time.
'''

import numpy as np
import pytest
import soundfile as sf
from synth import ARCTIC, SR

from echo_voice import recognise


def test_the_words_of_a_clip_and_when_each_is_said():
    """A sentence comes back as written, its words one after another from where the sound
    starts to where it stops, however quiet or long the silence around it."""
    clip, _ = sf.read(ARCTIC / "bdl_arctic_a0002.wav", dtype="float32")
    y = np.concatenate([np.zeros(2 * SR, np.float32), 0.05 * clip, np.zeros(SR, np.float32)])
    heard = recognise.words(y)
    assert " ".join(w["text"] for w in heard).startswith("Not at this particular case, Tom,")
    assert heard[0]["start"] == pytest.approx(2.1, abs=0.2)
    assert heard[-1]["end"] == pytest.approx(2 + len(clip) / SR, abs=0.4)
    for word, after in zip(heard, heard[1:]):
        assert word["start"] < word["end"] <= after["start"]
    assert all(0.5 < w["p"] <= 1 for w in heard)


def test_nothing_is_heard_where_nothing_is_said():
    """Silence, noise and a recording with no sound in it have no words."""
    noise = np.random.default_rng(0).normal(0, 0.05, 5 * SR).astype(np.float32)
    assert recognise.words(np.zeros(5 * SR, np.float32)) == []
    assert recognise.words(noise) == []
    assert recognise.words(np.zeros(0, np.float32)) == []


def test_pieces_are_joined_into_words():
    """A piece belongs to the word before it unless it begins one. Marks don't make a word
    longer or less certain, and a word ends where the next starts, or a little after its last
    piece."""
    begins = recognise.WORD_START
    written = [
        (f"{begins}1", 1.1, 0.9),
        ("2", 1.18, 0.7),
        (",", 1.26, 0.1),
        ("000", 1.34, 0.8),
        (f"{begins}people", 1.5, 1.0),
        ("!", 2.5, 0.2),
        (f"{begins}-", 3.0, 0.9),  # no letter or digit: not a word
    ]
    words = recognise._words(written, 5.0)
    assert [w["text"] for w in words] == ["12,000", "people!"]
    assert [w["p"] for w in words] == pytest.approx([0.8, 1.0])
    late, hold = recognise.LATE, recognise.HOLD
    assert (words[0]["start"], words[0]["end"]) == pytest.approx((1.1 - late, 1.5 - late))
    assert (words[1]["start"], words[1]["end"]) == pytest.approx((1.5 - late, 1.5 - late + hold))


def test_a_long_recording_is_heard_in_pieces_cut_where_it_is_quiet(monkeypatch):
    """A recording over PIECE long is heard in pieces, each cut at the quietest moment of the
    time before its end, and its words are timed from the recording's start."""
    # 1. 25 s of noise with quiet from 8.0 to 9.0 s and from 16.5 to 17.5 s; pieces of 10 s.
    monkeypatch.setattr(recognise, "PIECE", 10)
    monkeypatch.setattr(recognise, "CUT_SEARCH", 4)
    y = np.random.default_rng(0).normal(0, 0.1, 25 * SR).astype(np.float32)
    for start in (8.0, 16.5):
        y[int(start * SR) : int((start + 1) * SR)] *= 0.01
    pieces = recognise._cuts(y)
    cuts = [round(first / SR, 2) for first, _ in pieces]
    assert cuts[0] == 0 and 8.0 < cuts[1] < 9.0 and 16.5 < cuts[2] < 17.5
    assert [last for _, last in pieces] == [*(first for first, _ in pieces[1:]), len(y)]
    assert recognise._cuts(y[: 10 * SR]) == [(0, 10 * SR)]

    # 2. With one word heard half a second into each piece.
    said = [(f"{recognise.WORD_START}ready", 0.5 + recognise.LATE, 0.9)]
    monkeypatch.setattr(recognise, "_write", lambda piece: said)
    shares = []
    heard = recognise.words(y, shares.append)
    assert [w["start"] for w in heard] == pytest.approx([c + 0.5 for c in cuts], abs=0.01)
    assert shares == sorted(shares) and shares[-1] == 1.0
