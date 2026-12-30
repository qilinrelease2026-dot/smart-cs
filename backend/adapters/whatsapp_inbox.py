"""Business inbox. Only a verified inbound message can authorize a reply."""
import json
import os
import re
import time
from datetime import timedelta

import httpx
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from db import (Conversation, Message, SessionLocal, WhatsAppRecord as Record,
                WhatsAppEarlyReceipt as Receipt, now)
from .whatsapp import WhatsAppAdapter, graph_base

WINDOW = 24 * 3600
PROGRESS = {"accepted": 0, "sent": 1, "failed": 2, "delivered": 3, "read": 4}
RECEIPT_TTL = timedelta(minutes=5)
MAX_CANDIDATES = 32


def bound_phone(tenant):
    phone = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
    if (tenant.status == "active" and tenant.slug == os.getenv("WHATSAPP_TENANT_SLUG")
            and re.fullmatch(r"[1-9][0-9]{1,31}", phone) and os.getenv("WHATSAPP_APP_SECRET")):
        return phone
    return ""


def mode():
    try:
        graph_base()
    except RuntimeError:
        return "receive"
    value = os.getenv("WHATSAPP_SEND_MODE")
    return value if value in ("manual", "auto") and os.getenv("WHATSAPP_ACCESS_TOKEN") else "receive"


def _events(raw, phone):
    """Validate the whole batch before any database writes."""
    payload = json.loads(raw)
    if payload["object"] != "whatsapp_business_account":
        raise ValueError
    for entry in payload["entry"]:
        for change in entry["changes"]:
            if change["field"] != "messages":
                continue
            value = change["value"]
            if value["messaging_product"] != "whatsapp" or value["metadata"]["phone_number_id"] != phone:
                raise HTTPException(403, "WhatsApp 号码不匹配")
            for status in value.get("statuses", []):
                if status["status"] in PROGRESS:
                    if (not isinstance(status["id"], str) or len(status["id"]) > 512
                            or not isinstance(status["recipient_id"], str)):
                        raise ValueError
                    yield ("status", status["id"], status["recipient_id"], status["status"])
            for msg in value.get("messages", []):
                media_id = ""
                if msg["type"] == "text":
                    text = msg["text"]["body"].strip()
                    if not text:
                        continue
                elif msg["type"] in ("audio", "voice") or (msg["type"] == "document" and
                        msg["document"].get("mime_type", "").startswith("audio/")):
                    media_id = msg[msg["type"]]["id"]
                    if not re.fullmatch(r"[0-9]{1,40}", media_id):
                        raise ValueError
                    text = "【客户发来语音，原音请在官方客户端查看】"
                else:
                    continue
                if (not re.fullmatch(r"[1-9][0-9]{4,14}", msg["from"])
                        or not re.fullmatch(r"wamid\.[!-~]{1,506}", msg["id"])
                        or not re.fullmatch(r"[0-9]{1,11}", str(msg["timestamp"]))):
                    raise ValueError
                stamp = int(msg["timestamp"])
                if stamp <= 0 or stamp > time.time():
                    raise ValueError
                yield ("in", msg["id"], msg["from"], stamp, text, media_id)


def latest(db, conv):
    return db.query(Record).join(Message).filter(
        Message.conversation_id == conv.id, Record.tenant_id == conv.tenant_id,
        Record.contact == conv.visitor_id, Record.state == "received",
    ).order_by(Record.inbound_at.desc(), Record.message_id.desc()).first()


def _reason(db, conv, item, role):
    if not item or item.phone_id != bound_phone(conv.tenant):
        return "此会话没有当前商业号码的已验签来信。"
    if conv.status == "closed":
        return "本次会话已在本地结案。"
    if not 0 <= time.time() - item.inbound_at < WINDOW:
        return "24 小时回复窗口已关闭，请等待客户再次来信。"
    if mode() == "receive" or (role == "assistant" and mode() != "auto"):
        return "当前只收件。请核实通道授权、版本及发送开关。"
    pair = [f"{sender}:{item.message_id}" for sender in ("assistant", "human")]
    if db.query(Record).filter(Record.reply_key.in_(pair), Record.state.in_(("pending", "unknown"))).first():
        return "上次提交结果尚未确认，请先在官方平台核查，勿重发。"
    if db.query(Record).filter_by(reply_key=f"{role}:{item.message_id}").first():
        return "这条来信已有回复记录，请核实状态，勿重复发送。"
    return ""


