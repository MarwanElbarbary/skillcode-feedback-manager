"""One isolated runtime per authenticated browser session, one shared Chromium slot."""
from __future__ import annotations
import copy,csv,hashlib,io,json,math,queue,re,secrets,threading,time
from fastapi import HTTPException
import skillcode_bot as bot
from feedback import KEYS,SKILLS,NOTES,profiles,norm,fill,validate_backup,resources
from identity import IdentityError,origin
from storage import WorkspaceError

CONFIRMED={"SUCCESS","SUCCESS_MANUAL"}
PROTECTED=CONFIRMED|{"IN_FLIGHT","UNCERTAIN"}
JOB_ACTIONS={"collect","preview","run"}
LOGIN_ACTIONS={"connect","remote_clear","remote_click","remote_type","remote_key","remote_refresh","remote_scroll","remote_save","disconnect"}

# A browser launched for an abandoned login must not occupy a slot indefinitely.
LOGIN_QUEUE_TIMEOUT=30.0
PREAUTH_CLIENT_IDLE=45.0
LOGIN_CANCEL_ACTIONS={"connect","remote_clear"}

class LoginWaitEnded(Exception):
    def __init__(self,message,status="closed"):
        super().__init__(message);self.status=status

class BrowserGate:
    def __init__(self,slots=1):
        # One slot is the conservative default for Render's 512 MB service.
        # A larger instance can explicitly opt into concurrent isolated browsers.
        self.slots=max(1,min(4,int(slots)))
        self.cv=threading.Condition();self.waiters=[];self.holders=set()
    def acquire(self,r,login=False):
        started=time.monotonic()
        with self.cv:
            self.waiters.append(r)
            try:
                while True:
                    if login:
                        r.login_checkpoint()
                        remaining=LOGIN_QUEUE_TIMEOUT-(time.monotonic()-started)
                        if remaining<=0:
                            raise LoginWaitEnded("All browser slots are busy. No login was started. Try again when another operation finishes.","unavailable")
                    elif r.closed or r.stop_event.is_set():
                        raise ValueError("Queued job cancelled")
                    if len(self.holders)<self.slots and self.waiters[0] is r:
                        self.holders.add(r);return
                    if login:
                        r.set_browser("queued",f"Browser in use. Retrying for up to {max(1,math.ceil(remaining))} seconds. You can cancel.",clear=True)
                    else:
                        r.set_browser("queued",f"Waiting for browser. Queue position: {self.waiters.index(r)+1}",clear=True)
                    self.cv.wait(.4)
            finally:
                self.waiters.remove(r);self.cv.notify_all()
    def release(self,r):
        with self.cv:
            self.holders.discard(r)
            self.cv.notify_all()
    def position(self,r):
        # Lock-free read; callers may already hold the runtime lock.
        waiting=list(self.waiters)
        return waiting.index(r)+1 if r in waiting else 0

