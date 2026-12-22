"""V7: SkillCode-only verified login, isolated instructor workspaces and queued jobs."""
import os,time,secrets,threading,hmac,collections
from pathlib import Path
from urllib.parse import parse_qs
from starlette.concurrency import run_in_threadpool
from fastapi import FastAPI,Request,HTTPException
from fastapi.responses import HTMLResponse,JSONResponse,Response
from dotenv import load_dotenv
import skillcode_bot as bot
from storage import MongoStore
from identity import Verifier
from runtime import Runtime,BrowserGate,PREAUTH_CLIENT_IDLE

ROOT=Path(__file__).resolve().parent
load_dotenv(ROOT/'.env',override=False)
CLOUD=os.getenv("CLOUD_MODE","1")=="1"
COOKIE="sc_v7_session"
MAX_SESSIONS=32;MAX_PREAUTH=8;IDLE_SECONDS=3600;ABSOLUTE_SECONDS=12*3600
store=None;verifier=None;storage_error=""
try:
    verifier=Verifier(bot.BASE)
    if not os.getenv("MONGODB_URI"):raise RuntimeError("MongoDB URI required")
    store=MongoStore(os.environ["MONGODB_URI"],os.getenv("MONGODB_DB","skillcode"),verifier.owner_id)
except Exception as e:storage_error="Storage or identity configuration failed: "+type(e).__name__
app=FastAPI(title="SkillCode Feedback V8.2")
# Use only one browser on the existing free instance. Owners may increase
# this explicitly after allocating enough RAM for multiple Chromium processes.
try:
    browser_slots=int(os.getenv("SKILLCODE_BROWSER_SLOTS","1"))
    if not 1<=browser_slots<=4:raise ValueError()
except ValueError:
    browser_slots=1
    print("[V8.2] Invalid SKILLCODE_BROWSER_SLOTS; using 1",flush=True)
gate=BrowserGate(browser_slots);sessions={};retiring=[];registry=threading.RLock();attempts=collections.defaultdict(collections.deque)

def cookie(response,r):
    response.set_cookie(COOKIE,r.sid,httponly=True,secure=CLOUD,samesite="strict",path="/",max_age=ABSOLUTE_SECONDS)
    return response

def retire(r,reason="explicit_signout"):
    print(f"[V8.2] session retired: {reason}",flush=True)
    with registry:
        sessions.pop(r.sid,None)
        if r not in retiring:retiring.append(r)
    r.close()

def janitor():
    while True:
        time.sleep(10)
        with registry:
            active=list(sessions.values());old=list(retiring)
            cutoff=time.time()-600
            for ip in list(attempts):
                q=attempts[ip]
                while q and q[0]<cutoff:q.popleft()
                if not q:attempts.pop(ip,None)
        for r in active+old:
            try:
                if not r.closed:
                    expired=time.time()-r.created> (ABSOLUTE_SECONDS if r.authenticated else 600) or (not r.busy and time.time()-r.last_seen>IDLE_SECONDS)
                    # Abandoned sign-ins must not consume the preauth session
                    # cap, wait queue, or browser slot for the old ten minutes.
                    if not r.authenticated and time.time()-r.last_seen>PREAUTH_CLIENT_IDLE:expired=True
                    if expired:retire(r,"expired")
                if r.uid and r.thread.is_alive():
                    if not store.heartbeat(r.uid,r.lease):
                        retire(r,"workspace_lease_lost")
            except Exception as e:
                # A failing heartbeat prevents all later writes through the lease filter.
                retire(r,"heartbeat_failure/"+type(e).__name__)
        with registry:
            retiring[:]=[r for r in retiring if r.thread.is_alive()]
threading.Thread(target=janitor,daemon=True).start()

def get_runtime(req,auth=False,csrf=True):
    sid=req.cookies.get(COOKIE,"")
    with registry:r=sessions.get(sid)
    if not r or r.closed:
        reason="cookie_missing" if not sid else "session_not_found"
        if req.url.path in ("/","/api/state","/api/login/finish"):
            print(f"[V8.2] {req.url.path}: {reason}",flush=True)
        raise HTTPException(401,"Sign in to SkillCode")
    if csrf and not hmac.compare_digest(req.headers.get("x-token",""),r.token):
        if req.url.path in ("/api/state","/api/login/state"):print(f"[V8.2] {req.url.path}: csrf_mismatch",flush=True)
        raise HTTPException(403,"Invalid session token")
    if time.time()-r.created>(ABSOLUTE_SECONDS if r.authenticated else 600):
        retire(r,"expired");raise HTTPException(401,"Session expired")
    if auth:
        if not r.authenticated or not r.uid:
            if req.url.path=="/api/state":print("[V8.2] dashboard request arrived with pre-authentication session",flush=True)
            raise HTTPException(401,"Verify your SkillCode account first")
        if not store.permitted(r.uid):
            retire(r,"account_disabled");raise HTTPException(403,"Instructor account is disabled")
    r.last_seen=time.time()
    return r

