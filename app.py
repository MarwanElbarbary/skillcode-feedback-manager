import time,base64,hmac,os,json,threading,queue,secrets,csv,io,re,copy,hashlib
from pathlib import Path
from fastapi import FastAPI,Request,HTTPException
from fastapi.responses import HTMLResponse,Response
from dotenv import load_dotenv
import skillcode_bot as bot
from playwright.sync_api import expect
ROOT=Path(__file__).resolve().parent
load_dotenv(ROOT/'.env',override=False)
CLOUD=os.getenv("CLOUD_MODE")=="1"
if CLOUD:
    from cryptography.fernet import Fernet
    if not all(os.getenv(k) for k in ("MONGODB_URI","APP_PASSWORD","SESSION_KEY")): raise RuntimeError("Missing cloud environment variables")
    if len(os.environ["APP_PASSWORD"])<16: raise RuntimeError("APP_PASSWORD must be at least 16 characters")
    cipher=Fernet(os.environ["SESSION_KEY"].encode())
remote_image=None
remote_preview=None
app=FastAPI(); token=secrets.token_urlsafe(32); jobs=queue.Queue(); lock=threading.RLock(); busy=False; connected=False; logs=[]
activity={"phase":"Idle","period":"","message":"Ready","rows":[],"done":0,"total":0}
pause_event=threading.Event(); stop_event=threading.Event()
KEYS=list(bot.LEVEL_TO_RATING)
LABELS=['Beginning','Acceptable','Developing','Accomplished','Exemplary']
# Conservative defaults; instructor confirms the profile before sending.
SKILLS=['Identify the robot components','Identify the function of each robot component','Build the simple and complex structures','Utilize the different components of the robot effectively','Apply the mechanical concepts','Understand the programing functions','Apply the programming codes','Differentiate between the various programming codes.','Analyze the given data & Logic thinking in programming','Achieve the programming tasks','Work with classmates in teamwork','Communicate with classmates','Collaborate with classmates','Think out of the box (creativity)','Respect the coach’s instructions','Ability to Solve the problems','Express and share the ideas','Proactive Learner','Responsibility and commitment','Leadership']
def norm(s): return re.sub(r'[^a-z0-9]','',s.lower())
profiles={k:{norm(s):v for s,v in zip(SKILLS, scores)} for k,scores in zip(KEYS,[[5,5,5,5,4,5,5,5,4,5,5,5,5,4,5,5,5,5,5,4],[4,4,4,4,3,4,4,4,3,4,4,4,4,3,4,4,4,4,4,3],[3,3,3,3,3,3,3,3,3,3,4,4,4,3,4,3,3,3,3,3]])}
NOTES={'excellent':['Continue challenging yourself with new robotics and programming tasks.','Keep developing your creativity and independent problem-solving skills.','Maintain your strong effort and explore new ways to build and program robots.','Continue practising advanced concepts and sharing your ideas confidently.'], 'normal':['Regular practice will help strengthen your robotics and programming skills.','Keep practising the concepts covered in class and ask questions when needed.','Focus on completing tasks independently and checking your solutions.','Continue developing your logical thinking through consistent practice.'], 'needs_improvement':['Focus on practising the basic robotics and programming concepts step by step.','Ask for support when needed and practise the activities regularly.','Work on understanding each instruction before moving to the next task.','Consistent practice and attention to the lesson will support your progress.']}
state={'months':{},'profiles':profiles}; db=None; storage_error=''; local=ROOT/'private_state_v2.json'
try:
    uri=os.getenv('MONGODB_URI','')
    if uri:
        from pymongo import MongoClient
        client=MongoClient(uri,serverSelectionTimeoutMS=5000); client.admin.command('ping'); db=client[os.getenv('MONGODB_DB','skillcode')]; saved=db.settings.find_one({'_id':'workspace_v2'})
        if saved: state.update(saved['state'])
        else:
            old=db.settings.find_one({'_id':'workspace'})
            if old and old['state'].get('rows'):
                s=old['state']; state['months'][s.get('period','2026-12')]={'rows':s['rows'],'notes':s.get('notes',NOTES),'progress':s.get('progress',{}),'classes':[],'collected':False}
    elif CLOUD: raise RuntimeError("MongoDB required")
    elif local.exists(): state.update(json.loads(local.read_text(encoding='utf8')))
