"""Build the scoped agent assessment from saved, event-matched application evidence."""
import argparse
import csv
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUN = ROOT / "运行01"
HERE = ROOT / "意图复核"

def source(step):
    dbg = step.get('debug') or {}
    if step['turn'] == 1:
        op = dbg.get('opening') or {}
        container=dbg
        provenance={}
        reply=step.get('reply') or {}
        if not op and step.get('http')==200 and reply.get('opening'):
            op=reply['opening']
            container=reply
            provenance={'证据来源':'HTTP 200 start 回包，缺开场 debug'}
        instruments=op.get('instruments') or [item for item in container.get('layers',[]) if item.get('active')]
        return {
            **provenance,
            '阶段':'开场',
            '说明':op.get('model_reason') or op.get('reason',''),
            '设置':op.get('settings'), '乐器':[item.get('name') for item in instruments],
            '和弦':container.get('progression'), '错误':step.get('error'),
        }
    event = (step.get('reply',{}).get('feedback') or {}).get('id')
    turn = next((one for one in dbg.get('turns',[]) if event and (one.get('input_event') or {}).get('event_id') == event), {})
    plan = turn.get('proposed_plan') or turn.get('bound_plan') or {}
    extra = {}
    if not plan:
        decision = turn.get('decision') or {}
        attempts = decision.get('attempts') or []
        for attempt in reversed(attempts):
            reply = attempt.get('reply')
            if not isinstance(reply, str):
                continue
            try:
                parsed = json.loads(reply.strip().removeprefix('```json').removesuffix('```').strip())
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict) and ('actions' in parsed or parsed.get('reason')):
                plan=parsed
                extra={'计划版本':'未通过校验的模型草案','校验提示':attempt.get('validation_error') or decision.get('failure')}
                break
    fb = turn.get('feedback') or {}
    return {
        **extra,
        '阶段':'修改','说明':plan.get('reason',''), '动作':plan.get('actions',[]),
        '速度':plan.get('transport'), '保留':plan.get('preserve'), '未决':plan.get('unresolved'),
        '反馈':fb.get('message'), '错误':step.get('error'),
    }

def collect():
    gold = list(csv.DictReader((ROOT/'rubric.csv').open(encoding='utf-8-sig')))
    traces = {}
    for file in RUN.glob('*/trace.json'):
        try:
            traces[file.parent.name] = json.loads(file.read_text())
        except json.JSONDecodeError:
            pass
    return gold,traces

def fingerprint(evidence):
    return hashlib.sha256(json.dumps(evidence,ensure_ascii=False,sort_keys=True).encode()).hexdigest()[:12]

def build(dump=False):
    gold,traces = collect()
    manual={}
    for line in (HERE/'复核笔记.tsv').read_text().splitlines():
        if not line or line.startswith('#'):
            continue
        case,turn,digest,grade,note = line.split('\t')
        key=case,int(turn)
        assert key not in manual and grade in ('pass','partial','fail','unknown'), key
        manual[key] = (digest,grade,note)
    rows=[]
    for g in gold:
        case=g['dialogue']; i=int(g['轮次']);trace=traces.get(case,{})
        step=next((s for s in trace.get('steps',[]) if s['turn']==i),None)
        verdict='unknown';note='';state=''; origin='';digest=''
        if step:
            e=source(step);digest=fingerprint(e)
            if (case,i) in manual:
                h,verdict,note=manual[case,i]
                if h!=digest:
                    note='证据已更新；原复核结论作废，等待重新核对。';verdict='unknown';state='证据更新'
                else:
                    state='已复核';origin='离线代理逐轮审阅'
            elif e.get('错误') and not e['说明'] and not e.get('动作'):
                state='证据不足';note='请求在形成可读取计划前中止。';origin='确定性缺证据识别'
            elif i>1 and not e.get('说明') and not e.get('动作') and not e.get('未决'):
                state='证据不足';note='此事件无可对应的语义解释或动作，通用反馈无法推断理解。';origin='确定性缺证据识别'
            else:
                state='待审阅'; note='已取得本轮证据，等待离线复核。'
            if dump and state in ('待审阅','证据更新'):
                print(f"{case} {i} {digest} | {g['输入']} | {g['验收条件']}")
                print('理由', e['说明'])
                if i==1:
                    print('开场', json.dumps([e['设置'],e['乐器'],e['和弦']],ensure_ascii=False))
                else:
                    pretty=[(a.get('action'),a.get('scope'),a.get('parameters'),a.get('strength')) for a in e['动作']]
                    print('计划', *[json.dumps(x,ensure_ascii=False) for x in [pretty,e['速度'],e['保留'],e['未决']]])
        elif trace.get('error'):
            e={};state='未提交';note='前序轮中止，未送达本轮文字。';origin='会话记录'
        else:
            e={};state='待采集';note='尚无本轮记录。'
        rows.append([case,i,g['类别'],g['表达'],g['输入'],g['验收条件'],verdict,state,note,origin,digest,json.dumps(e,ensure_ascii=False)])
    if not dump:
        target=RUN/'意图逐轮复核.csv';tmp=target.with_suffix('.tmp')
        with tmp.open('w',encoding='utf-8-sig',newline='') as out:
            w=csv.writer(out);w.writerow(['场次','轮次','类别','表达','输入','验收条件','意图判定','审阅状态','理由','判定来源','证据指纹','提取证据']);w.writerows(rows)
        tmp.replace(target)
if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--pending',action='store_true')
    build(parser.parse_args().pending)
