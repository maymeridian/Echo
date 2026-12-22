'''
src/echo_voice/sources.py
Author: maymeridian
Description: Splits a long recording into lines to pick from, transcribing it once.
             - Long recordings: a YouTube video, a podcast, a compilation of a game character's
               voice lines. Echo scores one line at a time, so a long recording is transcribed
               once and split into lines to pick from.
             - A background job (`python -m echo_voice.sources <folder>`, started by the app or
               by `echo-voice import`) does this:
               1. Downloads the audio of a link (YouTube and the other sites yt-dlp supports), or
                  takes the uploaded file.
               2. Decodes it to 16 kHz mono FLAC, the rate everything else works at.
               3. Works out what is said, word by word (`recognise.py`), and who speaks when
                  (`diarize.py`). The two run side by side.
               4. Works out who says each word (`speakers.py`), and splits the words into lines
                  where the person changes, at sentence ends and at pauses. Long sentences are
                  split at a comma or a pause near the middle.
               5. Measures each line: how much of it is voiced (a whisper has no pitch to
                  compare), how sure the recogniser was of the words, and whether somebody else
                  speaks at the same time.
               6. Settles whose voice it is: with several people in it that is for the page to
                  ask, unless the voice has lines already that say so. Then the voice gets its
                  best lines (`autopick.py`).
             - The voice is separated from music only for the line that gets picked
               (`clean.py`). On the CPU separation runs at about 1.8x real time, which is too
               slow for hours of audio, while the lines of 25 minutes are found in about a
               minute.
             - There is no background-noise flag. The level between words is a poor guide: it
               called two thirds of one long video noisy, for sound 8-12 dB under the voice, and
               the separation takes out even music as loud as the voice (clean.py).
'''

from __future__ import annotations

import importlib
import importlib.metadata
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Collection
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

import numpy as np
import soundfile as sf

from . import diarize, identity, recognise, speakers
from .analysis import HOP, PITCH_CEILING, PITCH_FLOOR, SR
from .line import CLAUSE_END, SENTENCE_END
from .models import ModelError
from .priority import lower_priority
from .store import META_LOCK, _load, _write, held, lock_file

MAX_HOURS = 4  # the longest recording taken
# The files in a recording's folder.
AUDIO = "audio.flac"  # the whole recording, 16 kHz mono
LINES = "lines.json"  # the lines found in it
PEOPLE = "people.json"  # the voice of each person in it (speakers.Speech.voices)
META = "meta.json"  # its name, link and the job's status
LOCK = "job.lock"  # held by the job working on it, for as long as it runs

# Line splitting.
PAUSE = 0.7  # s of silence that always ends a line
MAX_LINE = 10.0  # s; longer stretches are split near the middle
MIN_PIECE = 1.5  # s; neither half of a split may be shorter
MIN_LINE = 0.6  # s; shorter lines ("Hm.") are left out
LEAD, TAIL = 0.2, 0.35  # s added before the first word and after the last

# Flags. See `flags()` for what each means.
WHISPER_VOICED = 0.2  # share of the words' frames with a pitch
# How sure the recogniser has to be of a line's words, on average. In two and a half hours of
# podcasts, talks and monologues with known words, 1.3% of lines were under this, and 77% of
# those had a wrong word in them, against 37% of all lines.
UNCLEAR = 0.8
# How likely somebody else is to be speaking too, averaged over a line's words. Of six such
# readings this one best told lines with one voice in them from the rest, in meetings and
# videos with known speakers (area under the ROC curve 0.94). Over this are 88% of the lines
# that are a fifth or more not one person's alone, and 15% of the others.
TALKED_OVER = 0.1

# Suggestions.
TYPICAL_PITCH = 4.0  # semitones from the voice's median that a suggested line may sit
OVERLAP_COST = 10.0  # what being talked over takes off a line's fit, times how much it is
# What being sure of a line's words adds to its fit: nothing at UNCLEAR, up to this at 1. In
# podcasts and talks with known words, 80% of the first ten lines by `rank` then had every word
# right, against 69% with the average itself added.
SURE_WORTH = 2.0
MAIN = frozenset({0})  # the person whose lines are the longest in all
SAMPLES = 3  # lines to know each person by


class SourceError(RuntimeError):
    """The recording can't be used; the message is safe to show the user."""


class DownloadFailed(SourceError):
    """The video downloader couldn't get a link, which an outdated yt-dlp also causes."""


# --- GETTING THE AUDIO ---