except Exception as e: storage_error=type(e).__name__+': MongoDB connection or access failed'; db=None

# V5: retain the V4 workspace as authoritative recovery snapshot.
# Separate collections are queryable projections, rebuilt on startup and save.
def sync_collections():
    if db is None: return
    docs={k:[] for k in ('students','classes','evaluations','months','monthly_notes','rating_profiles','automation_runs')}
    students={}
    for period,m in state['months'].items():
        docs['months'].append({'_id':period,'collected':m.get('collected',False),'count':len(m['rows'])})
        docs['monthly_notes'].append({'_id':period,'notes':m['notes']})
        docs['rating_profiles'].append({'_id':period,'profiles':m.get('profiles',state['profiles'])})
        for c in m.get('classes',[]):
            docs['classes'].append({'_id':period+':'+c['url'],'period':period,**c})
        for r in m['rows']:
            sid=str(bot.extract_student_id(r['feedback_url']))
            students[sid]={'_id':sid,'name':r['student_name'],'class_name':r['class_name']}
            docs['evaluations'].append({'_id':period+':'+r['feedback_url'],'period':period,'student_id':sid,'status':m['progress'].get(r['feedback_url'],'Pending'),**r})
    docs['students']=list(students.values())
    for name,items in docs.items():
        if name=='automation_runs': continue
        from pymongo import ReplaceOne
        if items: db[name].bulk_write([ReplaceOne({'_id':r['_id']},r,upsert=True) for r in items],ordered=True)
        # Retain older projection records; no destructive migration.
    db.automation_runs.replace_one({'_id':'latest'},{'_id':'latest','activity':copy.deepcopy(activity),'log':logs[-100:]},upsert=True)

def persist():
    if storage_error: raise RuntimeError(storage_error)
    if db is not None:
        db.settings.replace_one({'_id':'workspace_v2'},{'_id':'workspace_v2','state':state},upsert=True)
        if not busy: sync_collections()
    else:
        tmp=local.with_suffix('.tmp'); tmp.write_text(json.dumps(state,ensure_ascii=False),encoding='utf8'); tmp.replace(local)
def month(p):
    if not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])',p): raise ValueError('Invalid month')
    return state['months'].setdefault(p,{'rows':[],'notes':copy.deepcopy(NOTES),'progress':{},'classes':[],'collected':False})
def prior(p):
    out={}
    for q in sorted(state['months']):
        if q<p:
            for r in state['months'][q]['rows']: out[bot.extract_student_id(r['feedback_url'])]=r
    return out
def note_for(p,m,r):
    options=m['notes'][r['level']]; old=prior(p).get(bot.extract_student_id(r['feedback_url']),{}).get('_note'); choices=[n for n in options if n!=old] or options
    return choices[int(hashlib.sha256((p+r['feedback_url']).encode()).hexdigest(),16)%len(choices)]
