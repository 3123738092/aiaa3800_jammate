"""Read actually observed playback bars; make missing observations explicit."""
import csv,json,sys
from pathlib import Path
from collections import defaultdict
from facts import family
def measured(step):
    dbg=step.get('debug') or {};op=dbg.get('opening') or {}
    expected=step.get('sample_bars',[]); bars=dict(step.get('observed_score_bars',{}))
    cur=dbg.get('current') or {}
    if 'bar_index' in cur:bars[str(cur['bar_index'])]=cur
    result=[]
    for idx in expected:
        b=bars.get(str(idx))
        if b is None:result.append(None); continue
        notes=defaultdict(list)
        for n in b['notes']:
            voice=family(n['instrument'],op)
            notes[voice].append(n)
            if voice in ('piano','epiano','keyboard'):notes['keys'].append(n)
        result.append(dict(notes))
    return result
def sequence(ns):
    return sorted(set((round(n['start'],3),n['pitch']) for n in ns))
def onsets(ns):
    return sorted(set(round(n['start'],3) for n in ns))
def noteaudit(run):
    records=[]
    for path in sorted(run.glob('*/trace.json')):
        try:tr=json.loads(path.read_text())
        except json.JSONDecodeError:continue
        pair=path.parent.name.split('-')[0];series=[]
        for s in tr['steps']:
            t=s['turn'];sample=measured(s);series.append(sample)
            def emit(label,want,values,checks):
                good=[v for v in checks if v is not None]
                grade='fail' if False in good else 'pass' if len(good)==4 else 'unknown'
                records.append([path.parent.name,t,label,want,str(values),len(good),grade])
            def grid(voice,target,mode='equal'):
                vals=[None if b is None else onsets(b.get(voice,[])) for b in sample]
                checks=[None if v is None else v==target if mode=='equal' else all(abs(x-y)>.01 for x in v for y in target) if mode=='exclude' else all(x in v for x in target) for v in vals]
                emit(voice+'起音',target,vals,checks)
            if pair=='H05':
                bass=[None if b is None else sorted({n['pitch'] for n in b.get('bass',[])}) for b in sample]
                seen=set().union(*(set(pitches or []) for pitches in bass))
                if t in (1,3) and path.parent.name.endswith('-P'):
                    # Repeated attacks are acceptable evidence for a pedal pitch;
                    # the requested duration and the upper melody are separate.
                    verdict='fail' if len(seen)>1 else 'pass' if len(bass)==4 and all(bass) else 'unknown'
                    records.append([path.parent.name,t,'低音是否维持同一音高','各小节维持同一低音',str(bass),sum(b is not None for b in bass),verdict])
                if t==2 and path.parent.name.endswith('-P'):
                    h=(s.get('debug') or {}).get('jam_state',{}).get('harmony') or {}
                    progression=h.get('progression') or {};chords=progression.get('chords') or []
                    root=(h.get('key') or {}).get('tonic')
                    vals=[];oks=[]
                    for bar,b in zip(s.get('sample_bars',[]),sample):
                        ns=(b or {}).get('bass',[])
                        if not chords or root is None or not ns: vals.append(None);oks.append(None);continue
                        chord=chords[(bar-progression.get('start_bar',0))%len(chords)]
                        expected=(root+chord['offset'])%12
                        first=min(n['start'] for n in ns)
                        actual={n['pitch']%12 for n in ns if n['start']==first}
                        vals.append([expected,sorted(actual)]);oks.append(expected in actual)
                    emit('各小节起始低音的根音条件','低音跟随和弦根音',vals,oks)
            if pair in ('I03','I06','I07','R06') and t>1:
                # Align four-bar observations by the phase of the original chord
                # loop. Variations at the same phase count when preservation is explicit.
                compare=(pair=='I03' and t==2) or (pair=='I06' and t==2) or (pair in ('I07','R06') and t==3)
                if compare:
                    ref=2 if pair=='R06' else 1;first_step=tr['steps'][ref-1]
                    def phases(step,data):
                        dbg=step.get('debug') or {};cycles=len(dbg.get('progression') or []) or 4
                        result={}
                        for bar,z in zip(step.get('sample_bars',[]),data):
                            if z is None:continue
                            voice={'I03':'bass','I06':'keys','I07':'drums','R06':'drums'}[pair]
                            ns=z.get(voice,[])
                            seq=onsets(ns) if pair=='I03' else sequence(ns)
                            if pair=='R06': seq=[v for v in seq if v[0]<3]
                            result[(bar-(dbg.get('progression_start_bar') or 0))%cycles]=seq
                        return result
                    aa=phases(first_step,series[ref-1]);bb=phases(s,sample)
                    matched=sorted(aa.keys() & bb.keys())
                    if len(set(first_step.get('sample_bars',[])))==4 and len(matched)==4:
                        verdict='pass' if all(aa[q]==bb[q] for q in matched) and any(aa[q] for q in matched) else 'fail'
                    else:
                        verdict='fail' if any(aa[q]!=bb[q] for q in matched) else 'unknown'
                    target={'I03':'贝斯节奏型','I06':'琴谱的起音和音高','I07':'原鼓型','R06':'鼓前三拍'}[pair]
                    records.append([path.parent.name,t,target+'保留',f'与第{ref}轮相同和声相位小节比较',str([(q,aa[q],bb[q]) for q in matched]),len(matched),verdict])
            if pair=='R08':grid('guitar',[[0,2],[.5,2.5],[0,2.5]][t-1])
            if pair=='X08' and t>1:grid('drums',[0,2] if t==2 else [0])
            if pair=='R06' and t==3:grid('drums',[3],'include')
            if pair=='R06' and t==2:
                vals=[None if b is None else [round(n['start'],3) for n in b.get('drums',[]) if n['start']<4 and n['start']+n['duration']>3.002] for b in sample]
                emit('第4拍鼓休止','第4拍没有发声',vals,[None if v is None else not v for v in vals])
            if pair=='R07':
                vals=[None if b is None else onsets(b.get('keys',[])) for b in sample]
                off=.5 if t==2 else 0
                emit('琴的拍内偏移',off,vals,[None if v is None else bool(v) and all(abs(x%1-off)<.012 for x in v) and (t!=2 or v==[off+k for k in range(int((s.get('debug') or {}).get('current',{}).get('beats',4)))]) for v in vals])
            if pair=='I08' and t>1:
                offset=0 if t==2 else 12
                vals=[];tests=[]
                for b in sample:
                    if b is None:vals.append(None);tests.append(None);continue
                    v,f=sequence(b.get('violin',[])),sequence(b.get('flute',[]))
                    vals.append([len(v),len(f),len(set(f).intersection((a,p+offset) for a,p in v))])
                    tests.append(bool(v) and set(f)=={(a,p+offset) for a,p in v})
                emit('笛与小提琴的逐音同步',f'同起音且相差{offset}半音',vals,tests)
            if pair in ('R04','X03') and t>1 and len(series)>=t:
                prev=series[-2];vv=[]
                for xs in (prev,sample):
                    vv.append(None if len(xs)!=4 or None in xs else sum(len(onsets(b.get('drums',[]))) for b in xs))
                if all(n is not None for n in vv) and vv[0]>0:
                    if t==2:ok=vv[1]>vv[0]
                    elif pair=='X03':ok=vv[1]==vv[0]
                    else:
                        first=series[0];count=None if len(first)!=4 or None in first else sum(len(onsets(b.get('drums',[]))) for b in first)
                        ok=None if count is None or vv[0]<=count else abs(vv[1]-(vv[0]+count)/2)<=1
                else:ok=None
                records.append([path.parent.name,t,'四小节鼓的不同起音时刻数','按本轮相对要求',str(vv),4 if ok is not None else 0,'unknown' if ok is None else 'pass' if ok else 'fail'])
    with (run/'音符子项核对.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f);w.writerow(['场次','轮次','子项','目标','观测','可核小节数','结果']);w.writerows(records)
if __name__=='__main__':noteaudit(Path(sys.argv[1]))
