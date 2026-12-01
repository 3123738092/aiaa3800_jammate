"""Retest only cases cut short by the measurement connection, in separate sessions."""
import argparse
import asyncio
import getpass
import json
from pathlib import Path
from run_studio import ROOT, ORIGIN, api, async_playwright, case, login, save


def network_failures(run):
    answer=[]
    for f in sorted(run.glob('*/trace.json')):
        trace=json.loads(f.read_text())
        message=trace.get('error') or ''
        if 'ProxyError' in message or 'ConnectionError' in message and '/api/jam/debug' in message:
            answer.append(f.parent.name)
    return answer


async def recover(args):
    initial=args.primary
    ids=network_failures(initial)
    if not ids:return
    rows={d['id']:d for d in map(json.loads,(ROOT/'dialogues.jsonl').read_text().splitlines())}
    out=args.out
    if out.exists() and any((out/c).exists() for c in ids):
        raise RuntimeError('A recovery attempt already exists; use its saved evidence.')
    client=login(getpass.getpass('Team invite fragment: '))
    client.read_retries=2
    status=api(client,'status',{})
    assert status.get('mrt2_stream') and status.get('llm_ready')
    out.mkdir(parents=True,exist_ok=True)
    save(out/'service.json',status)
    async with async_playwright() as engine:
        browser=await engine.chromium.launch(args=['--autoplay-policy=no-user-gesture-required','--disable-dev-shm-usage'])
        context=await browser.new_context()
        await context.add_cookies([{'name':c.name,'value':c.value,'url':ORIGIN,'secure':True} for c in client.cookies])
        for cid in ids:
            print('Supplemental recovery',cid,flush=True)
            await case(context,client,rows[cid],out)
        await browser.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('primary',type=Path)
    parser.add_argument('out',type=Path)
    asyncio.run(recover(parser.parse_args()))
