"""Rebuild an evidence table and per-turn clips without contacting JamMate."""
from pathlib import Path
import argparse,csv,json,html
from collections import Counter
import numpy as np,soundfile as sf
ROOT=Path(__file__).resolve().parent
def summarize(run):
    gold={(r['dialogue'],int(r['轮次'])):r for r in csv.DictReader((ROOT/'rubric.csv').open(encoding='utf-8-sig'))}
    rows=[]
    cache_file=run/'clip_levels.json'
    cache=json.loads(cache_file.read_text()) if cache_file.exists() else {}
    for path in sorted(run.glob('*/trace.json')):
        try: trace=json.loads(path.read_text())
        except json.JSONDecodeError:continue
        for step in trace.get('steps',[]):
            i=step['turn'];cid=path.parent.name
            origin=gold[cid,i];dbg=step.get('debug') or {};event=(step.get('reply',{}).get('feedback') or {}).get('id')
            rec=next((t for t in dbg.get('turns',[]) if event and t.get('input_event',{}).get('event_id')==event),{})
            opening=dbg.get('opening') or {}; curr=dbg.get('current') or {}
            engine=(dbg.get('mrt2_stream') or {}).get('recent_bars',[])
            chosen=step.get('sample_bars',[]);reports=[x for x in engine if x['bar'] in chosen]
            engines=['sampled_drums' if x.get('audio_engine')=='fluidsynth' else 'silence' if x.get('conditioning')=='silence' else 'mrt2' if x.get('first_model_pcm_ms') is not None or x.get('frames',0)>0 and x.get('conditioning') not in ('silence',None) else 'unverified' for x in reports]
            audio=step.get('audio',[]);rate=0;power=None;clip=''
            dest=path.parent/f'turn-{i}.wav'
            cache_key=str(dest.relative_to(run))
            if audio and dest.exists() and cache_key in cache:
                rate,power=cache[cache_key];clip=cache_key
            elif audio:
                data=[]
                for name in audio:
                    p=path.parent/name
                    if p.suffix=='.pcm':
                        arr=np.fromfile(p,dtype='<i2').reshape(-1,2).astype('float32')/32768;sr=48000
                    else:arr,sr=sf.read(p,dtype='float32',always_2d=True)
                    assert arr.shape[1]==2 and sr==48000;data.append(arr);rate=sr
                wave=np.concatenate(data); power=float(np.sqrt(np.mean(wave**2)))
                dest=path.parent/f'turn-{i}.wav'
                if not dest.exists():sf.write(dest,wave,rate,subtype='PCM_16')
                clip=cache_key;cache[cache_key]=(rate,power)
            rows.append(dict(dialogue=cid,turn=i,group=origin['类别'],register=origin['表达'],text=step['text'],goal=origin['验收条件'],
                 status=step.get('status','incomplete'),error=step.get('error',''),session=trace.get('session'),bpm=dbg.get('bpm'),key=dbg.get('key'),
                 progression=dbg.get('progression'),opening_model=opening.get('model') if i==1 else None,decision_route=rec.get('decision',{}).get('source'),
                 arrangement=rec.get('renderer_input',{}).get('arrangement'),arranger_model=(rec.get('arrangement') or {}).get('model'),
                 bars=chosen,engines=engines,all_four_mrt2=len(set(x['bar'] for x in reports))==4 and set(engines)=={'mrt2'},
                 reply=rec.get('feedback',{}).get('message'),sample_rate=rate,rms=power,audio=clip,human_listening='unrated'))
    cache_file.write_text(json.dumps(cache))
    if rows:
        with (run/'逐轮证据.csv').open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,fieldnames=rows[0].keys());w.writeheader();w.writerows(rows)
    done=sum(all(any(r['dialogue']==cid and r['turn']==t and r['status'] in ('played','heard_existing_after_hold') for r in rows) for t in (1,2,3)) for cid in {r['dialogue'] for r in rows})
    counts=Counter(r['status'] for r in rows)
    md=['# 团队 Mac 三轮评测进度','',f'本地已收齐三个观察窗口的会话 {done}/80。通过真实网页提交，按实际路由分组。','','| 会话 | 轮次 | 输入 | 播放情况 | BPM | 调性 | 决策 | 编排 | 试听 |','|---|---:|---|---|---:|---|---|---|---|']
    for r in rows:
        audio='[四小节]('+r['audio']+')' if r['audio'] else '缺失'
        md.append('| '+' | '.join(str(x or '—').replace('|','／').replace('\n',' ') for x in [r['dialogue'],r['turn'],r['text'],r['status'],r['bpm'],r['key'],r['opening_model'] if r['turn']==1 else r['decision_route'],r['arrangement'],audio])+' |')
    md.extend(['','played 表示采集到确认播放的片段。heard_existing_after_hold 表示指令留置、后续听到原演奏。两者都要另对照目标评分。'])
    (run/'运行进度.md').write_text('\n'.join(md)+'\n')
    manifest={}
    for r in rows:
        manifest.setdefault(r['dialogue'],[]).append({k:r[k] for k in ('dialogue','turn','text','goal','audio')})
    (run/'三轮试听.html').write_text((ROOT/'试听模板.html').read_text().replace('=MANIFEST,','= '+json.dumps(manifest,ensure_ascii=False)+','))
    from facts import audit
    from score_notes import noteaudit
    from intent_ledger import build
    from scorecard import compile_card
    from report import render
    audit(run);noteaudit(run);build(run);compile_card(run);render(run)
    print(done,'complete dialogues;',len(rows),'turn records;',dict(counts))
if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('run',type=Path);summarize(a.parse_args().run)
