"""Call-and-response: answer the user's motif, or throw a new one at them.

This is the core of the "I throw something, the AI catches it and throws
something back" loop. Answers are classic motivic transformations (echo,
sequence, inversion, retrograde, rhythmic displacement), snapped to the
current key, kept in a singable register and resolved onto the tonic chord
so the user hears a clear end of the AI's turn.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, replace
from math import ceil

from jammate.generate.harmony import triad
from jammate.music import BEATS_PER_BAR, Key, Note

LEAD_LOW, LEAD_HIGH = 60, 84
TRANSFORMS = ("echo", "sequence", "inversion", "retrograde", "displace")
_SEQUENCE_STEPS = (2, -2, 3)
_DISPLACE_BEATS = 0.5
_LEAD_VELOCITY = 92
# (start, duration) templates for AI-initiated motifs; each fits one 4/4 bar.
_RHYTHMS = (
    ((0.0, 1.0), (1.0, 0.5), (1.5, 0.5), (2.0, 2.0)),
    ((0.0, 0.5), (0.5, 0.5), (1.0, 1.0), (2.0, 0.5), (2.5, 0.5), (3.0, 1.0)),
    ((0.0, 1.5), (1.5, 0.5), (2.0, 2.0)),
    ((0.0, 0.5), (0.5, 0.5), (1.0, 1.5), (3.0, 1.0)),
)
_WALK_STEPS = (-2, -1, 1, 1, 2)


@dataclass(frozen=True)
class Answer:
    notes: tuple[Note, ...]
    transform: str


def normalize(motif: tuple[Note, ...]) -> tuple[Note, ...]:
    """Sort by onset and move the first note to beat 0."""
    if not motif:
        return ()
    ordered = sorted(motif, key=lambda n: (n.start, n.pitch))
    origin = ordered[0].start
    return tuple(n.shifted(-origin) for n in ordered)


def _fold(pitch: int, low: int, high: int) -> int:
    while pitch < low:
        pitch += 12
    while pitch > high:
        pitch -= 12
    return pitch


def fit_register(pitches: list[int], low: int = LEAD_LOW, high: int = LEAD_HIGH) -> list[int]:
    """Shift by whole octaves to keep notes in range, preferring no shift."""

    def outside(ps: list[int]) -> int:
        return sum(1 for p in ps if p < low or p > high)

    octave = min(range(-3, 4), key=lambda k: (outside([p + 12 * k for p in pitches]), abs(k)))
    return [_fold(p + 12 * octave, low, high) for p in pitches]


def _resolve(pitch: int, key: Key, low: int = LEAD_LOW, high: int = LEAD_HIGH) -> int:
    targets = set(triad(key, 0).pcs)
    candidates = [p for p in range(low, high + 1) if p % 12 in targets]
    return min(candidates, key=lambda p: (abs(p - pitch), p))


def _finish(rhythm: list[tuple[float, float]], pitches: list[int], key: Key,
            low: int = LEAD_LOW, high: int = LEAD_HIGH) -> tuple[Note, ...]:
    in_key = fit_register([key.snap(p) for p in pitches], low, high)
    in_key[-1] = _resolve(in_key[-1], key, low, high)
    notes: list[Note] = []
    last_by_pitch: dict[int, int] = {}
    for pitch, (start, duration) in zip(in_key, rhythm):
        index = last_by_pitch.get(pitch)
        if index is not None and start < notes[index].end - 1e-9:
            # Different source pitches can land on the same key tone. Keep
            # one sustain so a note-off cannot cut the other voice in MIDI.
            previous = notes[index]
            notes[index] = replace(previous, duration=max(previous.end, start + duration) - previous.start)
        else:
            last_by_pitch[pitch] = len(notes)
            notes.append(Note(pitch, start, duration, velocity=_LEAD_VELOCITY, instrument="lead"))
    return tuple(notes)


def _displace(rhythm: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Hold the first note longer and push the rest off the beat."""
    span = max(start + dur for start, dur in rhythm)
    shifted = [(rhythm[0][0], rhythm[0][1] + _DISPLACE_BEATS)]
    shifted += [(start + _DISPLACE_BEATS, dur) for start, dur in rhythm[1:]]
    kept = [(start, min(dur, span - start)) for start, dur in shifted if start < span]
    return kept