def controls(db, conv):
    item = latest(db, conv)
    bound = bool(item and item.phone_id == bound_phone(conv.tenant))
    return {"can_manage": bound, "reply_to": item.message_id if bound else None,
            "window_end": item.inbound_at + WINDOW if bound else None,
            "blocked": _reason(db, conv, item, "human")}


def _accept(db, tenant, phone, provider_id, contact, stamp, text, media_id, lock):
    with lock:
        if db.query(Record).filter_by(provider_id=provider_id).first():
            return
        conv = db.query(Conversation).join(Message).join(Record).filter(
            Conversation.tenant_id == tenant.id, Conversation.visitor_id == contact,
            Conversation.channel == "whatsapp", Conversation.status != "closed",
            Record.phone_id == phone, Record.state == "received",
        ).order_by(Conversation.id.desc()).first()
        auto = mode() == "auto" and 0 <= time.time() - stamp < WINDOW
        if not conv:
            conv = Conversation(tenant_id=tenant.id, channel="whatsapp", visitor_id=contact,
                                status="bot" if auto else "human")
            db.add(conv)
            db.flush()
        elif not auto:
            conv.status = "human"
        conv.updated_at = now()
        msg = Message(conversation_id=conv.id, role="user", content=text)
        db.add(msg)
        db.flush()
        db.add(Record(message_id=msg.id, tenant_id=tenant.id, contact=contact, phone_id=phone,
                      provider_id=provider_id, inbound_at=stamp, state="received"))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            if db.query(Record).filter_by(provider_id=provider_id).first():
                return
            raise
        if auto and conv.status == "bot" and latest(db, conv).message_id == msg.id:
            return conv.id, msg.id, text, media_id


def _start_receipt_write(db):
    # SQLite takes the writer lock on DML even when no expired rows match.
    # Serialize read/modify/write with reply finalization across processes.
    cutoff = now() - RECEIPT_TTL
    db.query(Receipt).filter(Receipt.created_at < cutoff).delete(synchronize_session=False)
    return cutoff


def _status(db, tenant, phone, provider_id, contact, state, lock):
    with lock:
        cutoff = _start_receipt_write(db)
        bound = db.query(Record).filter_by(tenant_id=tenant.id, phone_id=phone, contact=contact)
        item = bound.filter_by(provider_id=provider_id).populate_existing().first()
        if item and item.state in PROGRESS and PROGRESS[state] > PROGRESS[item.state]:
            item.state = state
        elif not item:
            # A signed receipt can reach another worker before the sender
            # knows the provider ID. Do not infer delivery from contact alone.
            pending = bound.filter_by(state="pending", provider_id=None).join(Message).filter(
                Message.created_at >= cutoff)
            for reservation in pending:
                key = reservation.message_id
                candidate = db.get(Receipt, (key, provider_id))
                if candidate:
                    if PROGRESS[state] > PROGRESS[candidate.state]:
                        candidate.state = state
                elif db.query(Receipt).filter_by(reservation_id=key).count() < MAX_CANDIDATES:
                    db.add(Receipt(reservation_id=key, provider_id=provider_id, state=state))
        db.commit()


def _finish_reply(db, record, reservation, state, provider_id=None):
    # Consume only the ID returned for this send. Never match an ambiguous
    # timeout by phone number or infer that a different candidate was ours.
    _start_receipt_write(db)
    if provider_id:
        record.provider_id = provider_id
        candidate = db.get(Receipt, (reservation, provider_id))
        if candidate:
            state = candidate.state
    record.state = state
    db.query(Receipt).filter_by(reservation_id=reservation).delete(synchronize_session=False)
    db.commit()


