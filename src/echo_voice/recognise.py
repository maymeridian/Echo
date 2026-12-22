'''
src/echo_voice/recognise.py
Author: maymeridian
Description: Turns speech into words: what is said, when, and how sure that is.
             - Model: Parakeet TDT-CTC 110M (NVIDIA, English, with punctuation and capitals) in
               ONNX form with 8-bit weights, on the CPU, downloaded on first use and checked
               against pinned hashes.
             - It is a transducer, made of three networks. The encoder describes each 80 ms of
               sound. The writer keeps track of what has been written so far. The joiner takes
               one of each and says which piece of a word comes next, if any, and how many
               steps to move on by. The likeliest piece is taken each time, so the same sound
               always gives the same words.
             - The model writes a piece a little after it is said, by about the same amount each
               time, which is taken off (LATE).
             - A recording is heard in pieces of up to half a minute, each cut where it is
               quietest, so it can be of any length.
'''

from __future__ import annotations

import threading
from functools import cache
from pathlib import Path

import numpy as np

from .analysis import HOP, SR
from .models import fetch_from_archive

# --- THE MODEL ---

# Parakeet TDT-CTC 110M, exported and packed by the sherpa-onnx project: the folder it is kept
# in, the archive it is published in, and the SHA-256s of that and of the files taken from it.
MODEL_FOLDER = "parakeet-tdt-ctc-110m"
MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-nemo-parakeet_tdt_transducer_110m-en-36000-int8.tar.bz2"
)
ARCHIVE_SHA256S = ("f628312e9fdf8686374cb01a69425c41732529d540860311f16f37cbc32cfe9b",)
MODEL_SHA256S = {
    "encoder.int8.onnx": "0f35509ddeb9b39002fb077d979a9fe74f06eb0bc4dd5c34f512f82e5111d657",
    "decoder.int8.onnx": "f7c331c5504c2e593c76ed22b728e3f554af6c4a383dde862e719ced08b1da19",
    "joiner.int8.onnx": "bf7dff69e9f2cdbe9943d70da358f38b361c115ba0105bae7e908e0d6ec782f6",
    "tokens.txt": "450e56bd2f036fe5b6aa821865838cc5aa9d8b0106134ce9a9ba0664abe6cd10",
}
THREADS = 4  # for the encoder, which does nearly all the work

# What it hears: 80 mel bands of 25 ms frames, one every 10 ms (HOP), as it was trained on.
FFT = 512  # samples each frame looks at
WINDOW = 400  # samples of those that are weighted in
BANDS = 80
PRE_EMPHASIS = np.float32(0.97)  # share of the previous sample taken off each sample
LEAST_POWER = 2.0**-24  # added to each band's power, so that silence has a logarithm

# What it writes.
STEP = 0.08  # s of sound in one of the encoder's steps
MEMORY = (1, 1, 640)  # the shape of each of the writer's two memories
WORD_START = "\u2581"  # begins a piece that begins a word
MOST_AT_ONCE = 10  # pieces written at one step before it has to move on

# When it is said. Against the word times of 16 meetings of the AMI corpus, two minutes of each,
# which its makers found by fitting the words written down by hand to the sound.
LATE = 0.1  # s after a piece is said that it is written
HOLD = 0.3  # s a word goes on after its last piece begins, unless the next word starts

PIECE = 30  # s; the longest piece of a recording heard at a time
CUT_SEARCH = 10  # s before a piece must end in which to look for a quiet place to cut
CUT_STEP = 0.1  # s of sound whose level is compared there

# The three networks and the pieces they write, loaded on first use.
_lock = threading.Lock()
_loaded = None


def model_folder() -> Path:
    """The folder with the model's files, downloading them the first time."""
    return fetch_from_archive(
        MODEL_FOLDER,
        MODEL_URL,
        ARCHIVE_SHA256S,
        MODEL_SHA256S,
        "the speech recogniser, 108 MB",
    )


def _load():
    """The encoder, writer and joiner as ONNX sessions on the CPU, and the pieces they write,
    of which the last stands for nothing. Loaded once."""
    global _loaded
    with _lock:
        if _loaded is None:
            import onnxruntime

            folder = model_folder()
            sessions = []
            for name, threads in (("encoder", THREADS), ("decoder", 1), ("joiner", 1)):
                options = onnxruntime.SessionOptions()
                options.intra_op_num_threads = threads
                options.inter_op_num_threads = 1
                path = str(folder / f"{name}.int8.onnx")
                sessions.append(
                    onnxruntime.InferenceSession(path, options, providers=["CPUExecutionProvider"])
                )
            # Each line is a piece and its number, which is its place.
            lines = (folder / "tokens.txt").read_text(encoding="utf-8").splitlines()
            _loaded = (*sessions, [line.rsplit(" ", 1)[0] for line in lines])
        return _loaded


# --- HEARING A PIECE OF SOUND ---


