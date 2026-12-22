"""MongoDB tenant-scoped storage; legacy V6 snapshots are read-only."""
from __future__ import annotations
import copy,hashlib,time
from datetime import datetime,timezone

def principal_id(provider_id:str)->str:
    return hashlib.sha256(("skillcode:"+str(provider_id)).encode()).hexdigest()

def scoped_id(owner, key):
    return hashlib.sha256((owner+"\0"+str(key)).encode()).hexdigest()

def now(): return datetime.now(timezone.utc)

class WorkspaceError(RuntimeError):
    """An explicit, safe message about workspace state."""
    pass

class MongoStore:
    def __init__(self,uri,database,owner_provider_id):
        from pymongo import MongoClient, ASCENDING
        from pymongo.write_concern import WriteConcern
        self.client=MongoClient(uri,serverSelectionTimeoutMS=5000,connectTimeoutMS=5000)
        self.client.admin.command("ping")
        self.db=self.client[database].with_options(write_concern=WriteConcern("majority"))
        self.owner=principal_id(owner_provider_id) if owner_provider_id else None
        # Bind migration permanently to one explicitly configured owner.
        existing_owner=self.db.v7_config.find_one({"_id":"legacy_owner"})
        if existing_owner and existing_owner["instructor_id"]!=self.owner:
            raise RuntimeError("Owner configuration differs from the original V7 migration owner.")
        self.db.v7_users.create_index([("status",ASCENDING)])
        for name in ("students","classes","evaluations","months","monthly_notes","rating_profiles","automation_runs"):
            self.db["v7_"+name].create_index([("instructor_id",ASCENDING)])
    def user(self,uid):
        return self.db.v7_users.find_one({"_id":uid})
    def register(self,identity):
        uid=principal_id(identity["id"])
        is_owner=uid==self.owner
        self.db.v7_users.update_one({"_id":uid},{"$set":{"display_name":identity.get("name","SkillCode instructor"),"provider_id":identity["id"],"last_login":now()},
            "$setOnInsert":{"status":"active" if is_owner else "pending","created_at":now(),"role":"admin" if is_owner else "instructor"}},upsert=True)
        return self.user(uid)
    def permitted(self,uid):
        return bool(self.db.v7_users.find_one({"_id":uid,"status":"active"},{"_id":1}))
    def list_users(self,removed=False):
        query={"status":"removed"} if removed else {"status":{"$ne":"removed"}}
        return list(self.db.v7_users.find(query,{"_id":1,"display_name":1,"provider_id":1,"status":1,"role":1}).sort("display_name",1))
    def set_status(self,uid,status):
        # A removed account is a durable denial, not a deleted identity.
        # Re-registration must never recreate a pending request or grant access.
        transitions={
            "active":["pending","suspended","active"],
            "suspended":["pending","active","suspended"],
            "removed":["pending","active","suspended","removed"],
            "pending":["removed"],
        }
        if uid==self.owner or status not in transitions:
            raise ValueError("Invalid instructor status")
        values={"status":status,"status_changed_at":now()}
        if status=="removed":values["removed_at"]=now()
        result=self.db.v7_users.update_one(
            {"_id":uid,"role":{"$ne":"admin"},"status":{"$in":transitions[status]}},
            {"$set":values})
        if not result.matched_count:raise ValueError("Account not found or status transition not allowed")
    def legacy_state(self,defaults):
        result=copy.deepcopy(defaults)
        saved=self.db.settings.find_one({"_id":"workspace_v2"})
        if saved:
            old=saved.get("state")
            if not isinstance(old,dict) or not isinstance(old.get("months"),dict) or not isinstance(old.get("profiles"),dict):
                raise ValueError("Legacy workspace could not be validated; migration stopped")
            result=copy.deepcopy(old)
            return result,"workspace_v2"
        old=self.db.settings.find_one({"_id":"workspace"})
        if old and old.get("state",{}).get("rows"):
            s=old["state"]; result["months"][s.get("period","2026-12")]={"rows":copy.deepcopy(s["rows"]),"notes":copy.deepcopy(s.get("notes",{})),"progress":copy.deepcopy(s.get("progress",{})),"classes":[],"collected":False}
            return result,"workspace"
        return result,"none"
    def acquire(self,uid,lease_id,defaults):
        from pymongo import ReturnDocument
        if not self.permitted(uid): raise PermissionError("Account has not been approved")
        if uid==self.owner:
            self.db.v7_config.update_one({"_id":"legacy_owner"},{"$setOnInsert":{"instructor_id":uid}},upsert=True)
            if self.db.v7_config.find_one({"_id":"legacy_owner"})["instructor_id"]!=uid:
                raise RuntimeError("Legacy owner mismatch")
        work=self.db.v7_workspaces.find_one({"_id":uid},{"_id":1})
        if not work:
            initial,source=self.legacy_state(defaults) if uid==self.owner else (copy.deepcopy(defaults),"none")
            self.db.v7_workspaces.update_one({"_id":uid},{"$setOnInsert":{"instructor_id":uid,"state":initial,"legacy_source":source,"created_at":now()}},upsert=True)
        t=time.time()
        doc=self.db.v7_workspaces.find_one_and_update({"_id":uid,"instructor_id":uid,"$or":[{"lease_until":{"$lte":t}},{"lease_until":{"$exists":False}},{"lease_id":lease_id}]},{"$set":{"lease_id":lease_id,"lease_until":t+120}},return_document=ReturnDocument.AFTER)
        if not doc: raise WorkspaceError("Another session for this instructor is active. Close the other session or wait two minutes, then retry.")
        # Seed global submission protection from migrated/restored confirmed rows.
        # Always release our own lease if initialization fails, so a retry is
        # possible without clearing any data or another session's lease.
        try:
            self.seed_workspace_claims(uid,doc["state"])
            if not self.heartbeat(uid,lease_id):
                raise WorkspaceError("Workspace reservation expired during initialization. Retry verification.")
            return copy.deepcopy(doc["state"])
        except Exception:
            try:self.release(uid,lease_id)
            except Exception:pass
            raise
    def seed_workspace_claims(self,uid,state):
        from urllib.parse import urlsplit
        from pymongo import UpdateOne
        from pymongo.errors import BulkWriteError
        keys=set()
        for m in state["months"].values():
            for url,status in m.get("progress",{}).items():
                if status in ("SUCCESS","SUCCESS_MANUAL","IN_FLIGHT","UNCERTAIN"):
                    if not isinstance(url,str) or not url:
                        raise WorkspaceError("Legacy report protection contains an invalid link. Migration stopped without submitting feedback.")
                    keys.add(hashlib.sha256(urlsplit(url).path.rstrip("/").encode()).hexdigest())
        # Idempotent bulk upserts preserve existing reservation owners.
        # This avoids one network round trip per historical report on Atlas.
        keys=sorted(keys)
        for offset in range(0,len(keys),250):
            batch=keys[offset:offset+250]
            ops=[UpdateOne({"_id":key},{"$setOnInsert":{"instructor_id":uid,"created_at":now()}},upsert=True) for key in batch]
            try:self.db.v7_report_claims.bulk_write(ops,ordered=False)
            except BulkWriteError as e:
                details=e.details or {}
                errors=details.get("writeErrors",[])
                if details.get("writeConcernErrors") or not errors or any(err.get("code")!=11000 for err in errors):raise
                # A concurrent insert may race the upsert. Existing claims
                # remain protected; retry once to match those documents.
                self.db.v7_report_claims.bulk_write(ops,ordered=False)
    def claim(self,uid,url):
        from pymongo.errors import DuplicateKeyError
        from urllib.parse import urlsplit
        path=urlsplit(url).path.rstrip("/")
        key=hashlib.sha256(path.encode()).hexdigest()
        try:self.db.v7_report_claims.insert_one({"_id":key,"instructor_id":uid,"created_at":now()});return True
        except DuplicateKeyError:return False
    def seed_claim(self,uid,url):
        self.claim(uid,url)
    def clear_claim(self,uid,url):
        from urllib.parse import urlsplit
        key=hashlib.sha256(urlsplit(url).path.rstrip("/").encode()).hexdigest()
        self.db.v7_report_claims.delete_one({"_id":key,"instructor_id":uid})
    def heartbeat(self,uid,lease):
        return self.db.v7_workspaces.update_one({"_id":uid,"instructor_id":uid,"lease_id":lease},{"$set":{"lease_until":time.time()+120}}).matched_count==1
    def release(self,uid,lease):
        self.db.v7_workspaces.update_one({"_id":uid,"instructor_id":uid,"lease_id":lease},{"$unset":{"lease_id":"","lease_until":""}})
    def save(self,uid,lease,state):
        # A stopped/replaced session cannot overwrite the current workspace.
        result=self.db.v7_workspaces.update_one({"_id":uid,"instructor_id":uid,"lease_id":lease,"lease_until":{"$gt":time.time()}},{"$set":{"state":state,"updated_at":now()}})
        if not result.matched_count: raise RuntimeError("Workspace lease expired; sign in again")
    def before_restore(self,uid,state):
        self.db.v7_recovery.replace_one({"_id":uid},{"_id":uid,"instructor_id":uid,"state":state,"created_at":now()},upsert=True)
    def sync(self,uid,lease,state,activity,logs,extract_student_id):
        if not self.heartbeat(uid,lease): raise RuntimeError("Expired workspace lease")
        docs={name:{} for name in ("students","classes","evaluations","months","monthly_notes","rating_profiles","automation_runs")}
        def add(name,key,d):
            k=scoped_id(uid,key);docs[name][k]={**d,"_id":k,"instructor_id":uid}
        for period,m in state["months"].items():
            add("months",period,{"period":period,"collected":m.get("collected",False),"count":len(m["rows"])})
            add("monthly_notes",period,{"period":period,"notes":m["notes"]})
            add("rating_profiles",period,{"period":period,"profiles":m.get("profiles",state["profiles"])})
            for c in m.get("classes",[]): add("classes",period+":"+c["url"],{"period":period,**c})
            for r in m["rows"]:
                sid=str(extract_student_id(r["feedback_url"]))
                add("students",sid,{"student_id":sid,"name":r["student_name"],"class_name":r["class_name"]})
                add("evaluations",period+":"+r["feedback_url"],{**r,"period":period,"student_id":sid,"status":m["progress"].get(r["feedback_url"],"Pending")})
        add("automation_runs","latest",{"activity":activity,"log":logs[-100:]})
        # Only touch the current instructor's projections; old V6 collections remain intact.
        from pymongo import ReplaceOne
        for name,items in docs.items():
            col=self.db["v7_"+name]
            if items: col.bulk_write([ReplaceOne({"_id":k,"instructor_id":uid},v,upsert=True) for k,v in items.items()])
            col.delete_many({"instructor_id":uid,"_id":{"$nin":list(items)}})