def fill(page,r,profile):
    from urllib.parse import urlsplit
    import unicodedata
    def identity(text):
        return ''.join(c for c in unicodedata.normalize('NFKC', text).casefold() if c.isalnum())
    page.goto(r['feedback_url'],wait_until='domcontentloaded')
    cells=page.locator('tbody td.skillRatingSkillCol')
    cells.first.wait_for(timeout=20000)
    expected=urlsplit(r['feedback_url']); actual=urlsplit(page.url)
    if (expected.scheme,expected.netloc,expected.path.rstrip('/')) != (actual.scheme,actual.netloc,actual.path.rstrip('/')):
        raise ValueError(f'Unexpected report URL: expected {expected.path}, got {actual.path}')
    header=page.locator('.contentSection.modernFormWrapper .courseHeader')
    header.wait_for(state='visible',timeout=20000)
    expected_name=identity(r['student_name'])
    if not expected_name: raise ValueError('Missing student name')
    # Wait for the SPA to render the correct report title, not a stale title.
    import time
    deadline=time.monotonic()+10
    while True:
        title=header.inner_text().strip()
        if identity(title) in (expected_name,expected_name+'report'): break
        if time.monotonic()>=deadline:
            raise ValueError(f'Student identity mismatch: expected {r["student_name"]!r}, got {title!r}')
        page.wait_for_timeout(200)
    expect(cells).to_have_count(len(profile),timeout=20000)
    seen=set(); chosen=[]
    for cell in cells.all():
        skill=cell.inner_text().strip(); k=norm(skill)
        if k not in profile or k in seen: raise ValueError('Unknown or duplicate skill: '+skill)
        seen.add(k); row=cell.locator('xpath=..'); buttons=row.locator('button.skillRatingCircleBtn')
        score=profile[k]
        if type(score) is not int or not 1<=score<=5: raise ValueError('Invalid rating: '+skill)
        label=LABELS[score-1]
        if buttons.count()!=5: raise ValueError('Unexpected rating controls: '+skill)
        actual_labels=[button.get_attribute('aria-label') or '' for button in buttons.all()]
        # Normalize punctuation and spacing, but verify every level in the row.
        mapping={}
        for i,raw in enumerate(actual_labels):
            matches=[level for level in LABELS if norm(raw)==k+norm(level)]
            if len(matches)!=1 or matches[0] in mapping:
                raise ValueError(f'Rating label mismatch: {skill}; expected {label}; actual labels={actual_labels!r}')
            mapping[matches[0]]=i
        if set(mapping)!=set(LABELS): raise ValueError('Incomplete rating labels: '+skill)
        chosen.append((row,buttons.nth(mapping[label])))
    if seen!=set(profile): raise ValueError('Skill list differs from approved profile')
    for row,target in chosen:
        if target.get_attribute('aria-pressed')!='true': target.click()
        expect(target).to_have_attribute('aria-pressed','true')
        expect(row.locator('button.skillRatingCircleBtn[aria-pressed="true"]')).to_have_count(1)
    textarea=page.locator('textarea[name="description"]:visible')
    expect(textarea).to_have_count(1)
    textarea.fill(r['_note']); expect(textarea).to_have_value(r['_note'])
    for row,target in chosen:
        expect(target).to_have_attribute('aria-pressed','true')
        expect(row.locator('button.skillRatingCircleBtn[aria-pressed="true"]')).to_have_count(1)
    return len(chosen)
def resources():
    def read(path):
        try: return Path(path).read_text().strip()
        except OSError: return ''
    def mb(value):
        return round(int(value)/1048576,1) if value.isdigit() else None
    return {'memory_mb':mb(read('/sys/fs/cgroup/memory.current') or read('/sys/fs/cgroup/memory/memory.usage_in_bytes')),'limit_mb':mb(read('/sys/fs/cgroup/memory.max') or read('/sys/fs/cgroup/memory/memory.limit_in_bytes')),'memory_events':read('/sys/fs/cgroup/memory.events'),'cpu_stat':read('/sys/fs/cgroup/cpu.stat'),'engine':'Chromium' if CLOUD else 'Firefox'}

