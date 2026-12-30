"""Only synthetic signed events; all provider HTTP is mocked."""
import hashlib
import hmac
import json
import os
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Event
from unittest.mock import patch

import support_fixture
import httpx
from fastapi.testclient import TestClient
from main import app
from db import SessionLocal, Tenant, Conversation, WhatsAppEarlyReceipt, now


class Inbox(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = TestClient(app)
        r = cls.c.post("/api/login", json={"username": "admin", "password": os.environ["CS_ADMIN_PASSWORD"]})
        cls.auth = {"Authorization": "Bearer " + r.json()["token"]}
        key = r.json()["tenant"]["widget_key"]
        cls.hook = "/api/adapter/whatsapp/webhook/" + key
        with SessionLocal() as db:
            tenant = db.query(Tenant).filter_by(widget_key=key).one()
            cls.slug = tenant.slug
            cls.tid = tenant.id

    def setUp(self):
        self.contact = "1555010%04d" % list(sorted(k for k in dir(self) if k.startswith("test_"))).index(self._testMethodName)
        self.phone = "10000000000000"
        self.env = patch.dict(os.environ, WHATSAPP_PHONE_NUMBER_ID=self.phone,
                              WHATSAPP_TENANT_SLUG=self.slug, WHATSAPP_ACCESS_TOKEN="offline-test-token",
                              WHATSAPP_VERIFY_TOKEN="local-verify", WHATSAPP_APP_SECRET="offline-secret",
                              WHATSAPP_GRAPH_VERSION="v99.0", WHATSAPP_SEND_MODE="")
        self.env.start()
        self.addCleanup(self.env.stop)
        provider = patch("httpx.post")
        self.send = provider.start()
        self.addCleanup(provider.stop)
        self.mid = "wamid.out-" + self.contact
        self.send.return_value.json.return_value = {"messages": [{"id": self.mid}]}

    def msg(self, n=1, age=0):
        return {"type": "text", "text": {"body": f"客户留言 {n}"}, "from": self.contact,
                "id": f"wamid.in-{self.contact}-{n}", "timestamp": str(int(time.time()) - age)}

    def post(self, *messages, statuses=(), phone=None, valid=True):
        value = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": phone or self.phone},
                 "messages": messages, "statuses": statuses}
        payload = {"object": "whatsapp_business_account", "entry": [
            {"changes": [{"field": "messages", "value": value}]}]}
        raw = json.dumps(payload).encode()
        sig = "sha256=" + hmac.new(b"offline-secret", raw, hashlib.sha256).hexdigest()
        return self.c.post(self.hook, headers={"X-Hub-Signature-256": sig if valid else "bad"}, content=raw)

    def convs(self):
        with SessionLocal() as db:
            return [c.id for c in db.query(Conversation).filter_by(
                visitor_id=self.contact, tenant_id=self.tid, channel="whatsapp").order_by(Conversation.id)]

    def path(self, action="whatsapp"):
        return f"/api/conversations/{self.convs()[-1]}/{action}"

    def status(self):
        return self.c.get(self.path(), headers=self.auth).json()

    def history(self):
        return self.c.get(self.path("messages"), headers=self.auth).json()

    def reply(self, to=None, confirm=True):
        body = {"content": "确认服务时间", "reply_to": to or self.status()["reply_to"], "confirm_send": confirm}
        return self.c.post(self.path(), headers=self.auth, json=body)

    def test_subscription_and_signature(self):
        params = {"hub.mode": "subscribe", "hub.verify_token": "local-verify", "hub.challenge": "123"}
        self.assertEqual(self.c.get(self.hook, params=params).text, "123")
        self.assertEqual(self.c.get(self.hook+"x", params=params).status_code, 403)
        self.assertEqual(self.post(self.msg(), valid=False).status_code, 403)
        self.assertEqual(self.post(self.msg(), phone="123").status_code, 403)
        self.assertEqual(self.post(self.msg(), self.msg(2, -3600)).status_code, 400)
        with patch.dict(os.environ, WHATSAPP_TENANT_SLUG="different"):
            self.assertEqual(self.post(self.msg()).status_code, 403)
        self.assertEqual(self.convs(), [])
        self.send.assert_not_called()

    def test_default_inbox_replay_close(self):
        first = self.msg()
        for _ in range(2):
            self.assertEqual(self.post(first, self.msg(2)).status_code, 200)
        self.assertEqual([m["content"] for m in self.history()], ["客户留言 1", "客户留言 2"])
        self.assertEqual(self.reply().status_code, 409)
        self.assertEqual(self.c.post(self.path("reply"), headers=self.auth, json={"content": "test"}).status_code, 409)
        self.assertEqual(self.c.post(self.path("close"), headers=self.auth).status_code, 200)
        self.assertEqual(self.post(first).status_code, 200)
        self.assertEqual(len(self.convs()), 1)
        self.assertEqual(self.post(self.msg(3)).status_code, 200)
        self.assertEqual(len(self.convs()), 2)
        self.send.assert_not_called()

    def test_manual_only_and_receipt(self):
        os.environ["WHATSAPP_SEND_MODE"] = "manual"
        self.post(self.msg())
        self.assertEqual(self.reply(confirm=False).status_code, 409)
        self.assertEqual(self.c.get(self.path()).status_code, 401)
        self.assertEqual(self.c.post(self.path(), json={"content": "text", "reply_to": 1}).status_code, 401)
        stale = self.status()["reply_to"]
        self.post(self.msg(2))
        self.assertEqual(self.reply(stale).status_code, 409)
        self.assertEqual(self.reply().json()["status"], "accepted")
        self.assertEqual(self.reply().status_code, 409)
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.args[0], "https://graph.facebook.com/v99.0/"+self.phone+"/messages")
        self.assertEqual(self.send.call_args.kwargs["json"]["to"], self.contact)
        self.assertFalse(self.send.call_args.kwargs["follow_redirects"])
        self.assertEqual(self.history()[-1]["delivery"], "accepted")
        for who, state, expected in [("12345","read","accepted"), (self.contact,"delivered","delivered"),
                                     (self.contact,"sent","delivered"), (self.contact,"read","read")]:
            self.assertEqual(self.post(statuses=[{"id": self.mid, "status": state, "recipient_id": who}]).status_code, 200)
            self.assertEqual(self.history()[-1]["delivery"], expected)

    def test_window_and_binding(self):
        os.environ["WHATSAPP_SEND_MODE"] = "manual"
        self.post(self.msg(age=86400))
        self.assertEqual(self.reply().status_code, 409)
        self.post(self.msg(2))
        with patch.dict(os.environ, WHATSAPP_PHONE_NUMBER_ID="900000000"):
            self.assertFalse(self.status()["can_manage"])
            self.assertEqual(self.reply(1).status_code, 409)
        self.c.post(self.path("close"), headers=self.auth)
        self.assertEqual(self.reply().status_code, 409)
        self.send.assert_not_called()

    def test_auto_handoff_and_concurrent_redelivery(self):
        os.environ["WHATSAPP_SEND_MODE"] = "auto"
        with patch("adapters.whatsapp.WhatsAppAdapter.draft", return_value=("自动转人工", [], "human")):
            with ThreadPoolExecutor(max_workers=3) as pool:
                self.assertEqual(list(pool.map(lambda _: self.post(self.msg()).status_code, range(3))), [200]*3)
            self.post(self.msg(2))
        self.assertEqual([m["role"] for m in self.history()], ["user", "assistant", "user"])
        self.send.assert_called_once()

    def test_timeout_no_retry(self):
        os.environ["WHATSAPP_SEND_MODE"] = "manual"
        self.post(self.msg())
        self.send.side_effect = httpx.ReadTimeout("private-error")
        r = self.reply()
        self.assertEqual(r.status_code, 502)
        self.assertNotIn("private-error", r.text)
        self.assertEqual(self.history()[-1]["delivery"], "unknown")
        self.assertEqual(self.reply().status_code, 409)
        self.send.assert_called_once()

    def test_unconfirmed_provider_response(self):
        os.environ["WHATSAPP_SEND_MODE"] = "manual"
        self.post(self.msg())
        self.send.return_value.json.return_value = {}
        self.assertEqual(self.reply().status_code, 502)
        self.assertEqual(self.history()[-1]["delivery"], "unknown")

    def test_channel_status_and_foreign_store(self):
        for value, expected in [("manual", "manual"), ("auto", "auto"), ("disabled", "receive")]:
            with patch.dict(os.environ, WHATSAPP_SEND_MODE=value):
                r = self.c.get("/api/me", headers=self.auth)
                self.assertEqual(r.json()["whatsapp_mode"], expected)
                self.assertNotIn("offline-test-token", r.text)
                self.assertNotIn("offline-secret", r.text)
        os.environ["WHATSAPP_SEND_MODE"] = "manual"
        self.post(self.msg())
        self.assertEqual(self.c.post("/api/admin/tenants", headers=self.auth, json={
            "name": "WA second fixture", "slug": "other-wa-tenant", "admin_username": "wa-demo-other",
            "admin_password": "WA-Other-Only-Test"}).status_code, 200)
        other = self.c.post("/api/login", json={"username": "wa-demo-other", "password": "WA-Other-Only-Test"})
        headers = {"Authorization": "Bearer " + other.json()["token"]}
        self.assertEqual(self.c.get("/api/me", headers=headers).json()["whatsapp_mode"], "off")
        payload = {"content": "text", "reply_to": self.status()["reply_to"], "confirm_send": True}
        self.assertEqual(self.c.post(self.path(), headers=headers, json=payload).status_code, 404)
        self.assertEqual(self.c.post(self.path("close"), headers=headers).status_code, 404)
        self.send.assert_not_called()

    def test_pending_bot_reply_blocks_manual(self):
        os.environ["WHATSAPP_SEND_MODE"] = "auto"
        started, release = Event(), Event()
        def hold(**kwargs):
            started.set()
            release.wait(4)
            return httpx.Response(200, request=httpx.Request("POST", "https://example.invalid"),
                                  json={"messages": [{"id": self.mid}]})
        self.send.side_effect = lambda *a, **kw: hold(**kw)
        with patch("adapters.whatsapp.WhatsAppAdapter.draft", return_value=("草稿", [], "bot")):
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(self.post, self.msg())
                self.assertTrue(started.wait(4))
                try:
                    self.assertEqual(self.reply().status_code, 409)
                finally:
                    release.set()
                self.assertEqual(pending.result().status_code, 200)
        self.send.assert_called_once()

    def test_uncertain_bot_reply_blocks_manual(self):
        os.environ["WHATSAPP_SEND_MODE"] = "auto"
        self.send.side_effect = httpx.ReadTimeout("offline failure")
        with patch("adapters.whatsapp.WhatsAppAdapter.draft", return_value=("草稿", [], "bot")):
            self.assertEqual(self.post(self.msg()).status_code, 200)
        self.assertEqual(self.history()[-1]["delivery"], "unknown")
        self.assertEqual(self.reply().status_code, 409)
        self.send.assert_called_once()

    def test_outdated_draft_cannot_cancel_newer_reply(self):
        os.environ["WHATSAPP_SEND_MODE"] = "auto"
        started, release = Event(), Event()
        def draft(conv, text, media):
            if text.endswith("1"):
                started.set()
                release.wait(4)
            return text, [], "bot"
        with patch("adapters.whatsapp.WhatsAppAdapter.draft", side_effect=draft):
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(self.post, self.msg(1))
                self.assertTrue(started.wait(4))
                try:
                    self.assertEqual(self.post(self.msg(2)).status_code, 200)
                finally:
                    release.set()
                self.assertEqual(pending.result().status_code, 200)
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.kwargs["json"]["text"]["body"], "客户留言 2")
        with SessionLocal() as db:
            self.assertEqual(db.get(Conversation, self.convs()[-1]).status, "bot")

    def test_receipt_before_http_response(self):
        os.environ["WHATSAPP_SEND_MODE"] = "manual"
        self.post(self.msg())
        def early(*args, **kw):
            receipt = {"status": "delivered", "recipient_id": self.contact, "id": self.mid}
            r = self.post(statuses=[receipt, dict(receipt, status="sent"),
                                    dict(receipt, id="wamid.other", status="read"),
                                    dict(receipt, recipient_id="12345", status="read")])
            self.assertEqual(r.status_code, 200)
            return httpx.Response(200, request=httpx.Request("POST", "https://example.invalid"),
                                  json={"messages": [{"id": self.mid}]})
        self.send.side_effect = early
        self.assertEqual(self.reply().json()["status"], "delivered")
        self.assertEqual(self.history()[-1]["delivery"], "delivered")
        self.send.assert_called_once()

    def test_receipt_survives_receiver_process_restart(self):
        os.environ["WHATSAPP_SEND_MODE"] = "manual"
        self.post(self.msg())
        # Each interpreter exits before the sender receives the provider ID.
        # Only the isolated SQLite file is shared between these workers.
        worker = """
import hashlib, hmac, json, os, sys
from unittest.mock import patch
from fastapi.testclient import TestClient
from main import app
hook, phone, contact, mid, state = sys.argv[1:]
value = dict(messaging_product="whatsapp", metadata=dict(phone_number_id=phone),
             statuses=[dict(id=mid, recipient_id=contact, status=state)])
raw = json.dumps(dict(object="whatsapp_business_account",
                 entry=[dict(changes=[dict(field="messages", value=value)])])).encode()
sig = hmac.new(os.environ["WHATSAPP_APP_SECRET"].encode(), raw, hashlib.sha256).hexdigest()
with patch("httpx.post", side_effect=AssertionError("No outbound requests")):
    r = TestClient(app).post(hook, content=raw, headers={"X-Hub-Signature-256":"sha256="+sig})
    r.raise_for_status()
"""
        def early(*args, **kwargs):
            for state in ("delivered", "sent"):
                subprocess.run([sys.executable, "-c", worker, self.hook, self.phone,
                                self.contact, self.mid, state], check=True, timeout=15,
                               cwd=Path(__file__).resolve().parents[1]/"backend",
                               env=dict(os.environ, WHATSAPP_SEND_MODE="", WHATSAPP_ACCESS_TOKEN=""))
            with SessionLocal() as db:
                self.assertEqual(db.query(WhatsAppEarlyReceipt).filter_by(
                    provider_id=self.mid).one().state, "delivered")
            return self.send.return_value
        self.send.side_effect = early
        self.assertEqual(self.reply().json()["status"], "delivered")
        self.assertEqual(self.history()[-1]["delivery"], "delivered")
        with SessionLocal() as db:
            self.assertEqual(db.query(WhatsAppEarlyReceipt).filter_by(provider_id=self.mid).count(), 0)
        self.send.assert_called_once()

    def test_bounded_candidates_expire_and_never_authorize_sending(self):
        os.environ["WHATSAPP_SEND_MODE"] = "manual"
        self.post(self.msg())
        receipt = dict(status="read", recipient_id=self.contact, id=self.mid)
        self.post(statuses=[receipt])  # No pending reservation yet.
        with SessionLocal() as db:
            self.assertEqual(db.query(WhatsAppEarlyReceipt).count(), 0)
        def early(*args, **kw):
            extra = [dict(receipt, id=f"wamid.other{i}") for i in range(40)]
            self.assertEqual(self.post(statuses=[receipt, receipt] + extra).status_code, 200)
            with SessionLocal() as db:
                self.assertEqual(db.query(WhatsAppEarlyReceipt).count(), 32)
                db.query(WhatsAppEarlyReceipt).update({"created_at": now() - timedelta(minutes=6)})
                db.commit()
            return self.send.return_value
        self.send.side_effect = early
        self.assertEqual(self.reply().json()["status"], "accepted")
        with SessionLocal() as db:
            self.assertEqual(db.query(WhatsAppEarlyReceipt).count(), 0)
        self.send.assert_called_once()

    def test_unmatched_early_receipt_cannot_resolve_timeout(self):
        os.environ["WHATSAPP_SEND_MODE"] = "manual"
        self.post(self.msg())
        def early(*args, **kw):
            self.post(statuses=[dict(status="read", recipient_id=self.contact, id=self.mid)])
            raise httpx.ReadTimeout("test only")
        self.send.side_effect = early
        self.assertEqual(self.reply().status_code, 502)
        self.assertEqual(self.history()[-1]["delivery"], "unknown")
        self.assertEqual(self.reply().status_code, 409)
        with SessionLocal() as db:
            self.assertEqual(db.query(WhatsAppEarlyReceipt).count(), 0)
        self.send.assert_called_once()

    def test_transcriber_has_own_key_and_requires_https(self):
        from adapters.whatsapp import WhatsAppAdapter
        adapter = WhatsAppAdapter(None, None, {})
        with patch.dict(os.environ, WHATSAPP_ASR_ENDPOINT="https://example.invalid", WHATSAPP_ASR_KEY="",
                        ZHIPUAI_API_KEY="other-fixture"):
            self.assertEqual(adapter._transcribe(b"audio", "audio/ogg"), "")
        with patch.dict(os.environ, WHATSAPP_ASR_ENDPOINT="http://example.invalid", WHATSAPP_ASR_KEY="test"):
            self.assertEqual(adapter._transcribe(b"audio", "audio/ogg"), "")
        self.send.assert_not_called()

    def test_voice_download_pins_business_number_and_media_host(self):
        from adapters.whatsapp import WhatsAppAdapter
        adapter = WhatsAppAdapter(None, None, {})
        with patch("httpx.get") as lookup, patch("httpx.stream") as download:
            lookup.return_value.json.return_value = {"url": "https://lookaside.fbsbx.com.example.invalid"}
            with self.assertRaises(RuntimeError):
                adapter._download_media("1234")
            self.assertEqual(lookup.call_args.kwargs["params"], {"phone_number_id": self.phone})
            self.assertFalse(lookup.call_args.kwargs["follow_redirects"])
            download.assert_not_called()
