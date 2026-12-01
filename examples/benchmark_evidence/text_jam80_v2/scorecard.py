"""Compile a turn-level scorecard from published criteria and streamed score evidence."""
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from facts import family


def csv_rows(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def write_csv(path, rows):
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def score_voices(step):
    """Get the union of played-score voices in exactly the four collected bars."""
    debug = step.get('debug') or {}
    chosen = set(step.get('sample_bars', []))
    recent = (debug.get('mrt2_stream') or {}).get('recent_bars', [])
    layers = {b['bar']: b['score_layers'] for b in recent
              if b['bar'] in chosen and isinstance(b.get('score_layers'), dict)}
    if len(layers) != 4:
        return None
    op = debug.get('opening') or {}
    sounding = {family(voice, op) for per_bar in layers.values()
                for voice, count in per_bar.items() if count > 0}
    return sounding


def pitch_independent_roles(voices):
    if voices is None:
        return None
    names = {'piano':'keys', 'keyboard':'keys', 'epiano':'keys', 'violin':'strings'}
    return {names.get(v, v) for v in voices}


def performance_checks(cid, t, steps, checks):
    """Additional published requirements for which there is a direct score test."""
    s = steps[t]
    op = s['debug'].get('opening') or {}
    pair, reg = cid.split('-')
    voices = score_voices(s)
    roles = pitch_independent_roles(voices)
    previous = score_voices(steps[t-1]) if t-1 in steps else None
    earlier = score_voices(steps[1]) if 1 in steps else None
    def add(name, good, actual):
        checks.append((name, 'unknown' if good is None else 'pass' if good else 'fail', str(actual)))
    def equals(want):
        add('四小节合计仅这些声部有音符', None if roles is None else roles == set(want), sorted(roles) if roles is not None else None)
    def includes(want):
        add('所需声部在四小节中有音符', None if roles is None else set(want) <= roles, sorted(roles) if roles is not None else None)
    if pair in {'I01','I07','I09','X01'}:
        if pair=='I01': equals(('keys','bass','guitar') if t==2 else ('keys','bass'))
        if pair=='I07': equals(('keys','guitar') if t==2 else ('keys','guitar','drums'))
        if pair=='I09': equals([('guitar',),('guitar','bass'),('bass',)][t-1])
        if pair=='X01': equals(('keys','bass') if t==2 else ('keys',))
    if pair=='I04':
        if t in (1,3):equals(('keys',) if t==1 else ('strings',))
        else:includes(('keys','strings'))
    if pair in ('X10','I03'):
        includes(('drums','bass') if pair=='X10' and t==1 else ('drums','bass','keys'))
    if pair=='I06': includes(('keys','bass'))
    if pair=='R02' and t==3:
        add('与第二轮相同的实际谱面编制',None if voices is None or previous is None else voices==previous,(previous,voices))
    if pair=='R02' and t==1: add('稳定时钟下有谱面起音',None if voices is None else bool(voices),voices)
    if pair=='H04' and t>1:
        progress=lambda i:(steps[i].get('debug') or {}).get('progression') or []
        x,y,z=progress(1),progress(t-1),progress(t)
        if all(len(v)==4 for v in (x,y,z)):
            if t==2:add('仅第二个和弦换成另一个',z[1]!=y[1] and z[:1]+z[2:]==y[:1]+y[2:],(y,z))
            else:add('撤销第二轮的局部替换',x[1]!=y[1] and z==x,(x,y,z))
    if pair=='R05' and t==1:
        settings=op.get('settings') or {}; offsets=settings.get('rhythm_beats_zero_based', [])
        add('二大拍中的三分网格',len(offsets)==6 and all(abs(v-k/3)<.015 for k,v in enumerate(offsets)),offsets)
    if pair=='H09' and reg=='P' and t>1:
        harmony=s['debug']['jam_state']['harmony'];progress=(harmony.get('progression') or {}).get('chords') or []
        if progress:
            expected=7 if t==2 else 0
            add('末和弦根音相对主音',progress[-1].get('offset')==expected,progress[-1])
    if pair=='I01' and t==3:
        add('T2确有吉他且T3其余编制回到开场',None if any(v is None for v in (voices,previous,earlier)) else
            'guitar' in previous and 'guitar' not in voices and voices==earlier,(earlier,previous,voices))
    if pair=='X10' and t>1:
        ref=pitch_independent_roles(previous)
        add('第二轮是新增钢琴' if t==2 else '第三轮保留第二轮钢琴',
            None if ref is None or roles is None else 'keys' in roles and (('keys' not in ref) if t==2 else ('keys' in ref)),(ref,roles))
    # A green score needs evidence for all essential constraints. Complex musical
    # qualities or pitch-preservation comparisons remain open for score review.
    complete = {
        'R02':{1,2,3},'R03':{1},'R07':{2,3},'R08':{1,2,3},
        'I01':{3},'I03':{1,3},'I04':{1,3},'I07':{1,2},'I09':{2,3},
        'X01':{1,2,3},'X10':{1,2,3},'I08':{2,3},
    }
    return t in complete.get(pair,set())


def compile_card(run):
    gold=csv_rows(run.parent/'rubric.csv')
    existing={(r['dialogue'],int(r['turn'])):r for r in csv_rows(run/'逐轮证据.csv')}
    ratings_file=run/'意图逐轮复核.csv'
    ratings={(r['场次'],int(r['轮次'])):r for r in csv_rows(ratings_file)} if ratings_file.exists() else {}
    checks=defaultdict(list)
    for fn,label,actual,outcome in [('状态子项核对.csv','状态子项','实际','判定'),('音符子项核对.csv','子项','观测','结果')]:
        for r in csv_rows(run/fn):checks[r['场次'],int(r['轮次'])].append((r[label],r[outcome],r[actual]))
    traces={}
    for f in run.glob('*/trace.json'):
        try:traces[f.parent.name]=json.loads(f.read_text())
        except json.JSONDecodeError:continue
    output=[]
    for target in gold:
        cid,t=target['dialogue'],int(target['轮次'])
        trace=traces.get(cid,{})
        steps={s['turn']:s for s in trace.get('steps',[])}
        s=steps.get(t,{})
        evidence=existing.get((cid,t),{})
        transport=s.get('status')
        submitted=s.get('http') is not None
        if not transport:
            if s.get('error'):transport='request_or_observation_failed'
            elif trace.get('error'):transport='skipped_after_previous_failure'
            else:transport='pending'
        intent=ratings.get((cid,t),{})
        test=checks[cid,t]
        result='未知'
        if evidence.get('audio') and s.get('debug'):
            complete=performance_checks(cid,t,steps,test)
            if any(res=='fail' for _,res,_ in test):result='存在未满足的必要条件'
            elif transport=='heard_existing_after_hold' and t>1:result='未执行本轮修改'
            elif test and all(res=='pass' for _,res,_ in test) and complete:result='本轮谱面目标已核实'
            elif any(res=='pass' for _,res,_ in test):result='部分条件已核实'
        elif transport not in ('pending',):result='缺少本轮可验收输出'
        output.append({'场次':cid,'轮次':t,'类别':target['类别'],'表达':target['表达'],
            '输入':target['输入'],'验收条件':target['验收条件'],'收到HTTP回复':int(submitted),
            '执行与采集':transport,'HTTP':s.get('http',''),'意图判定':intent.get('意图判定','unknown'),'意图理由':intent.get('理由',''),'判读范围内的谱面结果':result,
            '状态与谱面证据':json.dumps(test,ensure_ascii=False),
            '决策':evidence.get('decision_route') or evidence.get('opening_model',''),
            '编排':evidence.get('arrangement',''),'四小节均有MRT2模型证据':evidence.get('all_four_mrt2',''),
            '试听':evidence.get('audio',''),'听感':'待独立听评' if evidence.get('audio') else '无音频',
            '异常':s.get('error') or (trace.get('error','') if transport=='skipped_after_previous_failure' else '')})
    write_csv(run/'240轮验收表.csv',output)
    return output


if __name__=='__main__':
    import sys
    rows=compile_card(Path(sys.argv[1]))
    print(Counter(r['判读范围内的谱面结果'] for r in rows))