MAX_DOWNLOAD_BYTES = 2 * 1024**3  # a long video's audio is a few hundred MB
# YouTube needs a JavaScript runtime to unlock its formats; yt-dlp is told to use any of
# these that's installed (its default is Deno only).
JS_RUNTIMES = ("deno", "node", "bun", "quickjs")
DOWNLOADER = "yt-dlp[default]"  # as pyproject.toml asks for it
PIP_OPTIONS = ("--disable-pip-version-check", "--no-input", "--no-warn-script-location")
UPDATE_SECONDS = 300  # longest an update of the downloader may take; it is about 5 MB


def _yt_dlp():
    """The yt_dlp module; a SourceError saying how to install it if it's missing."""
    try:
        import yt_dlp
    except ImportError as exc:
        raise DownloadFailed("The video downloader (yt-dlp) isn't installed.") from exc
    return yt_dlp


def is_link(text: str) -> bool:
    """Is this a web address (http or https, no spaces)?"""
    return bool(re.match(r"^https?://\S+$", text.strip()))


def download(url: str, folder: Path, progress=lambda share: None) -> tuple[Path, str, str | None]:
    """The audio of a video page, as the site serves it (no re-encoding, so no
    ffmpeg needed). Returns the file, the video's title and its channel.

    YouTube changes often and old yt-dlp versions stop working; when links
    start failing, the page offers to update it (update_downloader).
    """
    yt_dlp = _yt_dlp()

    def hook(d):
        """Pass yt-dlp's progress on as a share of the file downloaded."""
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if d.get("status") == "downloading" and total:
            progress(min(1.0, d.get("downloaded_bytes", 0) / total))

    options = {
        "format": "bestaudio/best",
        "outtmpl": str(folder / "download.%(ext)s"),
        "noplaylist": True,
        # A channel's page or a playlist is refused below: don't look up its videos first.
        "extract_flat": "in_playlist",
        "playlist_items": "1",
        "js_runtimes": {name: {} for name in JS_RUNTIMES},
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "progress_hooks": [hook],
        "max_filesize": MAX_DOWNLOAD_BYTES,
    }
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            # 1. Look at the page first: one video, not live, not too long.
            info = ydl.extract_info(url, download=False)
            if info.get("_type") == "playlist":
                raise SourceError("That's a playlist or a channel; paste the link of one video.")
            live = info.get("live_status") in ("is_live", "is_upcoming", "post_live")
            if info.get("is_live") or live:
                # A stream has no end to wait for, and its length isn't known.
                raise SourceError(
                    "That's a live stream; paste a link to a video once it's been published."
                )
            if (info.get("duration") or 0) > MAX_HOURS * 3600:
                raise SourceError(f"That video is over {MAX_HOURS} hours long.")
            # 2. Download it.
            info = ydl.process_ie_result(info, download=True)
    except yt_dlp.utils.DownloadError as exc:
        message = re.sub(r"^ERROR:\s*", "", str(exc)).strip()
        raise DownloadFailed(f"Couldn't download that: {message}") from exc
    files = [Path(d["filepath"]) for d in info.get("requested_downloads", []) if d.get("filepath")]
    if not files or not files[0].is_file():
        raise DownloadFailed("The download finished but no audio file appeared.")
    channel = info.get("channel") or info.get("uploader")
    return files[0], (info.get("title") or url).strip(), channel.strip() if channel else None


def video_info(url: str) -> tuple[str, str | None]:
    """A video page's title and channel, without downloading it."""
    yt_dlp = _yt_dlp()
    options = {
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "js_runtimes": {name: {} for name in JS_RUNTIMES},
    }
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False, process=False)
    except yt_dlp.utils.DownloadError as exc:
        message = re.sub(r"^ERROR:\s*", "", str(exc)).strip()
        raise SourceError(f"Couldn't read that link: {message}") from exc
    channel = info.get("channel") or info.get("uploader")
    return (info.get("title") or url).strip(), channel.strip() if channel else None


