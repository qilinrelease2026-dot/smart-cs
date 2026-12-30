"""Synthetic isolated API regression for the onboarding/customer close loop."""
import os,tempfile,unittest
from pathlib import Path
from urllib.parse import urlsplit,parse_qs
tmp=tempfile.TemporaryDirectory()
os.environ.update(CS_DATA_DIR=tmp.name,DATABASE_URL="sqlite:///"+str(Path(tmp.name)/"test.db"),CS_ADMIN_PASSWORD="Onboarding-Test-Only-Password",CS_ENABLE_IP_GEO="0",PUBLIC_BASE_URL="https://support.example.test",ZHIPUAI_API_KEY="")
from fastapi.testclient import TestClient
from main import app
from db import SessionLocal, Conversation
class Onboarding(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c=TestClient(app)
        r=cls.c.post("/api/login",json={"username":"admin","password":os.environ["CS_ADMIN_PASSWORD"]})
        assert r.status_code==200
        cls.auth={"Authorization":"Bearer "+r.json()["token"]}
        cls.key=r.json()["tenant"]["widget_key"]
    def demo(self):
        sess=self.c.post("/api/widget/session",json={"key":self.key}).json()
        r=self.c.post("/api/widget/chat",json={"key":self.key,"message":"【演练】收货地址如何修改？","channel":"widget",**sess})
        self.assertEqual(r.status_code,200)
        self.assertTrue(r.json()["handoff"])
        return sess,r.json()["conversation_id"]
    def poll(self,sess):
        return self.c.get("/api/widget/poll",params={"key":self.key,"visitor_id":sess["visitor_id"]},headers={"X-Widget-Session":sess["session_token"]})
    def test_status_public_link_only(self):
        self.assertEqual(self.c.get("/api/onboarding/status").status_code,401)
        r=self.c.get("/api/onboarding/status",headers=self.auth)
        self.assertEqual(r.status_code,200);self.assertEqual(r.headers["cache-control"],"no-store")
        d=r.json();self.assertTrue(d["owner"]);self.assertFalse(d["ai_configured"]);self.assertTrue(d["public_https_configured"])
        url=urlsplit(d["customer_url"]);self.assertEqual(url.scheme,"https");self.assertEqual(url.path,"/chat")
        self.assertEqual(parse_qs(url.query),{"key":[self.key]});self.assertNotIn(self.auth["Authorization"],r.text)
        self.assertTrue(d["customer_qr"].startswith("data:image/png;base64,"))
    def test_reply_close_and_new_conversation(self):
        sess,cid=self.demo()
        r=self.c.post(f"/api/conversations/{cid}/reply",headers=self.auth,json={"content":"【演练回复】已处理"})
        self.assertEqual(r.status_code,200);replyid=r.json()["id"]
        result=self.poll(sess).json();self.assertEqual(result["status"],"human")
        self.assertTrue(any(m["id"]==replyid and m["content"]=="【演练回复】已处理" for m in result["messages"]))
        self.assertEqual(self.c.post(f"/api/conversations/{cid}/close").status_code,401)
        for _ in range(2):
            self.assertEqual(self.c.post(f"/api/conversations/{cid}/close",headers=self.auth).json()["status"],"closed")
        self.assertEqual(self.poll(sess).json()["status"],"closed")
        msgs=self.c.get(f"/api/conversations/{cid}/messages",headers=self.auth).json()
        self.assertEqual(sum(m["role"]=="sys" and "已结束本次会话" in m["content"] for m in msgs),1)
        for action in ("reply","takeover"):
            self.assertEqual(self.c.post(f"/api/conversations/{cid}/{action}",headers=self.auth,json={"content":"不应发送"}).status_code,409)
        later=self.c.post("/api/widget/chat",json={"key":self.key,"message":"【演练】收货地址如何修改？",**sess})
        self.assertEqual(later.status_code,200);self.assertNotEqual(later.json()["conversation_id"],cid)
    def test_permissions_and_external_channel(self):
        _,cid=self.demo()
        r=self.c.post("/api/admin/tenants",headers=self.auth,json={"name":"DEMO-STORE-2","slug":"demo-store-2","admin_username":"owner-demo-2","admin_password":"Onboarding-Other-Only-Test"})
        self.assertEqual(r.status_code,200)
        other=self.c.post("/api/login",json={"username":"owner-demo-2","password":"Onboarding-Other-Only-Test"}).json()["token"]
        self.assertEqual(self.c.post(f"/api/conversations/{cid}/close",headers={"Authorization":"Bearer "+other}).status_code,404)
        r=self.c.post("/api/seats",headers=self.auth,json={"username":"agent-demo","password":"Onboarding-Agent-Only-Test"})
        self.assertEqual(r.status_code,200)
        agent=self.c.post("/api/login",json={"username":"agent-demo","password":"Onboarding-Agent-Only-Test"}).json()["token"]
        a={"Authorization":"Bearer "+agent}
        self.assertFalse(self.c.get("/api/onboarding/status",headers=a).json()["owner"])
        self.assertEqual(self.c.post("/api/settings",headers=a,json={"name":"未授权修改"}).status_code,403)
        self.assertEqual(self.c.post(f"/api/conversations/{cid}/close",headers=a).status_code,200)
        with SessionLocal() as db:
            conv=db.query(Conversation).filter(Conversation.id==cid).first()
            ext=Conversation(tenant_id=conv.tenant_id,visitor_id="DEMO-EXTERNAL",channel="whatsapp",status="human")
            db.add(ext);db.commit();external_id=ext.id
        self.assertEqual(self.c.post(f"/api/conversations/{external_id}/close",headers=self.auth).status_code,409)
if __name__=="__main__":unittest.main()