def worker():
    global busy,connected,remote_image,remote_preview
    pw=ctx=page=browser=None
    while True:
        action,d=jobs.get()
        try:
            if action=='connect':
                if ctx: ctx.close()
                if browser: browser.close()
                if pw: pw.stop()
                pw=ctx=page=browser=None
                remote_image=remote_preview=None
                connected=False; pw=bot.sync_playwright().start()
                if CLOUD:
                    browser=pw.chromium.launch(headless=True,args=["--disable-dev-shm-usage","--disable-gpu","--renderer-process-limit=1","--disable-background-networking"])
                    saved=db.settings.find_one({'_id':'cloud_session'})
                    ctx=browser.new_context(viewport={'width':1000,'height':750}, **({'storage_state':json.loads(cipher.decrypt(saved['data'].encode()))} if saved else {}))
                    ctx.route('**/*',lambda route: route.abort() if route.request.resource_type in ('media','font') else route.continue_())
                    page=ctx.new_page(); page.goto(bot.BASE,wait_until='domcontentloaded'); remote_image=page.screenshot(); logs.append('Remote browser opened. Sign in using remote controls.')
                else:
                    ctx=pw.firefox.launch_persistent_context(str(ROOT/'private_browser'),headless=False); page=ctx.pages[0] if ctx.pages else ctx.new_page(); page.goto(bot.BASE); connected=True; logs.append('Login window opened. Sign in before collecting.')
            elif action=='disconnect':
                pass
            elif action in ('remote_click','remote_type','remote_key','remote_refresh','remote_save','remote_clear'):
                if not CLOUD or not page: raise ValueError('Open remote browser first')
                if action=='remote_click': page.mouse.click(float(d['x']),float(d['y']))
                elif action=='remote_type': page.keyboard.insert_text(str(d['text'])[:2000])
                elif action=='remote_key':
                    if d['key'] not in ('Enter','Tab','Backspace','Control+a','Escape'): raise ValueError('Invalid key')
                    page.keyboard.press(d['key'])
                elif action=='remote_clear':
                    db.settings.delete_one({'_id':'cloud_session'}); ctx.clear_cookies(); page.goto(bot.BASE); connected=False
                elif action=='remote_save':
                    if not page.url.startswith(bot.BASE+'/') and page.url!=bot.BASE: raise ValueError('Unexpected login origin')
                    db.settings.replace_one({'_id':'cloud_session'},{'_id':'cloud_session','data':cipher.encrypt(json.dumps(ctx.storage_state()).encode()).decode()},upsert=True); connected=True; logs.append('Session saved; collection will verify access.')
                page.wait_for_timeout(500); remote_image=page.screenshot()

            else:
                if not ctx or not connected: raise ValueError('Connect account first')
                p=d['period']; m=month(p)
                if action=='collect':
                    old={r['feedback_url']:r for r in m['rows']}; rows=[]
                    activity.update(phase='Collecting',period=p,rows=[],done=0,total=len(d['classes']))
                    def update(message):
                        activity['message']=message; logs.append(message)
                    def discovered(r):
                        r['level']=old.get(r['feedback_url'],{}).get('level') or 'normal'
                        if old.get(r['feedback_url'],{}).get('custom_scores'): r['custom_scores']=copy.deepcopy(old[r['feedback_url']]['custom_scores'])
                        activity['rows'].append(copy.deepcopy(r))
                    for c in d['classes']:
                        update('Opening '+c['name'])
                        rows.extend(bot.collect_class_students(page,c['name'],c['url'],discovered,update))
                        activity['done']+=1
                    if not rows or len({r['feedback_url'] for r in rows})!=len(rows): raise ValueError('Empty or duplicate roster')
                    if any(r['feedback_url'] in other['progress'] for q,other in state['months'].items() if q!=p for r in rows): raise ValueError('Report links already used in another month')
                    m.update(rows=rows,classes=d['classes'],collected=True); persist(); logs.append(f'Collected {len(rows)} students')
                else:
                    rows=[r for r in m['rows'] if not d.get('targets') or r['feedback_url'] in d['targets']] if action=='run' else [r for r in m['rows'] if m['progress'].get(r['feedback_url']) not in ('SUCCESS','SUCCESS_MANUAL','IN_FLIGHT','UNCERTAIN')][:1]
                    activity.update(phase='Evaluating' if action=='run' else 'Preview',period=p,rows=[],done=0,total=len(rows))
                    for r in rows:
                        import time
                        while pause_event.is_set() and not stop_event.is_set():
                            activity['message']='Paused between students'; time.sleep(.25)
                        if stop_event.is_set(): logs.append('Stopped safely between students'); break
                        activity['message']='Processing '+r['student_name']; logs.append(activity['message'])
                        key=r['feedback_url']
                        if m['progress'].get(key) in ('SUCCESS','SUCCESS_MANUAL','IN_FLIGHT','UNCERTAIN'):
                            activity['done']+=1; continue
                        child=page if CLOUD else ctx.new_page(); attempted=False
                        try:
                            r['_note']=note_for(p,m,r); r['_level']=r['level']; r['_scores']=copy.deepcopy(r.get('custom_scores',{}).get(r['level'],m.get('profiles',state['profiles'])[r['level']])); fill(child,r,r['_scores'])
                            if action=='preview':
                                if CLOUD: remote_preview=child.screenshot(full_page=True)
                                logs.append('Preview filled; no submission.'); break
                            m['progress'][key]='IN_FLIGHT'; persist(); attempted=True
                            # Existing API verifier, with retry dispatch removed in bot module.
                            status,detail=bot.submit_and_verify(child,r); m['progress'][key]=status if status=='SUCCESS' else 'UNCERTAIN'; persist(); logs.append(r['student_name']+': '+m['progress'][key]+' — '+detail)
                        except Exception as e:
                            if action=='run': m['progress'][key]='UNCERTAIN' if attempted else 'FAILED_BEFORE_SUBMIT'; persist()
                            logs.append(str(e)); break
                        finally:
                            if not CLOUD and action!='preview': child.close()
                            if CLOUD and not child.is_closed():
                                try: child.goto('about:blank')
                                except Exception: pass
                            activity['done']+=1
        except Exception as e:
            logs.append(str(e)); activity['message']='Error: '+str(e)
            if CLOUD: logs.append('Resource diagnostics: '+json.dumps(resources()))
        finally:
            if CLOUD and (action in ('collect','run','preview','disconnect') or (browser and not browser.is_connected()) or 'crash' in activity.get('message','').lower()):
                for obj in (ctx,browser):
                    try:
                        if obj: obj.close()
                    except Exception: pass
                try:
                    if pw: pw.stop()
                except Exception: pass
                pw=ctx=page=browser=None; connected=False; remote_image=None
                logs.append('Browser resources released. Reconnect to restore saved session.')
            with lock:
                busy=False; activity['phase']='Idle'
                if db is not None and not storage_error and action in ('collect','run'):
                    try: sync_collections()
                    except Exception: logs.append('Projection sync failed; primary workspace retained')
