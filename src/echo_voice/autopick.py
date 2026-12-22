'''
src/echo_voice/autopick.py
Author: maymeridian
Description: Picks a voice's best lines from its recordings and adds them to the voice.
             - A recording can hold hundreds of lines, and the voice check wants five. So when a
               recording is ready, its job adds the best lines (`sources.rank`) to the voice until
               it has five, and the voice's page suggests the next best ones, each one click to add.
             - Adding a line here does what the page does when a line is picked by hand, without
               the trim step: the line's span (with its lead-in and tail) is cut from the
               recording, the voice is separated from any background, and the words are
               transcribed with their timings. Each line takes a few seconds on the CPU.
             - A recording can have several people in it, and a voice is of one of them. If the
               voice has lines already, they say which. If not, and more than one of them talks
               enough to be meant, the page asks (`whose`), and no lines are picked until then.
               The answer for one recording settles the voice's others too, where it can.
             - A line should start where its sentence does. The recording's transcript can miss a
               sentence's first words when they are soft or quick, and the line then starts after
               them: on a 25-minute video the fifth-best suggestion began three words into its
               sentence. It shows once the cut is read by itself, because its first word isn't the
               line's. The cut is then widened back, never into the line before, and read again.
               A line that still starts mid-sentence is left out of auto-pick and of the
               suggestions.
'''

from __future__ import annotations

import numpy as np

from . import clean, identity, line, sources
from .analysis import AnalysisError, analyze, load
from .scoring import CHECK_LINES
from .store import Store, held

WIDEN = 0.8  # s further back to look for the start of a sentence
# In a voice's folder: held while a line is added to it. The jobs of two recordings of one
# voice pick from both, so they often choose the same line at the same time.
ADD_LOCK = "add.lock"
ADD_WAIT = 30.0  # s to wait for another to add its line, which takes a fraction of a second

# Whose voice a recording is for. Somebody besides the one who talks most may be meant if they
# do at least ASK_SHARE of the talking, or have as many good lines as a voice check takes.
ASK_SHARE = 0.1
# A person is the voice's if they sound at least this much (cosine) like its lines, and more
# so than anyone else in the recording by at least AHEAD.
KNOWN_VOICE = 0.46
AHEAD = 0.15
KNOWN_LINES = 8  # of its lines that are listened to for that, the longest


# --- WHOSE VOICE ---


def _lines_of(store: Store, voice_id: str) -> list[dict]:
    """The voice's lines, oldest first."""
    return [t for t in store.list_targets() if t.get("voice_id") == voice_id]


def _sound_of(store: Store, voice_id: str) -> np.ndarray | None:
    """What the voice sounds like: the speaker embedding of its longest lines together, each
    counting for its length. None if it has no lines."""
    total = np.zeros(identity.SIZE)
    lines = sorted(_lines_of(store, voice_id), key=lambda t: -(t.get("duration") or 0))
    for target in lines[:KNOWN_LINES]:
        try:
            y = load(store.target_audio(target["id"]))
        except (AnalysisError, OSError):  # deleted meanwhile, or damaged
            continue
        total += len(y) * identity.embed(y)
    return total / np.linalg.norm(total) if total.any() else None


def whose(store: Store, recording: dict, rows: list[dict], voices: np.ndarray) -> dict:
    """Which of a recording's people its voice is, as fields for its meta: `speaker`, their
    number, with `matched` if the voice's own lines said so; or `choose`, when the page has to
    ask. `rows` and `voices`: its lines, and what each of its people sounds like."""
    found = sources.people(rows)
    if len(found) < 2:
        return {"speaker": found[0]["speaker"] if found else 0}
    # 1. The person the voice's lines are by, if they are in it.
    known = _sound_of(store, recording["voice_id"])
    if known is not None and len(voices):
        alike = sorted(((float(voices[p["speaker"]] @ known), p["speaker"]) for p in found))
        (next_best, _), (most, speaker) = alike[-2:]
        if most >= KNOWN_VOICE and most - next_best >= AHEAD:
            return {"speaker": speaker, "matched": True}
    # 2. The one who does nearly all the talking.
    main = max(found, key=lambda p: p["seconds"])
    others = [p for p in found if p is not main]
    if any(p["share"] >= ASK_SHARE or p["good"] >= CHECK_LINES for p in others):
        return {"choose": True}
    return {"speaker": main["speaker"]}


