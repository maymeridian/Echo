'''
src/echo_voice/sounds.py
Author: maymeridian
Description: Describes the sounds of speech apart from the voice that makes them.
             - Whisper's encoder (base.en, through faster-whisper, on the CPU) is trained to
               turn any voice into the same words. Two people saying one line come out close in
               its frames, and one person saying two lines comes out far apart.
             - Recordings are lined up by these frames, and Articulation compares them.
             - Whisper's other half, which writes the words down, isn't used: recognise.py does
               that.
'''

from __future__ import annotations

import math
import threading

import numpy as np

from .models import ModelError, installed

MODEL = "base.en"  # Whisper's English base model
MODEL_FOLDER = "whisper-base.en"  # the folder it is in when it was installed with the app
STEP = 0.02  # s between the encoder's frames
# The model, loaded on first use. One call into it at a time.
_lock = threading.Lock()
_model = None


def load_model(threads: int):
    """The Whisper model on the CPU, in 8 bits, running on this many threads: from the
    folder installed with the app, else by its name, which faster-whisper downloads from
    Hugging Face the first time. ModelError if it can't."""
    from faster_whisper import WhisperModel

    folder = installed(MODEL_FOLDER)
    try:
        return WhisperModel(
            str(folder or MODEL),
            device="cpu",
            compute_type="int8",
            cpu_threads=threads,
        )
    except Exception as exc:  # the download raises a family of errors
        if folder:
            raise
        raise ModelError(
            "Couldn't download the model that compares sounds. "
            "Check the internet connection and try again."
        ) from exc


def _get_model():
    """The Whisper model with two threads, loaded the first time."""
    global _model
    with _lock:
        if _model is None:
            _model = load_model(threads=2)
        return _model


def frames(y: np.ndarray) -> np.ndarray:
    """The sounds in a 16 kHz mono clip: the encoder's frames, (frames, 512), one every 20 ms.

    MFCCs, the usual description of sound, carry the voice as much as the words: on RAVDESS a
    stranger saying the right line is as far as the right actor saying the other sentence
    (scoring.measure). Clips are scored up to 30 s, which is the encoder's window."""
    from faster_whisper.audio import pad_or_trim

    model = _get_model()
    with _lock:
        clip = np.ascontiguousarray(y, dtype=np.float32)
        features = pad_or_trim(model.feature_extractor(clip))
        out = np.asarray(model.encode(features))[0]
    # Only the frames the clip fills; the rest of the window is padding.
    filled = max(2, math.ceil(len(y) / 16000 / STEP))
    return out[:filled].astype(np.float32)
