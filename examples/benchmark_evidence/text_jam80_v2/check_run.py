"""Validate session isolation, captured audio lineage, and listener clips from disk."""
import csv
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
import numpy as np
import soundfile as sf


def verify(run, partial=False):
    root=run.parent
    for line in (root/'题库指纹.sha256').read_text().splitlines():
        digest,rel=line.split(maxsplit=1)
        assert hashlib.sha256((root/rel).read_bytes()).hexdigest()==digest, rel
    prompts={d['id']:d['turns'] for d in map(json.loads,(root/'dialogues.jsonl').read_text().splitlines())}
    stats=Counter()
    sessions=set()
    integrity=[]
    for cid, texts in prompts.items():
        case=run/cid
        f=case/'trace.json'
        if not f.exists():continue
        trace=json.loads(f.read_text())
        stats['traces']+=1
        sid=trace['session']
        if sid:
            assert sid not in sessions,cid
            sessions.add(sid)
        claimed=set()
        for s in trace['steps']:
            n=s['turn']
            assert texts[n-1]==s['text']
            if not s.get('audio'):continue
            assert s['debug']['jam_state']['session_id']==sid
            ix=s['sample_bars']
            assert len(ix)==4 and ix==list(range(ix[0],ix[0]+4)) and not set(ix)&claimed,(cid,n,ix,claimed)
            claimed.update(ix)
            wav=case/f'turn-{n}.wav'
            if partial and not wav.exists():
                stats['awaiting_wav']+=1
                continue
            wav_info=sf.info(wav);assert wav_info.format=='WAV' and wav_info.samplerate==48000 and wav_info.channels==2
            wave,sr=sf.read(wav,dtype='float32',always_2d=True);cursor=0;err=0.
            for k,filename in zip(ix,s['audio'],strict=True):
                assert trace.get('captured_bars',{}).get(str(k),filename)==filename
                src=case/filename;assert int(src.stem.removeprefix('bar_'))==k
                if src.suffix=='.pcm':
                    block=np.fromfile(src,dtype='<i2').reshape(-1,2).astype('float32')/32768
                else:
                    block,src_rate=sf.read(src,dtype='float32',always_2d=True);assert src_rate==sr and block.shape[1]==2
                count=len(block);assert 0<count<=len(wave)-cursor
                diff=np.abs(np.clip(block,-1,32767/32768)-wave[cursor:cursor+count])
                err=max(err,float(np.max(diff)))
                cursor+=count
            assert cursor==len(wave) and err<=1/32768+1e-6,(cid,n,cursor,len(wave),err)
            peak=float(np.max(np.abs(wave)));power=float(np.sqrt(np.mean(wave**2)))
            if not peak:stats['zero_signal']+=1
            stats['verified_wav']+=1
            integrity.append([cid,n,' '.join(map(str,ix)),len(wave),round(len(wave)/sr,4),round(peak,6),round(power,6),err])
    with (run/'音频来源验证.csv').open('w',encoding='utf-8-sig',newline='') as fout:
        w=csv.writer(fout);w.writerow(['场次','轮次','流式小节索引','双声道帧数','秒','峰值','均方根','与源解码最大幅差']);w.writerows(integrity)
    return {**stats,'unique_sessions':len(sessions)}


if __name__=='__main__':
    print(verify(Path(sys.argv[1]), '--partial' in sys.argv[2:]))