def choose_elsewhere(store: Store, voice_id: str) -> None:
    """Choose the voice's person in its other recordings that still wait for that, wherever
    its lines, now that it has some, say who it is."""
    for recording in store.list_sources():
        waits = recording["status"] == "ready" and recording.get("choose")
        if recording.get("voice_id") != voice_id or not waits:
            continue
        rows, voices = sources.kept(store.source_dir(recording["id"]))
        found = whose(store, recording, rows or [], voices)
        if found.get("matched"):
            who = {found["speaker"]}
            good = sum(1 for r in rows if sources.is_clear(r) and sources.is_theirs(r, who))
            settled = found | {"choose": False, "good": good}

            def settle(meta: dict, settled: dict = settled) -> dict:
                """The choice, unless the page has made it meanwhile."""
                return settled if meta.get("choose") else {}

            store.change_source(recording["id"], settle)


def drop_others(store: Store, recording: dict, rows: list[dict]) -> None:
    """Remove the lines Echo picked from a recording that turn out not to be by whom its voice
    is of, now that this is known. Ones that were practised stay, and so do ones picked by
    hand."""
    who = sources.chosen(recording)
    theirs = {round(r["start"], 2): sources.is_theirs(r, who) for r in rows}
    for target in _lines_of(store, recording["voice_id"]):
        if target.get("source") != recording["id"] or not target.get("auto"):
            continue
        # Practised: it has takes, or attempts in the trainer.
        practised = target.get("takes") or store.list_drills(target["id"])
        if not practised and not theirs.get(round(target["line_start"], 2), True):
            store.delete_target(target["id"])


# --- SUGGESTIONS ---


def _added(store: Store, voice_id: str) -> dict[tuple[str, float], dict]:
    """The lines the voice already has, by (recording, line start)."""
    return {
        (t["source"], round(t["line_start"], 2)): t
        for t in _lines_of(store, voice_id)
        if t.get("source") and t.get("line_start") is not None
    }


def suggestions(store: Store, voice_id: str, n: int = 8) -> list[dict]:
    """The best lines from the voice's recordings that it doesn't have yet, best first."""
    added = _added(store, voice_id)
    out = []
    for recording in store.list_sources():
        if recording.get("voice_id") != voice_id:
            continue
        # Any recording whose lines are found: also one whose job is still
        # picking from it, which is how the job finds its own lines.
        rows = store.source_lines(recording["id"]) or []
        # Lines found to start mid-sentence, or silent.
        skipped = {round(s, 2) for s in recording.get("skipped") or []}
        # Only by the person the voice is of, in a recording with several.
        for fit, i in sources.rank(rows, sources.chosen(recording)):
            row = rows[i]
            start = round(row["start"], 2)
            if (recording["id"], start) in added or start in skipped:
                continue
            out.append(
                {
                    "fit": fit,
                    "source": recording["id"],
                    "recording": recording["name"],
                    "start": row["start"],
                    "end": row["end"],
                    "text": row["text"],
                    "pitch": row["pitch"],
                }
            )
    out.sort(key=lambda s: -s["fit"])
    return out[:n]


# --- CUTTING A LINE ---


def _first(words: list[str]) -> str:
    """The first word, normalised for comparing; empty if there are no words."""
    return line.normalise(words[0]) if words else ""


def _starts_as(timed: list[dict], row: dict) -> bool:
    """Does the cut, read by itself, begin with the line's first word?"""
    return line.same_word(_first([w["text"] for w in timed]), _first(row["text"].split()))


