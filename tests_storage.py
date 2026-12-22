"""Exercise real MongoStore migration/query code against a small in-memory Mongo-shaped fake."""
import copy,sys,types,unittest
from storage import MongoStore,principal_id
from feedback import profiles,NOTES

def matches(doc,flt):
    for k,v in flt.items():
        if k=="$or":
            if not any(matches(doc,x) for x in v):return False
        elif isinstance(v,dict):
            for op,a in v.items():
                if op=="$exists" and (k in doc)!=a:return False
                if op=="$lte" and (k not in doc or doc[k]>a):return False
                if op=="$gt" and (k not in doc or doc[k]<=a):return False
                if op=="$nin" and doc.get(k) in a:return False
                if op=="$ne" and doc.get(k)==a:return False
                if op=="$in" and doc.get(k) not in a:return False
        elif doc.get(k)!=v:return False
    return True
class DuplicateKeyError(Exception):pass
class Result:
    def __init__(self,n):self.matched_count=n
class Cursor(list):
    def sort(self,key,direction):return Cursor(sorted(self,key=lambda d:d.get(key,""),reverse=direction<0))
class Collection:
    def __init__(self):self.docs={}
    def find_one(self,query,*a):
        return next((copy.deepcopy(x) for x in self.docs.values() if matches(x,query)),None)
    def find(self,query,projection=None):
        return Cursor(copy.deepcopy(x) for x in self.docs.values() if matches(x,query))
    def insert_one(self,d):
        if d["_id"] in self.docs:raise DuplicateKeyError()
        self.docs[d["_id"]]=copy.deepcopy(d)
    def update_one(self,q,u,upsert=False):
        found=self.find_one(q)
        if not found and not upsert:return Result(0)
        if found:record=found
        else:record={k:v for k,v in q.items() if not k.startswith("$") and not isinstance(v,dict)};record.update(copy.deepcopy(u.get("$setOnInsert",{})))
        record.update(copy.deepcopy(u.get("$set",{})))
        for k in u.get("$unset",{}):record.pop(k,None)
        self.docs[record["_id"]]=record
        return Result(int(found is not None))
    def find_one_and_update(self,q,u,**k):
        old=self.find_one(q)
        if not old:return None
        self.update_one(q,u);return self.find_one({"_id":old["_id"]})
    def bulk_write(self,ops,ordered=False):
        for op in ops:self.update_one(op.query,op.update,op.upsert)
    def delete_one(self,q):
        d=self.find_one(q)
        if d:self.docs.pop(d["_id"])
class DB:
    def __init__(self):self.cols={}
    def __getattr__(self,key):return self.cols.setdefault(key,Collection())
    __getitem__=__getattr__

class UpdateOne:
    def __init__(self,query,update,upsert=False):
        self.query=query;self.update=update;self.upsert=upsert
class BulkWriteError(Exception):
    pass

class TestMigration(unittest.TestCase):
    def test_actual_storage_owner_migration_and_lease(self):
        # No dependency on installed PyMongo, but the actual MongoStore
        # methods receive/emit the same filter and update shapes.
        fake=types.ModuleType("pymongo");fake.ReturnDocument=types.SimpleNamespace(AFTER=True);fake.UpdateOne=UpdateOne
        errors=types.ModuleType("pymongo.errors");errors.DuplicateKeyError=DuplicateKeyError;errors.BulkWriteError=BulkWriteError
        old_modules={k:sys.modules.get(k) for k in ("pymongo","pymongo.errors")}
        sys.modules["pymongo"]=fake;sys.modules["pymongo.errors"]=errors
        try:
            st=MongoStore.__new__(MongoStore);st.db=DB();st.owner=principal_id("owner")
            u=st.register({"id":"owner","name":"Owner"})["_id"];v=st.register({"id":"other","name":"Other"})["_id"]
            url="https://system.skill-code.com/classes/1/reports/2/student/3/add"
            defaults={"months":{},"profiles":copy.deepcopy(profiles)}
            old={"months":{"2026-11":{"rows":[{"student_name":"Old","class_name":"Class","feedback_url":url,"level":"normal"}],"progress":{url:"SUCCESS"},"notes":NOTES,"classes":[]}},"profiles":profiles}
            st.db.settings.insert_one({"_id":"workspace_v2","state":old})
            actual=st.acquire(u,"lease-A",defaults)
            self.assertEqual(actual,old)
            with self.assertRaises(RuntimeError):st.acquire(u,"other-lease",defaults)
            with self.assertRaises(PermissionError):st.acquire(v,"lease-B",defaults)
            st.set_status(v,"active")
            self.assertEqual(st.acquire(v,"lease-B",defaults),defaults)
            self.assertFalse(st.claim(v,url))
            actual["months"]["2026-11"]["rows"][0]["level"]="excellent"
            st.save(u,"lease-A",actual)
            self.assertEqual(st.db.settings.find_one({"_id":"workspace_v2"})["state"],old)
            self.assertEqual(st.db.v7_workspaces.find_one({"_id":v})["state"],defaults)
            st.release(u,"lease-A")
            with self.assertRaises(RuntimeError):st.save(u,"lease-A",actual)
            self.assertEqual(st.acquire(u,"lease-C",defaults),actual)
            snapshot=copy.deepcopy(st.db.v7_workspaces.find_one({"_id":v}))
            st.set_status(v,"removed")
            self.assertFalse(st.permitted(v))
            self.assertEqual(st.register({"id":"other","name":"Other again"})["status"],"removed")
            self.assertNotIn(v,[x["_id"] for x in st.list_users()])
            self.assertEqual([x["_id"] for x in st.list_users(removed=True)],[v])
            self.assertEqual(st.db.v7_workspaces.find_one({"_id":v}),snapshot)
            with self.assertRaises(ValueError):st.set_status(u,"removed")
            with self.assertRaises(ValueError):st.set_status(v,"active")
            st.set_status(v,"pending")
            self.assertFalse(st.permitted(v))
            st.set_status(v,"active")
            self.assertTrue(st.permitted(v))
        finally:
            for k,m in old_modules.items():
                if m is None:sys.modules.pop(k,None)
                else:sys.modules[k]=m
if __name__=="__main__":unittest.main(verbosity=2)