if db is not None and not storage_error:
    try:
        db.settings.update_one({'_id':'pre_v5_backup'},{'$setOnInsert':{'state':copy.deepcopy(state)}},upsert=True)
        sync_collections()
    except Exception: storage_error='V5 collection synchronization failed; check database permissions'
threading.Thread(target=worker,daemon=True).start()
@app.middleware('http')
async def guard(request:Request,call_next):
    if request.url.path=='/health': return Response(status_code=503 if storage_error else 200)
    if CLOUD:
        try:
            scheme,encoded=request.headers.get('authorization','').split(' ',1)
            user,password=base64.b64decode(encoded,validate=True).decode().split(':',1)
            valid=scheme.lower()=='basic' and hmac.compare_digest(user.encode(),os.getenv('APP_USER','admin').encode()) and hmac.compare_digest(password.encode(),os.environ['APP_PASSWORD'].encode())
        except Exception: valid=False
        if not valid: return Response('Authentication required',401,headers={'WWW-Authenticate':'Basic realm="SkillCode", charset="UTF-8"'})
    elif request.headers.get('host','').split(':')[0] not in ('localhost','127.0.0.1'): return HTMLResponse('Local access only',403)
    if request.url.path.startswith('/api') and request.headers.get('x-token')!=token: return HTMLResponse('Forbidden',403)
    response=await call_next(request)
    response.headers["Cache-Control"]="no-store"
    response.headers["X-Frame-Options"]="DENY"
    return response