def new_runtime(req):
    if not store or storage_error:raise HTTPException(503,storage_error or "MongoDB unavailable")
    now=time.time();ip=req.client.host if req.client else "unknown"
    with registry:
        q=attempts[ip]
        while q and q[0]<now-600:q.popleft()
        if len(q)>=12:raise HTTPException(429,"Too many sign-in attempts. Wait and try again.")
        if len(sessions)+len(retiring)>=MAX_SESSIONS or sum(not r.authenticated for r in sessions.values())>=MAX_PREAUTH:raise HTTPException(429,"Too many active sign-ins. Try again later.")
        q.append(now)
        r=Runtime(store,verifier,gate);sessions[r.sid]=r
        return r

@app.middleware("http")
async def guard(request:Request,call_next):
    # Local mode must never be exposed publicly without HTTPS.
    if not CLOUD and request.headers.get("host","").split(":")[0] not in ("localhost","127.0.0.1","testserver"):
        return Response("Local access only",403)
    if request.method=="POST":
        # CSRF token is also required on every API operation.
        if request.headers.get("sec-fetch-site")=="cross-site":return Response("Forbidden",403)
        length=request.headers.get("content-length","")
        if length.isdigit() and int(length)>12*1024*1024:return Response("Request too large",413)
    response=await call_next(request)
    response.headers["Cache-Control"]="no-store"
    response.headers["X-Frame-Options"]="DENY"
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["Referrer-Policy"]="no-referrer"
    if CLOUD:response.headers["Strict-Transport-Security"]="max-age=31536000"
    return response

@app.get("/health")
def health():return Response(status_code=503 if storage_error else 200)

@app.get("/")
def home(request:Request):
    if storage_error:return HTMLResponse("Service configuration or database unavailable. Check Render environment.",503)
    try:r=get_runtime(request,csrf=False)
    except HTTPException:r=new_runtime(request)
    if r.authenticated:
        if not store.permitted(r.uid):
            retire(r,"account_disabled");return HTMLResponse("Account disabled. Contact the administrator.",403)
        page="index.html"
    else:page="login.html"
    print("[V8.2] home rendered "+("dashboard" if r.authenticated else "login"),flush=True)
    return render_page(r,page)

def render_page(r,page):
    html=(ROOT/page).read_text(encoding="utf8").replace("__TOKEN__",r.token)
    return cookie(HTMLResponse(html),r)

@app.get("/api/login/state")
def login_state(request:Request):
    r=get_runtime(request)
    with r.lock:
        if r.authenticated:return {"authenticated":True}
        # Polling is read-only; do not replace the cookie in a background
        # fetch. The top-level form submission completes the transition.
        if r.verified and r.uid and not r.busy:
            if not r.finish_nonce:r.finish_nonce=secrets.token_urlsafe(24)
            return {**r.login_state(),"ready_to_finish":True,"finish_nonce":r.finish_nonce}
        return r.login_state()

def finish_error(msg,status):
    # Only fixed, application-owned messages are passed to this HTML.
    return HTMLResponse("<!doctype html><html><meta charset='utf-8'><title>Workspace sign-in</title><main style='max-width:680px;margin:60px auto;font:16px system-ui'><h1>Workspace sign-in</h1><p>"+msg+"</p><p><a href='/'>Return to the sign-in page</a></p></main></html>",status_code=status)

