import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
temp = tempfile.TemporaryDirectory()
os.environ.update(CS_DATA_DIR=temp.name, DATABASE_URL="sqlite:///"+str(Path(temp.name)/"test.db"), CS_ADMIN_PASSWORD="Test-Only-Hard-Password-2026", CS_ENABLE_IP_GEO="0", PUBLIC_BASE_URL="https://support.example.test", ZHIPUAI_API_KEY="")
from fastapi.testclient import TestClient
from main import app, make_token
from db import SessionLocal, User, Tenant
class Candidate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c=TestClient(app)
        r=cls.c.post("/api/login",json={"username":"admin","password":os.environ["CS_ADMIN_PASSWORD"]}); assert r.status_code==200,r.text
        cls.auth={"Authorization":"Bearer "+r.json()["token"]}
        cls.key=r.json()["tenant"]["widget_key"]
    def sess(self,key=None):
        r=self.c.post("/api/widget/session",json={"key":key or self.key})
        self.assertEqual(r.status_code,200,r.text)
        return r.json()
    def chat(self,d,**kw):
        return self.c.post("/api/widget/chat",json=dict(key=self.key,message="转人工",**d)|kw)
    def test_bootstrap(self):
        self.assertEqual(self.c.post("/api/login",json={"username":"admin","password":"admin123"}).status_code,401)
        self.assertNotIn('value="admin123"', self.c.get("/admin").text)
    def test_widget_handoff(self):
        s=self.sess(); r=self.chat(s); self.assertEqual(r.status_code,200,r.text); conv=r.json()["conversation_id"]; self.assertTrue(r.json()["handoff"])
        r=self.c.post(f"/api/conversations/{conv}/reply",json={"content":"Test human reply"},headers=self.auth); self.assertEqual(r.status_code,200,r.text)
        base="/api/widget/poll"
        params={"key":self.key,"visitor_id":s["visitor_id"]}
        self.assertEqual(self.c.get(base,params=params).status_code,401)
        self.assertEqual(self.c.get(base,params=params,headers={"X-Widget-Session":"bad"}).status_code,401)
        self.assertEqual(self.c.get(base,params=params,headers={"X-Widget-Session":self.sess()["session_token"]}).status_code,401)
        r=self.c.get(base,params=params,headers={"X-Widget-Session":s["session_token"]}); self.assertEqual(r.status_code,200,r.text); self.assertEqual(r.json()["messages"][0]["content"],"Test human reply")
    def test_order_identity(self):
        d=self.sess()
        r=self.chat(d,message="查询订单 DEMO-ORDER-001",order_no="DEMO-ORDER-001",customer_ref="DEMO-CUSTOMER-001")
        self.assertEqual(r.status_code,200,r.text); self.assertTrue(r.json()["handoff"]); self.assertNotIn("DEMO-CUSTOMER-001",r.text)
    def test_upload_auth(self):
        f={"file":("test.csv",b"question,answer\nA,B","text/csv")}
        self.assertEqual(self.c.post("/api/knowledge/upload",files=f).status_code,401)
        self.assertEqual(self.c.post("/api/knowledge/upload",files=f,headers=self.auth).status_code,200)
        self.assertEqual(self.c.post("/api/knowledge/upload",files={"file":("test.csv",b"x"*2097153,"text/csv")},headers=self.auth).status_code,400)
    def test_seat_role(self):
        r=self.c.post("/api/seats",json={"username":"agenttest","password":"Test-Agent-Password-2026"},headers=self.auth); self.assertEqual(r.status_code,200,r.text); aid=r.json()["id"]
        r=self.c.post("/api/login",json={"username":"agenttest","password":"Test-Agent-Password-2026"}); self.assertEqual(r.status_code,200,r.text); agent={"Authorization":"Bearer "+r.json()["token"]}
        self.assertEqual(self.c.post("/api/seats",json={"username":"no","password":"Test-Agent-Password-2026"},headers=agent).status_code,403)
        self.assertEqual(self.c.delete(f"/api/seats/{aid}",headers=self.auth).status_code,200)
        self.assertEqual(self.c.get("/api/me",headers=agent).status_code,401)
    def test_cross_tenant_token(self):
        r=self.c.post("/api/admin/tenants",json={"name":"test2","slug":"test2","admin_username":"other","admin_password":"Test-other-Password-2026"},headers=self.auth); self.assertEqual(r.status_code,200,r.text)
        tid=r.json()["id"]
        with SessionLocal() as db:
            u=db.query(User).filter_by(username="admin").first(); uid=u.id; password_hash=u.password_hash
        self.assertEqual(self.c.get("/api/me",headers={"Authorization":"Bearer "+make_token(tid,uid,password_hash)}).status_code,401)
        one=self.sess(r.json()["widget_key"])
        self.assertEqual(self.chat(one).status_code,401)
    def test_mobile(self):
        chrome=self.c.get("/mobile",headers={"Host":"bad.example.test"})
        self.assertIn("https://support.example.test/admin",chrome.text)
        self.assertNotIn("bad.example.test",chrome.text)
        self.assertEqual(self.c.get("/api/mobile/qr.png",params={"url":"https://bad.example.test"}).status_code,400)
        self.assertEqual(self.c.get("/api/mobile/qr.png",params={"url":"https://support.example.test/admin"}).status_code,200)
        self.assertEqual(self.c.get("/manifest.webmanifest").json()["start_url"],"/admin")
        sw=self.c.get("/sw.js").text; self.assertIn("!ASSETS.includes",sw); self.assertNotIn("/api/",sw)
    def test_customer_page(self):
        self.assertEqual(self.c.get("/chat",params={"key":self.key}).status_code,200)
        self.assertEqual(self.c.get("/chat",params={"key":"unknown"}).status_code,404)
    def test_password_reset_revocation(self):
        r=self.c.post("/api/seats",json={"username":"resettest","password":"Test-Reset-Original-2026"},headers=self.auth); self.assertEqual(r.status_code,200,r.text)
        uid=r.json()["id"]; r=self.c.post("/api/login",json={"username":"resettest","password":"Test-Reset-Original-2026"}); old={"Authorization":"Bearer "+r.json()["token"]}
        self.assertEqual(self.c.post(f"/api/seats/{uid}/password",json={"password":"Test-Reset-Updated-2026"},headers=self.auth).status_code,200)
        self.assertEqual(self.c.get("/api/me",headers=old).status_code,401)
        self.assertEqual(self.c.post("/api/login",json={"username":"resettest","password":"Test-Reset-Updated-2026"}).status_code,200)
    def test_logo(self):
        self.assertEqual(self.c.post("/api/settings",headers=self.auth,json={"logo_url":"x\" onerror=\"bad"}).status_code,400)
if __name__=="__main__": unittest.main()