@app.get('/')
def home(): return HTMLResponse((ROOT/'index.html').read_text(encoding='utf8').replace('__TOKEN__',token))
@app.get('/api/browser-image')
def browser_image(kind:str='login'):
    data=remote_preview if kind=='preview' else remote_image
    return Response(data or b'',media_type='image/png',status_code=200 if data else 404)
@app.get('/api/state')
def get_state(): return {**state,'busy':busy,'connected':connected,'log':logs[-100:],'storage':storage_error or ('MongoDB Atlas' if db is not None else 'Local file'),'error':storage_error,'skills':SKILLS,'activity':activity,'default_notes':NOTES,'resources':resources()}
@app.get('/api/backup')
def backup():
    with lock:
        if busy: raise HTTPException(409,'Wait until execution finishes')
        return {'format':'skillcode-v5','state':copy.deepcopy(state)}

def validate_backup(value):
    if not isinstance(value,dict) or value.get('format')!='skillcode-v5': raise ValueError('Invalid backup format')
    candidate=value['state']
    if set(candidate)!= {'months','profiles'}: raise ValueError('Invalid workspace')
    for period,m in candidate['months'].items():
        if not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])',period): raise ValueError('Invalid month')
        if not isinstance(m['progress'],dict) or not isinstance(m['rows'],list): raise ValueError('Invalid month data')
        for r in m['rows']:
            bot.parse_sample(r['feedback_url'])
            if r['level'] not in KEYS or not r['student_name'] or not r['class_name']: raise ValueError('Invalid student')
        for k in KEYS:
            if not m['notes'][k] or not all(isinstance(n,str) and n.strip() for n in m['notes'][k]): raise ValueError('Invalid notes')
    return copy.deepcopy(candidate)

