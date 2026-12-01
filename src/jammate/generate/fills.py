"""Short, additive percussion fills on the active musical clock."""

from jammate.music import Note


def add_drum_fill(notes, state, bar, strength):
    end = (bar + 1) * state.beats_per_bar
    # In compound meter the final beat divides in three.
    tails = ((2 / 3, 47), (1 / 3, 45)) if state.beats_per_bar == 2 else ((.75, 50), (.5, 47), (.25, 45))
    occupied = {(note.start, note.pitch) for note in notes if note.instrument == "drums"}
    level = state.layer("drums").level
    accents = tuple(Note(pitch, end - distance, min(.13, distance),
                         max(1, min(127, round((40 + 10 * strength + i * 6) * level / .5))), "drums")
                    for i, (distance, pitch) in enumerate(tails)
                    if (end - distance, pitch) not in occupied)
    return tuple(sorted((*notes, *accents), key=lambda note: (note.start, note.instrument, note.pitch)))
