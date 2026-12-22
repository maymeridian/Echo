'''
src/echo_voice/diarize.py
Author: maymeridian
Description: Finds who speaks when in a recording (speaker diarisation).
             - Model: Nemotron-3-Diarization (NVIDIA, 100 million parameters) in ONNX form with
               8-bit weights, on the CPU, downloaded on first use and checked against a pinned
               hash. For every 10 ms it gives how likely each of up to eight people is to be
               speaking, so two people talking at once show as two.
             - A recording is heard in windows of 30.4 s that move on by 27.2 s. From one window
               to the next the model can carry a memory of about 2.6 s of each person, so that a
               person keeps the same number, 0 to 7.
             - The windows and the memory follow sherpa-onnx's implementation of the model
               (nemotron-diarization.cc), which follows NVIDIA's.
             - The memory is started afresh every two windows, so a recording comes back as
               sessions of 54.4 s, the last one up to twice as long. With one memory for a whole
               recording, a compilation with some 20 people in it had them share the eight
               numbers: 41 of 78 people had one mostly to themselves, against 76 with sessions.
               Which people of different sessions are the same is worked out from their voices
               (speakers.py).
             - A recording with next to no background, such as a game's voice lines, is turned
               down first: the model took two people in loud, clean ones for one more often.
'''

from __future__ import annotations

import threading
from pathlib import Path

import numpy as np

from .analysis import HOP
from .models import fetch_from_archive

# --- THE MODEL ---

# Nemotron-3-Diarization, exported and packed by the sherpa-onnx project: the folder it is kept
# in, the archive it is published in, the model's name inside it, and their SHA-256s.
MODEL_FOLDER = "nemotron-3-diarization"
MODEL_NAME = "nemotron-3-diarization.int8.onnx"
MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/"
    "sherpa-onnx-nemotron-3-diarization-int8-2026-12-21.tar.bz2"
)
ARCHIVE_SHA256S = ("cbc655c4bead88b20d4b229b84db6084631a1699170d3c8c5ea38bfa3e5ccf53",)
MODEL_SHA256S = {MODEL_NAME: "f8080df07a3d4f9410cca87d2af09f07d0d71eb293665a7913ae13a262af3040"}

# It hears 16 kHz audio in frames of 10 ms, as the rest of Echo does (SR and HOP).
PEOPLE = 8  # the most people it tells apart at once
FFT = 512  # samples each frame looks at
WINDOW = 400  # samples of those that are weighted in
PRE_EMPHASIS = np.float32(0.97)  # share of the previous sample taken off each sample

# The model works in steps of 80 ms, each eight frames. The lengths below are in steps, and are
# those of the profile it is most accurate with.
STEP = 8  # frames in a step
HIDDEN = 512  # numbers that describe a step
CHUNK = 340  # steps each window adds to the answer: 27.2 s
AHEAD = 40  # steps it looks past them: 3.2 s
MEMORY = 264  # steps of the past that are remembered, 33 for each person
RECENT = 40  # the latest steps, which follow those as they are
SESSION = 2  # windows heard before the memory is started afresh, if as many are left

# A recording is clean if its quietest tenth is this far below its speech, in dB. All 38 made
# of clean lines were over this, and all 110 videos and meetings under it.
CLEAN = 50.0
CLEAN_LEVEL = -32.0  # dBFS, the level the speech of such a recording is brought to
LEVEL_FRAME = 320  # samples whose level is measured at a time, 20 ms
SPEECH_RANGE = 20.0  # dB below its loud parts that speech goes down to

# Choosing what to remember.
SPEAKING = 0.5  # a person is speaking when that is at least this likely
SHARE = MEMORY // PEOPLE - 1  # steps kept for each person, beside one of silence
FLOOR = 0.25  # the least the chance that somebody is silent counts for
FRESH = 0.05  # added to a step's score for not having been in the memory yet

# The model, loaded on first use.
_lock = threading.Lock()
_session = None


