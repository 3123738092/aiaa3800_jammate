"""Generate one scoped phrase off the playback thread and admit it by score."""
from dataclasses import dataclass
from hashlib import sha256
from math import ceil
from fractions import Fraction
from time import perf_counter

import numpy as np
from scipy.signal import resample_poly

from jammate.render.midi_out import midi_program
from jammate.render.synth import SR


TIMBRES = {
    24: "natural nylon string acoustic guitar, gentle fingerpicking",
    27: "clean electric guitar, natural picked attack and string decay",
    33: "fingerstyle electric bass, rounded and clear plucked notes",
}
RATE = 48_000


def signature(notes):
    return tuple(sorted((note.pitch, round(note.start, 4), round(note.duration, 4), note.velocity)
                        for note in notes))


def verified_notes(audio, notes, bpm):
    """Check intended pitches near their scheduled attacks before mixing a take."""
    hits = 0
    for note in notes:
        start = round(note.start * 60 / bpm * RATE)
        length = min(round(note.duration * 60 / bpm * RATE), RATE // 4)
        signal = audio[start + 960:start + length].mean(axis=1)
        if len(signal) < 2048 or np.sqrt(np.mean(signal ** 2)) < .001:
            continue
        spectrum = np.abs(np.fft.rfft(signal * np.hanning(len(signal)), n=16384))
        frequency = 440 * 2 ** ((note.pitch - 69) / 12)
        center = round(frequency * 16384 / RATE)
        lo, hi = max(1, center - 2), center + 3
        peak = spectrum[lo:hi].max()
        local = spectrum[max(1, round(center * .8)):round(center * 1.25) + 1].max()
        hits += peak >= max(local * .56, spectrum.max() * .09)
    return int(hits)


def generate_notes(program, bpm, beats, bars, notes, model, cancelled):
    from mrt2_demo.browser_stream import _load_stream_model, _mlx_worker
    from mrt2_demo.inference import FRAME_SAMPLES, PITCH_KEY, STYLE_KEY, encode_style, generate_frame

    def render():
        started = perf_counter()
        engine = _load_stream_model(model)
        prompt = (f"solo {TIMBRES[program]}, {bpm:g} BPM, {beats} beats per bar, "
                  "unaccompanied, clearly separated attacks, no drums or other instruments")
        style = encode_style(engine, prompt)
        span = round(bars * beats * 60 / bpm * RATE)
        grid = np.zeros((ceil(span / FRAME_SAMPLES), 128), dtype=np.int32)
        for item in notes:
            at = min(len(grid) - 1, round(item.start * 60 / bpm * RATE / FRAME_SAMPLES))
            end = ceil(item.end * 60 / bpm * RATE / FRAME_SAMPLES)
            grid[at:end, item.pitch] = 1
            grid[at, item.pitch] = 2
        audio, state = [], None
        for index, frame in enumerate(grid):
            if index % 8 == 0 and cancelled():
                raise RuntimeError("The scoped phrase was cancelled.")
            samples, state = generate_frame(engine, {STYLE_KEY: style, PITCH_KEY: frame.tolist()}, state)
            audio.append(samples)
        pcm = np.concatenate(audio)[:span].astype(np.float32)
        hits = verified_notes(pcm, notes, bpm)
        audit = {"model": model, "prompt": prompt, "conditioning": "one_instrument_pitch_only",
                 "notes": len(notes), "pitch_hits": hits, "seconds": round(perf_counter() - started, 2),
                 "source_pcm_sha256": sha256(pcm.astype("<f4", copy=False).tobytes()).hexdigest()}
        if hits < ceil(.8 * len(notes)):
            return None, audit
        # Keep headroom for the existing mix, and release at this phrase's loop join.
        rms = float(np.sqrt(np.mean(pcm ** 2)))
        pcm *= min(.45, .07 / max(.001, rms))
        pcm[:480] *= np.linspace(0, 1, 480, dtype=np.float32)[:, None]
        pcm[-1920:] *= np.linspace(1, 0, 1920, dtype=np.float32)[:, None]
        ratio = Fraction(SR, RATE)
        lane = resample_poly(pcm, ratio.numerator, ratio.denominator, axis=0)
        return lane.astype(np.float32, copy=False), audit

    return _mlx_worker.submit(render).result()


@dataclass
class Phrase:
    program: int
    origin: int
    bpm: float
    beats: int
    signatures: tuple
    future: object
    started: bool = False

    def status(self):
        if not self.future.done():
            return {"status": "generating"}
        if self.future.cancelled():
            return {"status": "cancelled"}
        try:
            pcm, audit = self.future.result()
        except (RuntimeError, OSError, ValueError, ImportError) as error:
            return {"status": "failed", "error": str(error)[:200]}
        return {"status": "rendered" if self.started else "ready" if pcm is not None else "rejected", **audit}

    def bar(self, notes, program, index, bpm, frames):
        offset = (index - self.origin) % len(self.signatures)
        if (index < self.origin or program != self.program or bpm != self.bpm
                or (not self.started and offset != 0)
                or self.signatures[offset] != signature(notes) or not self.future.done() or self.future.cancelled()):
            return None
        try:
            pcm, audit = self.future.result()
        except (RuntimeError, OSError, ValueError, ImportError):
            return None
        if pcm is None:
            return None
        start = round(offset * self.beats * 60 / bpm * SR)
        end = round((offset + 1) * self.beats * 60 / bpm * SR)
        lane = np.zeros((frames, 2), dtype=np.float32)
        clip = pcm[start:end]
        lane[:len(clip)] = clip
        self.started = True
        return lane, {"engine": "mrt2_phrase", **audit}


def prepare_phrases(preview, scopes, timbres, workers, model, cancelled, *, lead_voice=None):
    timing, state = preview[0].timing, preview[0].state
    bpm, beats, origin = timing.tempo_bpm, state.beats_per_bar, timing.bar_index
    if not 50 <= bpm <= 180 or len(preview) * beats * 60 / bpm > 18:
        return {}
    prepared = {}
    for role in sorted(scopes):
        if not any(note.instrument == role for note in preview[0].notes):
            continue
        program = midi_program(lead_voice if role == "lead" and lead_voice else role, timbres)
        if program not in TIMBRES:
            continue
        bars = [tuple(note.shifted(-(origin + index) * beats) for note in bar.notes if note.instrument == role)
                for index, bar in enumerate(preview)]
        notes = tuple(note.shifted(index * beats) for index, bar in enumerate(bars) for note in bar)
        if not 2 <= len(notes) <= 48 or any(note.pitch < 24 for note in notes):
            continue
        future = workers.submit(generate_notes, program, bpm, beats, len(bars), notes, model, cancelled)
        prepared[role] = Phrase(program, origin, bpm, beats, tuple(map(signature, bars)), future)
    return prepared