def _transform_pitches(name: str, pitches: list[int], key: Key, rng: random.Random) -> list[int]:
    if name in ("echo", "displace"):
        return list(pitches)
    if name == "sequence":
        step = rng.choice(_SEQUENCE_STEPS)
        return [key.transpose_diatonic(p, step) for p in pitches]
    if name == "inversion":
        pivot = key.to_index(pitches[0])
        return [key.from_index(2 * pivot - key.to_index(p)) for p in pitches]
    if name == "retrograde":
        return list(reversed(pitches))
    raise ValueError(f"unknown transform {name!r}; expected one of {TRANSFORMS}")


def _build(name: str, notes: tuple[Note, ...], key: Key, rng: random.Random,
           low: int = LEAD_LOW, high: int = LEAD_HIGH) -> Answer:
    pitches = _transform_pitches(name, [n.pitch for n in notes], key, rng)
    rhythm = [(n.start, n.duration) for n in notes]
    if name == "displace":
        rhythm = _displace(rhythm)
        pitches = pitches[: len(rhythm)]
    return Answer(_finish(rhythm, pitches, key, low, high), name)


def _pitch_classes(notes: tuple[Note, ...]) -> list[int]:
    return [n.pitch % 12 for n in notes]


def answer_motif(
    motif: tuple[Note, ...], key: Key, rng: random.Random, transform: str | None = None
) -> Answer:
    """Answer with `transform`, or with a random one that is not a plain copy.

    A random answer must change the melody (pitch classes), otherwise e.g. the
    retrograde of a palindrome sounds like the AI just repeating the user.
    """
    notes = normalize(motif)
    if not notes:
        return Answer((), "none")
    if transform is not None:
        return _build(transform, notes, key, rng)
    heard = _pitch_classes(notes)
    candidates = [name for name in TRANSFORMS if name != "echo"]
    rng.shuffle(candidates)
    for name in candidates:
        answer = _build(name, notes, key, rng)
        if name == "displace" and len(answer.notes) < len(notes):
            continue
        if _pitch_classes(answer.notes) != heard:
            return answer
    return _build("echo", notes, key, rng)


def rephrase_motif(motif: tuple[Note, ...]) -> tuple[Note, ...]:
    """Move rhythmic accents within the phrase while keeping its original pitches."""
    notes = normalize(motif)
    if not notes:
        return ()
    if notes[-1].start == 0:
        # A single attack can answer with a shorter articulation.
        return tuple(replace(note, duration=note.duration * .75, instrument="lead") for note in notes)
    span = max(note.end for note in notes)
    amount = min(.5, .5 / span)  # Delay the middle of the phrase by at most a quarter beat.

    def shift(beat: float) -> float:
        return beat + amount * min(beat, span - beat)

    # The same timing change applies to each onset and release, preserving
    # chord voices, repeated attacks and the order of all rests.
    return tuple(replace(note, start=shift(note.start), duration=shift(note.end) - shift(note.start),
                         instrument="lead") for note in notes)


def reply_on_grid(motif: tuple[Note, ...], beats_per_bar: int, key: Key | None = None,
                  chord_tones: tuple[int, ...] = ()) -> tuple[Note, ...]:
    """Play one short motif from the clearest attacks in a sung phrase."""
    notes = normalize(motif)
    durable = tuple(note for note in notes if note.duration >= .18)
    source = durable if len({note.pitch for note in durable}) >= 2 else notes
    attacks = []
    for note in source:
        # Merge detections too close to be separate sung attacks. Keep the
        # longer note when a transition was detected as an extra pitch.
        if attacks and note.start - attacks[-1].start < .18:
            if note.duration > attacks[-1].duration:
                attacks[-1] = note
        else:
            attacks.append(note)
    if len({note.pitch for note in attacks}) < 2 or beats_per_bar < 2:
        return ()
    selected = attacks[:4]
    if len({note.pitch for note in selected}) < 2:
        selected[-1] = next(note for note in attacks[4:] if note.pitch != selected[0].pitch)

    subdivision = 1 / (3 if beats_per_bar == 2 else 2)
    available = round(beats_per_bar / subdivision)
    elapsed = selected[-1].start - selected[0].start
    scale = min(1., (available - 2) * subdivision / elapsed)
    starts = []
    for i, note in enumerate(selected):
        wanted = round((note.start - selected[0].start) * scale / subdivision)
        earliest = starts[-1] + 1 if starts else 0
        starts.append(min(available - len(selected) + i - 1, max(earliest, wanted)))
    pitches = fit_register([key.snap(note.pitch) if key else note.pitch for note in selected], 55, 79)
    if chord_tones:
        guide = tuple(p for p in range(55, 80) if p % 12 in chord_tones)
        pitches[-1] = min(guide, key=lambda pitch: (abs(pitch - pitches[-1]), pitch))
    return tuple(Note(pitch, start * subdivision,
                      min(max(subdivision * .6, note.duration * scale), (end - start) * subdivision * .85),
                      _LEAD_VELOCITY, "lead")
                 for pitch, note, start, end in zip(pitches, selected, starts, (*starts[1:], available), strict=True))


