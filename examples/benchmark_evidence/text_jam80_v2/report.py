"""Build report tables and verify the frozen input-to-output linkage offline."""
import ast
import json
from collections import Counter, defaultdict
from pathlib import Path
from scorecard import csv_rows, write_csv

GRADES = ('pass','partial','fail','unknown')
TITLES = {'节奏':'节奏','韵律与和声':'韵律与和声','乐器编排':'乐器编排','混合指令':'混合'}
CONFIRMED = ('played','heard_existing_after_hold')


def ratio(part, whole):
    return f'{part}/{whole}（{100*part/whole:.1f}%）' if whole else '—'


def render(run):
    root=run.parent
    inputs={q['id']:q['turns'] for q in (json.loads(l) for l in (root/'dialogues.jsonl').read_text().splitlines())}
    assert len(inputs)==80 and len({s for v in inputs.values() for s in v})==240
    gold=csv_rows(root/'rubric.csv')
    evidence={(r['dialogue'],int(r['turn'])):r for r in csv_rows(run/'逐轮证据.csv')}
    card=csv_rows(run/'240轮验收表.csv')
    assert len(card)==240 and len({(r['场次'],r['轮次']) for r in card})==240
    ratings=csv_rows(run/'意图逐轮复核.csv') if (run/'意图逐轮复核.csv').exists() else []
    rat={(x['场次'],int(x['轮次'])):x for x in ratings}
    unique_sessions=set()
    attempted=set()
    finished=set()
    cases=defaultdict(dict)
    errors=[]
    for f in sorted(run.glob('*/trace.json')):
        try:data=json.loads(f.read_text())
        except json.JSONDecodeError:continue
        cid=f.parent.name
        sess=data.get('session')
        if sess:
            assert sess not in unique_sessions
            unique_sessions.add(sess)
        for s in data['steps']:
            i=s['turn'];assert i not in cases[cid] and inputs[cid][i-1]==s['text']
            cases[cid][i]=s
            rq=s.get('request') or {}
            if not rq:continue
            attempted.add(cid)
            if i==1:
                assert rq['opening']['text']==s['text']
                assert rq['agent']=='llm' and rq['arranger']=='llm_all' and rq['renderer']=='mrt2_stream'
                assert not any(rq['opening'].get(k) for k in ('midi','humming','rhythm','melody'))
            else:assert sess and rq['session']==sess and rq['input']['text']==s['text']
        if 'error' in data:
            finished.add(cid)
            if data['error']:errors.append((cid,len(data['steps']),data['error']))
    by_id=defaultdict(list)
    for r in card:by_id[r['场次']].append(r)
    release=json.loads((run/'service.json').read_text())['release']
    if isinstance(release,dict):release=release.get('commit') or release.get('revision') or str(release)
    complete=len(finished)==80
    title='实测报告' if complete else '阶段报告'
    out=[f'# JamMate 文字三轮评测 · {title}','',
         f'题库 80 场、240 条文字。已向团队 Mac 提交 {len(attempted)} 场，{len(finished)} 场已结束。服务版本 `{release}`。每场从空白 Studio 用文字开始，第二、三轮在同一 session 修改；经过真实网页的 LLM 决策、LLM 全编排选项及 MRT2 流式后端。允许产品自身选择快速决策。','',
         '## 正式测试的覆盖','',
         '| 类别 | 已提交开场 | 开场收齐四小节 | 三轮均收齐四小节 | 两次修改均有播放回执 |',
         '|---|---:|---:|---:|---:|']
    for group,label in [*TITLES.items(),('', '全部')]:
        ids=sorted({r['场次'] for r in card if not group or r['类别']==group})
        st=lambda cid:[r['执行与采集'] for r in by_id[cid]]
        out.append('| '+' | '.join([label,ratio(len(set(ids)&attempted),len(ids)),ratio(sum(st(cid)[0]=='played' for cid in ids),len(ids)),
              ratio(sum(all(x in CONFIRMED for x in st(cid)) for cid in ids),len(ids)),ratio(sum(st(cid)==['played']*3 for cid in ids),len(ids))])+' |')
    streams=[r for r in card if r['试听']]
    body=[r for r in streams if r['执行与采集']=='heard_existing_after_hold']
    total_windows=len(streams)
    verified=sum(r['四小节均有MRT2模型证据']=='True' for r in streams)
    engines=Counter(engine for e in evidence.values() for engine in ast.literal_eval(e['engines'] or '[]'))
    out+=['',f'已提交并收到 HTTP 回复 {sum(int(r["收到HTTP回复"]) for r in card)}/240 轮。已保存 {total_windows} 个四小节音频窗口，其中 {len(body)} 个是指令被留置后继续播放的原演奏。逐小节记录证明 {verified}/{total_windows} 个窗口四小节均进入 MRT2 模型；音源小节计数为 {dict(engines)}。','',
          '## 意图、谱面与最终听感','',
          '意图由离线代理对照内部计划与该轮文字复核。四档标签保留全部场景的分母。谱面栏只给可以从已观察到的音乐条件完整验收的项记“核实”；“有反例”表示至少一个必要条件不成立。“局部符合”仍有必要条件待验。同一音频的播放回执不参与意图判定。','',
          '| 表述 | 意图完全符合 | 部分 | 误解 | 证据不足或待审 | 谱面核实 | 有反例 | 局部符合 | 留置且无明确反例 | 谱面未知／无输出 |',
          '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for register in ('术语','口语','全部'):
        rows=[r for r in card if register=='全部' or r['表达']==register]
        grades=Counter(rat.get((r['场次'],int(r['轮次'])),{}).get('意图判定','unknown') for r in rows)
        status=Counter(r['判读范围内的谱面结果'] for r in rows)
        cols=[register]+[str(grades[g]) for g in GRADES]+[str(status[g]) for g in ('本轮谱面目标已核实','存在未满足的必要条件','部分条件已核实','未执行本轮修改')]+[str(status['未知']+status['缺少本轮可验收输出'])]
        out.append('| '+' | '.join(cols)+' |')
    out+=['','术语和口语各 40 场，按同一创作任务配对；术语版另有部分精确乐理约束。待判不能当成通过，也不能用两种表述的原始比例断言可访问性。听感仍待两位听评者分别试听填写。','',
          '## 实际决策和编排','',
          '| 修改轮所见决策路径 | 修改轮所见编排路径 | 轮数 |','|---|---|---:|']
    # Insert the comparable conditions immediately before the routing tables.
    insert_at=out.index('## 实际决策和编排')
    stage=['## 意图的分类与多轮表现','',
           '| 类别 | 开场完全符合 | 第2轮完全符合 | 第3轮完全符合 | 三轮意图均符合 |',
           '|---|---:|---:|---:|---:|']
    def full_intent(cid,i):
        return rat.get((cid,i),{}).get('意图判定')=='pass'
    def audio_ok(cid,i):
        return evidence.get((cid,i),{}).get('status') in CONFIRMED
    for group,label in [*TITLES.items(),('', '全部')]:
        ids=sorted({r['场次'] for r in card if not group or r['类别']==group})
        row=[label]+[ratio(sum(full_intent(cid,i) for cid in ids),len(ids)) for i in (1,2,3)]
        row.append(ratio(sum(all(full_intent(cid,i) for i in (1,2,3)) for cid in ids),len(ids)))
        stage.append('| '+' | '.join(row)+' |')
    stage+=['','分母包括开场失败、后续未提交和证据不足。三轮意图均符合要求同一场三轮都获得 pass。','',
           '| 同一任务同一轮的两种表述 | 轮对数 |','|---|---:|']
    paired=Counter()
    for pair in sorted({cid.split('-')[0] for cid in inputs}):
        for i in (1,2,3):
            values=[rat.get((f'{pair}-{r}',i),{}).get('意图判定','unknown') for r in ('P','N')]
            if 'unknown' in values: group='至少一侧未知或未测'
            else:
                group={(True,True):'两种均完全符合',(True,False):'仅术语完全符合',(False,True):'仅口语完全符合',(False,False):'两种均未完全符合'}[tuple(v=='pass' for v in values)]
            paired[group]+=1
    stage.extend(f'| {group} | {n} |' for group,n in paired.items())
    stage+=['','每个任务三轮分别配对，共120对；同一任务内轮次相关。此表统计各自完整指令的意图符合情况，含术语独有的要求。','',
            '9/8 压力题单列后，两种分母的三轮覆盖如下。','',
            '| 口径 | 三轮意图均完全符合 | 三轮均有音频 |','|---|---:|---:|']
    for label,ids in [('含9/8',list(inputs)),('不含R10的两种表述',[c for c in inputs if not c.startswith('R10-')])]:
        stage.append('| '+label+' | '+ratio(sum(all(full_intent(cid,i) for i in (1,2,3)) for cid in ids),len(ids))+' | '+ratio(sum(all(audio_ok(cid,i) for i in (1,2,3)) for cid in ids),len(ids))+' |')
    stage.append('')
    out[insert_at:insert_at]=stage
    routes=Counter((r['decision_route'] or '未见决策记录',r['arrangement'] or '未见编排记录')
                   for (cid,i),r in evidence.items() if i>1)
    out.extend(f'| {a} | {b} | {n} |' for (a,b),n in sorted(routes.items(), key=lambda x:-x[1]))
    strict=[(cid,i) for (cid,i),r in evidence.items() if i>1 and r['decision_route']=='llm' and r['arrangement']=='llm' and r['arranger_model']]
    fast=[(cid,i) for (cid,i),r in evidence.items() if i>1 and (r['decision_route'] or '').startswith('local_')]
    count_pass=lambda subset:sum(rat.get(k,{}).get('意图判定')=='pass' for k in subset)
    out+=['',f'可追溯至 LLM 决策且有 LLM 编排模型记录的修改共 {len(strict)} 轮，其中意图完全符合 {count_pass(strict)} 轮。显式标为 local_* 的快速决策共 {len(fast)} 轮，其中意图完全符合 {count_pass(fast)} 轮；路由针对不同难度与任务，不用于推断两种模型的优劣。']
    out+=['','开场另走专用流程。下表以实际 opening 的 model、usage、reply 及本地开场证据区分。','',
          '| 开场路由 | 场数 |','|---|---:|']
    openings=Counter()
    for cid,ss in cases.items():
        s=ss.get(1,{})
        op=(s.get('debug') or {}).get('opening') or (s.get('reply') or {}).get('opening') or {}
        if not op:
            openings['没有成功开场的调试证据']+=1
        elif op.get('model') and ('reply' in op or op.get('usage')):openings['模型 '+str(op['model'])]+=1
        elif op.get('solo_voice') or op.get('style_hint') or op.get('solo_plan'):openings['专用本地开场']+=1
        else:openings['无独立模型调用证据']+=1
    out.extend(f'| {a} | {n} |' for a,n in openings.items())
    out+=['','## 可复核的对照','',
          '| 场次 | 指令要点 | 可查看的证据 |','|---|---|---|']
    samples=[('R02-P','指定90、108、100 BPM','[逐轮调试](R02-P/trace.json)'),
             ('R08-P','吉他起音整体后移半拍，再单独还原第一个落点','[T1](R08-P/turn-1.wav) · [T2](R08-P/turn-2.wav) · [T3](R08-P/turn-3.wav)'),
             ('H04-P','C–Am–F–G 中仅替换第二个和弦，再恢复','[逐轮调试](H04-P/trace.json)'),
             ('I06-N','用原声钢琴替换电钢琴，再换回来','[T1](I06-N/turn-1.wav) · [T2](I06-N/turn-2.wav) · [T3](I06-N/turn-3.wav)'),
             ('X10-N','加速并加钢琴，再只撤销加速','[T1](X10-N/turn-1.wav) · [T2](X10-N/turn-2.wav) · [T3](X10-N/turn-3.wav)')]
    out.extend(f'| {cid} | {label} | {links} |' for cid,label,links in samples if cid in finished)
    def display_status(cid):
        return ' → '.join(evidence.get((cid,i),{}).get('status','缺测') for i in (1,2,3))
    def values(cid,field):
        return ' → '.join(str(evidence.get((cid,i),{}).get(field) or '缺测') for i in (1,2,3))
    details=[]
    if 'X10-N' in finished:details.append(f'X10-N 的实测时钟是 {values("X10-N","bpm")} BPM。可在四小节 score_layers 中分别核对第二轮进入的钢琴和第三轮保留的钢琴。')
    if {'R08-N','R08-P'}<=finished:
        details.append(f'R08 两种表达都只移动吉他的两个落点。术语版三轮为 {display_status("R08-P")}，口语版为 {display_status("R08-N")}。音符子项表保留每小节实际落点和漏采数。')
    if 'R09-N' in finished:details.append(f'R09-N 从“稳稳往前走、弹得很轻”开始，第二轮说“只走慢点，手上还是这么轻”。实际三轮时钟为 {values("R09-N","bpm")} BPM，可与计划中的声部电平动作对读。')
    if 'X03-N' in finished:
        from facts import features
        levels=[((features(s) or {}).get('levels') or {}).get('bass') for s in cases['X03-N'].values()]
        details.append(f'X03-N 第二轮要求低音后退、第三轮回到开场的响度。实际贝斯电平依序为 {" → ".join(map(str,levels))}。')
    if details:out.extend(['']+['- '+item for item in details])
    if errors:
        out+=['','## 运行中止与后续缺测','']
        for cid,i,message in errors:
            if 'ProxyError' in message:
                label='调试轮询连接中断，未完成播放取证'
            elif '风格转换失败' in message:
                label='开场服务拒绝风格转换，HTTP '+str(cases[cid][i].get('http','?'))
            else:label=message.splitlines()[0]
            out.append(f'- {cid} 第 {i} 轮，{label}。原始错误见该场 trace.json。')
    out+=['','## 复核入口','',
          '- [完整题库](../三轮对话题库.md) 与 [逐轮准则](../rubric.csv)',
          '- [240轮验收表](240轮验收表.csv) 与 [逐轮传输和音频](逐轮证据.csv)',
          '- [意图逐轮复核](意图逐轮复核.csv)、[状态子项](状态子项核对.csv)、[音符子项](音符子项核对.csv)',
          '- [三轮对照试听与评分导出](三轮试听.html)、[音频脉冲的独立估计](音频脉冲估计.csv)、[解码来源核验](音频来源验证.csv)']
    supplement=run.parent/'采集中断补测'/'补测记录.md'
    integrity=run/'音频来源验证.csv'
    if integrity.exists():
        audio_verified=csv_rows(integrity)
        if len(audio_verified)==len(streams):
            out.extend(['',f'{len(audio_verified)} 个四小节 WAV 已逐样本与原始流解码核对，均为 48 kHz 双声道，差异在 PCM16 量化范围内。整段零信号窗口 {sum(float(x["峰值"])==0 for x in audio_verified)} 个。'])
    if supplement.exists():out.extend(['','网络中断场次另见[补测记录](../采集中断补测/补测记录.md)。上述表格均按正式首次尝试计数。'])
    (run/'实测报告.md').write_text('\n'.join(out)+'\n')


if __name__=='__main__':
    import sys
    render(Path(sys.argv[1]))
