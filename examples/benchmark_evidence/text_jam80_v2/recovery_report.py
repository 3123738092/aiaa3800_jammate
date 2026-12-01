"""Export supplementary audio windows for connection-related retests separately."""
from pathlib import Path
import json
import sys
import numpy as np
import soundfile as sf


def write(folder):
    rows=['# 采集中断补测','',
          '原始正式记录仍保存在运行01。这批只复跑取证连接中断的相同题面，每题重新开一场 Jam。全部正式统计遵循第一次尝试，补测单独报告。','',
          '| 场次 | 轮 | 输入 | 结果 | 时间／调性 | 决策／编排 | 试听 |',
          '|---|---:|---|---|---|---|---|']
    for f in sorted(folder.glob('*/trace.json')):
        d=json.loads(f.read_text())
        for s in d['steps']:
            debug=s.get('debug') or {};state=debug.get('jam_state') or {}
            event=(s.get('reply',{}).get('feedback') or {}).get('id')
            record=next((t for t in debug.get('turns',[]) if event and t.get('input_event',{}).get('event_id')==event),{})
            parts=[]
            for file in s.get('audio',[]):
                p=f.parent/file
                if p.suffix=='.pcm':sample=np.fromfile(p,dtype='<i2').reshape(-1,2).astype('float32')/32768
                else:
                    sample,rate=sf.read(p,dtype='float32',always_2d=True);assert rate==48000 and sample.shape[1]==2
                parts.append(sample)
            clip='—'
            if parts:
                dest=f.parent/('turn-'+str(s['turn'])+'.wav');sf.write(dest,np.concatenate(parts),48000,subtype='PCM_16')
                clip=f'[WAV]({f.parent.name}/{dest.name})'
            route=record.get('decision',{}).get('source') or (debug.get('opening') or {}).get('model') or '未标明'
            arranger=(record.get('renderer_input') or {}).get('arrangement','—')
            rows.append('| '+' | '.join(map(str,[f.parent.name,s['turn'],s['text'],s.get('status') or s.get('error','缺证据'),f'{debug.get("bpm","—")} BPM / {debug.get("key") or "—"}',f'{route} / {arranger}',clip]))+' |')
    (folder/'补测记录.md').write_text('\n'.join(rows)+'\n')


if __name__=='__main__':write(Path(sys.argv[1]))
