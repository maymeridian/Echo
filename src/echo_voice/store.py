'''
src/echo_voice/store.py
Author: maymeridian
Description: Keeps voices, their lines (targets), takes and long recordings on disk.
             - The layout under the data folder:
               <data>/voices/<voice_id>/meta.json         name, which lines the voice check uses
                                       /checks/<check_id>.json
               <data>/targets/<target_id>/meta.json       one line; `voice_id` says whose
                                         /target.wav      the cleaned line that gets scored
                                         /original.wav    the upload as it came
                                         /takes/<take_id>.wav
                                         /takes/<take_id>.json
                                         /drills/<drill_id>.wav, .json    trainer attempts
               <data>/sources/<source_id>/meta.json       status of the job (sources.py)
                                         /audio.flac      16 kHz mono
                                         /lines.json
               <data>/trash/                              folders being deleted (`_discard`)
             - JSON files are written whole or not at all (`_write`), and a list leaves out a
               file that doesn't read (`_listed`), so a file damaged by a crash doesn't stop the
               rest opening.
'''

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import soundfile as sf

from . import gender
from .analysis import SR, AnalysisError, Voice, analyze, load

# Ids come straight from URLs: letters, digits and hyphens only, so a path built from one
# stays inside its folder.
_ID = re.compile(r"[A-Za-z0-9-]{1,64}")
# Held while a recording's meta.json is read, changed and written (held).
META_LOCK = "meta.lock"


# --- FILES ---


def _write(path: Path, text: str) -> None:
    """Write a file whole or not at all: to a neighbour first, then swapped in.
    Written in place, a crash or a full disk part-way would leave half a JSON
    file, and the voice or line it describes would stop opening; another
    thread reading at that moment would see half of it too. The neighbour is on
    the disk itself before the swap: a power cut could otherwise leave the
    file's name there with nothing in it."""
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:  # a full disk, say: the old file stays as it was
        tmp.unlink(missing_ok=True)
        raise
    # 40 tries 25 ms apart: up to a second.
    for _ in range(40):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows refuses while a reader has the old file open
            time.sleep(0.025)
    path.write_text(text, "utf-8")  # still held after a second: in place, as before
    tmp.unlink(missing_ok=True)


def _load(path: Path):
    """Read a JSON file. Windows can refuse a read for a moment while the file
    is being swapped, so a refusal is tried again for up to a second (40 tries
    25 ms apart) before it is raised."""
    for attempt in range(40):
        try:
            return json.loads(path.read_text("utf-8"))
        except PermissionError:
            if attempt == 39:
                raise
            time.sleep(0.025)


def lock_file(handle) -> bool:
    """Take the operating system's lock on an open file, which processes share. False if
    another handle has it. Closing the handle lets go, as the process ending does."""
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


@contextmanager
def held(path: Path, seconds: float = 5.0):
    """Hold an operating-system lock on `path` (created if missing), shared
    between processes. The server and a recording's job (a separate process)
    both change the recording's meta.json; each reads, changes and writes it
    while holding the lock, so neither writes over a change the other made in
    between. Waits up to `seconds` for the other to let go (each holds it for
    milliseconds), then raises TimeoutError."""
    handle = open(path, "a+b")  # noqa: SIM115 (the lock lasts as long as the handle)
    try:
        deadline = time.monotonic() + seconds
        while not lock_file(handle):
            if time.monotonic() > deadline:
                raise TimeoutError(f"{path} stayed locked for {seconds} s")
            time.sleep(0.01)
        try:
            yield
        finally:
            if sys.platform == "win32":  # at once: Windows may take a moment after a close
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    finally:
        handle.close()  # closing also lets go of the lock


def _listed(paths) -> list:
    """Every file that reads as JSON. A list of voices, lines or takes leaves out
    one that doesn't (a file damaged by an earlier crash), not fail altogether."""
    out = []
    for path in paths:
        try:
            out.append(_load(path))
        except (OSError, ValueError):
            continue
    return out


class NotFound(LookupError):
    """No voice, line, take, check or recording with that id (the server answers 404)."""


class InUse(PermissionError):
    """What was to be deleted is open in this program or another (the server answers 409)."""