def receive(db, tenant, headers, raw, lock, check_rate, background):
    phone = bound_phone(tenant)
    adapter = WhatsAppAdapter(db, tenant, {})
    if not phone or not adapter.verify_signature(headers, raw):
        raise HTTPException(403, "WhatsApp 未绑定或签名错误")
    try:
        events = list(_events(raw, phone))
    except (KeyError, TypeError, AttributeError, ValueError, RecursionError):
        raise HTTPException(400, "无效的 WhatsApp 通知") from None
    pending = {}
    for kind, *data in events:
        if kind == "status":
            _status(db, tenant, phone, *data, lock)
        else:
            accepted = _accept(db, tenant, phone, *data, lock)
            if accepted:
                pending[accepted[0]] = accepted[1:]
    for cid, (mid, text, media_id) in pending.items():
        background.add_task(_draft, cid, mid, text, media_id, lock, check_rate)
    return {"ok": True}


def _draft(cid, mid, text, media_id, lock, check_rate):
    """Acknowledge the durable inbox first. Slow drafts must not override newer work."""
    with SessionLocal() as db:
        try:
            conv = db.get(Conversation, cid)
            if not conv or conv.status != "bot":
                return
            item = latest(db, conv)
            if not item or item.message_id != mid:
                return
            if _reason(db, conv, item, "assistant") or not check_rate(
                    db, f"whatsapp:{conv.tenant_id}:{conv.visitor_id}", conv.tenant.rate_limit_per_min):
                raise RuntimeError
            adapter = WhatsAppAdapter(db, conv.tenant, {})
            draft, sources, status = adapter.draft(conv, text, media_id)
            reply(db, conv, mid, draft, lock, role="assistant", sources=sources, status=status)
        except Exception:
            # The inbound message is durable. Never re-send on a webhook retry.
            db.rollback()
            with lock:
                db.expire_all()
                conv = db.get(Conversation, cid)
                if conv and conv.status == "bot":
                    item = latest(db, conv)
                    if item and item.message_id == mid:
                        conv.status = "human"
                        db.commit()


def reply(db, conv, reply_to, content, lock, *, role="human", sources=(), status="human"):
    """Commit the unique reservation before network I/O. Never retry an ambiguous send."""
    if not content.strip() or len(content) > 2000:
        raise HTTPException(400, "回复内容须为 1 至 2000 个字符")
    with lock:
        _start_receipt_write(db)
        db.expire_all()
        item = latest(db, conv)
        reason = _reason(db, conv, item, role)
        if reason:
            raise HTTPException(409, reason)
        if item.message_id != reply_to or (role == "assistant" and conv.status != "bot"):
            raise HTTPException(409, "会话发生变化，请刷新后确认最新来信。")
        conv.status = status
        conv.updated_at = now()
        msg = Message(conversation_id=conv.id, role=role, content=content,
                      source_ids=",".join(map(str, sources)))
        db.add(msg)
        db.flush()
        record = Record(message_id=msg.id, tenant_id=conv.tenant_id, phone_id=item.phone_id,
                        contact=item.contact, state="pending", reply_key=f"{role}:{reply_to}")
        db.add(record)
        reservation = msg.id
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "重复请求，已拦截") from None
    try:
        result = WhatsAppAdapter(db, conv.tenant, {}).send_reply(item.contact, content, inbound=item)
        mid = result["messages"][0]["id"]
        if not re.fullmatch(r"wamid\.[!-~]{1,506}", mid):
            raise ValueError
        with lock:
            _finish_reply(db, record, reservation, "accepted", mid)
    except Exception as exc:
        db.rollback()
        state = ("failed" if isinstance(exc, httpx.HTTPStatusError)
                 and 400 <= exc.response.status_code < 500 else "unknown")
        with lock:
            _finish_reply(db, record, reservation, state)
        raise HTTPException(502, "未确认提交成功，请先在官方平台核查，勿重发。") from None
    if record.state == "failed":
        raise HTTPException(502, "平台已回报发送失败，请核查通道状态。")
    return {"ok": True, "id": reservation, "status": record.state}
