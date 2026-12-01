"""Extract evidence for a blinded semantic review without treating an applied receipt as intent accuracy."""
from pathlib import Path
import json,csv,sys
def build(root):
    gold={(r['dialogue'],int(r['轮次'])):r for r in csv.DictReader((root.parent/'rubric.csv').open(encoding='utf-8-sig'))}
    rows=[]
    for path in sorted(root.glob('*/trace.json')):
        try:data=json.loads(path.read_text())
        except json.JSONDecodeError:continue
        for s in data['steps']:
            i=s['turn'];d=s.get('debug') or {};o=d.get('opening') or {};inp=(s.get('reply',{}).get('feedback') or {}).get('id')
            rec=next((t for t in d.get('turns',[]) if inp and t.get('input_event',{}).get('event_id')==inp),{})
            plan=rec.get('proposed_plan') or rec.get('bound_plan') or {}
            evidence=[(o.get('model_reason') or o.get('reason') or '') if i==1 else plan.get('reason','')]
            if plan.get('unresolved'):evidence+=plan['unresolved']
            if not ''.join(evidence):evidence.append((rec.get('feedback') or {}).get('message') or s.get('error') or '')
            actions=plan.get('actions',[]);trans=plan.get('transport',{})
            brief=', '.join(action['action']+'('+action['scope']+', '+json.dumps(action.get('parameters'),ensure_ascii=False)+')' for action in actions)
            rows.append([path.parent.name,i,s['text'],gold[path.parent.name,i]['验收条件'],' '.join(evidence),json.dumps(trans,ensure_ascii=False) if trans else '',brief,str(plan.get('preserve',[])),json.dumps(o.get('settings',{}),ensure_ascii=False) if i==1 else '',rec.get('decision',{}).get('source',''),str(s.get('error') or '')])
    with (root/'意图审核依据.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f);w.writerow(['场次','轮次','输入','验收条件','模型理由或未决项','速度与拍号控制','计划动作','显式保留','开场设置','决策路径','错误']);w.writerows(rows)
if __name__=='__main__':build(Path(sys.argv[1]))
