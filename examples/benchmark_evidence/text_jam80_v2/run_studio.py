"""Play three turns in the deployed Studio, with a fresh Studio page and session per dialogue."""
import argparse,asyncio,getpass,json,os,time
from pathlib import Path
from urllib.parse import urlsplit,parse_qs
import requests
from playwright.async_api import async_playwright
ROOT=Path(__file__).resolve().parent
ORIGIN=os.environ.get('JAMMATE_STUDIO_URL','http://localhost:8000').rstrip('/')
def save(path,obj):path.write_text(json.dumps(obj,ensure_ascii=False,indent=1),encoding='utf-8')
def login(token):
    s=requests.Session()
    s.headers['Origin']=ORIGIN
    r=s.post(ORIGIN+'/team-login',headers={'X-JamMate-Invite':token},timeout=20,allow_redirects=False)
    r.raise_for_status()
    if r.status_code!=204:raise ValueError('team invitation was not accepted')
    return s
def api(s,op,body):
    # Only status/debug are read-only. An ambiguous network response to a
    # state-changing request must never submit that command a second time.
    attempts=1+getattr(s,'read_retries',0) if op in ('debug','status') else 1
    for index in range(attempts):
        try:
            r=s.post(ORIGIN+'/api/jam/'+op,json=body,timeout=25,allow_redirects=False)
            r.raise_for_status()
            return r.json()
        except (requests.exceptions.ConnectionError,requests.exceptions.Timeout):
            if index+1==attempts:raise
            time.sleep(.5*(index+1))
async def case(context,client,row,root):
    home=root/row['id'];home.mkdir()
    session=None;steps=[];pending=set();audio={};errors=[];fatal=None
    page=await context.new_page()
    async def received(resp):
        url=urlsplit(resp.url)
        if url.path!='/api/jam/mrt2-stream' or resp.status!=200:return
        q=parse_qs(url.query);bar=int(q['bar'][0]);data=await resp.body()
        if not data:return
        ext='ogg' if data[:4]==b'OggS' else 'flac' if data[:4]==b'fLaC' else 'pcm'
        path=home/f'bar_{bar:03}.{ext}'
        path.write_bytes(data);audio[bar]=path.name
    def onresponse(resp):
        if '/api/jam/mrt2-stream?' not in resp.url:return
        task=asyncio.create_task(received(resp));pending.add(task)
        def done(job):
            pending.discard(job)
            if not job.cancelled() and job.exception():errors.append(type(job.exception()).__name__)
        task.add_done_callback(done)
    page.on('response',onresponse)
    page.on('pageerror', lambda e:errors.append(str(e)[:170]))
    try:
        doc=await page.goto(ORIGIN+'/jam.html',wait_until='domcontentloaded',timeout=45000)
        if not doc or doc.status!=200:raise RuntimeError(f'Studio HTML HTTP {doc.status if doc else None}')
        for attempt in range(3):
            try:
                await page.wait_for_function('window.JamMate?.connected === true',timeout=16000)
                break
            except Exception:
                if attempt==2: raise
                await page.locator('#backend-settings').click(timeout=4000)
                await page.keyboard.press('Escape')
        print(row['id'],'Studio connected',flush=True)
        for turn,text in enumerate(row['turns'],1):
            step={'turn':turn,'text':text};steps.append(step)
            op='start' if turn==1 else 'studio-input'
            await page.locator('#txt').fill(text,timeout=20000)
            async with page.expect_response(lambda r:urlsplit(r.url).path=='/api/jam/'+op,timeout=105000) as waiter:
                await page.locator('#sendText').click(timeout=15000)
            resp=await waiter.value
            body=await resp.json();step.update(request=resp.request.post_data_json,http=resp.status,reply=body)
            print(row['id'],turn,op,resp.status,flush=True)
            if resp.status!=200:raise ValueError(str(body.get('error','request rejected'))[:240])
            if turn==1:
                session=body['session'];rq=step['request']
                if (body.get('renderer')!='mrt2_stream' or rq.get('arranger')!='llm_all' or rq.get('agent')!='llm'
                    or rq['opening'].get('text')!=text or any(rq['opening'].get(k) for k in ['midi','humming','rhythm'])):
                    raise ValueError('unexpected opening pipeline')
            if turn>1 and (step['request'].get('session')!=session or step['request']['input'].get('text')!=text):
                raise ValueError('turn input/session mismatch')
            event=(body.get('feedback') or {}).get('id')
            deadline=time.monotonic()+100;first=None;last=None
            while time.monotonic()<deadline:
                debug=await asyncio.to_thread(api,client,'debug',{'session':session})
                current=debug.get('current') or {};idx=current.get('bar_index',-1)
                match=next((t for t in debug.get('turns',[]) if t.get('input_event',{}).get('event_id')==event),{})
                feedback=match.get('feedback',{})
                if first is None:
                    if turn==1:first=0
                    elif match.get('playback_receipt'):first=match['playback_receipt']['bar']
                    elif feedback.get('status') in ('held','expired','superseded','failed'):
                        first=max(0,idx+1)
                last=debug
                observed=step.setdefault('observed_score_bars',{})
                if idx>=0 and str(idx) not in observed:
                    observed[str(idx)]=current
                if first is not None and idx>=first+3 and all(b in audio for b in range(first,first+4)):
                    step.update(status='played' if turn==1 or match.get('playback_receipt') else 'heard_existing_after_hold',
                                sample_bars=list(range(first,first+4)),
                                audio=[audio[b] for b in range(first,first+4)],debug=debug)
                    break
                await asyncio.sleep(.75)
            else:
                step.update(debug=last,available_bars=sorted(audio));raise TimeoutError('four confirmed streamed bars unavailable')
            save(home/'trace.json',{'session':session,'steps':steps})
        return True
    except Exception as e:
        step=steps[-1] if steps else {}
        fatal=f'{type(e).__name__}: {str(e)[:320]}'
        step['error']=fatal
        print(row['id'],fatal,flush=True)
        return False
    finally:
        if session:
            try:await asyncio.to_thread(api,client,'stop',{'session':session})
            except Exception:errors.append('stop request failed')
        if pending:await asyncio.wait(list(pending),timeout=4)
        await page.close()
        save(home/'trace.json',{'session':session,'steps':steps,'capture_errors':errors,'error':fatal,'captured_bars':audio})