class Runtime:
    def __init__(self,store,verifier,gate):
        self.store=store;self.verifier=verifier;self.gate=gate
        self.sid=secrets.token_urlsafe(32);self.token=secrets.token_urlsafe(32);self.lease=secrets.token_urlsafe(24)
        self.lock=threading.RLock();self.jobs=queue.Queue();self.stop_event=threading.Event();self.pause_event=threading.Event()
        self.finish_nonce=None;self.dashboard_seen=False;self.initial_projection_pending=False;self.closed=False;self.authenticated=False;self.verified=False;self.user=None;self.uid=None;self.connected=False;self.busy=False;self.job_action=None;self.login_action=None;self.paused=False
        self.state={"months":{},"profiles":copy.deepcopy(profiles)}
        self.published_state=copy.deepcopy(self.state)
        self.logs=[];self.storage_error="";self.activity={"phase":"Idle","message":"Ready","period":"","rows":[],"done":0,"total":0}
        self.remote_image=None;self.remote_preview=None;self.browser_revision=0;self.preview_revision=0
        self.browser_status="closed";self.browser_message="Open SkillCode login";self.last_seen=time.time();self.created=time.time()
        self.thread=threading.Thread(target=self.worker,daemon=True);self.thread.start()
    def set_browser(self,status,message,clear=False):
        with self.lock:
            if self.login_action in LOGIN_CANCEL_ACTIONS and self.stop_event.is_set() and status in ("queued","opening","login"):
                return
            self.browser_status=status;self.browser_message=message
            if clear:self.remote_image=None;self.browser_revision+=1
    def update_frame(self,page):
        with self.lock:rev=self.browser_revision
        data=page.screenshot(timeout=5000,animations="disabled")
        with self.lock:
            if rev==self.browser_revision and data!=self.remote_image:self.remote_image=data;self.browser_revision+=1
    def sync_collections(self):
        self.store.sync(self.uid,self.lease,copy.deepcopy(self.state),copy.deepcopy(self.activity),self.logs,bot.extract_student_id)
    def persist(self):
        if not self.uid: raise RuntimeError("Not authenticated")
        self.store.save(self.uid,self.lease,self.state)
        with self.lock:self.published_state=copy.deepcopy(self.state)
        if not self.busy:
            try:self.sync_collections()
            except Exception:self.logs.append("Projection sync failed; primary workspace saved")
    def user_state(self):
        # No global roster or other user's runtime is ever exposed.
        with self.lock:
            return {**copy.deepcopy(self.published_state),"busy":self.busy,"connected":self.connected,"log":self.logs[-100:],"storage":"MongoDB Atlas","error":self.storage_error,"skills":SKILLS,"activity":copy.deepcopy(self.activity),"default_notes":NOTES,"resources":resources(),"browser":self.browser_state(),"user":{"name":self.user["display_name"],"role":self.user["role"]},"queue_position":self.gate.position(self),"job":{"action":self.job_action,"can_control":self.busy and self.job_action in JOB_ACTIONS,"pause_requested":self.pause_event.is_set(),"paused":self.paused,"stop_requested":self.stop_event.is_set()}}
    def browser_state(self):
        return {"cloud":True,"status":self.browser_status,"message":self.browser_message,"image_revision":self.browser_revision,"image_available":self.remote_image is not None,"preview_revision":self.preview_revision,"preview_available":self.remote_preview is not None}
    def login_state(self):
        with self.lock:return {"busy":self.busy,"browser":self.browser_state(),"verified":self.verified,"queue_position":self.gate.position(self),"configured":self.verifier.configured,"can_cancel_login":self.busy and self.login_action in LOGIN_CANCEL_ACTIONS and not self.stop_event.is_set()}
    def backup(self):
        with self.lock:
            if self.busy: raise HTTPException(409,"Wait until operation finishes")
            return {"format":"skillcode-v7","instructor_id":self.uid,"state":copy.deepcopy(self.state)}
    def validate_restore(self,b):
        if b.get("format")=="skillcode-v7":
            if b.get("instructor_id")!=self.uid: raise ValueError("This backup belongs to another instructor")
        elif b.get("format")=="skillcode-v5":
            if self.user.get("role")!="admin":raise ValueError("Only the legacy owner can restore a V6 backup")
        else: raise ValueError("Invalid backup format")
        return validate_backup({"format":"skillcode-v5","state":b["state"]})
    def close(self):
        with self.lock:
            self.closed=True;self.authenticated=False;self.verified=False;self.stop_event.set();self.pause_event.clear();self.remote_image=None;self.remote_preview=None
            self.jobs.put(("shutdown",{}))
    def enqueue_login(self,action,data):
        with self.lock:
            if self.closed or self.uid or self.verified: raise HTTPException(403,"Start a new session")
            if action not in LOGIN_ACTIONS:raise HTTPException(404)
            if self.busy:
                # Cancel out-of-band: putting disconnect behind a blocked
                # connect action in the same worker queue cannot stop it.
                if action=="disconnect" and self.login_action in LOGIN_CANCEL_ACTIONS:
                    self.stop_event.set()
                    self.set_browser("cancelling","Cancelling your login request…",clear=True)
                    return
                raise HTTPException(409,"Browser operation in progress")
            if action=="connect" and not self.verifier.configured:raise HTTPException(503,"Identity verification configuration is incomplete")
            if action not in ("connect","remote_clear","disconnect") and self.browser_status!="login":raise HTTPException(409,"Open login first")
            if action in LOGIN_CANCEL_ACTIONS:
                self.stop_event.clear()
                self.set_browser("queued","Requesting an available browser…",clear=True)
            self.login_action=action
            self.busy=True;self.jobs.put((action,data))
    def login_checkpoint(self):
        """Only pre-authentication browser work is subject to client presence."""
        if self.closed or self.stop_event.is_set():
            raise LoginWaitEnded("Login request cancelled. Open SkillCode login when ready.")
        if time.time()-self.last_seen>PREAUTH_CLIENT_IDLE:
            raise LoginWaitEnded("Login page was inactive. Open SkillCode login again.")
    def checkpoint(self, message=None):
        """Cooperative pause/stop before browser operations; never interrupt a write."""
        if self.closed or self.stop_event.is_set():
            raise bot.AutomationCancelled("Stopped safely.")
        if self.pause_event.is_set():
            before=message or self.activity.get("message","")
            with self.lock:self.paused=True;self.activity["message"]="Paused at a safe point. Resume or stop."
            start=time.monotonic()
            try:
                while self.pause_event.is_set():
                    if self.closed or self.stop_event.is_set():raise bot.AutomationCancelled("Stopped safely.")
                    if time.monotonic()-start>180:
                        self.stop_event.set();raise bot.AutomationCancelled("Paused for three minutes; stopped to release the shared browser.")
                    time.sleep(.2)
            finally:
                with self.lock:self.paused=False
            if self.closed or self.stop_event.is_set():raise bot.AutomationCancelled("Stopped safely.")
            self.activity["message"]=before
        if message:self.activity["message"]=message

    def worker(self):
        pw=ctx=page=browser=None;session=None;login_touch=0
        def release():
            nonlocal pw,ctx,page,browser
            for obj in (ctx,browser):
                if obj:
                    try:obj.close()
                    except Exception:pass
            if pw:
                try:pw.stop()
                except Exception:pass
            pw=ctx=page=browser=None
            self.gate.release(self)
        def launch(snapshot=None):
            nonlocal pw,ctx,page,browser
            self.gate.acquire(self,login=snapshot is None)
            if snapshot:self.checkpoint()
            else:self.login_checkpoint()
            self.set_browser("opening" if not snapshot else "working","Opening isolated browser…")
            pw=bot.sync_playwright().start()
            browser=pw.chromium.launch(headless=True,args=["--disable-dev-shm-usage","--disable-gpu","--renderer-process-limit=1","--disable-background-networking"])
            if snapshot is None:self.login_checkpoint()
            ctx=browser.new_context(viewport={"width":1000,"height":750},service_workers="block",**({"storage_state":snapshot["storage"]} if snapshot else {}))
            ctx.route("**/*",self.verifier.allow)
            if snapshot and snapshot.get("tab"):
                ctx.add_init_script("if(location.origin==="+json.dumps(bot.BASE)+"){const values="+json.dumps(snapshot["tab"])+";for(const [k,v] of Object.entries(values)){if(sessionStorage.getItem(k)===null)sessionStorage.setItem(k,v)}}")
            page=ctx.new_page();page.set_default_timeout(12000);page.set_default_navigation_timeout(35000)
            if snapshot is None:self.login_checkpoint()
        def snapshot():
            # Cookie/localStorage capture is sufficient for cookie-backed
            # authentication; IndexedDB is optional. Verify the account again
            # after restoring the snapshot before every automation job.
            try:storage=ctx.storage_state(indexed_db=True)
            except Exception:storage=ctx.storage_state()
            return {"storage":storage,"tab":page.evaluate("()=>Object.fromEntries(Object.entries(sessionStorage))") if origin(page.url)==origin(bot.BASE) else {}}
        def authorize_job():
            if self.closed or not self.store.permitted(self.uid) or not self.store.heartbeat(self.uid,self.lease):
                raise IdentityError("Instructor access expired or disabled.")
        def verify():
            return self.verifier.verify(ctx,page)
        try:
            while not self.closed:
                try:action,d=self.jobs.get(timeout=2.5)
                except queue.Empty:
                    # Derived collections are refreshed after the dashboard
                    # session is established, not on the login critical path.
                    with self.lock:
                        project=self.initial_projection_pending and self.authenticated and not self.busy and not self.closed
                        if project:self.initial_projection_pending=False;self.busy=True
                    if project:
                        try:self.sync_collections()
                        except Exception:self.logs.append("Projection synchronization failed; primary workspace retained")
                        finally:
                            with self.lock:self.busy=False
                    if page and self.browser_status=="login":
                        if time.time()-self.last_seen>PREAUTH_CLIENT_IDLE or time.monotonic()-login_touch>180:
                            release();self.set_browser("closed","Unused login browser released. Open a fresh login.",clear=True)
                        elif not self.busy:
                            try:self.update_frame(page)
                            except Exception:pass
                    continue
                if action=="shutdown" or self.closed:break
                stage=action
                try:
                    if action in ("connect","remote_clear"):
                        session=None;release();launch()
                        self.login_checkpoint()
                        self.verifier.test_anonymous(ctx)
                        self.login_checkpoint()
                        page.goto(bot.BASE,wait_until="domcontentloaded",timeout=35000)
                        self.login_checkpoint()
                        self.update_frame(page);login_touch=time.monotonic()
                        self.login_checkpoint()
                        # Finish atomically with respect to the cancel button.
                        with self.lock:
                            self.login_checkpoint()
                            self.set_browser("login","Sign in on SkillCode, then verify account.")
                    elif action=="disconnect":
                        session=None;release();self.set_browser("closed","Login browser released",clear=True)
                    elif action in LOGIN_ACTIONS:
                        if not page:raise ValueError("Open SkillCode login first")
                        login_touch=time.monotonic()
                        if action=="remote_click":
                            x,y=float(d["x"]),float(d["y"])
                            if not math.isfinite(x) or not math.isfinite(y) or not (0<=x<1000 and 0<=y<750):raise ValueError("Invalid click")
                            page.mouse.click(x,y)
                        elif action=="remote_type":page.keyboard.insert_text(str(d["text"])[:2000])
                        elif action=="remote_key":
                            if d["key"] not in ("Enter","Tab","Shift+Tab","Backspace","Control+a","Escape","ArrowDown","ArrowUp"):raise ValueError("Invalid key")
                            page.keyboard.press(d["key"])
                        elif action=="remote_scroll":
                            dy=float(d["dy"])
                            if not math.isfinite(dy):raise ValueError("Invalid scroll")
                            page.mouse.wheel(0,max(-1200,min(1200,dy)))
                        elif action=="remote_save":
                            stage="IDENTITY"
                            self.set_browser("verifying","Checking the signed-in SkillCode account…")
                            identity=verify()
                            stage="REGISTER"
                            self.set_browser("verifying","Account verified. Checking instructor approval…",clear=True)
                            user=self.store.register(identity)
                            if self.closed:raise IdentityError("Session closed")
                            if user["status"]!="active":
                                release()
                                message={
                                    "removed":"This account has been removed by the administrator. Contact the administrator to request access.",
                                    "suspended":"Access has been suspended by the administrator.",
                                }.get(user["status"],"This verified SkillCode account needs administrator approval. Sign in again after approval.")
                                self.set_browser("pending" if user["status"]=="pending" else "denied",message,clear=True)
                                continue
                            # Capture the browser session before claiming a database
                            # lease, avoiding stale leases if Chromium fails.
                            stage="SESSION"
                            self.set_browser("verifying","Saving the private browser session…",clear=True)
                            session=snapshot()
                            stage="WORKSPACE"
                            self.set_browser("verifying","Opening your private workspace and checking previous feedback…",clear=True)
                            saved=self.store.acquire(user["_id"],self.lease,{"months":{},"profiles":copy.deepcopy(profiles)})
                            self.uid=user["_id"];self.user=user
                            self.state=saved;self.published_state=copy.deepcopy(saved)
                            release()
                            # Do not block sign-in on derived Atlas projections.
                            # The authoritative workspace has already been opened.
                            with self.lock:self.connected=True;self.verified=True;self.initial_projection_pending=True
                            self.set_browser("ready","Account verified. Your private workspace is ready.",clear=True)
                            print("[V8.2] login verified; workspace opened",flush=True)
                        if page and action not in ("remote_save","connect","remote_clear"):
                            page.wait_for_timeout(350);self.update_frame(page)
                    else:
                        self.checkpoint()
                        authorize_job()
                        if not session or not self.connected:raise IdentityError("Sign in again to SkillCode.")
                        launch(session)
                        self.checkpoint()
                        identity=verify()
                        if str(identity["id"])!=str(self.user["provider_id"]):raise IdentityError("SkillCode account changed. Sign in again.")
                        self.checkpoint()
                        self.execute(action,d,page,authorize_job)
                        session=snapshot()
                except LoginWaitEnded as e:
                    session=None;release()
                    self.set_browser(e.status,str(e),clear=True)
                except Exception as e:
                    if action in LOGIN_CANCEL_ACTIONS and self.stop_event.is_set():
                        session=None;release()
                        self.set_browser("closed","Login request cancelled. Open SkillCode login when ready.",clear=True)
                    elif action in LOGIN_ACTIONS:
                        # Report only stage and exception class/number; never
                        # log exception repr, credentials, response body or PII.
                        code=getattr(e,"code",None)
                        diagnostic=f"{stage}/{type(e).__name__}"+(f"/{code}" if type(code) is int else "")
                        print(f"[V8.2] login failure {diagnostic}",flush=True)
                        if isinstance(e,(IdentityError,WorkspaceError)):msg=str(e)+f" [{diagnostic}]"
                        elif action!="remote_save" and isinstance(e,ValueError):msg="Invalid browser action."
                        else:
                            descriptions={"IDENTITY":"SkillCode identity check failed.","REGISTER":"Account approval lookup failed in MongoDB.","SESSION":"Could not save this private browser session.","WORKSPACE":"Could not open or initialize your MongoDB workspace."}
                            msg=descriptions.get(stage,"Login operation failed.")+f" [{diagnostic}]"
                        if page and action=="remote_save":
                            try:self.update_frame(page)
                            except Exception:pass
                        self.set_browser("login" if page and action not in ("connect","remote_clear") else "error",msg,clear=not page or action in ("connect","remote_clear"))
                        if action in ("connect","remote_clear") or self.uid or not browser or not browser.is_connected():
                            release();self.set_browser("error",msg,clear=True)
                            if self.uid and not self.verified:
                                try:self.store.release(self.uid,self.lease)
                                except Exception:pass
                                self.uid=None;self.user=None;self.state={"months":{},"profiles":copy.deepcopy(profiles)};self.published_state=copy.deepcopy(self.state)
                    else:
                        if isinstance(e,bot.AutomationCancelled) or self.stop_event.is_set() and isinstance(e,ValueError) and str(e)=="Queued job cancelled":
                            msg=str(e)+(" Previous roster retained; incomplete collection was not saved." if action=="collect" else " Completed submissions are preserved.")
                            self.logs.append(msg);self.activity["message"]=msg
                        else:
                            msg=str(e) if isinstance(e,(IdentityError,ValueError)) else "Automation stopped: "+type(e).__name__+". Review statuses before running again."
                            self.logs.append(msg);self.activity["message"]=msg
                            if isinstance(e,IdentityError):session=None;self.connected=False
                finally:
                    if action not in LOGIN_ACTIONS:
                        with self.lock:self.job_action=None;self.paused=False
                        release()
                        self.set_browser("ready" if self.connected else "closed","Current SkillCode login ready." if self.connected else "Sign out and sign in again.",clear=True)
                        try:self.sync_collections()
                        except Exception:self.logs.append("Projection sync failed; primary workspace retained")
                    # Cancellation can race with the final screenshot or status
                    # update. Never leave a browser open after accepting cancel.
                    with self.lock:
                        cancelled=action in LOGIN_CANCEL_ACTIONS and self.stop_event.is_set()
                        if not cancelled:
                            self.busy=False;self.login_action=None;self.job_action=None;self.paused=False;self.pause_event.clear();self.stop_event.clear();self.activity["phase"]="Idle"
                    if cancelled:
                        session=None;release()
                        with self.lock:
                            self.set_browser("closed","Login request cancelled. Open SkillCode login when ready.",clear=True)
                            self.busy=False;self.login_action=None;self.job_action=None;self.paused=False;self.pause_event.clear();self.stop_event.clear();self.activity["phase"]="Idle"
        finally:
            release();session=None;self.connected=False
            if self.uid:
                try:self.store.release(self.uid,self.lease)
                except Exception:pass

    def execute(self,action,d,page,authorize):
        period=d["period"];m=self.month(period)
        if action=="collect":
            old={r["feedback_url"]:r for r in m["rows"]};rows=[]
            self.activity.update(phase="Collecting",period=period,rows=[],done=0,total=len(d["classes"]))
            def update(msg):self.checkpoint(msg);self.logs.append(msg)
            def discovered(r):
                prior=old.get(r["feedback_url"],{})
                # Match identity before reusing the current-month setting.
                matched=bot.compact_name(prior.get("student_name",""))==bot.compact_name(r["student_name"])
                if prior and m["progress"].get(r["feedback_url"]) in PROTECTED:
                    if not matched: raise ValueError("Protected report student identity changed; collection stopped")
                    r.update(copy.deepcopy(prior))
                else:
                    r["level"]=prior.get("level","normal") if matched else "normal"
                    if matched and prior.get("custom_scores"):r["custom_scores"]=copy.deepcopy(prior["custom_scores"])
                self.activity["rows"].append(copy.deepcopy(r))
            for c in d["classes"]:
                authorize()
                self.checkpoint()
                update("Opening "+c["name"])
                rows.extend(bot.collect_class_students(page,c["name"],c["url"],discovered,update,checkpoint=self.checkpoint))
                self.activity["done"]+=1
            self.checkpoint()
            if not rows or len({r["feedback_url"] for r in rows})!=len(rows):raise ValueError("Empty or duplicate roster")
            if any(r["feedback_url"] in other["progress"] for q,other in self.state["months"].items() if q!=period for r in rows):raise ValueError("Report links already used in another month")
            # Preserve protected records removed from a later collection.
            seen={r["feedback_url"] for r in rows}
            rows.extend(copy.deepcopy(r) for r in m["rows"] if r["feedback_url"] not in seen and m["progress"].get(r["feedback_url"]) in PROTECTED)
            m.update(rows=rows,classes=d["classes"],class_draft="\n".join(c["name"]+" | "+c["url"] for c in d["classes"]),collected=True)
            self.persist();self.logs.append(f"Collected {len(rows)} students");return
        rows=[r for r in m["rows"] if m["progress"].get(r["feedback_url"]) not in PROTECTED and ("targets" not in d or r["feedback_url"] in d["targets"])]
        if action=="preview":rows=rows[:1]
        self.activity.update(phase="Evaluating" if action=="run" else "Preview",period=period,rows=[],done=0,total=len(rows))
        for r in rows:
            self.checkpoint()
            authorize()
            key=r["feedback_url"]
            if m["progress"].get(key) in PROTECTED:self.activity["done"]+=1;continue
            self.activity["message"]="Processing "+r["student_name"];self.logs.append(self.activity["message"])
            attempted=False
            try:
                r["_note"]=self.note_for(period,m,r);r["_level"]=r["level"]
                r["_scores"]=copy.deepcopy(r.get("custom_scores",{}).get(r["level"],m.get("profiles",self.state["profiles"])[r["level"]]))
                fill(page,r,r["_scores"],checkpoint=self.checkpoint)
                self.checkpoint()
                if action=="preview":
                    frame=page.screenshot(full_page=True,timeout=10000)
                    with self.lock:self.remote_preview=frame;self.preview_revision+=1
                    self.logs.append("Preview filled; not submitted.");break
                authorize()
                self.checkpoint()
                if not self.store.claim(self.uid,key):
                    m["progress"][key]="UNCERTAIN";self.persist()
                    self.logs.append("Report already reserved or previously attempted. Inspect SkillCode before further action.")
                    break
                m["progress"][key]="IN_FLIGHT";self.persist();attempted=True
                self.activity["message"]="Submitting "+r["student_name"]+"; waiting for confirmation (safe stop waits here).";status,detail=bot.submit_and_verify(page,r)
                m["progress"][key]=status if status=="SUCCESS" else "UNCERTAIN"
                self.persist();self.logs.append(r["student_name"]+": "+m["progress"][key])
            except bot.AutomationCancelled:
                raise
            except Exception as e:
                if action=="run":
                    m["progress"][key]="UNCERTAIN" if attempted else "FAILED_BEFORE_SUBMIT";self.persist()
                self.logs.append(str(e));break
            finally:self.activity["done"]+=1
    def month(self, p ):
        if not re .fullmatch (r'\d{4}-(0[1-9]|1[0-2])',p ):raise ValueError ('Invalid month')
        return self.state ['months'].setdefault (p ,{'rows':[],'notes':copy .deepcopy (NOTES ),'progress':{},'classes':[],'collected':False })
    def prior(self, p ):
        out ={}
        for q in sorted (self.state ['months']):
            if q <p :
                for r in self.state ['months'][q ]['rows']:out [bot .extract_student_id (r ['feedback_url'])]=r 
        return out 
    def note_for(self, p ,m ,r ):
        options =m ['notes'][r ['level']];old =self.prior (p ).get (bot .extract_student_id (r ['feedback_url']),{}).get ('_note');choices =[n for n in options if n !=old ]or options 
        return choices [int (hashlib .sha256 ((p +r ['feedback_url']).encode ()).hexdigest (),16 )%len (choices )]
    def command(self, action :str ,d :dict ):
        with self.lock :
            if self.closed or not self.authenticated: raise HTTPException(401,'Sign in again')
            if action not in ('pause','resume','stop','restore','resolve_report','profiles','import','reuse','collect','draft','save','preview','run'):raise HTTPException(404,'Unknown action')
            if action in ('pause','resume','stop'):
                if not self.busy or self.job_action not in JOB_ACTIONS:raise HTTPException(409,"No controllable job running")
                if self.stop_event.is_set() and action!="stop":raise HTTPException(409,"Stop already requested")
                if action =='pause':self.pause_event .set ()
                elif action =='resume':self.pause_event .clear ()
                else :self.stop_event .set ();self.pause_event .clear ()
                return {'ok':True,'stop_requested':self.stop_event.is_set(),'pause_requested':self.pause_event.is_set()}
            if self.busy :raise HTTPException (409 ,'Job running')
            if self.storage_error :raise HTTPException (503 ,self.storage_error )
            try :
                if action =='restore':
                    candidate =self .validate_restore (d ['backup'])
                    # Never erase current submission protection when restoring older data.
                    for period ,m in self.state ['months'].items ():
                        target =candidate ['months'].setdefault (period ,copy .deepcopy (m ))
                        for url ,status in m ['progress'].items ():
                            if status in ('SUCCESS','SUCCESS_MANUAL','IN_FLIGHT','UNCERTAIN'):
                                target ['progress'][url ]=status 
                                oldrow =next ((r for r in m ['rows']if r ['feedback_url']==url ),None )
                                if oldrow :
                                    target ['rows']=[r for r in target ['rows']if r ['feedback_url']!=url ]+[copy .deepcopy (oldrow )]
                    self .store .before_restore (self .uid ,copy .deepcopy (self.state ))
                    old_state=copy.deepcopy(self.state)
                    self.state=candidate
                    try:
                        for month in candidate['months'].values():
                            for url,status in month['progress'].items():
                                if status in PROTECTED:self.store.seed_claim(self.uid,url)
                        self.persist()
                    except Exception:
                        self.state=old_state
                        raise
                    return {'ok':True}
                if action in ('connect','disconnect','remote_save','remote_click','remote_type','remote_key','remote_refresh','remote_clear','remote_scroll'):
                    raise ValueError ('Use the account sign-in page')
                else :
                    if action in ('collect','preview','run')and not self.connected :raise ValueError ('Open a fresh login and confirm it first')
                    p =d ['period'];m =self.month (p )
                    if action =='resolve_report':
                        url =d ['url'];target =d ['status']
                        if target not in ('SUCCESS_MANUAL','PENDING')or d .get ('confirmed')is not True :raise ValueError ('Explicit review confirmation required')
                        row =next ((r for r in m ['rows']if r ['feedback_url']==url ),None )
                        old=m["progress"].get(url,"PENDING")
                        if not row:raise ValueError("Student not found in this month")
                        if old in CONFIRMED:raise ValueError("Confirmed reports cannot be reset or submitted again")
                        # Prevent clearing a protected reservation referenced by another month.
                        from urllib.parse import urlsplit
                        path=urlsplit(url).path.rstrip("/")
                        if target=="PENDING" and any(
                            urlsplit(other_url).path.rstrip("/")==path and other_status in PROTECTED
                            for other_period,other_month in self.state["months"].items()
                            for other_url,other_status in other_month["progress"].items()
                            if (other_period,other_url)!=(p,url)
                        ):raise ValueError("Report is protected by another saved record")
                        if not self.store.heartbeat(self.uid,self.lease):raise ValueError("Workspace expired; sign in again")
                        previous=copy.deepcopy(row)
                        existed=url in m["progress"]
                        # Reserve first when manually confirmed, so a failure never
                        # leaves a confirmed report without duplicate protection.
                        if target=="SUCCESS_MANUAL":self.store.seed_claim(self.uid,url)
                        row.setdefault("review_history",[]).append({"from":old,"to":target,"at":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime()),"method":"manual review"})
                        m["progress"][url]=target
                        try:self.persist()
                        except Exception:
                            row.clear();row.update(previous)
                            if existed:m["progress"][url]=old
                            else:m["progress"].pop(url,None)
                            raise
                        if target=="PENDING":self.store.clear_claim(self.uid,url)
                        self.logs.append("Manual report review: "+row["student_name"]+" -> "+target)
                        return {"ok":True}
                    if action =='profiles':
                        values =d ['profiles'];expected ={norm (x )for x in SKILLS }
                        if set (values )!=set (KEYS )or any (set (v )!=expected or any (type (n )is not int or not 1 <=n <=5 for n in v .values ())for v in values .values ()):raise ValueError ('Invalid profiles')
                        targets =set (d .get ('targets',[]));scope =d .get ('scope')
                        if scope =='month':m ['profiles']=copy .deepcopy (values )
                        elif scope not in ('selected','reset'):raise ValueError ('Invalid scope')
                        if scope !='month'and not targets :raise ValueError ('Select students')
                        for r in m ['rows']:
                            if m ['progress'].get (r ['feedback_url'])in ('SUCCESS','SUCCESS_MANUAL','IN_FLIGHT','UNCERTAIN'):continue 
                            if scope =='month'or r ['feedback_url']in targets :
                                if scope =='selected':r ['custom_scores']=copy .deepcopy (values )
                                else :r .pop ('custom_scores',None )
                        self.persist ();return {'ok':True }
                    if action =='import':
                        if m ['collected']:raise ValueError ('Import into a historical month only')
                        rows =list (csv .DictReader (io .StringIO (d ['csv'].lstrip ('\ufeff'))))
                        for r in rows :
                            bot .parse_sample (r ['feedback_url']);r ['level']=bot .LEVEL_ALIASES .get (r .get ('level','').lower (),'')
                            if not bot .extract_student_id (r ['feedback_url'])or not r ['level']:raise ValueError ('Invalid roster row')
                        if any(not r.get('student_name') or not r.get('class_name') for r in rows) or len({r['feedback_url'] for r in rows})!=len(rows):raise ValueError('Invalid or duplicate roster rows')
                        previous={r['feedback_url']:r for r in m['rows'] if m['progress'].get(r['feedback_url']) in PROTECTED}
                        rows=[copy.deepcopy(previous.pop(r['feedback_url'])) if r['feedback_url'] in previous else r for r in rows]
                        rows.extend(copy.deepcopy(list(previous.values())))
                        m['rows']=rows;self.persist();return {'ok':True}
                    if action =='reuse':
                        source =d ['source']
                        if source >=p or source not in self.state ['months']:raise ValueError ('Choose an earlier month')
                        previous ={bot .extract_student_id (r ['feedback_url']):r for r in self.state ['months'][source ]['rows']}
                        matched =0 
                        for r in m ['rows']:
                            old =previous .get (bot .extract_student_id (r ['feedback_url']),{})
                            if m ['progress'].get (r ['feedback_url'])in ('SUCCESS','SUCCESS_MANUAL','IN_FLIGHT','UNCERTAIN'):continue 
                            if old .get ('level')in KEYS and bot .compact_name (old .get ('student_name',''))==bot .compact_name (r ['student_name']):
                                r ['level']=old ['level'];matched +=1 
                        self.persist ();self.logs .append (f'Reused {matched } levels from {source }');return {'ok':True ,'matched':matched }
                    if action =='collect':
                        if not d ['classes']:raise ValueError ('Add class links')
                        for c in d ['classes']:bot .parse_sample (c ['url'])
                    if action =='draft':
                        value =d .get ('classes_draft','')
                        if not isinstance (value ,str )or len (value )>100000 :raise ValueError ('Class draft too long')
                        m ['class_draft']=value 
                        self.persist ();return {'ok':True }
                    if action in ('save','preview','run'):
                        if len (d ['levels'])!=len (m ['rows'])or any (k not in KEYS for k in d ['levels']):raise ValueError ('Review all levels')
                        if any (not d ['notes'].get (k )or not all (isinstance (n ,str )and n .strip ()for n in d ['notes'][k ])for k in KEYS ):raise ValueError ('Missing notes')
                        if action !='save'and (not m ['collected']or not m ['rows']):raise ValueError ('Collect current month first')
                        if action =='run'and d .get ('confirm')!='RUN':raise ValueError ('Confirmation required')
                        if action in ("run","preview"):
                            eligible={r["feedback_url"] for r in m["rows"] if m["progress"].get(r["feedback_url"]) not in PROTECTED}
                            if "targets" in d:
                                targets=d["targets"]
                                if not isinstance(targets,list) or not targets or any(not isinstance(u,str) for u in targets) or not set(targets)<=eligible:
                                    raise ValueError("Choose one or more pending or failed students only. Review uncertain reports first.")
                            elif not eligible:raise ValueError("No pending students to evaluate. Review uncertain reports first.")

                        for r ,k in zip (m ['rows'],d ['levels']):
                            if m ['progress'].get (r ['feedback_url'])not in ('SUCCESS','SUCCESS_MANUAL','IN_FLIGHT','UNCERTAIN'):r ['level']=k 
                        m ['notes']=d ['notes']
                        if isinstance (d .get ('classes_draft'),str )and len (d ['classes_draft'])<=100000 :m ['class_draft']=d ['classes_draft']
                        self.persist ()
                        if action =='save':return {'ok':True }
                    if action not in ('collect','preview','run'):raise ValueError ('Unknown action')
                self.pause_event .clear ();self.stop_event .clear ();self.activity .update (phase =action ,period =d .get ('period',''),message ='Starting '+action ,rows =[],done =0 ,total =0 )
                if action in ('collect','preview','run'):
                    self.set_browser ('queued','Waiting for an available browser worker.',clear =True )
                if action =='preview':
                    self.remote_preview =None 
                    self.preview_revision +=1 
                self.job_action=action;self.paused=False;self.busy=True;self.jobs.put((action,copy.deepcopy(d)));return {'ok':True}
            except Exception as e :raise HTTPException (400 ,str (e ))
