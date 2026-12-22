"""Offline multi-instructor tests. Does not use real SkillCode, MongoDB or student data."""
import copy,os,re,time,unittest,threading
from unittest.mock import patch
import runtime
from pathlib import Path
os.environ["CLOUD_MODE"]="0"
os.environ["MONGODB_URI"]=""
from fastapi.testclient import TestClient
import app
from storage import principal_id
from identity import Verifier
from feedback import profiles,NOTES

URL="https://system.skill-code.com/classes/1/reports/2/student/3/add"
OWNER=principal_id("owner");OTHER=principal_id("other")
class TestStore:
    owner=OWNER
    def __init__(self):
        self.users={};self.workspaces={};self.claims={};self.leases={}
        self.legacy={"months":{"2026-11":{"rows":[{"student_name":"Old Mock Student","class_name":"Mock Class","feedback_url":URL,"level":"normal"}],"notes":copy.deepcopy(NOTES),"progress":{URL:"UNCERTAIN"},"classes":[],"collected":True}},"profiles":copy.deepcopy(profiles)}
    def register(self,i):
        uid=principal_id(i["id"])
        return self.users.setdefault(uid,{"_id":uid,"provider_id":i["id"],"display_name":i["name"],"role":"admin" if uid==OWNER else "instructor","status":"active" if uid==OWNER else "pending"})
    def permitted(self,u):return self.users.get(u,{}).get("status")=="active"
    def acquire(self,u,lease,defaults):
        if not self.permitted(u):raise PermissionError("not approved")
        if u in self.leases and self.leases[u]!=lease:raise RuntimeError("active")
        self.leases[u]=lease
        return copy.deepcopy(self.workspaces.setdefault(u,copy.deepcopy(self.legacy if u==OWNER else defaults)))
    def heartbeat(self,u,l):return self.leases.get(u)==l
    def release(self,u,l):
        if self.leases.get(u)==l:self.leases.pop(u)
    def save(self,u,l,state):
        assert self.leases.get(u)==l
        self.workspaces[u]=copy.deepcopy(state)
    def sync(self,u,l,state,activity,logs,fn):assert self.leases.get(u)==l
    def before_restore(self,u,state):pass
    def list_users(self,removed=False):return [u for u in self.users.values() if (u["status"]=="removed")==removed]
    def set_status(self,u,s):
        allowed={"active":["pending","suspended","active"],"suspended":["pending","active","suspended"],"removed":["pending","active","suspended","removed"],"pending":["removed"]}
        if u==OWNER or u not in self.users or self.users[u]["role"]=="admin" or self.users[u]["status"] not in allowed.get(s,[]):raise ValueError("invalid transition")
        self.users[u]["status"]=s
    def claim(self,u,url):
        if url in self.claims:return False
        self.claims[url]=u;return True
    seed_claim=claim
    def clear_claim(self,u,url):
        if self.claims.get(url)==u:self.claims.pop(url)

class FakeBrowserVerifier:
    configured=True
    def test_anonymous(self,ctx):assert not ctx.data.get("id")
    def verify(self,ctx,page):
        if not ctx.data.get("id"):raise ValueError("Sign in first")
        return {"id":ctx.data["id"],"name":"Mock "+ctx.data["id"]}
    def allow(self,route):pass

class MockPage:
    url="https://system.skill-code.com"
    def __init__(self,c):self.context=c;self.mouse=self;self.keyboard=self
    def goto(self,*a,**k):pass
    def set_default_timeout(self,*a):pass
    def set_default_navigation_timeout(self,*a):pass
    def screenshot(self,**k):return b"frame-"+str(self.context.data.get("id","blank")).encode()
    def wait_for_timeout(self,*a):pass
    def evaluate(self,*a):return {"session":"mock"}
    def click(self,*a):pass
    def wheel(self,*a):pass
    def press(self,*a):pass
    def insert_text(self,text):self.context.data["id"]=text
class MockContext:
    def __init__(self,storage_state=None,**k):self.data=copy.deepcopy(storage_state or {})
    def route(self,*a):pass
    def new_page(self):return MockPage(self)
    def add_init_script(self,*a):pass
    def storage_state(self,**k):return copy.deepcopy(self.data)
    def close(self):pass