def _now() -> str:
    """The local time to the second, with its UTC offset, as ISO 8601."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _time_id() -> str:
    """An id for a check, take or trainer attempt that sorts by when it was made:
    the local date and time to the microsecond, then 4 random hex digits."""
    return f"{datetime.now():%Y%m%d-%H%M%S-%f}-{secrets.token_hex(2)}"


class Store:
    """The data folder: voices, lines with their takes and trainer attempts, and long
    recordings, each a folder with a meta.json."""

    def __init__(self, root: Path):
        """Use the data folder `root`, making its three folders if they're missing."""
        # Requests are served on several threads, and saved takes are scored
        # again on another (server.rescore). Every read-modify-write of a JSON
        # file goes through this lock, so two of them never interleave and
        # undo each other.
        self.lock = threading.RLock()
        self.root = Path(root) / "targets"
        self.root.mkdir(parents=True, exist_ok=True)
        self.sources = Path(root) / "sources"
        self.sources.mkdir(parents=True, exist_ok=True)
        self.voices = Path(root) / "voices"
        self.voices.mkdir(parents=True, exist_ok=True)
        self.trash = Path(root) / "trash"

    # --- DELETING ---

    def empty_trash(self) -> None:
        """Delete what an earlier run was still deleting when it stopped."""
        shutil.rmtree(self.trash, ignore_errors=True)

    def _discard(self, folder: Path) -> None:
        """Delete a folder: all of it, or nothing. It is moved away first, in one step that
        Windows refuses while a file in it is open; deleted in place, it would stop at that
        file with the rest already gone. A job that has just ended can hold its log open for
        a moment, and a clip may be playing, so the move is tried for up to 10 s (50 tries
        0.2 s apart), then InUse is raised."""
        self.trash.mkdir(exist_ok=True)
        gone = self.trash / secrets.token_hex(6)
        for attempt in range(50):
            try:
                os.replace(folder, gone)
                break
            except PermissionError as exc:
                if attempt == 49:
                    raise InUse(f"{folder} is in use") from exc
                time.sleep(0.2)
        shutil.rmtree(gone, ignore_errors=True)  # anything left goes with empty_trash

    # --- VOICES ---
    # A voice is a person or character, with lines and recordings.

    def new_voice(self, name: str) -> dict:
        """Make a voice with no lines yet; returns its meta."""
        meta = {"id": secrets.token_hex(6), "name": name, "created": _now(), "check_lines": None}
        (self.voices / meta["id"] / "checks").mkdir(parents=True)
        _write(self.voices / meta["id"] / "meta.json", json.dumps(meta, indent=2))
        return meta

    def voice_dir(self, voice_id: str) -> Path:
        """The voice's folder; NotFound if there's no such voice."""
        path = self.voices / voice_id
        if not _ID.fullmatch(voice_id) or not (path / "meta.json").is_file():
            raise NotFound(voice_id)
        return path

    def voice_meta(self, voice_id: str) -> dict:
        """The voice's meta.json."""
        return _load(self.voice_dir(voice_id) / "meta.json")

    def update_voice(self, voice_id: str, **fields) -> dict:
        """Set some of the voice's fields; returns its whole meta as it now is."""
        with self.lock:
            meta = self.voice_meta(voice_id) | fields
            _write(self.voice_dir(voice_id) / "meta.json", json.dumps(meta, indent=2))
            return meta

    def list_voices(self) -> list[dict]:
        """Every voice, oldest first; not one merged into another."""
        metas = _listed(self.voices.glob("*/meta.json"))
        return sorted((m for m in metas if not m.get("merged_into")), key=lambda m: m["created"])

    def voice_named(self, name: str) -> dict:
        """The voice with this name, made if there isn't one."""
        name = name.strip()[:80] or "Untitled"
        for meta in self.list_voices():
            if meta["name"] == name:
                return meta
        return self.new_voice(name)

    def delete_voice(self, voice_id: str) -> None:
        """Delete the voice's folder: its meta and its checks."""
        self._discard(self.voice_dir(voice_id))

    def tick_line(self, voice_id: str, line_id: str, limit: int) -> None:
        """Put a new line in the voice check if lines were picked for it by
        hand and there's room. (With none picked, the check takes the first
        lines anyway.)"""
        with self.lock:
            meta = self.voice_meta(voice_id)
            chosen = meta.get("check_lines")
            if chosen is None:
                return
            existing = {p.parent.name for p in self.root.glob("*/meta.json")}
            chosen = [i for i in chosen if i in existing]
            if len(chosen) < limit and line_id not in chosen:
                self.update_voice(voice_id, check_lines=chosen + [line_id])

    # --- VOICE CHECKS ---

    def add_check(self, voice_id: str, record: dict) -> dict:
        """Save a voice check; returns it with its id and time."""
        record = {"id": _time_id(), "created": _now(), **record}
        folder = self.voice_dir(voice_id) / "checks"
        folder.mkdir(exist_ok=True)
        _write(folder / f"{record['id']}.json", json.dumps(record))
        return record

    def list_checks(self, voice_id: str) -> list[dict]:
        """Every voice check of the voice, oldest first."""
        return _listed(sorted((self.voice_dir(voice_id) / "checks").glob("*.json")))

    def check(self, voice_id: str, check_id: str) -> dict:
        """One voice check; NotFound if there's no such check."""
        path = self.voice_dir(voice_id) / "checks" / f"{check_id}.json"
        if not _ID.fullmatch(check_id) or not path.is_file():
            raise NotFound(check_id)
        return _load(path)

    def replace_check(self, voice_id: str, record: dict) -> None:
        """Write a voice check's record again (worked out anew)."""
        with self.lock:
            _write(self.voice_dir(voice_id) / "checks" / f"{record['id']}.json", json.dumps(record))

    # --- WHOSE LINES AND RECORDINGS ARE ---

    def migrate(self) -> None:
        """Give every recording and line a voice that is there. Before voices
        existed, a recording's name stood for the voice, and a line cut from it
        was named "<recording>: <words>"; a clip's own name was the voice's."""
        with self.lock:
            # 1. Voices whose file was damaged, and ones merged into another.
            self._recover_voices()
            self._follow_merges()
            # 2. Recordings: the voice named after them.
            for meta in self.list_sources():
                if not meta.get("voice_id") and meta["status"] != "uploading":
                    voice_id = self.voice_named(meta["name"] or "Untitled")["id"]
                    self.update_source(meta["id"], voice_id=voice_id)
            # 3. Lines: their recording's voice, else the voice their name gives.
            recordings = {m["id"]: m for m in self.list_sources()}
            for meta in _listed(self.root.glob("*/meta.json")):
                if meta.get("voice_id"):
                    continue
                recording = recordings.get(meta.get("source") or "")
                if recording and recording.get("voice_id"):
                    voice_id = recording["voice_id"]
                else:
                    voice_id = self.voice_for_line(meta["name"])["id"]
                self.update_target(meta["id"], voice_id=voice_id)
            # 4. Lines cut from a recording before they kept a link to it.
            self._link_old_lines(recordings)

    def _recover_voices(self) -> None:
        """A voice whose meta.json doesn't read, after a power cut say, gets a new one: its
        name is lost, but its lines and their takes aren't."""
        for path in self.voices.glob("*/meta.json"):
            try:
                _load(path)
            except OSError:
                continue  # held by something for a moment, not damaged
            except ValueError:
                meta = {
                    "id": path.parent.name,
                    "name": "Recovered voice",
                    "created": _now(),
                    "check_lines": None,
                }
                _write(path, json.dumps(meta, indent=2))

    def _follow_merges(self) -> None:
        """What was added to a voice before it was merged into another goes along: its
        lines, recordings and voice checks. (A link's voice joins its channel's once the
        video is known, sources._name_voice.)"""
        metas = {m["id"]: m for m in _listed(self.voices.glob("*/meta.json"))}
        merged = {}
        for voice_id, meta in metas.items():
            seen = {voice_id}
            while meta and meta.get("merged_into") and meta["merged_into"] not in seen:
                seen.add(meta["merged_into"])
                meta = metas.get(meta["merged_into"])
            if meta and meta["id"] != voice_id:
                merged[voice_id] = meta["id"]
        if not merged:
            return
        for meta in _listed(self.root.glob("*/meta.json")):
            if meta.get("voice_id") in merged:
                self.update_target(meta["id"], voice_id=merged[meta["voice_id"]])
        for meta in self.list_sources():
            if meta.get("voice_id") in merged:
                self.update_source(meta["id"], voice_id=merged[meta["voice_id"]])
        for old, new in merged.items():
            for path in (self.voices / old / "checks").glob("*.json"):
                folder = self.voices / new / "checks"
                folder.mkdir(exist_ok=True)
                os.replace(path, folder / path.name)

    def _link_old_lines(self, recordings: dict) -> None:
        """Lines cut from a recording before lines kept a link to it. Their
        name is "<recording>: <the line's text, cut at 50 characters…>", so the
        recording's line that starts with that text is the one, if only one does.
        Text under 8 characters is too little to tell."""
        by_name = {m["name"]: m for m in recordings.values() if m["status"] == "ready"}
        for meta in _listed(self.root.glob("*/meta.json")):
            if meta.get("source") or ": " not in meta["name"]:
                continue
            prefix, text = meta["name"].split(": ", 1)
            recording = by_name.get(prefix)
            text = text.rstrip("…").strip()
            if not recording or len(text) < 8:
                continue
            rows = self.source_lines(recording["id"]) or []
            matches = [r for r in rows if r["text"].startswith(text)]
            if len(matches) == 1:
                self.update_target(
                    meta["id"],
                    source=recording["id"],
                    voice=recording["name"],
                    line_start=matches[0]["start"],
                )

    def voice_for_line(self, name: str) -> dict:
        """The voice a line named the old way belongs to: "<voice>: <words>",
        or a clip named after its voice."""
        names = {v["name"]: v for v in self.list_voices()}
        prefix = name.split(": ", 1)[0]
        return names.get(prefix) or names.get(name) or self.voice_named(name)

    # --- LONG RECORDINGS ---

    def new_source(
        self,
        name: str,
        link: str | None = None,
        file: str | None = None,
        status: str = "queued",
    ) -> tuple[dict, Path]:
        """A folder for a recording that a job (sources.py) will process.
        Returns its meta and the folder."""
        meta = {
            "id": secrets.token_hex(6),
            "name": name,
            "created": _now(),
            "link": link,
            "file": file,
            "status": status,
            "progress": None,
            "duration": None,
            "count": None,  # lines found
            "good": None,  # lines without flags
            "error": None,
        }
        path = self.sources / meta["id"]
        path.mkdir(parents=True)
        _write(path / "meta.json", json.dumps(meta, indent=2))
        return meta, path

    def source_dir(self, source_id: str) -> Path:
        """The recording's folder; NotFound if there's no such recording."""
        path = self.sources / source_id
        if not _ID.fullmatch(source_id) or not (path / "meta.json").is_file():
            raise NotFound(source_id)
        return path

    def source_meta(self, source_id: str) -> dict:
        """The recording's meta.json."""
        return _load(self.source_dir(source_id) / "meta.json")

    def update_source(self, source_id: str, **fields) -> dict:
        """Set some of the recording's fields; returns its whole meta as it now is."""
        return self.change_source(source_id, lambda meta: fields)

    def change_source(self, source_id: str, change) -> dict:
        """Set the fields `change(meta)` returns from the recording's meta as it
        is now, read and written in one step: its job may be writing the same
        file from another process (held). Returns the whole meta."""
        folder = self.source_dir(source_id)
        with self.lock, held(folder / META_LOCK):
            meta = self.source_meta(source_id)
            meta |= change(meta)
            _write(folder / "meta.json", json.dumps(meta, indent=2))
            return meta

    def list_sources(self) -> list[dict]:
        """Every recording, oldest first."""
        metas = _listed(self.sources.glob("*/meta.json"))
        return sorted(metas, key=lambda m: m["created"])

    def source_lines(self, source_id: str) -> list[dict] | None:
        """The lines found in a recording; None before they are found, or if
        the file can't be read (its job then finds them again)."""
        path = self.source_dir(source_id) / "lines.json"
        try:
            return _load(path) if path.is_file() else None
        except (OSError, ValueError):
            return None

    def delete_source(self, source_id: str) -> None:
        """Delete the recording's folder."""
        self._discard(self.source_dir(source_id))

    # --- LINES ---

    def _target_dir(self, target_id: str) -> Path:
        """The line's folder; NotFound if there's no such line."""
        # Ids come straight from URLs; the pattern keeps them inside the root.
        path = self.root / target_id
        if not _ID.fullmatch(target_id) or not path.is_dir():
            raise NotFound(target_id)
        return path

    def list_targets(self) -> list[dict]:
        """Every line, oldest first, with its count of takes and best score."""
        metas = []
        for p in self.root.glob("*/meta.json"):
            try:
                meta = _load(p)
            except (OSError, ValueError):
                continue  # a damaged line is left out; the rest still list
            if "best" not in meta:  # targets from before the count was kept
                overalls = [r["overall"] for r in _listed((p.parent / "takes").glob("*.json"))]
                meta |= {"takes": len(overalls), "best": max(overalls, default=None)}
            metas.append(meta)
        return sorted(metas, key=lambda m: m["created"])

    def add_target(
        self,
        name: str,
        voice: Voice,
        words: list[str] | None = None,
        original=None,
        word_times: list[dict] | None = None,
        words_v: int | None = None,
        source: str | None = None,
        voice_name: str | None = None,
        line_start: float | None = None,
        voice_id: str | None = None,
        auto: bool = False,
    ) -> dict:
        """A new line; returns its meta. `voice` is the cleaned clip that gets
        scored; `original` (samples at SR) is the upload as it came, kept for
        reference. `words_v`: the line.WORDS_VERSION of its words and their
        times. `source`, `voice_name` and `line_start` say which recording's
        line it came from, if any."""
        # 1. The line's meta.
        meta = {
            "id": secrets.token_hex(6),
            "name": name,
            "created": _now(),
            "duration": round(voice.duration, 2),
            "words": words,
            "word_times": word_times,
            "words_v": words_v,
            "source": source,
            "voice": voice_name,
            "line_start": line_start,
            "voice_id": voice_id,
            "auto": auto,
            "median_f0": None if voice.median_f0 is None else round(voice.median_f0, 1),
            "gender": gender.score(voice),
            "ceiling": voice.formant_ceiling,  # the formant ceiling this line picks for itself
            "takes": 0,
            "best": None,
        }
        # 2. Its folder and audio, then its meta.json, which makes it a line.
        path = self.root / meta["id"]
        (path / "takes").mkdir(parents=True)
        sf.write(path / "target.wav", voice.y, SR, subtype="PCM_16")
        if original is not None:
            sf.write(path / "original.wav", original, SR, subtype="PCM_16")
        _write(path / "meta.json", json.dumps(meta, indent=2))
        return meta

    def target_meta(self, target_id: str) -> dict:
        """The line's meta.json."""
        return _load(self._target_dir(target_id) / "meta.json")

    def update_target(self, target_id: str, **fields) -> dict:
        """Set some of the line's fields; returns its whole meta as it now is."""
        with self.lock:
            meta = self.target_meta(target_id) | fields
            _write(self._target_dir(target_id) / "meta.json", json.dumps(meta, indent=2))
            return meta

    def delete_target(self, target_id: str) -> None:
        """Delete the line's folder, with its takes and trainer attempts."""
        self._discard(self._target_dir(target_id))

    def target_audio(self, target_id: str) -> Path:
        """The cleaned line's WAV file."""
        return self._target_dir(target_id) / "target.wav"

    # --- TAKES ---

    def _take_file(self, target_id: str, take_id: str, suffix: str) -> Path:
        """A take's .wav or .json (`suffix`); NotFound if there's no such take."""
        path = self._target_dir(target_id) / "takes" / f"{take_id}{suffix}"
        if not _ID.fullmatch(take_id) or not path.is_file():
            raise NotFound(take_id)
        return path

    def add_take(self, target_id: str, voice: Voice, result: dict) -> dict:
        """Save a scored take with its audio, and the line's summary with it.
        Returns the take's record."""
        takes = self._target_dir(target_id) / "takes"
        take_id = _time_id()
        record = {"id": take_id, "created": _now(), **result}
        sf.write(takes / f"{take_id}.wav", voice.y, SR, subtype="PCM_16")
        with self.lock:
            _write(takes / f"{take_id}.json", json.dumps(record))
            overalls = [r["overall"] for r in _listed(takes.glob("*.json"))]
            self.update_target(
                target_id,
                takes=len(overalls),
                best=max(overalls),
                last=record["created"],
                last_score=record["overall"],
                focus=(record.get("coach") or {}).get("focus"),
            )
        return record

    def take_records(self, target_id: str) -> list[dict]:
        """Every take on a line, whole, oldest first."""
        return _listed(sorted((self._target_dir(target_id) / "takes").glob("*.json")))

    def replace_take(self, target_id: str, record: dict) -> None:
        """Write a take's record again (scored anew), and the line's summary with it."""
        takes = self._target_dir(target_id) / "takes"
        with self.lock:
            _write(takes / f"{record['id']}.json", json.dumps(record))
            records = sorted(_listed(takes.glob("*.json")), key=lambda r: r["created"])
            self.update_target(
                target_id,
                takes=len(records),
                best=max(r["overall"] for r in records),
                last=records[-1]["created"],
                last_score=records[-1]["overall"],
            )

    def takes_for_voice(self, voice_id: str, limit: int = 10) -> list[dict]:
        """The latest takes on any of a voice's lines, newest last."""
        records = []
        for meta in self.list_targets():
            if meta.get("voice_id") != voice_id:
                continue
            records += _listed((self.root / meta["id"] / "takes").glob("*.json"))
        return sorted(records, key=lambda r: r["created"])[-limit:]

    def list_takes(self, target_id: str) -> list[dict]:
        """Oldest first: the headline and each part's score, for trends."""
        takes = []
        for record in _listed(sorted((self._target_dir(target_id) / "takes").glob("*.json"))):
            headline = {k: record[k] for k in ("id", "created", "overall")}
            parts = {c["key"]: c["score"] for c in record["components"]}
            focus = (record.get("coach") or {}).get("focus")
            takes.append(headline | {"parts": parts, "focus": focus})
        return takes

    def take_ceilings(self, voice_id: str, limit: int = 15) -> list[float]:
        """The formant ceilings picked for the latest takes on a voice's lines.
        Oldest first, each the take's own pick. Takes from before the ceiling
        was kept are analysed once and updated."""
        # 1. The take files on the voice's lines; their names sort by time.
        files = []
        for meta in self.list_targets():
            if meta.get("voice_id") == voice_id:
                files += list((self.root / meta["id"] / "takes").glob("*.json"))
        # 2. The latest ones' ceilings, worked out and kept for a take that has none.
        out = []
        for path in sorted(files, key=lambda p: p.name)[-limit:]:
            try:
                record = _load(path)
            except (OSError, ValueError):
                continue  # a damaged take has no say
            measures = record.get("measures") or {}
            if "ceiling" not in measures:
                try:
                    ceiling = analyze(load(path.with_suffix(".wav")), trim=False).formant_ceiling
                except (AnalysisError, OSError):
                    ceiling = None
                with self.lock:  # the record as it is now, in case it was scored again meanwhile
                    try:
                        record = _load(path)
                    except (OSError, ValueError):
                        continue
                    measures = record.get("measures") or {}
                    if "ceiling" not in measures:
                        measures["ceiling"] = ceiling
                        record["measures"] = measures
                        _write(path, json.dumps(record))
            if measures["ceiling"]:
                out.append(float(measures["ceiling"]))
        return out

    def last_take(self, target_id: str) -> dict | None:
        """The latest take on a line that reads; None if it has none."""
        for path in sorted((self._target_dir(target_id) / "takes").glob("*.json"), reverse=True):
            if record := _listed([path]):
                return record[0]
        return None

    def take(self, target_id: str, take_id: str) -> dict:
        """One take's record."""
        return _load(self._take_file(target_id, take_id, ".json"))

    def take_audio(self, target_id: str, take_id: str) -> Path:
        """One take's WAV file."""
        return self._take_file(target_id, take_id, ".wav")

    # --- TRAINER ATTEMPTS ---

    def add_drill(self, target_id: str, voice: Voice, record: dict) -> dict:
        """One trainer attempt at one word, kept with its audio."""
        folder = self._target_dir(target_id) / "drills"
        folder.mkdir(exist_ok=True)
        record = {"id": _time_id(), "created": _now(), **record}
        sf.write(folder / f"{record['id']}.wav", voice.y, SR, subtype="PCM_16")
        _write(folder / f"{record['id']}.json", json.dumps(record))
        return record

    def replace_drill(self, target_id: str, record: dict) -> None:
        """Write a trainer attempt's record again (measured anew)."""
        with self.lock:
            path = self._target_dir(target_id) / "drills" / f"{record['id']}.json"
            _write(path, json.dumps(record))

    def list_drills(self, target_id: str) -> list[dict]:
        """Every trainer attempt on the line, oldest first."""
        folder = self._target_dir(target_id) / "drills"
        return _listed(sorted(folder.glob("*.json"))) if folder.is_dir() else []

    def drill_audio(self, target_id: str, drill_id: str) -> Path:
        """One trainer attempt's WAV file; NotFound if there's no such attempt."""
        path = self._target_dir(target_id) / "drills" / f"{drill_id}.wav"
        if not _ID.fullmatch(drill_id) or not path.is_file():
            raise NotFound(drill_id)
        return path