def _cut(store: Store, recording: dict, row: dict):
    """The line's span of the recording: as it came, cleaned, its words with
    their timings, and whether it starts where its sentence does."""
    # 1. Cut the line as the recording's transcript places it, and read it by itself.
    folder = store.source_dir(recording["id"])
    original = sources.read_audio(folder, row["start"], row["end"])
    cleaned = analyze(clean.vocals(original))
    timed = line.transcribe_timed(cleaned.y)
    if _starts_as(timed, row):
        return original, cleaned, timed, True
    # 2. Words before the line's first: look further back, as far as the line before allows
    #    (a line ending within 0.01 s of this one's start counts as before it).
    rows = store.source_lines(recording["id"]) or []
    before = max((r["end"] for r in rows if r["end"] <= row["start"] + 0.01), default=0.0)
    start = max(row["start"] - WIDEN, before)
    # 3. With at least 0.1 s more to look at, read the wider cut.
    if start < row["start"] - 0.1:
        try:
            wider = sources.read_audio(folder, start, row["end"])
            wider_cleaned = analyze(clean.vocals(wider))
            wider_timed = line.transcribe_timed(wider_cleaned.y)
        except AnalysisError:
            wider_timed = []
        first = _first(row["text"].split())
        heard = [line.normalise(w["text"]) for w in wider_timed]
        # The sentence's own start is in it now: the line's first word comes after others.
        if len(wider_timed) > len(timed) and any(line.same_word(w, first) for w in heard[1:]):
            return wider, wider_cleaned, wider_timed, True
    return original, cleaned, timed, False


def _skip(store: Store, recording: dict, row: dict) -> None:
    """Remember a line that can't be used, so it isn't suggested again."""
    store.change_source(
        recording["id"],
        lambda meta: {"skipped": sorted({*(meta.get("skipped") or []), row["start"]})},
    )


# --- ADDING LINES ---


def add_from_recording(
    store: Store,
    recording: dict,
    row: dict,
    want: int | None = None,
) -> dict | None:
    """One line of a recording, added to the recording's voice. `want`: it was
    picked by Echo, not by hand, to give the voice that many lines. It may then be
    swapped out if the speaker changes, and is only added if it starts where its
    sentence does and the voice still wants it (None otherwise). A line picked by
    hand is added as it is heard, or if the voice has it already, that one is
    returned. Returns the line's meta."""
    # 1. Cut the line, widened back to its sentence's start if it can be.
    original, cleaned, timed, whole = _cut(store, recording, row)
    auto = want is not None
    if auto and not whole:
        _skip(store, recording, row)
        return None
    words = [w["text"] for w in timed]
    name = row["text"] if _starts_as(timed, row) else " ".join(words)
    voice_id = recording["voice_id"]
    with held(store.voice_dir(voice_id) / ADD_LOCK, ADD_WAIT):
        # 2. Leave it if another job or a click added it while it was cut.
        if auto and len(_lines_of(store, voice_id)) >= want:
            return None
        same = _added(store, voice_id).get((recording["id"], round(row["start"], 2)))
        if same is not None:
            return None if auto else same
        # 3. Add it, named by the recording's transcript if the cut starts as that does.
        meta = store.add_target(
            name[:80],
            cleaned,
            words,
            original,
            word_times=timed,
            words_v=line.WORDS_VERSION,
            source=recording["id"],
            voice_name=recording["name"],
            line_start=row["start"],
            voice_id=voice_id,
            auto=auto,
        )
        # 4. Put it in the voice check if there's room there.
        store.tick_line(voice_id, meta["id"], CHECK_LINES)
    return meta


def pick(
    store: Store,
    voice_id: str,
    want: int = CHECK_LINES,
    report=lambda done, total: None,
) -> list[dict]:
    """Add the best suggested lines until the voice has `want` lines. Returns
    the lines added; `report(done, total)` is told after each try."""
    need = max(0, want - len(_lines_of(store, voice_id)))
    added = []
    # A line that can't be used is skipped for the next best, within reason: 3 tries a line.
    for _ in range(3 * need):
        if len(_lines_of(store, voice_id)) >= want:
            break
        best = suggestions(store, voice_id, 1)
        if not best:
            break
        s = best[0]
        recording = store.source_meta(s["source"])
        rows = store.source_lines(s["source"]) or []
        row = next((r for r in rows if r["start"] == s["start"]), None)
        if row is None:
            break
        try:
            meta = add_from_recording(store, recording, row, want)
        except AnalysisError:
            _skip(store, recording, row)  # silent once the background is gone, say
            meta = None
        if meta:
            added.append(meta)
        report(len(added), need)
    return added
