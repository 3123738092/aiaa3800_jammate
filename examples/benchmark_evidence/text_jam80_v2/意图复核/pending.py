from review import *
build()
with (RUN/'意图逐轮复核.csv').open(encoding='utf-8-sig') as f:
    for r in csv.DictReader(f):
        if r['审阅状态'] not in ('待审阅','证据更新','证据不足'):continue
        e=json.loads(r['提取证据'])
        if e.get('错误') and not e['说明']:continue
        print(r['场次'],r['轮次'],r['验收条件'])
        print('理由',e['说明'][:480])
        if r['轮次']=='1':print('字段',e['设置'],e['乐器'],e['和弦'])
        else:
            print('动作',[(x.get('action'),x.get('scope'),x.get('parameters')) for x in e['动作']],e['速度'],e['保留'])
            if e['未决']:print('未决', e['未决'])
            if not e['说明']:print('反馈',e['反馈'])
