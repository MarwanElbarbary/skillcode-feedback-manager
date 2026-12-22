"""Offline multi-instructor tests. Does not use real SkillCode, MongoDB or student data."""
import copy,os,re,time,unittest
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
    def list_users(self):return list(self.users.values())
    def set_status(self,u,s):
        if u==OWNER:raise ValueError("owner")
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
        app.store=TestStore();app.verifier=FakeBrowserVerifier();app.storage_error=""
        app.bot.sync_playwright=MockDriver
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
        self.assertIn("SkillCode Feedback V7.2",reply.text)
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
        def collect(page,name,url,on_student,on_status):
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

    def test_identity_config_no_unsafe_endpoint(self):
        with self.assertRaises(ValueError):Verifier("https://system.skill-code.com",{"SKILLCODE_IDENTITY_URL":"https://example.com/person","SKILLCODE_ID_PATH":"id","SKILLCODE_OWNER_ID":"1"})
        v=Verifier("https://system.skill-code.com",{"SKILLCODE_IDENTITY_URL":"https://apisystem.skill-code.com/example","SKILLCODE_ID_PATH":"data.id","SKILLCODE_OWNER_ID":"1"})
        self.assertEqual(v.read_identity({"data":{"id":1}})["id"],"1")
        self.assertIsNone(v.read_identity({"data":{"id":True}}))

if __name__=="__main__":unittest.main(verbosity=2)
