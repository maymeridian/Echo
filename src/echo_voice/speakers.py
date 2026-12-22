'''
src/echo_voice/speakers.py
Author: maymeridian
Description: Works out which person of a recording says each of its words.
             - diarize.py says who speaks when, in sessions of just under a minute. Each session
               numbers its people from 0 again, so its "person 2" may be another's "person 0".
             - It can also give two people one number, mostly in recordings of single lines with
               silence between them, such as a game's voice lines. So the turns under one number
               are compared first, by a speaker embedding (identity.py) of each, and a number
               with two voices in it is split.
             - Then each person of a session gets a voice: the embedding of the moments when they
               speak alone. People of different sessions whose voices are alike are one person.
               Two people of one session never are, however alike.
             - A word goes to the person speaking during it. When it is said is only roughly
               known, so the whole sequence of words is decided at once: changing from one
               person to another costs less at a pause or the end of a sentence than in the
               middle of one.
             - For each line it is also known how much anyone else speaks at the same time.
'''

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass

import numpy as np

from . import identity
from .analysis import HOP, SR
from .diarize import SPEAKING
from .line import CLAUSE_END, SENTENCE_END

# --- SETTINGS ---

FRAMES = SR // HOP  # frames a second

# What a person's voice is taken from: runs of at least ALONE_RUN seconds in which they are
# speaking and nobody else is likelier than QUIET to be, up to VOICE_SECONDS in all.
ALONE_RUN = 0.3
QUIET = 0.3
VOICE_SECONDS = 20.0

# Matching people across sessions, by the cosine between their voices. In four meetings and
# seven compilations with known speakers, one person's voices from 3 s of speech or more were
# above 0.49 in 95% of cases, and different people's below 0.43 in 99%.
SAME_PERSON = 0.46
CLEAR_SECONDS = 1.5  # s of speech alone that a voice needs for that
# A briefer voice says less. It joins the most similar person who isn't in its session
# already, if the two are at least this alike.
MAYBE_PERSON = 0.2
LEAST_SECONDS = 0.5  # s; from less speech than this no voice is taken

# Splitting a number that two people share. Turns are grouped by how alike they are, again
# with SAME_PERSON. In 110 recordings with known speakers and 62 made of single lines, 14 of the
# 18 groups this split off were indeed by somebody else.
TURN_GAP = 0.5  # s; runs of speech closer than this, with nobody between, are one turn
TURN_SECONDS = (1.0, 6.0)  # s of a turn that are compared: shorter ones aren't, and no more is
OTHER_SECONDS = 3.0  # s of speech a group of turns needs to be another person

# Giving words to people: the cost of changing person before a word, against the evidence of
# the sound.
PAUSE, CHANGE_AFTER_PAUSE = 0.7, 1.0  # s of silence, and the cost after that much
CHANGE_AFTER_SENTENCE = 1.5
SHORT_PAUSE, CHANGE_AFTER_CLAUSE = 0.3, 4.0  # after a comma, or this many s of silence
CHANGE_ANYWHERE = 6.0
EVIDENCE = 10.0  # what a second of sound counts for
LONG_WORD = 1.0  # s; a longer word counts for no more than this
LEAST_CHANCE = 0.02  # the least likely that anyone is taken to be speaking
# A line is a person's if, over its words, they are at least this likely to be speaking.
HEARD = 0.25


# --- WHO SPEAKS WHEN ---


@dataclass
class Speech:
    """Who speaks when in a whole recording. Its people are numbered from 0, in no particular
    order."""

    # As diarize.activity returns them, with a column more for each number that was split.
    sessions: list[tuple[int, np.ndarray]]
    names: list[dict[int, int]]  # for each session, {its number for a person: the recording's}
    voices: np.ndarray  # each person's voice, (people, identity.SIZE)

    def during(self, start: float, end: float) -> np.ndarray:
        """How likely each person is to be speaking in each frame from `start` to `end`
        seconds, (frames, people + 1). The last column is anyone not matched to a person."""
        first = int(start * FRAMES)
        last = max(first + 1, int(np.ceil(end * FRAMES)))
        nobody = len(self.voices)
        out = np.zeros((last - first, nobody + 1), dtype=np.float32)
        at = max(0, bisect_right(self.sessions, first, key=lambda s: s[0]) - 1)
        for (begins, chances), names in zip(self.sessions[at:], self.names[at:]):
            if begins >= last:
                break
            a, b = max(first, begins), min(last, begins + len(chances))
            for number in range(chances.shape[1]) if a < b else ():
                column = out[a - first : b - first, names.get(number, nobody)]
                np.maximum(column, chances[a - begins : b - begins, number], out=column)
        return out


