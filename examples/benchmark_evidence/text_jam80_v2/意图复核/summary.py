"""Summarize available offline semantic ratings with fixed and evaluable denominators."""
import csv
from collections import Counter
from review import RUN, build

def format_row(label, rows):
    counts=Counter(row['意图判定'] for row in rows)
    denominator=len(rows)-counts['unknown']
    successes=counts['pass']
    rate=(f'{successes/denominator:.1%}' if denominator else '—')
    return ('| '+ ' | '.join(str(x) for x in (label,len(rows),counts['pass'],counts['partial'],counts['fail'],counts['unknown'],rate))+ ' |')

def header():
    return ['| 分组 | 设计轮数 | pass | partial | fail | unknown | 可判轮的严格通过率 |',
            '|---|---:|---:|---:|---:|---:|---:|']
def write():
    build()
    with (RUN/'意图逐轮复核.csv').open(encoding='utf-8-sig') as f:rows=list(csv.DictReader(f))
    lookup={(r['场次'],r['轮次']):r for r in rows}
    out=['# 文字意图离线复核','','以冻结的240条文字请求为总分母。代理逐条核对应用解释、乐器和参数、历史参照及保留项。每个 pass、partial、fail 都在逐轮表中有理由与对应证据。严格通过只计 pass，unknown 含未送达、没有语义证据和当前待审阅轮。','','## 各轮与类别','',*header(),format_row('全部',rows)]
    for dim in ['轮次','类别','表达']:
        for val in dict.fromkeys(r[dim] for r in rows):
            out.append(format_row('第'+val+'轮' if dim=='轮次' else val,[r for r in rows if r[dim]==val]))
    out+=['','## 整场与成对比较','']
    cases=sorted({r['场次'] for r in rows})
    all_known=[c for c in cases if all(lookup[c,str(t)]['意图判定']!='unknown' for t in (1,2,3))]
    all_pass=[c for c in all_known if all(lookup[c,str(t)]['意图判定']=='pass' for t in (1,2,3))]
    out.append(f'同一场三轮意图全部严格通过 {len(all_pass)}/80 场。三轮均有证据可判的为 {len(all_known)}/80 场。')
    pairs=Counter()
    for n in (row for row in rows if row['场次'].endswith('-N')):
        p=lookup[n['场次'][:-1]+'P',n['轮次']]
        a,b=p['意图判定'],n['意图判定']
        if 'unknown' in (a,b):k='至少一版未知'
        elif a=='pass' and b=='pass':k='两版均通过'
        elif a=='pass':k='仅术语版通过'
        elif b=='pass':k='仅口语版通过'
        else:k='两版均未全通过'
        pairs[k]+=1
    out+=['', '在同一任务同一轮上配对，共120对。每版依其实际题面判定，包含术语版有额外约束的题目。每种表述各运行了一次。以下差异仍混合了语言要求与生成随机性。','',
          '| 配对结果 | 对数 |','|---|---:|']
    for k in ['两版均通过','仅术语版通过','仅口语版通过','两版均未全通过','至少一版未知']:
        out.append(f'| {k} | {pairs[k]} |')
    out+=['','## 复查入口','','[完整240轮意图表](意图逐轮复核.csv) · [审阅方法](../意图复核/说明.md) · [音乐目标](../rubric.csv)']
    tmp=RUN/'意图评审汇总.tmp'
    tmp.write_text('\n'.join(out)+'\n')
    tmp.replace(RUN/'意图评审汇总.md')
if __name__=='__main__':write()
