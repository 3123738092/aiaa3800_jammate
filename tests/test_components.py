import numpy as np

from jammate.music import Note
from jammate.render.components import ComponentRenderer, InstrumentSamples


class StubSoundFont:
    programs = {33: "Fingered Bass", 4: "Electric Piano"}

    def render_all(self, notes, bpm, rate, *, total_s, timbres):
        return np.full(round(total_s * rate), .04 * len(notes), dtype=np.float32)


def test_sibling_stem_has_exact_same_pcm_across_addition(tmp_path):
    bank_path = tmp_path / "bass.npz"
    source_id = "1" * 64
    np.savez(bank_path, program=33, sample_rate=22050, source_pcm_sha256=source_id,
             pitch_36=np.full((2, 3000, 2), .08, dtype=np.float32))
    renderer = ComponentRenderer(StubSoundFont(), (InstrumentSamples(bank_path),))
    drums = (Note(36, 0, .25, 100, "drums"), Note(38, 1, .25, 95, "drums"))
    notes = (*drums, Note(36, 0, .25, 90, "bass"), Note(44, 1, .25, 90, "bass"))
    _, before = renderer.render(drums, drums, 96, 22050, 2.5, {"keys": 4, "bass": 33})
    mix, after = renderer.render(notes, notes, 96, 22050, 2.5, {"keys": 4, "bass": 33})
    assert mix.shape == (55125, 2)
    assert after[1] == before[0]
    assert after[0]["sources"] == [
        {"engine": "mrt2_sample", "source_pcm_sha256": source_id, "notes": 1},
        {"engine": "fluidsynth", "notes": 1},
    ]