def finish_verified_login(request,token,nonce):
    try:r=get_runtime(request,csrf=False)
    except HTTPException:
        return finish_error("Your pre-login session expired or the browser did not send its cookie. Open SkillCode login again.",401)
    with r.lock:
        if not hmac.compare_digest(token,r.token):
            print("[V8.2] finish rejected: csrf_mismatch",flush=True)
            return finish_error("Sign-in confirmation token was not accepted. Return to the sign-in page.",403)
        if r.authenticated or not r.verified or not r.uid or r.busy:
            print("[V8.2] finish rejected: not_ready",flush=True)
            return finish_error("The verified workspace is not ready. Return to the sign-in page.",409)
        if not r.finish_nonce or not hmac.compare_digest(nonce,r.finish_nonce):
            print("[V8.2] finish rejected: nonce_mismatch",flush=True)
            return finish_error("Sign-in confirmation expired. Return to the sign-in page.",403)
        try:
            if not store.permitted(r.uid) or not store.heartbeat(r.uid,r.lease):
                retire(r,"approval_or_lease_lost_at_finish")
                return finish_error("The approved workspace is no longer available. Sign in again.",403)
        except Exception as e:
            print("[V8.2] finish storage check failed: "+type(e).__name__,flush=True)
            return finish_error("MongoDB was unavailable during the final session check. Try again shortly.",503)
        # The top-level navigation rotates the authenticated cookie AND CSRF
        # token and returns the private dashboard directly. No follow-up
        # reload can accidentally request the page with the old cookie.
        with registry:
            if sessions.get(r.sid) is not r or r.closed:
                return finish_error("Your session expired. Return to the sign-in page.",401)
            sessions.pop(r.sid)
            r.sid=secrets.token_urlsafe(32)
            r.token=secrets.token_urlsafe(32)
            sessions[r.sid]=r
            r.authenticated=True;r.created=time.time();r.finish_nonce=None
        print("[V8.2] dashboard handoff completed; authenticated cookie sent",flush=True)
        return render_page(r,"index.html")

@app.post("/api/login/finish")
async def login_finish(request:Request):
    if request.headers.get("content-type","").split(";")[0]!="application/x-www-form-urlencoded":
        return finish_error("This sign-in confirmation requires the workspace form.",400)
    raw=await request.body()
    if len(raw)>4096:return finish_error("Invalid sign-in confirmation.",400)
    try:
        vals=parse_qs(raw.decode("utf8"),strict_parsing=True,max_num_fields=2)
        if set(vals)!={"token","nonce"} or any(len(v)!=1 for v in vals.values()):
            raise ValueError()
        token=vals["token"][0];nonce=vals["nonce"][0]
    except (ValueError,UnicodeError):
        return finish_error("Invalid sign-in confirmation.",400)
    return await run_in_threadpool(finish_verified_login,request,token,nonce)

@app.post("/api/login/{action}")
def login_action(action:str,d:dict,request:Request):
    r=get_runtime(request)
    if r.authenticated:raise HTTPException(403,"Sign out before changing accounts")
    r.enqueue_login(action,d);return {"ok":True}

@app.get("/api/browser-image")
def browser_image(request:Request,kind:str="login",revision:int|None=None):
    if kind not in ("login","preview"):raise HTTPException(400,"Invalid image")
    r=get_runtime(request,auth=kind=="preview")
    with r.lock:
        data=r.remote_preview if kind=="preview" else r.remote_image
        rev=r.preview_revision if kind=="preview" else r.browser_revision
        if revision is not None and rev!=revision:data=None
        return Response(data or b"",media_type="image/png",status_code=200 if data else 404)

@app.get("/api/state")
def state(request:Request):
    r=get_runtime(request,auth=True)
    with r.lock:
        if not r.dashboard_seen:
            r.dashboard_seen=True
            print("[V8.2] first authenticated dashboard request accepted",flush=True)
    return r.user_state()

@app.get("/api/backup")
def backup(request:Request):return get_runtime(request,auth=True).backup()

@app.get("/api/admin/users")
def users(request:Request,removed:bool=False):
    r=get_runtime(request,auth=True)
    if r.user["role"]!="admin":raise HTTPException(403,"Administrator only")
    # Account administration only: no other instructor's student records.
    return {"users":store.list_users(removed=removed)}

@app.post("/api/admin/users")
def update_user(request:Request,d:dict):
    r=get_runtime(request,auth=True)
    if r.user["role"]!="admin":raise HTTPException(403,"Administrator only")
    uid,status=d.get("id"),d.get("status")
    if not isinstance(uid,str) or not isinstance(status,str):raise HTTPException(400,"Invalid account or status")
    try:store.set_status(uid,status)
    except ValueError as e:raise HTTPException(400,str(e))
    if status in ("suspended","removed"):
        with registry:targets=[v for v in sessions.values() if v.uid==uid]
        for target in targets:retire(target)
    return {"ok":True}

@app.post("/api/logout")
def logout(request:Request):
    r=get_runtime(request)
    retire(r)
    response=JSONResponse({"ok":True});response.delete_cookie(COOKIE,path="/",secure=CLOUD,samesite="strict",httponly=True)
    return response

@app.post("/api/{action}")
def command(action:str,d:dict,request:Request):
    r=get_runtime(request,auth=True)
    if r.closed:raise HTTPException(401,"Session expired")
    return r.command(action,d)
