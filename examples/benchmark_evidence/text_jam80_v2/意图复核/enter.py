"""Record evidence-bound offline assessments. Input lines contain ID, turn, grade and note."""
import sys
from review import HERE, collect, fingerprint, source, build

if __name__=='__main__':
    _, traces=collect()
    target=HERE/'复核笔记.tsv'
    entries={tuple(line.split('\t',2)[:2]):line for line in target.read_text().splitlines() if line}
    for line in sys.stdin:
        if not line.strip():continue
        case,turn,grade,note=line.strip().split(' ',3)
        step=next(s for s in traces[case]['steps'] if s['turn']==int(turn))
        digest=fingerprint(source(step)); assert grade in ('pass','partial','unknown','fail')
        key=case,turn
        if key in entries: raise ValueError(f'duplicate judgement {key}')
        entries[key]='\t'.join((case,turn,digest,grade,note))
    target.write_text('\n'.join(entries[k] for k in sorted(entries))+'\n')
    build()