async def main():
    ap=argparse.ArgumentParser();ap.add_argument('--out',type=Path,required=True);ap.add_argument('--limit',type=int,default=80);ap.add_argument('--first');ap.add_argument('--read-retries',type=int,choices=range(4),default=0);args=ap.parse_args()
    client=login(getpass.getpass('Team invite fragment: '))
    client.read_retries=args.read_retries
    status=api(client,'status',{});root=args.out;root.mkdir(exist_ok=True,parents=True)
    if not status.get('llm_ready') or not status.get('mrt2_stream'):raise RuntimeError('MRT2 or LLM unavailable')
    save(root/'service.json',status)
    rows=[json.loads(s) for s in (ROOT/'dialogues.jsonl').read_text().splitlines()]
    if args.first: rows.sort(key=lambda r:r['id']!=args.first)
    async with async_playwright() as p:
        br=await p.chromium.launch(args=['--autoplay-policy=no-user-gesture-required','--disable-dev-shm-usage'])
        context=await br.new_context()
        await context.add_cookies([{'name':c.name,'value':c.value,'url':ORIGIN,'secure':True} for c in client.cookies])
        failures=0
        for r in rows[:args.limit]:
            existing=root/r['id']
            if existing.exists():
                receipt=existing/'trace.json'
                if receipt.exists():
                    earlier=json.loads(receipt.read_text())
                    if earlier.get('session') or any(t.get('http') for t in earlier.get('steps',[])):continue
                if any(existing.glob('bar_*')):continue
                archive=root/'startup_diagnostics'
                archive.mkdir(exist_ok=True)
                existing.rename(archive/(r['id']+'-'+str(time.time_ns())))

            ok=await case(context,client,r,root);print(r['id'],ok,flush=True)
            failures=0 if ok else failures+1
            if failures>=3:raise RuntimeError('three consecutive incomplete dialogues; inspect before continuing')
            if (root/'stop_after_dialogue').exists():break
        await br.close()
if __name__=='__main__':asyncio.run(main())