@cache
def _filters() -> tuple[np.ndarray, np.ndarray]:
    """The weights of a frame's samples, and those that gather its spectrum into bands."""
    import librosa

    window = np.pad(np.hanning(WINDOW), (FFT - WINDOW) // 2).astype(np.float32)
    return window, librosa.filters.mel(sr=SR, n_fft=FFT, n_mels=BANDS).T


def _features(y: np.ndarray) -> np.ndarray:
    """What the encoder is given: the logarithm of each band's power in each frame, (bands,
    frames), each band shifted and scaled to mean 0 and deviation 1 over the sound."""
    window, bands = _filters()
    y = y.astype(np.float32)
    y = np.concatenate([y[:1], y[1:] - PRE_EMPHASIS * y[:-1]])
    padded = np.pad(y, FFT // 2)
    frames = np.lib.stride_tricks.sliding_window_view(padded, FFT)[::HOP][: len(y) // HOP]
    power = np.abs(np.fft.rfft(frames * window, axis=1)) ** 2
    levels = np.log(power @ bands + LEAST_POWER)
    levels = (levels - levels.mean(axis=0)) / (levels.std(axis=0, ddof=1) + 1e-5)
    return levels.T.astype(np.float32)


def _write(y: np.ndarray) -> list[tuple[str, float, float]]:
    """The pieces of words in up to PIECE seconds of sound: each with the second it is written
    at and how likely it was."""
    encoder, writer, joiner, pieces = _load()
    if len(y) < FFT:
        return []
    # 1. What is heard in each step.
    features = _features(y)
    length = np.array([features.shape[1]], dtype=np.int64)
    heard, steps = encoder.run(None, {"audio_signal": features[None], "length": length})
    nothing = len(pieces) - 1

    def write(piece: int, memory: list[np.ndarray]) -> tuple[np.ndarray, list[np.ndarray]]:
        """What the writer makes of one more piece, and its memory after it."""
        state, _, *memory = writer.run(
            None,
            {
                "targets": np.array([[piece]], dtype=np.int32),
                "target_length": np.array([1], dtype=np.int32),
                "states.1": memory[0],
                "onnx::LSTM_3": memory[1],
            },
        )
        return state, memory

    # 2. Step by step, the likeliest piece and how far to move on.
    state, memory = write(nothing, [np.zeros(MEMORY, dtype=np.float32)] * 2)
    out, at, here = [], 0, 0
    while at < int(steps[0]):
        (scores,) = joiner.run(
            None,
            {"encoder_outputs": heard[:, :, at : at + 1], "decoder_outputs": state},
        )
        scores = scores.ravel()
        of_pieces, of_moves = scores[: len(pieces)], scores[len(pieces) :]
        piece, move = int(of_pieces.argmax()), int(of_moves.argmax())
        if piece == nothing:
            move = max(move, 1)
        else:
            likely = 1 / np.exp(of_pieces - of_pieces[piece]).sum()
            out.append((pieces[piece], at * STEP, float(likely)))
            state, memory = write(piece, memory)
            here += 1
            if here >= MOST_AT_ONCE:
                move = max(move, 1)
        if move:
            here = 0
        at += move
    return out


def _words(written: list[tuple[str, float, float]], duration: float) -> list[dict]:
    """The words the pieces make up, each with `text`, `start` and `end` in seconds, and `p`,
    how likely its pieces were on average. Marks and signs belong to the word before them."""
    words = []
    for piece, at, likely in written:
        at = max(0.0, at - LATE)
        spoken = any(c.isalnum() for c in piece)
        if piece.startswith(WORD_START) or not words:
            words.append({"text": "", "start": at, "last": at, "p": []})
        word = words[-1]
        word["text"] += piece.removeprefix(WORD_START)
        if spoken:
            word["last"] = at
            word["p"].append(likely)
    words = [w for w in words if w["p"]]
    ends = [w["start"] for w in words[1:]] + [duration]
    return [
        {
            "text": w["text"],
            "start": w["start"],
            "end": max(min(w["last"] + HOLD, end), w["start"] + STEP / 2),
            "p": float(np.mean(w["p"])),
        }
        for w, end in zip(words, ends)
    ]


# --- A WHOLE RECORDING ---


def _cuts(y: np.ndarray) -> list[tuple[int, int]]:
    """Where the recording's pieces start and end, in samples: none longer than PIECE, each cut
    in the middle of the quietest moment of the CUT_SEARCH seconds before that."""
    step, search = int(CUT_STEP * SR), CUT_SEARCH * SR
    cuts = [0]
    while len(y) - cuts[-1] > PIECE * SR:
        start = cuts[-1] + PIECE * SR - search
        levels = np.square(y[start : start + search]).reshape(-1, step).mean(axis=1)
        # The quietest stretch of three steps, so that a stop inside a word isn't taken.
        levels = np.convolve(levels, np.ones(3), mode="valid")
        cuts.append(start + (int(levels.argmin()) + 1) * step + step // 2)
    return list(zip(cuts, [*cuts[1:], len(y)]))


def words(y: np.ndarray, progress=lambda share: None) -> list[dict]:
    """Every word said in a 16 kHz mono recording, in order: `text` as written, with any
    punctuation after it, `start` and `end` in seconds, and `p`, how sure the recogniser is of
    it, 0 to 1. `progress(share)` hears how much of the recording is done."""
    out = []
    for first, last in _cuts(y):
        for word in _words(_write(y[first:last]), (last - first) / SR):
            out.append(
                word | {"start": first / SR + word["start"], "end": first / SR + word["end"]}
            )
        progress(last / max(len(y), 1))
    return out
