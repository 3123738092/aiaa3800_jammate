"""Explicit constraints in the submitted or scheduled music state, separate from auditory ratings."""
from pathlib import Path
import json,csv,sys
from collections import Counter
ROOT=Path(__file__).resolve().parent
def family(name,opening):
    if name=='lead':name=opening.get('solo_voice') or name
    if name.startswith('gm_'):
        n=int(name[3:])
        if n<4:return 'piano'
        if n in (4,5):return 'epiano'
        if 24<=n<=31:return 'guitar'
        if 32<=n<=39:return 'bass'
        if n==40:return 'violin'
        if 40<=n<=51:return 'strings'
        if n==73:return 'flute'
    return {'keys':'keyboard'}.get(name,name)
def features(step):
    d=step.get('debug') or {}
    if not d or not d.get('current'):return None
    j=d['jam_state'];o=d.get('opening') or {};layers=j['arrangement']['layers']
    parts={l['name']:l['level'] for l in layers if l['active'] and l['level']>0 and l['density']>0}
    fam={family(k,o) for k in parts}
    if 'keyboard' in fam or fam.intersection({'piano','epiano'}):fam.add('keys')
    if 'violin' in fam:fam.add('strings')
    levels={family(k,o):v for k,v in parts.items()}
    if 'keys' in fam:levels['keys']=max(levels[k] for k in ['keyboard','epiano','piano'] if k in levels)
    return {'bpm':d['bpm'],'meter':d['current']['beats'],'key':d['key'],'cycle':d['progression'],'parts':parts,'families':sorted(fam),'levels':levels}
def audit(root):
    rows=[]
    for f in sorted(root.glob('*/trace.json')):
        try:d=json.loads(f.read_text())
        except json.JSONDecodeError:continue
        pair,reg=f.parent.name.split('-'); chain=[]
        for t in d.get('steps',[]):
            z=features(t);chain.append(z);i=t['turn']; checks=[]
            if not z:continue
            initial=chain[0];prev=chain[-2] if len(chain)>1 else None
            b=z['bpm'];fam=set(z['families'])
            def add(label,expected,actual,ok):checks.append((label,expected,actual,ok))
            def bpm(value):add('BPM',value,b,b==value)
            def met(value):add('每小节脉冲数',value,z['meter'],z['meter']==value)
            def has(*names):
                for name in names:add('启用声部',name,sorted(fam),name in fam)
            def off(*names):
                for name in names:add('退出声部',name,sorted(fam),name not in fam)
            def same_bpm(s):
                if s:bpm(s['bpm'])
            def rel(s,sign):
                if s:add('BPM 相对变化','上升' if sign>0 else '下降',[s['bpm'],b],(b-s['bpm'])*sign>0)
            def level(name,ref,sign):
                if not ref:return
                before=ref['levels'].get(name);now=z['levels'].get(name)
                ok=None if before is None or now is None else ((now-before)*sign>0 if sign else abs(now-before)<.00001)
                add('声部电平 '+name,{-1:'降低',0:'持平',1:'提高'}[sign],[before,now],ok)
            if pair=='R01':
                if i==2:rel(prev,1)
                if i==3:same_bpm(initial)
            if pair=='R02':bpm([90,108,100][i-1])
            if pair=='R03':met(3)
            if pair=='R04':
                met(4)
                if i==2:same_bpm(prev)
            if pair=='R05':met(2)
            if pair=='R06':met(4);has('drums','bass')
            if pair=='R07':
                has('keys')
                if i>1:same_bpm(initial)
            if pair=='R08':has('guitar')
            if pair=='R09':
                if i==2:rel(prev,-1)
                if i==3:same_bpm(prev)
            if pair=='R10':
                # JamMate uses two dotted beats to represent 6/8. Accept either a
                # three-pulse or nine-subdivision 9/8 candidate; exact notation still needs evidence.
                add('九八拍候选脉冲组织','3 或 9',z['meter'],z['meter'] in (3,9))
            if pair=='H03' and reg=='P':
                expected=['C major','C minor','C major'][i-1];add('调性',expected,z['key'],z['key']==expected)
            if pair=='H04' and reg=='P':
                expected=['C','Em' if i==2 else 'Am','F','G'];add('精确和弦进行',expected,z['cycle'],z['cycle']==expected)
            if pair=='H07' and i>1:same_bpm(initial)
            if pair=='I01':
                has('keys','bass');(has if i==2 else off)('guitar')
            if pair=='I02':
                has('keys','guitar' if i==2 else 'flute')
                if i>1:off('flute' if i==2 else 'guitar')
            if pair=='I03':
                has('keys','bass','drums')
                if i>1:level('bass',prev,-1 if i==2 else 1)
                if i==3 and initial and 'bass' in z['levels'] and 'bass' in initial['levels']:
                    add('贝斯电平上限',initial['levels']['bass'],z['levels']['bass'],z['levels']['bass']<=initial['levels']['bass'])
            if pair=='I04':
                (off if i==3 else has)('keys')
                if i>1:has('strings')
            if pair=='I05':
                has('keys','guitar')
                if i==2:level('guitar',prev,1);level('keys',prev,-1)
                if i==3:level('keys',initial,0);level('guitar',prev,0)
            if pair=='I06':
                has('bass')
                target='piano' if i==2 else 'epiano'
                add('钢琴音色',target,sorted(fam),None if 'keyboard' in fam and target not in fam else target in fam)
                if i>1:off('epiano' if i==2 else 'piano')
            if pair=='I07':has('keys','guitar');(off if i==2 else has)('drums')
            if pair=='I08':
                has('keys','violin')
                if i>1:has('flute')
            if pair=='I09':
                (off if i==3 else has)('guitar');(off if i==1 else has)('bass');off('drums')
            if pair=='I10':has('keys','guitar')
            if pair=='X01':
                bpm([96,108,108][i-1]);has('keys');(has if i==2 else off)('bass')
            if pair=='X02':met(3);has('keys');(has if i==2 else off)('strings')
            if pair=='X03':
                has('drums','bass')
                if i==2:level('bass',prev,-1)
                if i==3:level('bass',initial,0)
            if pair=='X04':
                has('flute' if i==1 else 'keys')
                if reg=='P':
                    mode='minor' if i==2 else 'major';add('调式',mode,z['key'],bool(z['key'] and z['key'].endswith(mode)))
            if pair=='X05':
                met(4);has('keys')
                if i==2:rel(prev,-1)
                if i==3:same_bpm(prev)
            if pair=='X06':
                has('keys')
                if i>1:has('bass')
            if pair=='X07':
                has('drums','keys','guitar');met(4)
                if i==2:level('guitar',prev,-1)
                if i==3:level('guitar',initial,0)
            if pair=='X08':
                met(4);has('keys','bass')
                if i>1:has('drums')
            if pair=='X09':
                has('keys','guitar')
                if i==2:level('keys',prev,-1)
                if i==3:level('keys',initial,0)
            if pair=='X10':
                bpm([100,112,100][i-1]);has('bass','drums')
                if i>1:has('keys')
            for name,want,actual,ok in checks:
                rows.append((f.parent.name,i,name,want,actual,'unknown' if ok is None else 'pass' if ok else 'fail'))
    with (root/'状态子项核对.csv').open('w',encoding='utf-8-sig',newline='') as out:
        w=csv.writer(out);w.writerow(['场次','轮次','状态子项','期望','实际','判定']);w.writerows(rows)
if __name__=='__main__':audit(Path(sys.argv[1]))