def split_motif_opening(motif: tuple[Note, ...], onsets: int) -> tuple[tuple[Note, ...], tuple[Note, ...]]:
    """Split after the requested attacks, keeping chord voices together."""
    ordered = tuple(sorted(motif, key=lambda note: (note.start, note.pitch)))
    starts = sorted({note.start for note in ordered})
    if not 0 < onsets <= len(starts):
        raise ValueError("not enough onsets to preserve the requested opening")
    end = starts[onsets - 1]
    return (tuple(note for note in ordered if note.start <= end),
            tuple(note for note in ordered if note.start > end))


def develop_motif_opening(motif: tuple[Note, ...], key: Key | None, rng: random.Random,
                          *, keep_onsets: int, end_beat: float) -> tuple[Note, ...]:
    opening, suffix = split_motif_opening(motif, keep_onsets)
    # Leave held notes in the protected opening intact. Start the response after them.
    start = max(max(note.end for note in opening), suffix[0].start if suffix else 0.)
    if start >= end_beat:
        raise ValueError("the plan leaves no time to develop the melody after its opening")
    source = suffix or opening
    original = normalize(source)
    tail = answer_motif(source, key, rng).notes if key else rephrase_motif(source)
    if [(n.pitch, n.start, n.duration) for n in tail] == [(n.pitch, n.start, n.duration) for n in original]:
        tail = rephrase_motif(source)
    # Retain the original phrase length where it leaves room for a response.
    original_end = max(note.end for note in motif)
    limit = min(end_beat, original_end) if original_end > start else end_beat
    scale = min(1., (limit - start) / max(note.end for note in tail))
    protected = tuple(replace(note, instrument="lead") for note in opening)
    developed = tuple(replace(note, start=start + note.start * scale, duration=note.duration * scale)
                      for note in tail)
    return protected + developed


def continue_motif(motif: tuple[Note, ...], key: Key, *,
                   low: int = LEAD_LOW, high: int = LEAD_HIGH) -> tuple[Note, ...]:
    """Develop a short ending from the last few notes of a recognized melody."""
    phrase = sorted(motif, key=lambda note: (note.start, note.pitch))
    start = ceil(max(note.end for note in phrase) * 2) / 2
    tail = normalize(tuple(phrase[-4:]))
    span = max(note.end for note in tail)
    scale = min(1., BEATS_PER_BAR / span)
    tail = tuple(replace(note, start=note.start * scale, duration=note.duration * scale) for note in tail)
    answer = _build("sequence", tail, key, random.Random(0), low, high)
    return tuple(note.shifted(start) for note in answer.notes)


def initiate_motif(key: Key, rng: random.Random) -> tuple[Note, ...]:
    """A short, stepwise motif starting on a tonic-chord tone: easy to sing back."""
    rhythm = list(rng.choice(_RHYTHMS))
    tonic_pitch = LEAD_LOW + (key.tonic - LEAD_LOW) % 12
    index = key.to_index(tonic_pitch) + rng.choice((0, 2, 4))
    pitches = []
    for _ in rhythm:
        pitches.append(key.from_index(index))
        step = rng.choice(_WALK_STEPS)
        if not LEAD_LOW <= key.from_index(index + step) <= LEAD_HIGH - 3:
            step = -step
        index += step
    return _finish(rhythm, pitches, key)


def bossa_motif(key: Key, beats_per_bar: int) -> tuple[Note, ...]:
    """Two syncopated measures around the tonic triad and passing tones."""
    tonic = 60 + key.tonic
    origin = key.to_index(tonic)
    offsets = (0.0, .25, .4375, .6875, .875, 1.125, 1.375, 1.625)
    degrees = (0, 2, 4, 3, 2, 4, 1, 0)
    return tuple(Note(key.from_index(origin + degree), phase * beats_per_bar,
                      (.11 if i % 3 else .16) * beats_per_bar, 72 + 8 * (i % 3 == 0), "lead")
                 for i, (phase, degree) in enumerate(zip(offsets, degrees)))
