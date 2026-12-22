"""Offline verification tests with the response shape observed on SkillCode.
No live SkillCode request, token or actual instructor data."""
import unittest
from identity import Verifier,IdentityError

BASE="https://system.skill-code.com"
URL="https://apisystem.skill-code.com/dashboard/profile/teacher"
PROFILE=BASE+"/account"
SETTINGS={"SKILLCODE_IDENTITY_URL":URL,"SKILLCODE_ID_PATH":"data.id","SKILLCODE_OWNER_ID":"10001","SKILLCODE_NAME_PATH":"data.name","SKILLCODE_PROFILE_URL":PROFILE}
class FakeResponse:
    def __init__(self,status,body,url=URL):
        self.status=status;self.body=body;self.url=url;self.headers={"content-type":"application/json"}
    def json(self):return self.body
class FakeRequest:
    url=URL;method="GET"
    def __init__(self,response):self.result=response
    def response(self):return self.result
class FakeAPI:
    def __init__(self,response):self.response=response;self.calls=[]
    def get(self,url,**kw):self.calls.append((url,kw));return self.response
class FakeContext:
    def __init__(self,direct,observed=None):
        self.request=FakeAPI(direct);self.listeners={};self.observed=observed
    def on(self,name,fn):self.listeners[name]=fn
    def remove_listener(self,name,fn):self.listeners.pop(name,None)
class FakeLocator:
    def __init__(self,visible):self.visible=visible
    def count(self):return int(self.visible)
class FakePage:
    def __init__(self,ctx,url=PROFILE,visible=False):self.ctx=ctx;self.url=url;self.visible=visible;self.gotos=0
    def locator(self,selector):return FakeLocator(self.visible)
    def goto(self,url,**kw):
        self.url=url;self.gotos+=1
        if self.ctx.observed:self.ctx.listeners["requestfinished"](FakeRequest(self.ctx.observed))
    def wait_for_timeout(self,duration):pass
class Tests(unittest.TestCase):
    def setUp(self):self.v=Verifier(BASE,SETTINGS);self.ok=FakeResponse(200,{"status":"success","data":{"id":10001,"name":"Mock Instructor"}})
    def test_direct_no_page_reload(self):
        ctx=FakeContext(self.ok);page=FakePage(ctx)
        self.assertEqual(self.v.verify(ctx,page),{"id":"10001","name":"Mock Instructor"})
        self.assertEqual(page.gotos,0)
        self.assertEqual(ctx.request.calls[0][0],URL)
        self.assertEqual(ctx.request.calls[0][1]["max_redirects"],0)
        self.assertNotIn("Authorization",ctx.request.calls[0][1]["headers"])
    def test_direct_rejects_visible_login(self):
        ctx=FakeContext(self.ok);page=FakePage(ctx,visible=True)
        with self.assertRaises(IdentityError):self.v.verify(ctx,page)
    def test_fallback_finished_request(self):
        ctx=FakeContext(FakeResponse(401,{}),self.ok);page=FakePage(ctx)
        self.assertEqual(self.v.verify(ctx,page)["id"],"10001")
        self.assertEqual(page.gotos,1);self.assertEqual(ctx.listeners,{})
    def test_anonymous_check(self):
        with self.assertRaises(IdentityError):self.v.test_anonymous(FakeContext(self.ok))
        self.v.test_anonymous(FakeContext(FakeResponse(401,{})))
    def test_error_json_not_identity(self):
        self.assertIsNone(self.v.response_identity(FakeResponse(200,{"status":"error","data":{"id":10001}})))
        self.assertIsNone(self.v.response_identity(FakeResponse(200,{"data":{"id":10001}},url="https://example.com/")))
if __name__=="__main__":unittest.main(verbosity=2)
