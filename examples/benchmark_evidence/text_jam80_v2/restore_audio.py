"""Extract original Studio stream fragments and reconstruct the recorded four-bar WAVs."""
import argparse
import hashlib
import json
import re
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parent
RUNS = ('运行01', '采集中断补测', '不可判五场复跑_20261201_120801')


def restore(archive):
    wanted = (ROOT/'audio.sha256').read_text().split()[0]
    with archive.open('rb') as stream:
        actual = hashlib.file_digest(stream, 'sha256').hexdigest()
    if actual != wanted:
        raise ValueError('Audio archive SHA-256 mismatch.')
    with ZipFile(archive) as bundle:
        for name in bundle.namelist():
            parts = name.split('/')
            if (len(parts) != 3 or parts[0] not in RUNS or not re.fullmatch(r'[RHIX]\d{2}-[NP]', parts[1])
                    or not re.fullmatch(r'bar_\d+\.ogg', parts[2])):
                raise ValueError(f'Unexpected archive entry {name!r}')
            target = ROOT / name
            data = bundle.read(name)
            if target.exists():
                if target.read_bytes() != data:
                    raise ValueError(f'Existing stream fragment differs: {name}')
            else:
                target.write_bytes(data)
    windows = 0
    for run in RUNS:
        for trace in sorted((ROOT / run).glob('*/trace.json')):
            for step in json.loads(trace.read_text(encoding='utf-8'))['steps']:
                sources = step.get('audio', [])
                if not sources:
                    continue
                chunks = []
                assert len(sources) == 4
                for name in sources:
                    samples, rate = sf.read(trace.parent / name, dtype='float32', always_2d=True)
                    assert rate == 48000 and samples.shape[1] == 2
                    chunks.append(samples)
                audio = np.concatenate(chunks)
                wav = trace.parent / f"turn-{step['turn']}.wav"
                if wav.exists():
                    current, rate = sf.read(wav, dtype='float32', always_2d=True)
                    expected = np.clip(audio, -1., 32767 / 32768)
                    if rate != 48000 or current.shape != audio.shape or not np.allclose(current, expected, atol=1/32768+1e-7, rtol=0):
                        raise ValueError(f'Existing WAV differs: {wav.relative_to(ROOT)}')
                else:
                    sf.write(wav, audio, 48000, subtype='PCM_16')
                windows += 1
    print(f'{windows} verified four-bar WAVs across three recorded runs.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    restore(parser.parse_args().archive)
