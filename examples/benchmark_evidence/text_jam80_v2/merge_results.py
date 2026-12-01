"""Merge whole sessions, using the five complete reruns for the final 80-session table."""
from pathlib import Path
from scorecard import csv_rows, write_csv

ROOT = Path(__file__).resolve().parent
FIRST = ROOT / '运行01'
RERUN = ROOT / '不可判五场复跑_20261201_120801'


def merge():
    first = csv_rows(FIRST / '240轮验收表.csv')
    reviews = {(r['场次'], r['轮']): r for r in csv_rows(RERUN / '逐轮对照.csv')}
    reruns = {(r['场次'], r['轮次']): r for r in csv_rows(RERUN / '复跑谱面逐轮表.csv')}
    assert reviews.keys() == reruns.keys() and len(reviews) == 15
    result = []
    for row in first:
        key = row['场次'], row['轮次']
        source = FIRST
        if key in reviews:
            comparison = reviews[key]
            assert comparison['首跑意图'] == row['意图判定'] and comparison['输入'] == row['输入']
            row = dict(reruns[key])
            row.update(意图判定=comparison['复测意图'], 意图理由=comparison['判读理由'])
            source = RERUN
        row['来源'] = source.name
        row['试听'] = source.name + '/' + row['试听']
        result.append(row)
    assert len({(r['场次'], r['轮次']) for r in result}) == len(result) == 240
    write_csv(ROOT / '补跑后逐轮总表.csv', result)


if __name__ == '__main__':
    merge()