def model_path() -> Path:
    """Path to the model, downloading it the first time."""
    folder = fetch_from_archive(
        MODEL_FOLDER,
        MODEL_URL,
        ARCHIVE_SHA256S,
        MODEL_SHA256S,
        "the model that tells people apart, 68 MB",
    )
    return folder / MODEL_NAME


def _get_session():
    """The model's ONNX session on the CPU (four threads), loaded once."""
    global _session
    with _lock:
        if _session is None:
            import onnxruntime

            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = 4
            options.inter_op_num_threads = 1
            _session = onnxruntime.InferenceSession(
                str(model_path()),
                options,
                providers=["CPUExecutionProvider"],
            )
        return _session


# --- HEARING A WINDOW ---


def _prepare(y: np.ndarray, at: int, available: int, frames: int) -> np.ndarray:
    """The samples the model needs for `frames` frames from sample `at`: half a frame earlier,
    pre-emphasised, and silent before the recording and after the `available` samples."""
    first = at - FFT // 2
    out = np.zeros((frames - 1) * HOP + FFT, dtype=np.float32)
    start, end = max(0, first), min(at + available, first + len(out))
    samples = y[start:end].astype(np.float32)
    before = y[start - 1 : end - 1] if start else np.concatenate([[0.0], y[: end - 1]])
    samples -= PRE_EMPHASIS * before.astype(np.float32)
    out[start - first : end - first] = samples
    return out


def _hear(y: np.ndarray, at: int, available: int, context: np.ndarray):
    """One window from sample `at`, after the steps in `context`. Returns how likely each
    person is to be speaking in each frame of both, the steps' descriptions, and the
    description of silence."""
    from scipy.special import expit

    valid = available // HOP
    frames = min((CHUNK + AHEAD) * STEP, valid + 1)
    logits, steps, silence = _get_session().run(
        None,
        {
            "frontend/preemphasized": _prepare(y, at, available, frames)[None],
            "chunk_mel_length": np.array(valid, dtype=np.int64),
            "context_embeds": context[None],
            "context_length": np.array(len(context), dtype=np.int64),
        },
    )
    return expit(logits[0]), steps[0], silence


# --- THE MEMORY ---


