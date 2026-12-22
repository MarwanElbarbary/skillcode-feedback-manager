"""Read-only SkillCode identity verification; never accept an identity from the dashboard client."""
from urllib.parse import urlsplit
import os,time

class IdentityError(ValueError): pass

def origin(url):
    s=urlsplit(url)
    return (s.scheme.lower(),s.netloc.lower())

def get_path(value,path):
    for part in path.split("."):
        if not part or not isinstance(value,dict) or part not in value: return None
        value=value[part]
    return value

class Verifier:
    def __init__(self,base,env=None):
        e=env or os.environ
        self.base=base.rstrip("/")
        self.url=e.get("SKILLCODE_IDENTITY_URL","").strip()
        self.id_path=e.get("SKILLCODE_ID_PATH","").strip()
        self.name_path=e.get("SKILLCODE_NAME_PATH","").strip()
        self.role_path=e.get("SKILLCODE_ROLE_PATH","").strip()
        self.role_value=e.get("SKILLCODE_ROLE_VALUE","").strip()
        if bool(self.role_path)!=bool(self.role_value):raise IdentityError("Configure both teacher role path and value, or use a teacher-only identity endpoint.")
        self.owner_id=e.get("SKILLCODE_OWNER_ID","").strip()
        self.profile_url=e.get("SKILLCODE_PROFILE_URL","").strip()
        self.allowed={origin(self.base),("https","apisystem.skill-code.com")}
        self.configured=bool(self.url and self.id_path and self.owner_id)
        for url in (self.url,self.profile_url):
            if url:
                x=urlsplit(url)
                if origin(url) not in self.allowed or x.username or x.password or x.query or x.fragment:
                    raise IdentityError("Identity and profile URLs must be exact, first-party HTTPS URLs with no query or fragment.")
        if self.url and origin(self.url)!=("https","apisystem.skill-code.com"):
            raise IdentityError("Identity endpoint must use the observed SkillCode API origin.")
    def allow(self,route):
        req=route.request
        if origin(req.url) not in self.allowed or req.resource_type=="media":
            route.abort()
        else: route.continue_()
    def read_identity(self,data):
        if not self.id_path or not isinstance(data,dict): return None
        if "status" in data and data["status"]!="success": return None
        if self.role_path and str(get_path(data,self.role_path))!=self.role_value:return None
        raw=get_path(data,self.id_path)
        if type(raw) not in (int,str): return None
        raw=str(raw)
        if not raw or len(raw)>200 or not raw.strip()==raw: return None
        name=get_path(data,self.name_path) if self.name_path else None
        if not isinstance(name,str): name="SkillCode instructor"
        return {"id":raw,"name":name[:160]}
    def response_identity(self,response):
        try:
            if response.url!=self.url or response.status!=200: return None
            if "json" not in response.headers.get("content-type","").lower():return None
            return self.read_identity(response.json())
        except Exception: return None
    def get_current(self,ctx):
        # BrowserContext.request shares only this context's cookie jar.
        # Do not extract authentication headers, tokens or passwords.
        return ctx.request.get(self.url,headers={
            "Accept":"application/json",
            "Origin":self.base,
            "Referer":self.profile_url or self.base+"/",
            "Cache-Control":"no-cache",
        },timeout=12000,max_redirects=0)
    def test_anonymous(self,ctx):
        if not self.configured: raise IdentityError("Setup incomplete: configure the exact logged-in identity endpoint, ID field and legacy owner ID in Render.")
        try:
            r=self.get_current(ctx)
            # The endpoint must not identify anyone before authentication.
            if self.response_identity(r): raise IdentityError("Unsafe identity endpoint: it identifies an account without authentication.")
            if r.status not in (200,401,403): raise IdentityError("Identity endpoint returned an unexpected unauthenticated status. Verify its exact request URL.")
        except IdentityError:raise
        except Exception:raise IdentityError("Cannot check the identity endpoint before login. Verify its URL and connectivity.")
    def verify(self,ctx,page):
        if not self.configured: raise IdentityError("Identity verification is not configured.")
        status="unavailable"
        # SkillCode's observed endpoint uses cookies. Check it directly first,
        # without reloading the signed-in SPA or waiting for its other assets.
        # Newly restored automation contexts may start at about:blank.
        page_url=page.url
        if page_url=="about:blank" or origin(page_url)==origin(self.base):
            try:
                direct=self.get_current(ctx)
                status=str(int(direct.status))
                identity=self.response_identity(direct)
            except Exception:
                identity=None
            if identity:
                if page_url!="about:blank" and page.locator("input[type=password]:visible").count():
                    raise IdentityError("Sign-in page is still visible. Finish signing in, then verify.")
                return identity
        # Some deployments authenticate requests with headers attached by the
        # SkillCode app itself. Observe a fresh finished GET in this private
        # context, and parse the response only after its body has arrived.
        finished=[]
        def observe(request):
            if request.url==self.url and request.method=="GET":finished.append(request)
        ctx.on("requestfinished",observe)
        try:
            target=self.profile_url or self.base
            try:
                page.goto(target,wait_until="commit",timeout=20000)
            except Exception:
                # A slow page can still send the required authenticated API
                # request. Check finished responses before returning an error.
                pass
            deadline=time.monotonic()+12
            seen=[]
            while time.monotonic()<deadline:
                while finished:
                    try:
                        response=finished.pop(0).response()
                        if response:
                            status=str(int(response.status))
                            hit=self.response_identity(response)
                            if hit:seen.append(hit)
                    except Exception:pass
                if seen and origin(page.url)==origin(self.base):
                    if any(v["id"]!=seen[0]["id"] for v in seen):
                        raise IdentityError("Conflicting account identities. Start a new login.")
                    if not page.locator("input[type=password]:visible").count():return seen[0]
                page.wait_for_timeout(200)
            raise IdentityError("SkillCode account could not be verified (identity API HTTP "+status+"). Confirm you are signed in, then retry.")
        finally:
            try:ctx.remove_listener("requestfinished",observe)
            except Exception:pass