def tell_apart(
    y: np.ndarray,
    sessions: list[tuple[int, np.ndarray]],
    progress=lambda share: None,
) -> Speech:
    """Match the people of a recording's sessions (diarize.activity) to one another.
    `progress(share)` hears how far it has got."""
    # 1. The voice of each session's people, as far as they speak alone.
    sessions = list(sessions)
    found = []  # (session, number, seconds alone, voice)
    for s, (first, chances) in enumerate(sessions):
        chances = _split(y, first, chances)
        sessions[s] = first, chances
        for number in range(chances.shape[1]):
            seconds, clip = _sound(y, first, _runs(chances, number), VOICE_SECONDS)
            if seconds >= LEAST_SECONDS:
                found.append((s, number, seconds, identity.embed(clip)))
        progress((s + 1) / len(sessions))
    # 2. The people: the clear voices, grouped. With none that is clear, the clearest one; in
    #    one session, where nobody has to be matched, everyone.
    found.sort(key=lambda f: -f[2])
    clear = [f for f in found if f[2] >= CLEAR_SECONDS] or found[:1]
    if len(sessions) == 1:
        clear = found
    groups = _group(clear)
    names: list[dict[int, int]] = [{} for _ in sessions]
    for person, members in enumerate(groups):
        for i in members:
            names[clear[i][0]][clear[i][1]] = person
    voices = np.zeros((len(groups), identity.SIZE))
    for person, members in enumerate(groups):
        voices[person] = _centre([clear[i] for i in members])
    # 3. The brief ones, each to the most similar person who isn't in its session already.
    for s, number, _, voice in found[len(clear) :]:
        free = [p for p in range(len(groups)) if p not in names[s].values()]
        if free and (alike := voices[free] @ voice).max() >= MAYBE_PERSON:
            names[s][number] = free[int(alike.argmax())]
    return Speech(sessions, names, voices)


def _runs(chances: np.ndarray, number: int) -> list[tuple[int, int]]:
    """The runs of frames in a session when one of its people speaks and nobody else does."""
    others = np.delete(chances, number, axis=1).max(axis=1)
    alone = (chances[:, number] > SPEAKING) & (others < QUIET)
    edges = np.flatnonzero(np.diff(alone, prepend=False, append=False))
    return [(a, b) for a, b in zip(edges[::2], edges[1::2]) if b - a >= ALONE_RUN * FRAMES]


def _sound(y: np.ndarray, first: int, runs, most: float) -> tuple[float, np.ndarray]:
    """The runs of frames of a session, which starts at frame `first`: their length in seconds
    and their samples, joined; the longest runs first, up to `most` seconds."""
    left, kept = int(most * FRAMES), []
    for a, b in sorted(runs, key=lambda r: r[0] - r[1]):
        kept.append((a, min(b, a + left)))
        left -= kept[-1][1] - a
        if not left:
            break
    clips = [y[(first + a) * HOP : (first + b) * HOP] for a, b in sorted(kept)]
    return sum(b - a for a, b in kept) / FRAMES, np.concatenate(clips or [y[:0]])


