"""Render independent score parts and preserve their identities through mixing."""

from collections import defaultdict
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
import re

import numpy as np
from scipy.signal import resample_poly

from jammate.render.midi_out import midi_program


class InstrumentSamples:
    """An authored bank of dry articulations for one GM instrument."""

    def __init__(self, path, *, tuning_limit=2):
        self.tuning_limit = tuning_limit
        with np.load(Path(path), allow_pickle=False) as data:
            self.program = int(data["program"])
            self.rate = int(data["sample_rate"])
            self.source = str(data["source_pcm_sha256"])
            self.voices = {int(name[6:]): data[name].astype(np.float32)
                           for name in data.files if name.startswith("pitch_")}
        if (not 0 <= self.program <= 127 or not 8000 <= self.rate <= 96000
                or not re.fullmatch(r"[a-f0-9]{64}", self.source) or not self.voices):
            raise ValueError("Invalid component sample bank.")
        if any(not 0 <= pitch <= 127 or audio.ndim != 3 or audio.shape[2] != 2
               or audio.shape[0] < 1 or not 64 <= audio.shape[1] <= self.rate * 2
               or not np.isfinite(audio).all() or np.max(np.abs(audio)) > 1
               for pitch, audio in self.voices.items()):
            raise ValueError("Invalid articulation in component sample bank.")

    def render(self, notes, bpm, rate, frames):
        output = np.zeros((frames, 2), dtype=np.float32)
        missing = []
        for index, note in enumerate(notes):
            root = min(self.voices, key=lambda pitch: abs(pitch - note.pitch))
            if abs(root - note.pitch) > self.tuning_limit:
                missing.append(note)
                continue
            take = self.voices[root][index % len(self.voices[root])]
            ratio = Fraction(rate / self.rate * 2 ** ((root - note.pitch) / 12)).limit_denominator(300)
            voice = resample_poly(take, ratio.numerator, ratio.denominator, axis=0)
            start = round(note.start * 60 / bpm * rate)
            release = round(note.duration * 60 / bpm * rate)
            size = min(len(voice), frames - start, release + round(.075 * rate))
            if size <= 0:
                continue
            signal = voice[:size].copy()
            fade = min(size, round(.045 * rate))
            signal[-fade:] *= np.linspace(1, 0, fade, dtype=np.float32)[:, None]
            output[start:start + size] += signal * np.float32(.42 * note.velocity / 80)
        return output, tuple(missing)


class ComponentRenderer:
    """Use one score part per render. A sibling part can't change its PCM."""

    def __init__(self, soundfont, banks=()):
        self.soundfont = soundfont
        self.banks = {bank.program: bank for bank in banks}

    def render(self, source, notes, bpm, rate, duration, timbres, *, phrases=None, bar=0):
        frames = round(duration * rate)
        mix = np.zeros((frames, 2), dtype=np.float32)
        parts = defaultdict(list)
        for original, note in zip(source, notes, strict=True):
            parts[(original.instrument, note.instrument)].append(note)
        report = []
        for (role, instrument), events in sorted(parts.items()):
            notes = unresolved = tuple(events)
            program = None if instrument == "drums" else midi_program(instrument, timbres)
            bank = self.banks.get(program)
            lane = np.zeros_like(mix)
            sources = []
            phrase = phrases.get(role) if phrases else None
            if phrase is not None and (rendered := phrase.bar(notes, program, bar, bpm, frames)) is not None:
                lane, take = rendered
                sources.append(take)
                unresolved = ()
            elif bank:
                lane, unresolved = bank.render(notes, bpm, rate, frames)
                if len(unresolved) < len(notes):
                    sources.append({"engine": "mrt2_sample", "source_pcm_sha256": bank.source,
                                    "notes": len(notes) - len(unresolved)})
            if unresolved:
                wave = self.soundfont.render_all(unresolved, bpm, rate, total_s=duration, timbres=timbres)
                lane += wave[:, None]
                sources.append({"engine": "fluidsynth", "notes": len(unresolved)})
            mix += lane * np.float32(.65)
            report.append({"score_part": role, "instrument": instrument, "engine": sources[0]["engine"],
                           "program": program, "timbre": self.soundfont.programs.get(program),
                           "notes": len(notes), "sources": sources,
                           "pcm_sha256": sha256(lane.astype("<f4", copy=False).tobytes()).hexdigest()})
        return np.clip(mix, -1, 1), report