def _remember(
    chances: np.ndarray,
    heard: np.ndarray,
    steps: np.ndarray,
    silence: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """What the model is told of the past in the next window: the MEMORY steps that show each
    person best, then the RECENT latest. `chances`: who was speaking in the steps kept before
    (none at first); `heard`, `steps` and `silence`: the window just heard, as `_hear` returns
    it. Returns the same `chances` for the steps kept now, and the steps."""
    # 1. Who was speaking in each step that can be kept: all but the look-ahead and the latest.
    end = (len(chances) + RECENT if len(chances) else 0) + CHUNK
    weighed = end - RECENT
    new = heard[len(chances) * STEP : weighed * STEP].reshape(-1, STEP, PEOPLE).mean(axis=1)
    every = np.concatenate([chances, new])
    # 2. The best of them, with silence where there is nothing to keep.
    chosen = _choose(every)
    blank = (chosen == weighed)[:, None]
    inside = np.minimum(chosen, weighed - 1)
    kept = np.where(blank, silence[None], steps[inside])
    return (
        np.where(blank, 0, every[inside]).astype(np.float32),
        np.concatenate([kept, steps[weighed:end]]).astype(np.float32),
    )


def _choose(chances: np.ndarray) -> np.ndarray:
    """Which steps to remember, given how likely each person is to be speaking in each:
    MEMORY indices, person by person in the order heard. The index one past the last stands
    for silence: one between each person and the next, and wherever there is nothing to keep."""
    count = len(chances)
    # 1. A step is worth more for a person the likelier they, and they alone, are speaking in
    #    it; a step they aren't speaking in is worth nothing.
    others = np.log(np.maximum(FLOOR, 1 - chances))
    alone = np.log(np.maximum(chances, 1e-12)) - others + others.sum(axis=1, keepdims=True)
    worth = np.where(chances > SPEAKING, alone + np.log(2), -np.inf)
    scores = np.full((PEOPLE, count + 1), -np.inf)
    scores[:, :count] = worth.T
    for row in scores[:, :count]:
        # 2. With enough good steps for a person, the poor ones are dropped.
        poor = row <= 0
        if (~poor).sum() < SHARE // 2:
            poor[:] = False
        row[MEMORY:][~poor[MEMORY:]] += FRESH
        row[poor] = -np.inf
        # 3. Each person's best steps go ahead of everyone else's rest, so that somebody who
        #    talks a lot doesn't push the others out.
        best = np.lexsort((np.arange(count), -row))
        row[best[: SHARE * 3 // 4]] += 2 * np.log(2)
        row[best[: SHARE * 3 // 2]] += np.log(2)
    scores[:, count] = np.inf  # the silence after each person
    # 4. The best MEMORY of all, back in order.
    flat = scores.ravel()
    order = np.lexsort((np.arange(len(flat)), -flat))[:MEMORY]
    order = np.where(np.isneginf(flat[order]), len(flat), order)
    order = np.sort(np.concatenate([order, np.full(MEMORY - len(order), len(flat))]))
    return np.where(order == len(flat), count, order % (count + 1))


# --- A WHOLE RECORDING ---


def _settle(y: np.ndarray) -> np.ndarray:
    """The recording, turned down to CLEAN_LEVEL if it has next to no background. With 38
    recordings of clean lines by known people, that raised the lines given to the right person
    from 95.6% to 96.9%; on videos it made no clear difference, so they are left as they are."""
    if len(y) < LEVEL_FRAME:
        return y
    frames = y[: len(y) // LEVEL_FRAME * LEVEL_FRAME].reshape(-1, LEVEL_FRAME)
    power = np.square(frames).mean(axis=1) + 1e-12  # silence counts as -120 dB
    quiet, loud = np.percentile(power, [10, 95])
    speech = 10 * np.log10(power[power >= loud / 10 ** (SPEECH_RANGE / 10)].mean())
    if speech - 10 * np.log10(quiet) < CLEAN:
        return y
    return y * np.float32(10 ** ((CLEAN_LEVEL - speech) / 20))


def activity(y: np.ndarray, progress=lambda share: None) -> list[tuple[int, np.ndarray]]:
    """Who speaks when in a 16 kHz mono recording: its sessions, each its first frame and, for
    every frame of 10 ms from there, how likely each of eight people is to be speaking. Each
    session numbers its people by itself. `progress(share)` hears how far it has got."""
    reach = ((CHUNK + AHEAD) * STEP - 1) * HOP + WINDOW // 2  # samples a window looks at
    whole = SESSION * CHUNK * STEP * HOP  # samples in a session
    y = _settle(y)
    sessions, at = [], 0
    while len(y) - at >= HOP:
        first, answer = at // HOP, []
        # What the model remembers: who was speaking in the steps kept, and the steps.
        chances = np.zeros((0, PEOPLE), dtype=np.float32)
        context = np.zeros((0, HIDDEN), dtype=np.float32)
        while (available := min(len(y) - at, reach)) >= HOP:
            # 1. Hear the next window, and keep the part it adds to the answer.
            heard, steps, silence = _hear(y, at, available, context)
            old, new = len(context) * STEP, min(CHUNK * STEP, available // HOP)
            answer.append(heard[old : old + new].astype(np.float32))
            at += new * HOP
            progress(min(1.0, at / len(y)))
            # 2. End the session here if another is left, else remember this one for the next.
            if len(answer) >= SESSION and len(y) - at > whole:
                break
            if available // HOP > new:
                chances, context = _remember(chances, heard, steps, silence)
        sessions.append((first, np.concatenate(answer)))
    return sessions