def _split(y: np.ndarray, first: int, chances: np.ndarray) -> np.ndarray:
    """The `chances` of a session that starts at frame `first`, with a column more for every
    further voice found under one number."""
    columns = [chances]
    for number in range(chances.shape[1]):
        # 1. The turns under this number that are long enough to compare, and their voices.
        turns = []
        for a, b in _runs(chances, number):
            between = chances[turns[-1][-1][1] : a] if turns else None
            others = 0 if between is None else np.delete(between, number, axis=1).max(initial=0)
            if turns and len(between) < TURN_GAP * FRAMES and others < SPEAKING:
                turns[-1].append((a, b))
            else:
                turns.append([(a, b)])
        turns = [t for t in turns if sum(b - a for a, b in t) >= TURN_SECONDS[0] * FRAMES]
        if len(turns) < 2:
            continue
        heard = [_sound(y, first, turn, TURN_SECONDS[1]) for turn in turns]
        voices = [(i, 0, sec, identity.embed(clip)) for i, (sec, clip) in enumerate(heard)]
        # 2. The turns grouped by voice, and the groups with enough speech in them.
        groups = _group(voices)
        spoken = [sum(b - a for i in g for a, b in turns[i]) / FRAMES for g in groups]
        big = [g for g, s in zip(groups, spoken) if s >= OTHER_SECONDS or s == max(spoken)]
        if len(big) < 2:
            continue
        # 3. Each turn is one of those voices', the most similar one's if it is in no big group,
        #    and so are the frames nearer to it than to any other turn.
        centres = np.stack([_centre([voices[i] for i in g]) for g in big])
        whose = [
            next((n for n, g in enumerate(big) if i in g), int((centres @ voices[i][3]).argmax()))
            for i in range(len(turns))
        ]
        ends = [(before[-1][1] + after[0][0]) // 2 for before, after in zip(turns, turns[1:])]
        whose = np.repeat(whose, np.diff([0, *ends, len(chances)]))
        for n in range(1, len(big)):
            columns.append(np.where(whose == n, chances[:, number], 0)[:, None])
        columns[0] = columns[0].copy()
        columns[0][whose != 0, number] = 0
    return np.concatenate(columns, axis=1)


def _centre(found: list[tuple[int, int, float, np.ndarray]]) -> np.ndarray:
    """The voice of several of the voices `tell_apart` found, each counting for as long as it
    was heard."""
    total = sum(seconds * voice for _, _, seconds, voice in found)
    return total / np.linalg.norm(total)


def _group(found: list[tuple[int, int, float, np.ndarray]]) -> list[list[int]]:
    """Which of the voices found are one person's, as lists of indices. The two most similar
    groups are joined again and again, until none are as alike as SAME_PERSON; two with people
    of the same session in them are never joined."""
    if not found:
        return []
    # 1. How alike every two voices are; -1 for those that can't be the same person.
    session = np.array([f[0] for f in found])
    centres = np.stack([f[3] for f in found])
    totals = centres * np.array([f[2] for f in found])[:, None]
    apart = session[:, None] == session[None, :]
    alike = np.where(apart, -1.0, centres @ centres.T)
    groups = {i: [i] for i in range(len(found))}
    while True:
        # 2. The most similar two; b joins a.
        a, b = np.unravel_index(alike.argmax(), alike.shape)
        if alike[a, b] < SAME_PERSON:
            return list(groups.values())
        groups[a] += groups.pop(b)
        totals[a] += totals[b]
        centres[a] = totals[a] / np.linalg.norm(totals[a])
        # 3. How alike the group is to the others now. b is gone.
        apart[a] |= apart[b]
        apart[b] = True
        apart[:, a], apart[:, b] = apart[a], True
        alike[a] = np.where(apart[a], -1.0, centres @ centres[a])
        alike[:, a] = alike[a]
        alike[b] = alike[:, b] = -1.0


# --- WHO SAID WHAT ---


def _change_cost(before: dict, word: dict) -> float:
    """How much there is against a new person starting with `word`, after the word `before`."""
    gap = word["start"] - before["end"]
    if gap >= PAUSE:
        return CHANGE_AFTER_PAUSE
    if SENTENCE_END.search(before["text"]):
        return CHANGE_AFTER_SENTENCE
    if CLAUSE_END.search(before["text"]) or gap >= SHORT_PAUSE:
        return CHANGE_AFTER_CLAUSE
    return CHANGE_ANYWHERE


def who_said(words: list[dict], speech: Speech) -> list[int | None]:
    """Each word's person, or None where it is nobody that was told apart: the likeliest
    sequence of people for all the words together (the Viterbi algorithm)."""
    if not words:
        return []
    # 1. How well each word's sound fits each person.
    chances = np.stack([speech.during(w["start"], w["end"]).mean(axis=0) for w in words])
    seconds = np.array([min(LONG_WORD, w["end"] - w["start"]) for w in words])
    fits = EVIDENCE * seconds[:, None] * np.log(np.maximum(chances, LEAST_CHANCE))
    # 2. The best score of a sequence that ends with each person, word by word, and who came
    #    before them in it.
    score, before = fits[0], []
    for i in range(1, len(words)):
        best = int(score.argmax())
        changed = score[best] - _change_cost(words[i - 1], words[i])
        before.append(np.where(score >= changed, np.arange(len(score)), best))
        score = np.maximum(score, changed) + fits[i]
    # 3. The best sequence, read back from its end.
    person = int(score.argmax())
    people = [person]
    for came in reversed(before):
        person = int(came[person])
        people.append(person)
    nobody = len(speech.voices)
    return [None if p == nobody else p for p in reversed(people)]


def heard_in(line: list[dict], person: int | None, speech: Speech) -> dict:
    """Who is heard in a line whose words are all `person`'s, as the fields of its row:
    `speaker`, the person, or None if they are hardly heard in it; `heard`, how likely they are
    to be speaking, averaged over its words, 0 to 1; and `overlap`, the same for somebody else
    at the same time."""
    chances = np.concatenate([speech.during(w["start"], w["end"]) for w in line])
    own = len(speech.voices) if person is None else person
    heard = float(chances[:, own].mean())
    overlap = float(np.delete(chances, own, axis=1).max(axis=1, initial=0.0).mean())
    return {
        "speaker": None if heard < HEARD else person,
        "heard": round(heard, 3),
        "overlap": round(overlap, 3),
    }