class MockBrowser:
    def __init__(self):self.closed=False
    def new_context(self,**k):return MockContext(**k)
    def close(self):self.closed=True
    def is_connected(self):return not self.closed
class MockDriver:
    chromium=None
    def __init__(self):self.chromium=self
    def start(self):return self
    def launch(self,**k):return MockBrowser()
    def stop(self):pass

class V7Tests(unittest.TestCase):
    def setUp(self):
        app.store=TestStore();app.verifier=FakeBrowserVerifier();app.storage_error="";app.gate=runtime.BrowserGate(1)
        app.bot.sync_playwright=MockDriver
        with app.registry:app.attempts.clear()
        self.clients=[]
    def tearDown(self):
        for r in list(app.sessions.values()):app.retire(r)
        for c in self.clients:c.close()
        time.sleep(.1)
    def client(self):
        c=TestClient(app.app);self.clients.append(c)
        h=c.get("/");self.assertEqual(h.status_code,200)
        match=re.search(r"const token='([^']+)'",h.text);self.assertIsNotNone(match)
        c.headers["x-token"]=match[1]
        return c
    def wait(self,c,stop=None):
        for _ in range(300):
            v=c.get("/api/login/state");self.assertEqual(v.status_code,200,v.text);s=v.json()
            if s.get("authenticated"):return s
            if s.get("ready_to_finish"):
                if stop and stop!="ready":return s
                return self.finish(c,s)
            if not s["busy"] and (not stop or s["browser"]["status"]==stop):return s
            time.sleep(.02)
        self.fail(str(s))
    def finish(self,c,state):
        reply=c.post("/api/login/finish",data={"token":c.headers["x-token"],"nonce":state["finish_nonce"]})
        self.assertEqual(reply.status_code,200,reply.text)
        self.assertIn("SkillCode Feedback V8.2",reply.text)
        match=re.search(r"const token='([^']+)'",reply.text)
        self.assertIsNotNone(match)
        c.headers["x-token"]=match[1]
        return {"authenticated":True}
    def login(self,c,name,active=True):
        self.assertEqual(c.post("/api/login/connect",json={}).status_code,200)
        self.wait(c,"login")
        # Preauth may only see its own image, never any dashboard.
        self.assertIn(c.get("/api/state").status_code,(401,403))
        self.assertEqual(c.post("/api/login/remote_type",json={"text":name}).status_code,200)
        self.wait(c,"login")
        self.assertEqual(c.post("/api/login/remote_save",json={}).status_code,200)
        return self.wait(c,"ready" if active else "pending")
    def test_top_level_handoff_rotates_cookie_and_token(self):
        a=self.client()
        before=a.cookies.get(app.COOKIE)
        before_token=a.headers["x-token"]
        a.post("/api/login/connect",json={});self.wait(a,"login")
        a.post("/api/login/remote_type",json={"text":"owner"});self.wait(a,"login")
        a.post("/api/login/remote_save",json={})
        ready=None
        for _ in range(300):
            reply=a.get("/api/login/state")
            self.assertEqual(reply.status_code,200)
            if reply.json().get("ready_to_finish"):
                ready=reply.json()
                self.assertNotIn("set-cookie",reply.headers);break
            time.sleep(.02)
        self.assertIsNotNone(ready)
        # Polling did not authenticate or rotate the original session.
        self.assertEqual(a.cookies.get(app.COOKIE),before)
        self.assertEqual(a.get("/api/state").status_code,401)
        bad=a.post("/api/login/finish",data={"token":before_token,"nonce":"wrong"})
        self.assertEqual(bad.status_code,403)
        self.assertEqual(a.get("/api/state").status_code,401)
        self.assertTrue(self.finish(a,ready)["authenticated"])
        self.assertNotEqual(a.cookies.get(app.COOKIE),before)
        self.assertNotEqual(a.headers["x-token"],before_token)
        # The dashboard works immediately after the top-level POST.
        self.assertEqual(a.get("/api/state").status_code,200)
        self.assertIn("Old Mock Student",str(a.get("/api/state").json()))
        self.assertIn("Monthly workspace",a.get("/").text)
        # Old pre-authentication cookie and token cannot read private records.
        with TestClient(app.app) as old:
            old.cookies.set(app.COOKIE,before)
            old.headers["x-token"]=before_token
            self.assertEqual(old.get("/api/state").status_code,401)
            self.assertEqual(old.post("/api/login/finish",data={"token":before_token,"nonce":ready["finish_nonce"]}).status_code,401)
        # New cookie with the old CSRF token is also rejected.
        new_token=a.headers["x-token"];a.headers["x-token"]=before_token
        self.assertEqual(a.get("/api/state").status_code,403);a.headers["x-token"]=new_token

    def test_two_instructors_and_legacy(self):
        a,b=self.client(),self.client()
        self.assertTrue(self.login(a,"owner")["authenticated"])
        self.assertEqual(a.get("/api/state").json()["months"]["2026-11"]["rows"][0]["student_name"],"Old Mock Student")
        self.assertEqual(self.login(b,"other",False)["browser"]["status"],"pending")
        self.assertEqual(b.get("/api/state").status_code,401)
        self.assertEqual(a.post("/api/admin/users",json={"id":OTHER,"status":"active"}).status_code,200)
        self.assertTrue(self.login(b,"other")["authenticated"])
        self.assertEqual(b.get("/api/state").json()["months"],{})
        self.assertEqual(b.get("/api/admin/users").status_code,403)
        backup=a.get("/api/backup").json()
        self.assertEqual(b.post("/api/restore",json={"backup":backup}).status_code,400)
        payload={"period":"2026-12","levels":[],"notes":NOTES,"classes_draft":"Private Other Class | "+URL}
        self.assertEqual(b.post("/api/save",json=payload).status_code,200)
        self.assertNotIn("2026-12",a.get("/api/state").json()["months"])
        self.assertIn("Private Other",b.get("/api/state").json()["months"]["2026-12"]["class_draft"])
        self.assertEqual(a.post("/api/resolve_report",json={"period":"2026-11","url":URL,"status":"SUCCESS_MANUAL","confirmed":True}).status_code,200)
        self.assertEqual(a.get("/api/state").json()["months"]["2026-11"]["progress"][URL],"SUCCESS_MANUAL")
        self.assertEqual(app.store.legacy["months"]["2026-11"]["progress"][URL],"UNCERTAIN")
        # Switching CSRF tokens cannot expose another user's session.
        previous=b.headers["x-token"];b.headers["x-token"]=a.headers["x-token"]
        self.assertEqual(b.get("/api/state").status_code,403);b.headers["x-token"]=previous
        self.assertEqual(a.post("/api/admin/users",json={"id":OTHER,"status":"suspended"}).status_code,200)
        self.assertIn(b.get("/api/state").status_code,(401,403))
        self.assertEqual(a.post("/api/logout",json={}).status_code,200)
        self.assertEqual(a.get("/api/state").status_code,401)

    def test_remove_instructor_preserves_workspace_and_denies_relogin(self):
        a,b=self.client(),self.client()
        self.login(a,"owner");self.login(b,"other",False)
        before=copy.deepcopy(app.store.legacy)
        self.assertEqual(a.post("/api/admin/users",json={"id":OWNER,"status":"removed"}).status_code,400)
        self.assertEqual(a.post("/api/admin/users",json={"id":OTHER,"status":"removed"}).status_code,200)
        self.assertEqual([u["_id"] for u in a.get("/api/admin/users").json()["users"]],[OWNER])
        self.assertEqual([u["_id"] for u in a.get("/api/admin/users?removed=true").json()["users"]],[OTHER])
        # Re-verification of the same SkillCode identity does not recreate a request.
        self.assertEqual(b.post("/api/login/connect",json={}).status_code,200);self.wait(b,"login")
        self.assertEqual(b.post("/api/login/remote_type",json={"text":"other"}).status_code,200);self.wait(b,"login")
        self.assertEqual(b.post("/api/login/remote_save",json={}).status_code,200)
        self.assertEqual(self.wait(b,"denied")["browser"]["status"],"denied")
        self.assertEqual(b.get("/api/state").status_code,401)
        self.assertEqual(a.post("/api/admin/users",json={"id":OTHER,"status":"active"}).status_code,400)
        self.assertEqual(a.post("/api/admin/users",json={"id":OTHER,"status":"pending"}).status_code,200)
        self.assertEqual(a.get("/api/admin/users?removed=true").json()["users"],[])
        self.assertEqual(a.post("/api/admin/users",json={"id":OTHER,"status":"active"}).status_code,200)
        self.login(b,"other")
        self.assertEqual(b.post("/api/admin/users",json={"id":OWNER,"status":"removed"}).status_code,403)
        self.assertEqual(b.get("/api/admin/users?removed=true").status_code,403)
        payload={"period":"2026-12","levels":[],"notes":NOTES,"classes_draft":"My private class | "+URL}
        self.assertEqual(b.post("/api/save",json=payload).status_code,200)
        saved=copy.deepcopy(app.store.workspaces[OTHER])
        self.assertEqual(a.post("/api/admin/users",json={"id":OTHER,"status":"removed"}).status_code,200)
        self.assertIn(b.get("/api/state").status_code,(401,403))
        self.assertEqual(app.store.workspaces[OTHER],saved)
        self.assertEqual(app.store.legacy,before)

    def test_verify_failure_has_safe_stage(self):
        a=self.client()
        def fail(uid,lease,defaults):raise RuntimeError("mock-sensitive-database-detail")
        app.store.acquire=fail
        self.assertEqual(a.post("/api/login/connect",json={}).status_code,200)
        self.wait(a,"login")
        self.assertEqual(a.post("/api/login/remote_type",json={"text":"owner"}).status_code,200)
        self.wait(a,"login")
        self.assertEqual(a.post("/api/login/remote_save",json={}).status_code,200)
        s=self.wait(a,"login")
        self.assertIn("WORKSPACE/RuntimeError",s["browser"]["message"])
        self.assertNotIn("mock-sensitive",str(s))
        self.assertEqual(a.get("/api/state").status_code,401)

    def test_automation_boundary(self):
        a,b=self.client(),self.client()
        self.login(a,"owner");self.login(b,"other",False)
        a.post("/api/admin/users",json={"id":OTHER,"status":"active"});self.login(b,"other")
        other_url="https://system.skill-code.com/classes/10/reports/20/student/30/add"
        def collect(page,name,url,on_student,on_status,checkpoint=None):
            r={"student_name":"Student "+page.context.data["id"],"class_name":name,"feedback_url":other_url,"level":""}
            on_student(r);return [r]
        app.bot.collect_class_students=collect
        for c,name in ((a,"owner"),(b,"other")):
            self.assertEqual(c.post("/api/collect",json={"period":"2026-12","classes":[{"name":"Class "+name,"url":other_url}]}).status_code,200)
        for c,name in ((a,"owner"),(b,"other")):
            for _ in range(300):
                s=c.get("/api/state").json()
                if not s["busy"]:break
                time.sleep(.02)
            self.assertEqual(s["months"]["2026-12"]["rows"][0]["student_name"],"Student "+name)
            self.assertEqual(s["months"]["2026-12"]["rows"][0]["level"],"normal")
        self.assertEqual(b.get("/api/state").json()["months"].keys(),{"2026-12"})

    def test_queue_and_private_login_images(self):
        a,b=self.client(),self.client()
        self.assertEqual(a.post("/api/login/connect",json={}).status_code,200)
        self.wait(a,"login")
        self.assertEqual(a.post("/api/login/remote_type",json={"text":"owner"}).status_code,200)
        self.wait(a,"login")
        self.assertEqual(b.post("/api/login/connect",json={}).status_code,200)
        time.sleep(.1)
        state=b.get("/api/login/state").json()
        self.assertTrue(state["busy"]);self.assertEqual(state["browser"]["status"],"queued")
        self.assertEqual(b.get("/api/browser-image").status_code,404)
        self.assertIn(b"owner",a.get("/api/browser-image").content)
        self.assertEqual(a.post("/api/login/disconnect",json={}).status_code,200)
        self.wait(a,"closed");self.wait(b,"login")
        self.assertEqual(b.get("/api/browser-image").content,b"frame-blank")
        self.assertEqual(a.get("/api/browser-image").status_code,404)

    def test_cancel_login_wait_without_interrupting_holder(self):
        a,b=self.client(),self.client()
        a.post("/api/login/connect",json={});self.wait(a,"login")
        a.post("/api/login/remote_type",json={"text":"owner"});self.wait(a,"login")
        self.assertEqual(b.post("/api/login/connect",json={}).status_code,200)
        s=b.get("/api/login/state").json()
        self.assertTrue(s["busy"]);self.assertTrue(s["can_cancel_login"])
        self.assertEqual(b.post("/api/login/disconnect",json={}).status_code,200)
        self.wait(b,"closed")
        self.assertIn(b"owner",a.get("/api/browser-image").content)
        self.assertEqual(b.get("/api/browser-image").status_code,404)
        self.assertEqual(b.post("/api/login/connect",json={}).status_code,200)
        a.post("/api/login/disconnect",json={});self.wait(a,"closed");self.wait(b,"login")
        self.assertEqual(b.get("/api/browser-image").content,b"frame-blank")

    def test_bounded_wait_and_retry(self):
        a,b=self.client(),self.client()
        a.post("/api/login/connect",json={});self.wait(a,"login")
        with patch.object(runtime,"LOGIN_QUEUE_TIMEOUT",.12):
            self.assertEqual(b.post("/api/login/connect",json={}).status_code,200)
            s=self.wait(b,"unavailable")
        self.assertFalse(s["busy"]);self.assertFalse(s["can_cancel_login"])
        self.assertIn("No login was started",s["browser"]["message"])
        self.assertEqual(b.get("/api/browser-image").status_code,404)
        self.assertEqual(len(app.gate.waiters),0)
        a.post("/api/login/disconnect",json={});self.wait(a,"closed")
        b.post("/api/login/connect",json={});self.wait(b,"login")

    def test_abandoned_waiter_does_not_take_browser(self):
        a,b=self.client(),self.client()
        a.post("/api/login/connect",json={});self.wait(a,"login")
        b.post("/api/login/connect",json={})
        r=app.sessions[b.cookies.get(app.COOKIE)]
        end=time.time()+2
        while time.time()<end and r not in app.gate.waiters:time.sleep(.02)
        self.assertIn(r,app.gate.waiters)
        r.last_seen=time.time()-runtime.PREAUTH_CLIENT_IDLE-2
        end=time.time()+2
        while time.time()<end and r.busy:time.sleep(.02)
        self.assertFalse(r.busy);self.assertNotIn(r,app.gate.waiters)
        self.assertNotIn(r,app.gate.holders)
        self.assertIn("inactive",r.browser_message)
        self.assertEqual(a.get("/api/browser-image").content,b"frame-blank")

    def test_abandoned_open_login_releases_slot(self):
        a,b=self.client(),self.client()
        a.post("/api/login/connect",json={});self.wait(a,"login")
        r=app.sessions[a.cookies.get(app.COOKIE)]
        r.last_seen=time.time()-runtime.PREAUTH_CLIENT_IDLE-2
        b.post("/api/login/connect",json={});self.wait(b,"login")
        self.assertNotIn(r,app.gate.holders)
        self.assertEqual(b.get("/api/browser-image").content,b"frame-blank")

    def test_cancel_during_browser_opening(self):
        c=self.client();begin=threading.Event();unblock=threading.Event()
        original=MockDriver.launch
        def slow_launch(self,*args,**kwargs):
            begin.set();assert unblock.wait(3);return original(self,*args,**kwargs)
        with patch.object(MockDriver,"launch",slow_launch):
            c.post("/api/login/connect",json={});self.assertTrue(begin.wait(2))
            self.assertTrue(c.get("/api/login/state").json()["can_cancel_login"])
            self.assertEqual(c.post("/api/login/disconnect",json={}).status_code,200)
            unblock.set();self.wait(c,"closed")
        r=app.sessions[c.cookies.get(app.COOKIE)]
        self.assertNotIn(r,app.gate.holders)
        self.assertEqual(c.get("/api/browser-image").status_code,404)

    def test_two_slots_keep_login_images_separate(self):
        app.gate=runtime.BrowserGate(2)
        a,b,c=self.client(),self.client(),self.client()
        a.post("/api/login/connect",json={});self.wait(a,"login")
        b.post("/api/login/connect",json={});self.wait(b,"login")
        a.post("/api/login/remote_type",json={"text":"owner"});self.wait(a,"login")
        b.post("/api/login/remote_type",json={"text":"other"});self.wait(b,"login")
        self.assertEqual(a.get("/api/browser-image").content,b"frame-owner")
        self.assertEqual(b.get("/api/browser-image").content,b"frame-other")
        c.post("/api/login/connect",json={})
        self.assertTrue(c.get("/api/login/state").json()["can_cancel_login"])
        self.assertEqual(c.post("/api/login/disconnect",json={}).status_code,200);self.wait(c,"closed")
        self.assertEqual(len(app.gate.holders),2)

    def state_until(self,c,predicate):
        for _ in range(400):
            result=c.get("/api/state");self.assertEqual(result.status_code,200,result.text)
            state=result.json()
            if predicate(state):return state
            time.sleep(.015)
        self.fail("State did not reach expected condition: "+str(state.get("job")))
    def test_collect_pause_resume_stop_survives_refresh(self):
        c=self.client();self.login(c,"owner")
        began=threading.Event();proceed=threading.Event();next_student=threading.Event();hold=threading.Event()
        def collect(page,name,url,on_student,on_status,checkpoint=None):
            on_status("Checking first student")
            began.set();self.assertTrue(proceed.wait(3))
            checkpoint()
            on_student({"student_name":"New Mock Student","class_name":name,"feedback_url":"https://system.skill-code.com/classes/1/reports/2/student/99/add","level":""})
            on_status("Checking second student");next_student.set();self.assertTrue(hold.wait(3));checkpoint()
            self.fail("Cancelled collection must not reach normal completion")
        with patch.object(app.bot,"collect_class_students",collect):
            self.assertEqual(c.post("/api/collect",json={"period":"2026-11","classes":[{"name":"Mock","url":URL}]}).status_code,200)
            self.assertTrue(began.wait(3))
            self.assertEqual(c.post("/api/pause",json={}).status_code,200)
            proceed.set()
            state=self.state_until(c,lambda s:s["job"]["paused"])
            self.assertEqual(state["job"]["action"],"collect")
            self.assertTrue(state["job"]["can_control"])
            # F5 reuses the same signed-in session and shows job flags.
            self.assertIn("SkillCode Feedback V8.2",c.get("/").text)
            self.assertTrue(c.get("/api/state").json()["job"]["paused"])
            self.assertFalse(next_student.is_set())
            self.assertEqual(c.post("/api/resume",json={}).status_code,200)
            self.assertTrue(next_student.wait(3))
            self.assertEqual(c.post("/api/stop",json={}).status_code,200)
            self.assertTrue(c.get("/api/state").json()["job"]["stop_requested"])
            hold.set();after=self.state_until(c,lambda s:not s["busy"])
            self.assertEqual(after["months"]["2026-11"],app.store.legacy["months"]["2026-11"])
            self.assertFalse(after["job"]["can_control"])
            self.assertIn("Previous roster retained",after["activity"]["message"])
    def test_stop_queued_operation(self):
        c=self.client();self.login(c,"owner")
        blocker=object()
        with app.gate.cv:app.gate.holders.add(blocker)
        calls=[]
        try:
            with patch.object(app.bot,"collect_class_students",lambda *a,**k:calls.append(True)):
                self.assertEqual(c.post("/api/collect",json={"period":"2026-11","classes":[{"name":"Mock","url":URL}]}).status_code,200)
                self.state_until(c,lambda s:s["queue_position"]>0)
                self.assertEqual(c.post("/api/stop",json={}).status_code,200)
                state=self.state_until(c,lambda s:not s["busy"])
            self.assertEqual(calls,[])
            self.assertEqual(state["months"]["2026-11"],app.store.legacy["months"]["2026-11"])
        finally:app.gate.release(blocker)

    def test_manual_resolution_and_single_student_retry(self):
        c=self.client()
        u2="https://system.skill-code.com/classes/1/reports/2/student/4/add"
        u3="https://system.skill-code.com/classes/1/reports/2/student/5/add"
        m=app.store.legacy["months"]["2026-11"]
        m["rows"]+= [{"student_name":"Other Mock "+str(i),"class_name":"Mock","feedback_url":u,"level":"normal"} for i,u in enumerate([u2,u3])]
        m["progress"][u2]="FAILED_BEFORE_SUBMIT"
        self.login(c,"owner")
        def review(url,status,confirmed=True):
            return c.post("/api/resolve_report",json={"period":"2026-11","url":url,"status":status,"confirmed":confirmed})
        app.store.seed_claim(OWNER,URL)
        self.assertEqual(review(URL,"PENDING",False).status_code,400)
        self.assertEqual(review(URL,"PENDING").status_code,200)
        self.assertNotIn(URL,app.store.claims)
        self.assertEqual(review(u2,"SUCCESS_MANUAL").status_code,200)
        self.assertEqual(review(u2,"PENDING").status_code,400)
        self.assertEqual(review("https://system.skill-code.com/classes/1/reports/2/student/99/add","PENDING").status_code,400)
        saved=c.get("/api/state").json()["months"]["2026-11"]
        self.assertEqual(saved["progress"][URL],"PENDING")
        self.assertEqual(saved["progress"][u2],"SUCCESS_MANUAL")
        self.assertEqual(saved["rows"][0]["review_history"][-1]["from"],"UNCERTAIN")
        self.assertEqual(app.store.workspaces[OWNER]["months"]["2026-11"]["progress"][URL],"PENDING")
        payload={"period":"2026-11","levels":["normal"]*3,"notes":NOTES,"confirm":"RUN"}
        self.assertEqual(c.post("/api/run",json={**payload,"targets":[]}).status_code,400)
        self.assertEqual(c.post("/api/run",json={**payload,"targets":[u2]}).status_code,400)
        calls=[]
        with patch.object(runtime,"fill",lambda *a,**k:None),patch.object(app.bot,"submit_and_verify",lambda page,row:(calls.append(row["feedback_url"]) or "SUCCESS","mock")):
            self.assertEqual(c.post("/api/run",json={**payload,"targets":[URL]}).status_code,200)
            state=self.state_until(c,lambda s:not s["busy"])
        self.assertEqual(calls,[URL])
        self.assertEqual(state["months"]["2026-11"]["progress"][URL],"SUCCESS")
        self.assertNotIn(u3,state["months"]["2026-11"]["progress"])
        self.assertEqual(review(URL,"PENDING").status_code,400)
        self.assertEqual(review(u3,"SUCCESS_MANUAL").status_code,200)
    def test_stop_during_submit_preserves_result_and_skips_next(self):
        c=self.client()
        m=app.store.legacy["months"]["2026-11"];m["progress"].clear()
        u2="https://system.skill-code.com/classes/1/reports/2/student/4/add"
        m["rows"].append({"student_name":"Second Mock","class_name":"Mock","feedback_url":u2,"level":"normal"})
        self.login(c,"owner")
        submitted=threading.Event();finish=threading.Event();calls=[]
        def submit(page,row):
            calls.append(row["feedback_url"]);submitted.set()
            self.assertTrue(finish.wait(3));return "SUCCESS","mock"
        with patch.object(runtime,"fill",lambda *a,**k:None),patch.object(app.bot,"submit_and_verify",submit):
            self.assertEqual(c.post("/api/run",json={"period":"2026-11","levels":["normal"]*2,"notes":NOTES,"confirm":"RUN"}).status_code,200)
            self.assertTrue(submitted.wait(3))
            self.assertEqual(c.post("/api/stop",json={}).status_code,200)
            self.assertEqual(c.post("/api/resolve_report",json={"period":"2026-11","url":URL,"status":"PENDING","confirmed":True}).status_code,409)
            finish.set();s=self.state_until(c,lambda s:not s["busy"])
        self.assertEqual(calls,[URL]);self.assertEqual(s["months"]["2026-11"]["progress"][URL],"SUCCESS")
        self.assertNotIn(u2,s["months"]["2026-11"]["progress"])
    def test_identity_config_no_unsafe_endpoint(self):
        with self.assertRaises(ValueError):Verifier("https://system.skill-code.com",{"SKILLCODE_IDENTITY_URL":"https://example.com/person","SKILLCODE_ID_PATH":"id","SKILLCODE_OWNER_ID":"1"})
        v=Verifier("https://system.skill-code.com",{"SKILLCODE_IDENTITY_URL":"https://apisystem.skill-code.com/example","SKILLCODE_ID_PATH":"data.id","SKILLCODE_OWNER_ID":"1"})
        self.assertEqual(v.read_identity({"data":{"id":1}})["id"],"1")
        self.assertIsNone(v.read_identity({"data":{"id":True}}))

if __name__=="__main__":unittest.main(verbosity=2)
