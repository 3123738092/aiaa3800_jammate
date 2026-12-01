"""Describe periodicity in real audio for the three fixed-BPM tasks; use no score as input."""
import csv
import sys
from pathlib import Path
import numpy as np
import soundfile as sf
from scipy.ndimage import uniform_filter1d
from scipy.signal import find_peaks, resample_poly, stft

TARGETS={'R02':(90,108,100),'X01':(96,108,108),'X10':(100,112,100)}
HOP=60
RATE=12000


def candidates(wave, sr):
    if wave.ndim==2:wave=wave.mean(axis=1)
    if not np.any(wave):return []
    if sr!=RATE:
        common=np.gcd(sr,RATE)
        wave=resample_poly(wave,RATE//common,sr//common)
    freq,_,spec=stft(wave,fs=RATE,nperseg=512,noverlap=512-HOP,padded=False,boundary=None)
    spec=np.abs(spec[(freq>=45)&(freq<=5500)])
    # Limit dominance by individual frequency bands, then keep new attacks.
    norm=np.maximum(spec.mean(axis=1,keepdims=True),1e-5)
    onset=np.maximum(0,np.diff(np.log1p(spec/norm),axis=1)).mean(axis=0)
    onset=onset-uniform_filter1d(onset,61,mode='nearest')
    lags=np.arange(67,251)
    correlations=[]
    for lag in lags:
        a,b=onset[:-lag],onset[lag:]
        denom=np.sqrt(np.dot(a,a)*np.dot(b,b))
        correlations.append(float(np.dot(a,b)/denom) if denom>0 else 0.)
    corr=np.array(correlations)
    peaks=find_peaks(corr,distance=3)[0]
    peaks=sorted(peaks,key=lambda ix:-corr[ix])
    return [(round(float(60*RATE/(HOP*lags[ix])),2),round(float(corr[ix]),4)) for ix in peaks[:3] if corr[ix]>0]


def evaluate(run):
    results=[]
    for pair,seq in TARGETS.items():
        for style in ('P','N'):
            cid=f'{pair}-{style}'
            for turn,target in enumerate(seq,1):
                clip=run/cid/f'turn-{turn}.wav'
                if not clip.exists():continue
                wave,sr=sf.read(clip,dtype='float32',always_2d=True)
                peaks=candidates(wave,sr)
                main=peaks[0][0] if peaks else None
                results.append([cid,turn,target,main,peaks[0][1] if peaks else None,
                                str(peaks),round(main-target,1) if main is not None else None])
    with (run/'音频脉冲估计.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f);w.writerow(['场次','轮次','题面目标BPM','音频最强候选BPM','归一化起音相关','前三个候选与相关','最强候选减目标']);w.writerows(results)
    return results


if __name__=='__main__':
    if sys.argv[1]=='--self-test':
        for bpm in [90,96,100,108,112]:
            x=np.zeros(int(RATE*10),dtype='float32')
            pulse=np.sin(2*np.pi*480*np.arange(500)/RATE)*np.hanning(500)
            for start in np.arange(0,len(x)-len(pulse),RATE*60/bpm):x[round(start):round(start)+len(pulse)]+=pulse
            found=candidates(x,RATE)
            assert any(abs(number-bpm)<1.2 for number,val in found[:3]),(bpm,found)
            print(bpm,found)
    else:
        print('Audio windows:',len(evaluate(Path(sys.argv[1]))))