def update_downloader() -> str:
    """Install the latest yt-dlp into the Python this runs in; returns its version, or
    raises a SourceError if that didn't work. Links use it from the next one on."""
    # 1. Install it with pip, in a process of its own without a window.
    command = [sys.executable, "-m", "pip", "install", "--upgrade", *PIP_OPTIONS, DOWNLOADER]
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        done = subprocess.run(
            command,
            capture_output=True,
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=UPDATE_SECONDS,
            creationflags=flags,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise SourceError("The update took too long. Check the connection and try again.") from exc
    if done.returncode:
        print(done.stdout, done.stderr, sep="\n", file=sys.stderr, flush=True)
        lines = [line for line in done.stderr.splitlines() if line.startswith("ERROR:")]
        reason = lines[-1].removeprefix("ERROR:").strip() if lines else "pip failed"
        raise SourceError(f"Couldn't update the downloader: {reason}")
    # 2. Forget the old one, if this process has loaded it.
    for name in [n for n in sys.modules if n.split(".")[0] in ("yt_dlp", "yt_dlp_ejs")]:
        del sys.modules[name]
    importlib.invalidate_caches()
    return importlib.metadata.version("yt-dlp")


def clean_title(title: str) -> str:
    """A video title made into a voice's name: without [tags], (asides),
    #hashtags, emoji, or anything after a " | " or " - "; at most 60
    characters. "The lighthouse keeper's story (extended cut) [4K][HD]"
    becomes "The lighthouse keeper's story"."""
    text = re.sub(r"[\[(\{][^\])}]*[\])}]", " ", title)
    text = re.split(r"\s[|•·–—-]\s|\s#", text)[0]
    text = re.sub(r"[^\w\s'’&!?.,:]", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" -,:")
    if len(text) > 60:
        text = text[:60].rsplit(" ", 1)[0]
    return text or title[:60].strip()


def decode(path: Path, out: Path, progress=lambda share: None) -> float:
    """Any audio or video file to 16 kHz mono FLAC, a block at a time so hours
    of audio never sit in memory twice. Returns the length in seconds."""
    import av

    # 1. Open the file, and check that it has sound and is not too long.
    try:
        container = av.open(str(path))
    except Exception as exc:  # PyAV raises a family of FFmpeg errors
        raise SourceError("Couldn't read that file as audio or video.") from exc
    with container:
        if not container.streams.audio:
            raise SourceError("That file has no sound.")
        stream = container.streams.audio[0]
        total = container.duration / 1e6 if container.duration else None
        if total and total > MAX_HOURS * 3600:
            raise SourceError(f"That recording is over {MAX_HOURS} hours long.")
        # 2. Decode it a block at a time into 16 kHz mono FLAC. Keep the channels and
        # average them here: FFmpeg's stereo-to-mono
        # matrix adds the channels at 0.71 each, which can clip.
        resampler = av.AudioResampler(format="fltp", rate=SR)
        written = 0
        with sf.SoundFile(out, "w", SR, 1, subtype="PCM_16", format="FLAC") as f:

            def write(frames):
                """Average the frames' channels and append them to the FLAC file."""
                nonlocal written
                for frame in frames:
                    block = frame.to_ndarray().reshape(frame.layout.nb_channels, -1).mean(axis=0)
                    f.write(np.clip(block, -1, 1))
                    written += block.size

            try:
                for frame in container.decode(stream):
                    write(resampler.resample(frame))
                    if total and frame.time is not None:
                        progress(min(1.0, frame.time / total))
            except av.error.FFmpegError as exc:
                if written < SR:  # a damaged tail is fine; a file that won't start isn't
                    raise SourceError("Couldn't read that file as audio or video.") from exc
            write(resampler.resample(None))
    # 3. Check the length of what was read.
    if written < SR:
        raise SourceError("That recording is under a second long.")
    if written > MAX_HOURS * 3600 * SR:
        raise SourceError(f"That recording is over {MAX_HOURS} hours long.")
    return written / SR


def read_audio(folder: Path, start: float = 0.0, end: float | None = None) -> np.ndarray:
    """The recording's samples from `start` to `end` in seconds (to its end if None)."""
    with sf.SoundFile(folder / AUDIO) as f:
        a = max(0, int(start * SR))
        f.seek(min(a, f.frames))
        count = -1 if end is None else max(0, int(end * SR) - a)
        return f.read(count, dtype="float32")


# --- WORDS AND LINES ---


def split_lines(words: list[dict]) -> list[list[dict]]:
    """Group words into lines that one person could say in one go. A word's `who` says whose
    it is, once that is known."""
    lines, current = [], []
    for w in words:
        if current:
            gap = w["start"] - current[-1]["end"]
            ended = SENTENCE_END.search(current[-1]["text"])
            changed = w.get("who") != current[-1].get("who")
            # A sentence of one or two words ("Ready?") runs on into the next
            # one when there's barely a breath (under 0.25 s) between them.
            if changed or gap >= PAUSE or (ended and (len(current) >= 3 or gap >= 0.25)):
                lines.append(current)
                current = []
        current.append(w)
    if current:
        lines.append(current)
    return [piece for line in lines for piece in _shorten(line)]


def _shorten(line: list[dict]) -> list[list[dict]]:
    """Split a long stretch where a speaker would breathe: at a comma or a
    pause, as near the middle as possible."""
    duration = line[-1]["end"] - line[0]["start"]
    if duration <= MAX_LINE:
        return [line]
    middle = (line[0]["start"] + line[-1]["end"]) / 2
    best, best_cost = None, np.inf
    for i in range(1, len(line)):
        left = line[i - 1]["end"] - line[0]["start"]
        right = line[-1]["end"] - line[i]["start"]
        if min(left, right) < MIN_PIECE:
            continue
        # The cost of splitting before word i: how far from the middle, as a share of the
        # line, less 0.4 after a sentence end or 0.3 after a clause end, and less half the
        # pause (counted up to 0.6 s).
        gap = line[i]["start"] - line[i - 1]["end"]
        prev = line[i - 1]["text"]
        mark = 0.4 if SENTENCE_END.search(prev) else 0.3 if CLAUSE_END.search(prev) else 0.0
        cost = abs(line[i]["start"] - middle) / duration - mark - 0.5 * min(gap, 0.6)
        if cost < best_cost:
            best, best_cost = i, cost
    if best is None:
        return [line]
    return _shorten(line[:best]) + _shorten(line[best:])


def spans(lines: list[list[dict]], duration: float) -> list[tuple[float, float]]:
    """Where each line's audio starts and ends: a little before the first word
    and after the last, without running into the neighbouring lines."""
    out = []
    for i, line in enumerate(lines):
        start = line[0]["start"] - LEAD
        end = line[-1]["end"] + TAIL
        if i > 0:
            start = max(start, (lines[i - 1][-1]["end"] + line[0]["start"]) / 2)
        if i + 1 < len(lines):
            end = min(end, (line[-1]["end"] + lines[i + 1][0]["start"]) / 2)
        out.append((max(0.0, start), min(duration, end)))
    return out


# --- MEASURING LINES ---


def measure(y: np.ndarray, lines: list[list[dict]], speech: speakers.Speech) -> list[dict]:
    """Each line's text, span, person and the numbers behind its flags. Lines under MIN_LINE
    are left out, though the lines beside them still keep clear of them."""
    import parselmouth

    rows = []
    for line, (start, end) in zip(lines, spans(lines, len(y) / SR)):
        if line[-1]["end"] - line[0]["start"] < MIN_LINE:
            continue
        # 1. Its pitch.
        clip = y[int(start * SR) : int(end * SR)]
        snd = parselmouth.Sound(clip.astype(np.float64), sampling_frequency=SR)
        pitch = snd.to_pitch_ac(
            time_step=HOP / SR,
            pitch_floor=PITCH_FLOOR,
            pitch_ceiling=PITCH_CEILING,
        )
        f0 = pitch.selected_array["frequency"]
        t = start + pitch.xs()
        # Voicing is counted only inside words, so pauses don't make a line
        # look whispered.
        spoken = np.zeros(len(t), dtype=bool)
        for w in line:
            spoken |= (t >= w["start"]) & (t < w["end"])
        voiced = (f0 > 0) & spoken
        # 2. What it says, how, and who is heard in it.
        row = {
            "start": round(start, 2),
            "end": round(end, 2),
            "text": " ".join(w["text"] for w in line),
            "confidence": round(float(np.mean([w["p"] for w in line])), 2),
            "voiced": round(float(voiced.sum() / spoken.sum()), 2) if spoken.any() else 0.0,
            # A pitch needs at least 20 voiced frames (0.2 s).
            "pitch": round(float(np.median(f0[voiced]))) if voiced.sum() >= 20 else None,
            **speakers.heard_in(line, line[0]["who"], speech),
        }
        rows.append(row | {"flags": flags(row)})
    return rows


def flags(row: dict) -> list[str]:
    """Why a line may be a poor one to practise on."""
    out = []
    if row["voiced"] < WHISPER_VOICED:
        out.append("whispered")  # no pitch: Pitch, Melody and Resonance can't be compared
    if row["confidence"] < UNCLEAR:
        out.append("unclear")  # the recogniser wasn't sure of the words
    return out + _whose_flags(row)


def _whose_flags(row: dict) -> list[str]:
    """The part of a line's `flags` that is about who says it."""
    out = []
    if row["overlap"] > TALKED_OVER:
        out.append("talked over")  # somebody else speaks at the same time
    if row["speaker"] is None:
        out.append("unsure who")  # it may be anyone's, or a sound that isn't speech
    return out


# --- A WHOLE RECORDING ---


def find_lines(y: np.ndarray, report=lambda step, share: None) -> tuple[list[dict], np.ndarray]:
    """A whole recording's lines, measured and flagged, and the voices of its people, who are
    numbered as the lines' `speaker` is. `report(step, share)` hears how far it has got."""
    # 1. What is said, and who speaks when. Neither uses more than four threads, so they run
    #    side by side. The slower one says how far along this is.
    shares = {"words": 0.0, "people": 0.0}

    def heard(share: float) -> None:
        """Note how far the people have got. It is called from another thread, and `report`
        writes files, so that is left to this one."""
        shares["people"] = share

    def transcribed(share: float) -> None:
        """Report how far the words have got."""
        shares["words"] = share
        report("transcribing", min(shares.values()))

    transcribed(0.0)
    with ThreadPoolExecutor(1) as pool:
        activity = pool.submit(diarize.activity, y, heard)
        words = recognise.words(y, transcribed)
        while wait([activity], timeout=1).not_done:
            transcribed(1.0)
    # 2. Who the people are, and who says each word.
    report("speakers", 0.0)
    speech = speakers.tell_apart(y, activity.result(), lambda share: report("speakers", share))
    for word, person in zip(words, speakers.who_said(words, speech)):
        word["who"] = person
    # 3. The lines.
    rows = measure(y, split_lines(words), speech)
    return rows, _number(rows, speech.voices)


def find_people(y: np.ndarray, rows: list[dict], report=lambda step, share: None) -> np.ndarray:
    """Work out who says each line of a recording that was split by an earlier version of Echo,
    which told people apart less well. The lines stay as they are. Returns the voices of its
    people. `report(step, share)` hears how far it has got."""
    # 1. Who speaks when, which takes most of the time.
    activity = diarize.activity(y, lambda share: report("speakers", 0.9 * share))
    speech = speakers.tell_apart(y, activity, lambda share: report("speakers", 0.9 + 0.1 * share))
    # 2. Each line without the time added around its words, as if it were one word.
    lines = []
    for row in rows:
        start, end = row["start"] + LEAD, row["end"] - TAIL
        if end - start < MIN_LINE / 2:  # little or nothing was added around it
            start, end = row["start"], row["end"]
        lines.append({"start": start, "end": end, "text": row["text"]})
    # 3. Whose each one is. What was found about its words and its sound still holds.
    for row, line, person in zip(rows, lines, speakers.who_said(lines, speech)):
        row |= speakers.heard_in([line], person, speech)
        kept = [flag for flag in row["flags"] if flag in ("whispered", "unclear")]
        row["flags"] = kept + _whose_flags(row)
    return _number(rows, speech.voices)


def _number(rows: list[dict], voices: np.ndarray) -> np.ndarray:
    """Number the people in the lines by how long their lines are together, the longest first.
    Returns their voices in that order."""
    seconds = np.zeros(len(voices))
    for row in rows:
        if row["speaker"] is not None:
            seconds[row["speaker"]] += row["end"] - row["start"]
    order = np.argsort(-seconds, kind="stable")
    place = {int(person): i for i, person in enumerate(order)}
    for row in rows:
        row["speaker"] = place.get(row["speaker"])
    return voices[order]


# --- WHOSE LINES ---


def chosen(meta: dict) -> set[int]:
    """The people of a recording whose lines are its voice's: nobody's while that is still to
    be chosen, else the main person's unless another was."""
    if meta.get("choose"):
        return set()
    return {meta.get("speaker") or 0, *(meta.get("also") or [])}


def is_theirs(row: dict, who: Collection[int] = MAIN) -> bool:
    """Is this line by one of these people?"""
    if row.get("speaker") is not None:
        return row["speaker"] in who
    # Recordings split before Echo 1.3 have no `overlap`. A line of one that was too short to
    # judge counts as anybody's, unless it sounded unlike most of the recording.
    return bool(who) and "overlap" not in row and "other voice" not in row["flags"]


def is_clear(row: dict) -> bool:
    """Is nothing wrong with this line, whoever says it?"""
    return not set(row["flags"]) - {"other voice"}


def people(rows: list[dict]) -> list[dict]:
    """Everyone who says a line of the recording, by number, which puts the one who says most
    first: how many lines they say (`lines`), how many of those are good to practise (`good`),
    for how long (`seconds`), what share of everyone's lines that is, their typical pitch, and
    up to SAMPLES lines to know them by, as indices: their best, else their clearest."""

    def clarity(i: int) -> float:
        """How good line i is to play as a sample: voiced, clear, and near 3.5 s long."""
        seconds = rows[i]["end"] - rows[i]["start"]
        return rows[i]["voiced"] + rows[i]["confidence"] - 0.2 * abs(seconds - 3.5)

    out = []
    for k in sorted({r["speaker"] for r in rows if r.get("speaker") is not None}):
        mine = [i for i, r in enumerate(rows) if r.get("speaker") == k]
        good = [i for _, i in rank(rows, {k}) if rows[i].get("speaker") == k]
        pitches = [rows[i]["pitch"] for i in mine if rows[i]["pitch"]]
        out.append(
            {
                "speaker": k,
                "lines": len(mine),
                "good": len(good),
                "seconds": round(sum(rows[i]["end"] - rows[i]["start"] for i in mine), 1),
                "pitch": round(float(np.median(pitches))) if pitches else None,
                "samples": (good or sorted(mine, key=clarity, reverse=True))[:SAMPLES],
            }
        )
    total = sum(p["seconds"] for p in out)
    return [p | {"share": round(p["seconds"] / total, 3)} for p in out]


# --- SUGGESTING LINES ---


def rank(rows: list[dict], who: Collection[int] = MAIN) -> list[tuple[float, int]]:
    """(fit, index) for every line by these people that is worth suggesting, best first.

    A good line to practise is untagged, has at least three words, is near
    3.5 s long (long enough to have a tune, short enough to hold in your
    head), clearly voiced, sure of the words, clearly this person's and not
    talked over, a whole sentence rather than a piece of one (its own start
    and ending make its tune), and in the voice's usual range: within 4
    semitones of its median pitch. A line far outside it is usually creaky
    voice or a pitch tracker off by an octave, and makes a poor target either
    way."""
    mine = [i for i, r in enumerate(rows) if is_clear(r) and is_theirs(r, who)]
    pitches = [rows[i]["pitch"] for i in mine if rows[i]["pitch"]]
    typical = float(np.median(pitches)) if len(pitches) >= 5 else None
    ranked = []
    for i in mine:
        r = rows[i]
        # 1. Leave out lines under three words or outside 1.5 to 8 s, and ones outside the
        #    voice's usual range.
        seconds = r["end"] - r["start"]
        if len(r["text"].split()) < 3 or not 1.5 <= seconds <= 8:
            continue
        if typical and (not r["pitch"] or abs(12 * np.log2(r["pitch"] / typical)) > TYPICAL_PITCH):
            continue
        # 2. Fit: length, voicing and how clearly the person is heard, each up to 1, and how sure
        #    the words are, up to SURE_WORTH, less what being talked over costs, then 0.3 for
        #    ending a sentence and 0.1 for starting with a capital.
        length = 1 - min(abs(seconds - 3.5) / 3.5, 1)
        sure = max(0.0, (r["confidence"] - UNCLEAR) / (1 - UNCLEAR))
        fit = length + r["voiced"] + r.get("heard", 0.5) + SURE_WORTH * sure
        fit -= OVERLAP_COST * r.get("overlap", 0.0)
        text = r["text"].strip()
        fit += 0.3 * bool(SENTENCE_END.search(text)) + 0.1 * text[:1].isupper()  # a whole sentence
        ranked.append((round(fit, 3), i))
    return sorted(ranked, reverse=True)


def suggest(rows: list[dict], n: int = 5, who: Collection[int] = MAIN) -> list[int]:
    """The `n` lines of these people to start with, best first (see `rank`)."""
    return [i for _, i in rank(rows, who)[:n]]


def summary(rows: list[dict]) -> dict | None:
    """The voice at a glance, from its untagged lines: typical pitch and range
    (10th to 90th percentile of the lines' medians), pace in words a second,
    and how much of the speech is voiced. Of 171 people in videos and meetings,
    half were voiced on 70% or more of their words' frames, and a tenth on 51%
    or less. With fewer than 3 pitches there is no pitch or range."""
    good = [r for r in rows if is_clear(r)] or rows
    pitches = [r["pitch"] for r in good if r["pitch"]]
    if not good:
        return None
    words = sum(len(r["text"].split()) for r in good)
    # Speech time: each line's span less its lead-in and tail, at least 0.3 s a line.
    seconds = sum(max(0.3, r["end"] - r["start"] - LEAD - TAIL) for r in good)
    out = {
        "pitch": None,
        "low": None,
        "high": None,
        "rate": round(words / seconds, 1),
        "voiced": round(float(np.median([r["voiced"] for r in good])), 2),
    }
    if len(pitches) >= 3:
        low, median, high = np.percentile(pitches, [10, 50, 90])
        out |= {"pitch": round(float(median)), "low": round(float(low)), "high": round(float(high))}
    return out


# --- THE JOB ---


def _lock(folder: Path):
    """Hold the folder's lock for as long as this process runs; the OS lets go
    when the process ends, however it ends. None if another process has it."""
    # Kept open on purpose: the lock lasts as long as the handle.
    handle = open(folder / LOCK, "a+b")  # noqa: SIM115
    if lock_file(handle):
        return handle
    handle.close()
    return None


def can_retry(folder: Path, meta: dict) -> bool:
    """Is there something to process again: the audio, the upload, the file or the link?
    Not when the upload or the copy it came from never finished (`incomplete`)."""
    if meta.get("incomplete"):
        return False
    if (folder / AUDIO).is_file() or meta.get("link"):
        return True
    if meta.get("file"):
        return Path(meta["file"]).is_file()
    return any(folder.glob("upload.*"))


def job_running(folder: Path) -> bool:
    """Is a job (from this app or another process) working on the folder now?"""
    handle = _lock(folder)
    if handle is None:
        return True
    handle.close()  # closing releases the lock
    return False


def _name_voice(folder: Path, meta: dict) -> None:
    """Name a link's voice once the video is known: after its channel, which
    for a YouTuber is the person, else after its title. A second video from a
    channel that already has a voice joins that voice instead of making
    another. A recording with no voice yet gets one named after it."""
    from .store import Store

    store = Store(folder.parent.parent)
    if meta.get("voice_id"):
        try:
            voice = store.voice_meta(meta["voice_id"])
        except LookupError:
            return
        if voice.get("merged_into"):  # by the job of another link added to the same voice
            meta["voice_id"] = voice["merged_into"]
        if not voice.get("name_pending"):
            return
        channel = meta.get("channel")
        name = channel or meta.get("name")
        if not name:
            return
        voices = store.list_voices()
        same = (v for v in voices if v["name"] == name and v["id"] != voice["id"] and channel)
        existing = next(same, None)
        if existing:
            store.update_voice(voice["id"], merged_into=existing["id"], name_pending=False)
            meta["voice_id"] = existing["id"]
            meta["joined"] = True  # pick some of its lines even if the voice has five already
        else:
            store.update_voice(
                voice["id"],
                name=name,
                name_pending=False,
                named_from="channel" if channel else "title",
            )
    elif meta.get("name"):
        meta["voice_id"] = store.voice_named(meta["name"])["id"]


def _keep(folder: Path, rows: list[dict], voices: np.ndarray) -> None:
    """Write the lines found in a recording, and the voices of its people, to its folder."""
    _write(folder / PEOPLE, json.dumps(np.round(voices, 4).tolist()))
    _write(folder / LINES, json.dumps(rows))  # last: with it there, the job doesn't look again


def kept(folder: Path) -> tuple[list[dict] | None, np.ndarray]:
    """The lines found in a recording before, or None if there are none that read; and the
    voices of its people, or none where they weren't kept (before Echo 1.3)."""
    found = []
    for name in (LINES, PEOPLE):
        try:
            found.append(_load(folder / name))
        except (OSError, ValueError):
            found.append(None)
    rows, voices = found
    return rows, np.array(voices or np.zeros((0, identity.SIZE)))


def _pick(folder: Path, meta: dict, rows: list[dict], voices: np.ndarray, report) -> None:
    """Settle which of the recording's people its voice is, unless that was chosen before, and
    give the voice its best lines. With nobody chosen yet, none are picked."""
    from . import autopick
    from .store import Store

    # 1. Whose voice it is.
    store = Store(folder.parent.parent)
    report("picking", 0.0)  # this also reads what the page has chosen meanwhile
    if meta.get("speaker") is None:
        meta.update(autopick.whose(store, meta, rows, voices))
    if meta.get("choose"):
        return
    # 2. The lines picked before for somebody else make room.
    voice_id = meta["voice_id"]
    autopick.drop_others(store, meta, rows)
    want = autopick.CHECK_LINES
    # 3. A new video for a voice that has lines: 3 of its own on top of them.
    if meta.pop("joined", False):
        have = sum(1 for line in store.list_targets() if line.get("voice_id") == voice_id)
        want = max(want, have + 3)
    # 4. The best lines are picked from what is on disk, so the choice has to be there.
    store.update_source(meta["id"], speaker=meta["speaker"], choose=False)
    autopick.pick(store, voice_id, want, lambda done, total: report("picking", done / total))
    # 5. Its lines may now say who it is in recordings that wait for a choice.
    autopick.choose_elsewhere(store, voice_id)


def run(folder: Path, report=lambda step, share: None) -> int:
    """Process one source folder, keeping meta.json's status up to date.
    `report(step, share)` hears each status written. Returns 0 when done, or
    when another process is already on it, and 1 if the recording can't be
    used (SourceError, ModelError); any other error is raised once it's recorded."""
    folder = Path(folder)
    lock = _lock(folder)
    if lock is None:
        return 0  # another process is already on it
    meta = json.loads((folder / META).read_text("utf-8"))
    synced = dict(meta)  # meta.json as this job last read or wrote it
    last = [0.0]  # when the status was last written

    def save() -> None:
        """Write what the job changed in `meta` since it last wrote it onto
        meta.json as it is now. The server changes the same file meanwhile (a
        new speaker, a link), and those changes are kept; `meta` then holds
        them too."""
        nonlocal synced
        with held(folder / META_LOCK):
            current = _load(folder / META)
            for key in synced.keys() - meta.keys():
                current.pop(key, None)
            current |= {k: v for k, v in meta.items() if k not in synced or synced[k] != v}
            _write(folder / META, json.dumps(current, indent=2))
        meta.clear()
        meta.update(current)
        synced = dict(current)

    def status(step: str, share: float | None = None) -> None:
        """Write the job's step and how far through it is (0 to 1), at most
        once a second within a step."""
        now = time.monotonic()
        if step == meta.get("status") and now - last[0] < 1.0:
            return
        last[0] = now
        meta.update(status=step, progress=None if share is None else round(share, 3))
        save()
        report(step, share)

    try:
        # 1. The audio, decoded once to 16 kHz mono FLAC.
        if not (folder / AUDIO).is_file():
            owned = True  # a download or upload copy, deleted once decoded
            # The recording's own audio comes before its link's: an upload or an imported file
            # can be given a link before this job has read it.
            upload = next(folder.glob("upload.*"), None)
            file = Path(meta["file"]) if meta.get("file") else None
            if upload is not None:
                path = upload
            elif file is not None and (file.is_file() or not meta.get("link")):
                path, owned = file, False  # `echo-voice import` of a file on this computer
            elif meta.get("link"):
                status("downloading", 0.0)
                path, title, channel = download(
                    meta["link"],
                    folder,
                    lambda s: status("downloading", s),
                )
                if not meta.get("name"):
                    meta["name"] = clean_title(title)
                meta["title"] = title
                meta["channel"] = channel
                _name_voice(folder, meta)
            else:
                raise SourceError("There is nothing left of this recording to read.")
            status("reading", 0.0)
            tmp = folder / ("partial." + AUDIO)
            try:
                meta["duration"] = round(decode(path, tmp, lambda s: status("reading", s)), 2)
            except SourceError:
                if owned:  # it won't read another time either, and can be gigabytes
                    path.unlink()
                raise
            os.replace(tmp, folder / AUDIO)
            if owned:
                path.unlink()
        meta["duration"] = round(sf.info(folder / AUDIO).duration, 2)
        # 2. The lines, and who says each. Lines found before are kept (the job stopped
        #    part-way, or is only to pick), so the ones already added keep their place.
        rows, voices = kept(folder)
        if rows is None:
            rows, voices = find_lines(read_audio(folder), status)
            _keep(folder, rows, voices)
        elif meta.get("again"):  # they are from an earlier version: who says each, again
            voices = find_people(read_audio(folder), rows, status)
            _keep(folder, rows, voices)
        meta.pop("again", None)
        meta.update(count=len(rows), error=None)
        # 3. The voice it is for, which of its people that is, and its best lines, so
        #    practice can start at once.
        if not meta.get("voice_id"):
            _name_voice(folder, meta)
        if meta.get("voice_id"):
            try:
                _pick(folder, meta, rows, voices, status)
            except Exception as exc:  # noqa: BLE001
                # The lines are found either way; picking is a bonus.
                print(f"Couldn't pick lines: {exc!r}", file=sys.stderr, flush=True)
        meta["good"] = sum(1 for r in rows if is_clear(r) and is_theirs(r, chosen(meta)))
        status("ready")
        return 0
    except Exception as exc:  # the job must always leave a status the page can show
        known = isinstance(exc, (SourceError, ModelError))
        meta["error"] = str(exc) if known else f"Something went wrong: {exc!r}"
        meta["download_failed"] = isinstance(exc, DownloadFailed)
        status("failed")
        if not known:
            raise
        return 1
    finally:
        lock.close()


if __name__ == "__main__":
    lower_priority()  # stay out of the way of games and other work
    sys.exit(run(Path(sys.argv[1])))