@app.post('/api/{action}')
def command(action:str,d:dict):
    global busy
    with lock:
        if action in ('pause','resume','stop'):
            if not busy or activity['phase'] not in ('run','Evaluating'): raise HTTPException(409,'No evaluation running')
            if action=='pause': pause_event.set()
            elif action=='resume': pause_event.clear()
            else: stop_event.set(); pause_event.clear()
            return {'ok':True}
        if busy: raise HTTPException(409,'Job running')
        if storage_error: raise HTTPException(503,storage_error)
        try:
            if action=='restore':
                candidate=validate_backup(d['backup'])
                # Never erase current submission protection when restoring older data.
                for period,m in state['months'].items():
                    target=candidate['months'].setdefault(period,copy.deepcopy(m))
                    for url,status in m['progress'].items():
                        if status in ('SUCCESS','SUCCESS_MANUAL','IN_FLIGHT','UNCERTAIN'):
                            target['progress'][url]=status
                            oldrow=next((r for r in m['rows'] if r['feedback_url']==url),None)
                            if oldrow:
                                target['rows']=[r for r in target['rows'] if r['feedback_url']!=url]+[copy.deepcopy(oldrow)]
                recovery={'format':'skillcode-v5','state':copy.deepcopy(state)}
                if db is not None: db.settings.replace_one({'_id':'before_restore'},{'_id':'before_restore','state':recovery['state']},upsert=True)
                else: (ROOT/'private_before_restore.json').write_text(json.dumps(recovery,ensure_ascii=False),encoding='utf8')
                state.clear(); state.update(candidate); persist(); return {'ok':True}
            if action in ('connect','disconnect') or (CLOUD and action in ('remote_click','remote_type','remote_key','remote_refresh','remote_save','remote_clear')): pass
            else:
                p=d['period']; m=month(p)
                if action=='resolve_report':
                    url=d['url']; target=d['status']
                    if target not in ('SUCCESS_MANUAL','PENDING') or d.get('confirmed') is not True: raise ValueError('Explicit review confirmation required')
                    row=next((r for r in m['rows'] if r['feedback_url']==url),None)
                    old=m['progress'].get(url)
                    if not row or old not in ('UNCERTAIN','IN_FLIGHT'): raise ValueError('Only uncertain reports can be resolved')
                    previous=copy.deepcopy(row)
                    row.setdefault('review_history',[]).append({'from':old,'to':target,'at':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),'method':'manual review'})
                    m['progress'][url]=target
                    try: persist()
                    except Exception:
                        row.clear(); row.update(previous); m['progress'][url]=old
                        raise
                    logs.append('Manual report review: '+row['student_name']+' -> '+target)
                    return {'ok':True}
                if action=='profiles':
                    values=d['profiles']; expected={norm(x) for x in SKILLS}
                    if set(values)!=set(KEYS) or any(set(v)!=expected or any(type(n) is not int or not 1<=n<=5 for n in v.values()) for v in values.values()): raise ValueError('Invalid profiles')
                    targets=set(d.get('targets',[])); scope=d.get('scope')
                    if scope=='month': m['profiles']=copy.deepcopy(values)
                    elif scope not in ('selected','reset'): raise ValueError('Invalid scope')
                    if scope!='month' and not targets: raise ValueError('Select students')
                    for r in m['rows']:
                        if m['progress'].get(r['feedback_url']) in ('SUCCESS','SUCCESS_MANUAL','IN_FLIGHT','UNCERTAIN'): continue
                        if scope=='month' or r['feedback_url'] in targets:
                            if scope=='selected': r['custom_scores']=copy.deepcopy(values)
                            else: r.pop('custom_scores',None)
                    persist(); return {'ok':True}
                if action=='import':
                    if m['collected']: raise ValueError('Import into a historical month only')
                    rows=list(csv.DictReader(io.StringIO(d['csv'].lstrip('\ufeff'))))
                    for r in rows:
                        bot.parse_sample(r['feedback_url']); r['level']=bot.LEVEL_ALIASES.get(r.get('level','').lower(),'')
                        if not bot.extract_student_id(r['feedback_url']) or not r['level']: raise ValueError('Invalid roster row')
                    m['rows']=rows; persist(); return {'ok':True}
                if action=='reuse':
                    source=d['source']
                    if source>=p or source not in state['months']: raise ValueError('Choose an earlier month')
                    previous={bot.extract_student_id(r['feedback_url']):r for r in state['months'][source]['rows']}
                    matched=0
                    for r in m['rows']:
                        old=previous.get(bot.extract_student_id(r['feedback_url']),{})
                        if m['progress'].get(r['feedback_url']) in ('SUCCESS','SUCCESS_MANUAL','IN_FLIGHT','UNCERTAIN'): continue
                        if old.get('level') in KEYS and bot.compact_name(old.get('student_name',''))==bot.compact_name(r['student_name']):
                            r['level']=old['level']; matched+=1
                    persist(); logs.append(f'Reused {matched} levels from {source}'); return {'ok':True,'matched':matched}
                if action=='collect':
                    if not d['classes']: raise ValueError('Add class links')
                    for c in d['classes']: bot.parse_sample(c['url'])
                if action in ('save','preview','run'):
                    if len(d['levels'])!=len(m['rows']) or any(k not in KEYS for k in d['levels']): raise ValueError('Review all levels')
                    if any(not d['notes'].get(k) or not all(isinstance(n,str) and n.strip() for n in d['notes'][k]) for k in KEYS): raise ValueError('Missing notes')
                    if action!='save' and (not m['collected'] or not m['rows']): raise ValueError('Collect current month first')
                    if action=='run' and d.get('confirm')!='RUN': raise ValueError('Confirmation required')
                    for r,k in zip(m['rows'],d['levels']):
                        if m['progress'].get(r['feedback_url']) not in ('SUCCESS','SUCCESS_MANUAL','IN_FLIGHT','UNCERTAIN'): r['level']=k
                    m['notes']=d['notes']; persist()
                    if action=='save': return {'ok':True}
                if action not in ('collect','preview','run'): raise ValueError('Unknown action')
            pause_event.clear(); stop_event.clear(); activity.update(phase=action,period=d.get('period',''),message='Starting '+action,rows=[],done=0,total=0); busy=True; jobs.put((action,d)); return {'ok':True}
        except Exception as e: raise HTTPException(400,str(e))
