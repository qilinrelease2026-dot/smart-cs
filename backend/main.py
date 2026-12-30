"""智能客服 SaaS —— API 服务入口。

合规口径（写死在系统里，不是口号）：
1. 所有客服回复只由「客户主动发起会话」触发，系统不主动群发、不骚扰。
2. 每个租户、每个访客都有频率限制，超频直接限流。
3. 客户喊转人工 / 连续答不上来，立刻切人工，AI 不再硬撑。
4. 国内平台接入只走官方开放 API，不提供任何绕过风控的能力。
"""
import base64
import hashlib
import io
import hmac
import os
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

import logging
from fastapi import BackgroundTasks, Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, StrictBool
from sqlalchemy import func
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from db import (DATA_DIR, Conversation, Knowledge, Message, Order, PLANS, SessionLocal,
                Tenant, User, init_db, verify_password, hash_password)
from llm import answer, handoff_reason, retrieve as kb_retrieve, ZHIPU_API_KEY
from geo import country_of
from adapters import whatsapp_inbox
from db import WhatsAppRecord
from starlette.concurrency import run_in_threadpool
from mobile import router as mobile_router, public_base

ROOT_DIR = Path(__file__).resolve().parent.parent
FRONTEND = ROOT_DIR / "frontend"
WIDGET = ROOT_DIR / "widget"

def _load_secret_key() -> str:
    """优先用环境变量；否则把随机密钥落到本地文件。

    绝不再用硬编码默认值 —— 那等于任何人都能自己签出管理员 token。
    """
    env_key = os.getenv("CS_SECRET_KEY")
    if env_key:
        if len(env_key.encode()) < 32:
            raise ValueError("CS_SECRET_KEY must be at least 32 bytes")
        return env_key
    key_file = DATA_DIR / "secret.key"
    key_file.parent.mkdir(exist_ok=True)
    if key_file.exists():
        cached = key_file.read_text(encoding="utf-8").strip()
        if cached:
            return cached
    generated = secrets.token_hex(32)
    try:
        with os.fdopen(os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as handle:
            handle.write(generated)
    except FileExistsError:
        return key_file.read_text(encoding="utf-8").strip()
    return generated


logger = logging.getLogger(__name__)
SECRET_KEY = _load_secret_key()
TOKEN_TTL = 12 * 3600

app = FastAPI(title="智能客服 SaaS", version="0.1.0")
app.include_router(mobile_router)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 独立站挂件需要跨域；生产可收紧到已登记域名白名单
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def protect_responses(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


init_db()

# ---------------- 鉴权 ----------------


def make_token(tenant_id: int, user_id: int, password_hash: str = "") -> str:
    fingerprint = hashlib.sha256(password_hash.encode()).hexdigest()[:24]
    payload = f"{tenant_id}:{user_id}:{int(time.time())}:{fingerprint}"
    sig = hmac.new(SECRET_KEY.encode(), payload.encode(), hashlib.sha256).hexdigest()[:20]
    return base64.urlsafe_b64encode(f"{payload}:{sig}".encode()).decode()


def parse_token(token: str):
    try:
        raw = base64.urlsafe_b64decode(token.encode()).decode()
        payload, sig = raw.rsplit(":", 1)
        tenant_id, user_id, ts, fingerprint = payload.split(":")
        expected = hmac.new(SECRET_KEY.encode(), payload.encode(), hashlib.sha256).hexdigest()[:20]
        if not hmac.compare_digest(sig, expected):
            return None
        if not 0 <= time.time() - int(ts) <= TOKEN_TTL:
            return None
        return int(tenant_id), int(user_id), fingerprint
    except Exception:
        return None


def current_tenant(request: Request, db: Session) -> Tenant:
    user = current_user(request, db)
    return user.tenant


def current_user(request: Request, db: Session) -> User:
    auth = request.headers.get("Authorization", "")
    parsed = parse_token(auth[7:]) if auth.startswith("Bearer ") else None
    if not parsed:
        raise HTTPException(401, "登录已过期，请重新登录")
    user = db.query(User).filter(User.id == parsed[1], User.tenant_id == parsed[0]).first()
    if not user or not user.tenant or not hmac.compare_digest(parsed[2],hashlib.sha256(user.password_hash.encode()).hexdigest()[:24]):
        raise HTTPException(401, "账号不存在")
    if user.tenant.status != "active":
        raise HTTPException(403, "店铺停用")
    return user


def require_owner(request: Request, db: Session) -> User:
    user = current_user(request, db)
    if user.role != "owner":
        raise HTTPException(403, "需要店主权限")
    return user


def validate_password(password: str):
    if not 12 <= len(password.encode("utf-8")) <= 72 or password in ("admin123", "password1234"):
        raise HTTPException(400, "密码须为 12–72 字节且不能是公开默认值")


def safe_logo(data: str) -> str:
    if data and (len(data) > 512*1024 or not re.fullmatch(r"data:image/(png|jpeg|jpg|webp|gif);base64,[A-Za-z0-9+/=]+", data)):
        raise HTTPException(400, "仅支持不超过 512KB 的 PNG/JPG/WEBP/GIF 图片")
    return data


def require_platform_admin(request: Request, db: Session) -> User:
    """平台超管专属操作（开号、改套餐、停用）。"""
    user = current_user(request, db)
    if not user.platform_admin:
        raise HTTPException(403, "需要平台管理员权限")
    return user


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ---------------- 频率限制 ----------------

_last_rate_cleanup = 0.0
# SQLite 单写者：进程内把写操作串行化，避免并发直接撞 database is locked。
# 多进程部署时靠 WAL + busy_timeout + 下面的重试兜底。
_write_lock = threading.Lock()


def check_rate(db: Session, key: str, limit: int) -> bool:
    """限流事件落库，多进程共享；写冲突重试，清理失败不影响主流程。"""
    from db import RateEvent

    global _last_rate_cleanup
    now = time.time()
    cutoff = now - 60

    # 清理旧事件放到低频路径；清理失败绝不能变成用户看到的 500
    if now - _last_rate_cleanup > 60:
        _last_rate_cleanup = now
        try:
            db.query(RateEvent).filter(RateEvent.ts < cutoff).delete(
                synchronize_session=False
            )
            db.commit()
        except Exception:
            db.rollback()

    for attempt in range(5):
        try:
            count = db.query(func.count(RateEvent.id)).filter(
                RateEvent.scope == key, RateEvent.ts >= cutoff
            ).scalar()
            if count >= limit:
                return False
            db.add(RateEvent(scope=key, ts=now))
            db.commit()
            return True
        except OperationalError as exc:
            db.rollback()
            if "locked" in str(exc).lower() and attempt < 4:
                time.sleep(0.03 * (attempt + 1))
                continue
            raise


# ---------------- 请求模型 ----------------


class LoginIn(BaseModel):
    username: str
    password: str


class KnowledgeIn(BaseModel):
    question: str
    answer: str
    category: str = "通用"


class KnowledgeBatchIn(BaseModel):
    items: list[KnowledgeIn]


class ToggleIn(BaseModel):
    enabled: bool


class SettingsIn(BaseModel):
    name: str | None = None
    greeting: str | None = None
    fallback: str | None = None
    handoff_threshold: int | None = None
    rate_limit_per_min: int | None = None
    logo_url: str | None = None
    agent_name: str | None = None
    agent_title: str | None = None
    theme_color: str | None = None
    widget_position: str | None = None
    show_ai_label: bool | None = None


class LogoIn(BaseModel):
    data_url: str


class WidgetSessionIn(BaseModel):
    key: str


class WidgetChatIn(BaseModel):
    key: str
    message: str
    session_token: str = ""
    visitor_id: str = "anonymous"
    channel: str = "widget"
    order_no: str = ""        # 挂件可带当前买家订单号，实现"查我那单"
    customer_ref: str = ""    # 买家标识（手机号/会员ID），下单账号可带


class TenantCreateIn(BaseModel):
    name: str
    slug: str
    plan: str = "trial"
    admin_username: str = "admin"
    admin_password: str


class TenantPlanIn(BaseModel):
    plan: str | None = None
    status: str | None = None
    seat_limit: int | None = None
    kb_limit: int | None = None
    conv_limit: int | None = None


class PasswordResetIn(BaseModel):
    password: str


class SeatCreateIn(BaseModel):
    username: str
    password: str
    role: str = "agent"


class OrderIn(BaseModel):
    order_no: str
    customer_ref: str = ""
    customer_name: str = ""
    items: str = ""
    status: str = ""
    amount: str = ""
    logistics: str = ""
    tracking_no: str = ""
    placed_at: str = ""
    address: str = ""
    note: str = ""


# ---------------- 配额与状态守卫 ----------------


def _limit_reached(used: int, limit: int) -> bool:
    return limit >= 0 and used >= limit


def guard_kb_quota(db: Session, t: Tenant, adding: int = 1):
    if (t.status or "active") != "active":
        raise HTTPException(403, "该店铺已停用，请联系服务商")
    if t.kb_limit is None:
        return
    used = db.query(func.count(Knowledge.id)).filter(Knowledge.tenant_id == t.id).scalar()
    if _limit_reached(used, t.kb_limit) or _limit_reached(used + adding - 1, t.kb_limit):
        raise HTTPException(
            402,
            f"自动回复条数已达套餐上限（{t.kb_limit} 条），请升级套餐或删除旧条目。",
        )


def guard_seat_quota(db: Session, t: Tenant, adding: int = 1):
    """坐席只统计客服 agent，店主 owner 不占客服号名额。"""
    if t.seat_limit is None:
        return
    used = db.query(func.count(User.id)).filter(
        User.tenant_id == t.id, User.role == "agent").scalar()
    if _limit_reached(used, t.seat_limit) or _limit_reached(used + adding - 1, t.seat_limit):
        raise HTTPException(
            402, f"客服号数量已达套餐上限（{t.seat_limit} 个），请升级套餐。")


def apply_plan(t: Tenant, plan: str):
    if plan not in PLANS:
        raise HTTPException(400, f"套餐无效，可选：{', '.join(PLANS)}")
    p = PLANS[plan]
    t.plan = plan
    t.seat_limit = p["seats"]
    t.kb_limit = p["kb"]
    t.conv_limit = p["conv"]


# ---------------- 后台 API ----------------


@app.post("/api/login")
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    client_ip = request.client.host if request.client else "unknown"
    with _write_lock:
        if not check_rate(db, f"login-ip:{client_ip}", 20) or not check_rate(db, f"login-user:{body.username[:50]}", 8):
            raise HTTPException(429, "登录请求过多，请稍后重试")
    user = db.query(User).filter(User.username == body.username).first()
    if not user or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "账号或密码错误")
    tenant = db.query(Tenant).filter(Tenant.id == user.tenant_id).first()
    if not tenant or tenant.status != "active":
        raise HTTPException(403, "店铺停用")
    return {
        "token": make_token(tenant.id, user.id, user.password_hash),
        "tenant": {"id": tenant.id, "name": tenant.name, "slug": tenant.slug,
                   "widget_key": tenant.widget_key},
    }


def _quota(db: Session, t: Tenant) -> dict:
    """返回当前用量与套餐上限。"""
    seats = db.query(func.count(User.id)).filter(
        User.tenant_id == t.id, User.role == "agent").scalar()
    kb = db.query(func.count(Knowledge.id)).filter(Knowledge.tenant_id == t.id).scalar()
    month = time.strftime("%Y-%m", time.gmtime())
    conv = db.query(func.count(Conversation.id)).filter(
        Conversation.tenant_id == t.id,
        func.strftime("%Y-%m", Conversation.created_at) == month,
    ).scalar()
    plan = PLANS.get(t.plan or "trial", PLANS["trial"])
    return {
        "plan": t.plan or "trial", "plan_name": plan["name"], "plan_price": plan["price"],
        "status": t.status or "active",
        "seats": {"used": seats, "limit": t.seat_limit},
        "knowledge": {"used": kb, "limit": t.kb_limit},
        "conversations": {"used": conv, "limit": t.conv_limit, "period": month},
    }


@app.get("/api/me")
def me(request: Request, db: Session = Depends(get_db)):
    t = current_tenant(request, db)
    u = current_user(request, db)
    data = {"id": t.id, "name": t.name, "slug": t.slug, "widget_key": t.widget_key,
            "greeting": t.greeting, "fallback": t.fallback,
            "handoff_threshold": t.handoff_threshold,
            "rate_limit_per_min": t.rate_limit_per_min,
            "logo_url": t.logo_url or "",
            "agent_name": t.agent_name or "在线客服",
            "agent_title": t.agent_title or "通常几分钟内回复",
            "theme_color": t.theme_color or "#5b8cff",
            "widget_position": t.widget_position or "right",
            "show_ai_label": t.show_ai_label if t.show_ai_label is not None else True,
            "username": u.username, "role":u.role, "is_platform_admin": bool(u.platform_admin),
            "role": u.role}
    data["whatsapp_mode"] = whatsapp_inbox.mode() if whatsapp_inbox.bound_phone(t) else "off"
    data["quota"] = _quota(db, t)
    return data


@app.get("/api/onboarding/status")
def onboarding_status(request: Request, db: Session = Depends(get_db)):
    """Return only deployment readiness and an explicitly public customer link/QR."""
    user = current_user(request, db)
    t = user.tenant
    public = public_base()
    loopback = request.url.hostname in {"127.0.0.1", "localhost", "::1"}
    base = public or (str(request.base_url).rstrip("/") if loopback else "")
    link = base + "/chat?" + urlencode({"key": t.widget_key}) if base else ""
    png = ""
    if link:
        import qrcode
        buf = io.BytesIO()
        qrcode.make(link).save(buf, format="PNG")
        png = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    return JSONResponse({"owner": user.role == "owner",
                         "ai_configured": bool(ZHIPU_API_KEY),
                         "public_https_configured": bool(public),
                         "customer_url": link,
                         "customer_qr": png},
                        headers={"Cache-Control":"no-store"})


@app.get("/api/stats")
def stats(request: Request, db: Session = Depends(get_db)):
    t = current_tenant(request, db)
    kb = db.query(func.count(Knowledge.id)).filter(Knowledge.tenant_id == t.id).scalar()
    conv = db.query(func.count(Conversation.id)).filter(Conversation.tenant_id == t.id).scalar()
    today_convs = db.query(func.count(Conversation.id)).filter(
        Conversation.tenant_id == t.id,
        func.date(Conversation.created_at) == time.strftime("%Y-%m-%d", time.gmtime()),
    ).scalar()
    msgs = db.query(func.count(Message.id)).join(Conversation).filter(
        Conversation.tenant_id == t.id).scalar()
    return {"knowledge": kb, "conversations": conv, "today_conversations": today_convs,
            "messages": msgs}


# ---------------- 知识与转化洞察（差异化卖点） ----------------

# 购买意向信号词：买家问到价格/下单/优惠，说明有转化机会
INTENT_WORDS = ("多少钱", "什么价", "价格", "怎么买", "下单", "优惠", "折扣",
                "便宜", "包邮", "有货吗", "现货", "能订", "怎么付款", "定金")


@app.get("/api/knowledge/gaps")
def knowledge_gaps(request: Request, db: Session = Depends(get_db)):
    """知识盲区：从"没答上来"的助手消息里，找回它上一条买家问题，
    聚合去重、按出现次数排序。让卖家一眼看到该补哪些知识——越用越聪明。"""
    t = current_tenant(request, db)
    # 该租户所有会话里的消息，按会话+时间排序
    conv_ids = [r[0] for r in db.query(Conversation.id).filter(
        Conversation.tenant_id == t.id).all()]
    if not conv_ids:
        return []
    msgs = db.query(Message).filter(Message.conversation_id.in_(conv_ids)).order_by(
        Message.conversation_id, Message.created_at, Message.id).all()
    gaps = {}
    prev_user = {}
    for m in msgs:
        if m.role == "user":
            prev_user[m.conversation_id] = (m.content or "").strip()
        elif m.role == "assistant":
            content = m.content or ""
            # 兜底话术 / 转接人工 = 没答上来
            if "抱歉" in content or "转接人工" in content or "转人工" in content:
                q = prev_user.get(m.conversation_id, "").strip()
                # 过滤：转人工本身/太短/订单引导类/合规转人工信号（投诉、维权、风险等）——
                # 这些是"按规则该转人工"，不是"知识没覆盖"，不该算盲区误导卖家补库
                if (q and len(q) >= 3 and "转人工" not in q
                        and "订单号发我" not in content
                        and not handoff_reason(q)):
                    key = q
                    if key not in gaps:
                        gaps[key] = {"question": q, "count": 0}
                    gaps[key]["count"] += 1
    result = sorted(gaps.values(), key=lambda x: x["count"], reverse=True)
    return result[:30]


@app.get("/api/insights")
def insights(request: Request, db: Session = Depends(get_db)):
    """转化归因看板：AI 独立解决率、转人工率、意向咨询数、高频问题、每日趋势。
    这是能给卖家看"客服到底创造多少价值"的数据，也是竞品主打的卖点。"""
    t = current_tenant(request, db)
    convs = db.query(Conversation).filter(Conversation.tenant_id == t.id).all()
    conv_ids = [c.id for c in convs]
    total_conv = len(convs)
    human_conv = sum(1 for c in convs if c.status == "human")
    # AI 独立解决 = 会话保持 bot 状态且有过 assistant 回复，没有转人工
    ai_resolved = 0
    intent_count = 0
    hot = {}
    daily = {}
    if conv_ids:
        msgs = db.query(Message).filter(Message.conversation_id.in_(conv_ids)).all()
        bot_replied = set()
        for m in msgs:
            if m.role == "assistant":
                bot_replied.add(m.conversation_id)
            elif m.role == "user":
                content = m.content or ""
                if any(w in content for w in INTENT_WORDS):
                    intent_count += 1
                # 高频问题（去掉纯转人工/订单号，取前 20 字）
                q = content.strip()
                if q and len(q) >= 3 and "转人工" not in q:
                    k = q[:20]
                    hot[k] = hot.get(k, 0) + 1
        ai_resolved = sum(1 for c in convs
                          if c.id in bot_replied and c.status != "human")
    for c in convs:
        d = c.created_at.strftime("%Y-%m-%d") if c.created_at else "unknown"
        daily[d] = daily.get(d, 0) + 1
    days = sorted(daily.items())[-14:]
    # 访客国家分布：帮独立站卖家看清客户来自哪，是竞品主打的客户洞察
    countries = {}
    for c in convs:
        k = c.country or "未知"
        countries[k] = countries.get(k, 0) + 1
    country_dist = [{"country": k, "n": v} for k, v in
                    sorted(countries.items(), key=lambda x: x[1], reverse=True)[:10]]
    return {
        "total_conversations": total_conv,
        "ai_resolved": ai_resolved,
        "ai_resolve_rate": round(ai_resolved / total_conv * 100, 1) if total_conv else 0,
        "human_handoffs": human_conv,
        "handoff_rate": round(human_conv / total_conv * 100, 1) if total_conv else 0,
        "intent_conversations": intent_count,
        "hot_questions": [{"q": k, "n": v} for k, v in
                          sorted(hot.items(), key=lambda x: x[1], reverse=True)[:10]],
        "daily": [{"day": d, "n": n} for d, n in days],
        "countries": country_dist,
    }


@app.get("/api/knowledge/health")
def knowledge_health(request: Request, db: Session = Depends(get_db)):
    """知识库体检：用每条知识自己的问题回测召回，找出答不准的条目。

    纯本地召回测试，不调用大模型、不产生费用。返回命中率 + 需改进的问题清单。
    """
    t = current_tenant(request, db)
    items = db.query(Knowledge).filter(Knowledge.tenant_id == t.id,
                                       Knowledge.enabled == True).all()
    if not items:
        return {"total": 0, "hit": 0, "rate": 0, "weak": [], "duplicate_questions": []}
    hit = 0
    weak = []
    for it in items:
        top, _ = kb_retrieve(db, t.id, it.question, top_k=3)
        ids = [x.id for x in top]
        if it.id in ids:
            hit += 1
        else:
            weak.append({"id": it.id, "question": it.question,
                         "answer": it.answer[:80],
                         "got": [x.question[:40] for x in top]})
    # 重复问题检测（归一化后相同）
    seen = {}
    dups = []
    for it in items:
        key = re.sub(r"\s+", "", it.question).lower()
        if key in seen:
            dups.append({"question": it.question, "same_as": seen[key]})
        else:
            seen[key] = it.question
    return {"total": len(items), "hit": hit,
            "rate": round(hit * 100 / len(items)) if items else 0,
            "weak": weak[:20], "duplicate_questions": dups[:20]}


@app.get("/api/knowledge")
def list_knowledge(request: Request, db: Session = Depends(get_db)):
    t = current_tenant(request, db)
    items = db.query(Knowledge).filter(Knowledge.tenant_id == t.id)\
        .order_by(Knowledge.created_at.desc()).all()
    return [{"id": i.id, "question": i.question, "answer": i.answer,
             "category": i.category, "enabled": i.enabled} for i in items]


@app.post("/api/knowledge")
def add_knowledge(body: KnowledgeIn, request: Request, db: Session = Depends(get_db)):
    t = current_tenant(request, db)
    if not body.question.strip() or not body.answer.strip():
        raise HTTPException(400, "问题和答案都不能为空")
    guard_kb_quota(db, t, 1)
    item = Knowledge(tenant_id=t.id, question=body.question.strip(),
                     answer=body.answer.strip(), category=body.category.strip() or "通用")
    db.add(item)
    db.commit()
    return {"id": item.id, "ok": True}


@app.post("/api/knowledge/batch")
def batch_knowledge(body: KnowledgeBatchIn, request: Request, db: Session = Depends(get_db)):
    t = current_tenant(request, db)
    valid = [it for it in body.items if it.question.strip() and it.answer.strip()]
    guard_kb_quota(db, t, len(valid))
    added = 0
    for it in valid:
            db.add(Knowledge(tenant_id=t.id, question=it.question.strip(),
                             answer=it.answer.strip(),
                             category=(it.category or "通用").strip()))
            added += 1
    db.commit()
    return {"added": added}


def parse_kb_text(text: str):
    """支持三种常见粘贴格式：
    Q: xxx / A: xxx    问：xxx / 答：xxx    xxx | xxx
    同行写法「问：xxx 答：xxx」也能识别。
    """
    items = []
    blocks = re.split(r"\n\s*\n", text.strip())
    for block in blocks:
        # 先吃同行写法：问：… 答：…（含跨行，re.S 让 . 匹配换行）
        inline = re.search(
            r"(?:问|Q)[:：]\s*(.+?)\s*(?:答|A)[:：]\s*(.+?)\s*$",
            block, re.I | re.S,
        )
        if inline:
            q, a = inline.group(1).strip(), inline.group(2).strip()
            if q and a:
                items.append({"question": q, "answer": a, "category": "导入"})
                continue
        q = a = None
        m = re.search(r"(?:^|\n)\s*(?:Q|问)[:：]\s*(.+?)(?=\n|$)", block, re.I)
        if m:
            q = m.group(1).strip()
        m2 = re.search(r"(?:^|\n)\s*(?:A|答)[:：]\s*(.+?)(?=\n|$)", block, re.I | re.S)
        if m2:
            a = m2.group(1).strip()
        if q and a:
            items.append({"question": q, "answer": a, "category": "导入"})
            continue
        if "|" in block:
            parts = block.split("|", 1)
            if parts[0].strip() and parts[1].strip():
                items.append({"question": parts[0].strip(),
                              "answer": parts[1].strip(), "category": "导入"})
    return items


@app.post("/api/knowledge/upload")
async def upload_knowledge_file(request: Request, file: UploadFile = File(...), db: Session = Depends(get_db)):
    """上传 FAQ 文件，解析成问答行返回预览（不入库，等卖家确认）。

    支持 .csv / .xlsx / .xls / .txt。自动识别问答列（表头含"问/问题/question/q"
    与"答/答案/answer/a"），没有表头时取前两列。返回 rows 供前端勾选导入。
    """
    current_tenant(request, db)
    filename = (file.filename or "").lower()
    ext = Path(filename).suffix
    if ext not in (".csv", ".xlsx", ".txt"):
        raise HTTPException(400, "只支持 CSV / Excel / TXT 文件")
    raw = await file.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise HTTPException(400, "文件不能超过 2MB")
    rows = []
    try:
        if ext == ".csv":
            import csv, io
            text = raw.decode("utf-8-sig", errors="replace")
            from itertools import islice
            data = [row[:100] for row in islice(csv.reader(io.StringIO(text)), 501)]
        elif ext in (".xlsx", ".xls"):
            import io, zipfile
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                entries = archive.infolist()
                if len(entries)>500 or sum(i.file_size for i in entries)>16*1024*1024:
                    raise ValueError("xlsx exceeds expansion limit")
            from openpyxl import load_workbook
            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            ws = wb.active
            data = [[("" if c is None else str(c)) for c in row] for row in ws.iter_rows(min_row=1,max_row=min(ws.max_row or 501,501),max_col=min(ws.max_column or 100,100),values_only=True)]
            wb.close()
        else:  # txt —— 走已有的文本解析
            text = raw.decode("utf-8-sig", errors="replace")
            for it in parse_kb_text(text):
                rows.append({"question": it["question"], "answer": it["answer"], "category": "导入"})
            return {"rows": rows[:500], "total": len(rows), "format": "text"}
    except Exception as exc:
        logger.warning("解析FAQ文件失败：%s", type(exc).__name__)
        raise HTTPException(400, "文件解析失败，请检查格式是否正确")

    if not data:
        return {"rows": [], "total": 0, "format": "table"}
    header = [str(c).strip() for c in data[0]]
    q_idx, a_idx = None, None
    for i, h in enumerate(header):
        hl = h.lower()
        if q_idx is None and any(k in hl for k in ("问", "问题", "question", "^q$")):
            q_idx = i
        if a_idx is None and any(k in hl for k in ("答", "答案", "回答", "answer")):
            a_idx = i
    has_header = q_idx is not None and a_idx is not None
    if not has_header:
        q_idx, a_idx = 0, 1
        start = 0
    else:
        start = 1
    c_idx = next((i for i, h in enumerate(header) if "分类" in h or "类别" in h or "category" in h.lower()), None)
    for line in data[start:]:
        if len(line) <= max(q_idx, a_idx):
            continue
        q = str(line[q_idx] or "").strip()
        a = str(line[a_idx] or "").strip()
        if not q or not a:
            continue
        cat = str(line[c_idx] or "").strip() if c_idx is not None and len(line) > c_idx else "导入"
        rows.append({"question": q[:200], "answer": a[:2000], "category": cat or "导入"})
    return {"rows": rows[:500], "total": len(rows), "format": "table", "has_header": has_header}


@app.post("/api/knowledge/import")
def import_knowledge(body: dict, request: Request, db: Session = Depends(get_db)):
    t = current_tenant(request, db)
    items = parse_kb_text(body.get("text", ""))
    guard_kb_quota(db, t, len(items))
    for it in items:
        db.add(Knowledge(tenant_id=t.id, **it))
    db.commit()
    return {"added": len(items)}


@app.patch("/api/knowledge/{item_id}")
def toggle_knowledge(item_id: int, body: ToggleIn, request: Request,
                     db: Session = Depends(get_db)):
    t = current_tenant(request, db)
    item = db.query(Knowledge).filter(Knowledge.id == item_id,
                                      Knowledge.tenant_id == t.id).first()
    if not item:
        raise HTTPException(404, "知识条目不存在")
    item.enabled = body.enabled
    db.commit()
    return {"ok": True}


@app.delete("/api/knowledge/{item_id}")
def delete_knowledge(item_id: int, request: Request, db: Session = Depends(get_db)):
    t = current_tenant(request, db)
    item = db.query(Knowledge).filter(Knowledge.id == item_id,
                                      Knowledge.tenant_id == t.id).first()
    if not item:
        raise HTTPException(404, "知识条目不存在")
    db.delete(item)
    db.commit()
    return {"ok": True}


@app.get("/api/conversations")
def list_conversations(request: Request, db: Session = Depends(get_db)):
    t = current_tenant(request, db)
    convs = db.query(Conversation).filter(Conversation.tenant_id == t.id)\
        .order_by(Conversation.updated_at.desc()).limit(100).all()
    result = []
    for c in convs:
        last = db.query(Message).filter(Message.conversation_id == c.id)\
            .order_by(Message.created_at.desc()).first()
        result.append({
            "id": c.id, "visitor_id": c.visitor_id, "channel": c.channel,
            "status": c.status, "updated_at": str(c.updated_at),
            "client_ip": c.client_ip or "", "country": c.country or "",
            "last_message": last.content[:60] if last else "",
        })
    return result


@app.get("/api/conversations/{conv_id}/messages")
def get_messages(conv_id: int, request: Request, db: Session = Depends(get_db)):
    t = current_tenant(request, db)
    conv = db.query(Conversation).filter(Conversation.id == conv_id,
                                         Conversation.tenant_id == t.id).first()
    if not conv:
        raise HTTPException(404, "会话不存在")
    msgs = db.query(Message, WhatsAppRecord.state).outerjoin(WhatsAppRecord).filter(
        Message.conversation_id == conv_id).order_by(Message.created_at, Message.id).all()
    return [{"role": m.role, "content": m.content, "delivery": state,
             "source_ids": m.source_ids, "created_at": str(m.created_at)} for m, state in msgs]


def _managed_conversation(db: Session, tenant_id: int, conv_id: int, *, widget_only=False):
    conv = db.query(Conversation).filter(Conversation.id == conv_id,
                                         Conversation.tenant_id == tenant_id).first()
    if not conv:
        raise HTTPException(404, "会话不存在")
    if not widget_only and conv.channel == "whatsapp" and whatsapp_inbox.controls(db, conv)["can_manage"]:
        return conv
    if conv.channel != "widget":
        raise HTTPException(409, "此渠道尚未接入后台会话操作，请使用平台官方客户端。")
    return conv


@app.post("/api/conversations/{conv_id}/takeover")
def takeover_conversation(conv_id: int, request: Request, db: Session = Depends(get_db)):
    """坐席主动接管；已结束的会话不可重新打开。"""
    tenant_id = current_tenant(request, db).id
    with _write_lock:
        db.expire_all()
        conv = _managed_conversation(db, tenant_id, conv_id)
        if conv.status == "closed":
            raise HTTPException(409, "该会话已结束；访客可以发起新的咨询。")
        if conv.status != "human":
            conv.status = "human"
            db.add(Message(conversation_id=conv_id, role="sys",
                           content="人工客服已接管，AI 不再自动回复。"))
            db.commit()
    return {"ok": True, "status": "human"}


class AgentReplyIn(BaseModel):
    content: str


@app.post("/api/conversations/{conv_id}/reply")
def agent_reply(conv_id: int, body: AgentReplyIn, request: Request,
                db: Session = Depends(get_db)):
    """坐席回复；不能向已经结束或外部渠道会话发送。"""
    tenant_id = current_tenant(request, db).id
    content = (body.content or "").strip()
    if not content:
        raise HTTPException(400, "回复内容不能为空")
    with _write_lock:
        db.expire_all()
        conv = _managed_conversation(db, tenant_id, conv_id, widget_only=True)
        if conv.status == "closed":
            raise HTTPException(409, "该会话已结束；请勿重复回复。")
        conv.status = "human"
        msg = Message(conversation_id=conv_id, role="human", content=content[:2000])
        db.add(msg)
        db.commit()
        db.refresh(msg)
        msg_id = msg.id
    return {"ok": True, "id": msg_id}


@app.post("/api/conversations/{conv_id}/close")
def close_conversation(conv_id: int, request: Request, db: Session = Depends(get_db)):
    """结束本店网页会话，保留全部记录；幂等，不虚构外部平台的结案状态。"""
    tenant_id = current_tenant(request, db).id
    with _write_lock:
        db.expire_all()
        conv = _managed_conversation(db, tenant_id, conv_id)
        if conv.channel == "whatsapp" and db.query(WhatsAppRecord).join(Message).filter(
                Message.conversation_id == conv.id, WhatsAppRecord.state == "pending").first():
            raise HTTPException(409, "消息提交中，请先核实发送状态。")
        if conv.status != "closed":
            conv.status = "closed"
            db.add(Message(conversation_id=conv_id, role="sys",
                           content="客服已结束本次会话；后续消息将创建新的咨询。"))
            db.commit()
    return {"ok": True, "status": "closed"}


@app.get("/api/widget/poll")
def widget_poll(request: Request, key: str, visitor_id: str, since: int = 0, channel: str = "widget",
                db: Session = Depends(get_db)):
    """挂件轮询人工回复：只返回 role=human 且 id>since 的新消息。

    无需登录，但必须用 widget_key + visitor_id + channel 三元组定位，
    跨租户/跨访客都取不到，避免越权读取他人会话。
    """
    if channel != "widget" or not re.fullmatch(r"v_[0-9a-f]{32}", visitor_id):
        raise HTTPException(400, "请刷新客服窗口再试")
    t = db.query(Tenant).filter(Tenant.widget_key == key).first()
    if not t or t.status != "active":
        raise HTTPException(404, "客服配置不存在")
    verify_visitor(t.id, visitor_id, request.headers.get("X-Widget-Session", ""))
    conv = db.query(Conversation).filter(
        Conversation.tenant_id == t.id,
        Conversation.visitor_id == visitor_id,
        Conversation.channel == channel,
    ).order_by(Conversation.updated_at.desc()).first()
    if not conv:
        return {"messages": [], "last_id": since, "status": "bot"}
    msgs = db.query(Message).filter(
        Message.conversation_id == conv.id,
        Message.role == "human",
        Message.id > since,
    ).order_by(Message.id.asc()).limit(50).all()
    return {
        "messages": [{"id": m.id, "content": m.content,
                      "created_at": str(m.created_at)} for m in msgs],
        "last_id": msgs[-1].id if msgs else since,
        "status": conv.status or "bot",
    }


@app.post("/api/settings")
def update_settings(body: SettingsIn, request: Request, db: Session = Depends(get_db)):
    t = require_owner(request, db).tenant
    for field, limit in (("name", 100), ("greeting", 1000), ("agent_name", 50)):
        value = getattr(body, field)
        if value is not None and (not value.strip() or len(value) > limit):
            raise HTTPException(400, "店铺名、客服名或欢迎语为空或超长")
    for field in ("name", "greeting", "fallback", "handoff_threshold",
                  "rate_limit_per_min", "logo_url", "agent_name", "agent_title",
                  "theme_color", "widget_position", "show_ai_label"):
        value = getattr(body, field)
        if value is not None:
            if field == "theme_color" and not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                raise HTTPException(400, "主题色必须是 #RRGGBB 格式")
            if field == "widget_position" and value not in ("right", "left"):
                raise HTTPException(400, "挂件位置只能是 right 或 left")
            if field == "logo_url":
                safe_logo(value)
            setattr(t, field, value)
    db.commit()
    return {"ok": True}


@app.post("/api/brand/logo")
def upload_logo(body: LogoIn, request: Request, db: Session = Depends(get_db)):
    """接收 base64 data URL 图片，最大 512KB，禁止 SVG 防脚本注入。"""
    t = current_tenant(request, db)
    data = body.data_url.strip()
    if not re.fullmatch(r"data:image/(png|jpeg|jpg|webp|gif);base64,[A-Za-z0-9+/=]+", data):
        raise HTTPException(400, "仅支持 PNG/JPG/WEBP/GIF 图片的 base64 数据")
    if len(data) > 512 * 1024:
        raise HTTPException(400, "LOGO 不能超过 512KB，请压缩后再传")
    t.logo_url = data
    db.commit()
    return {"ok": True, "length": len(data)}


# ---------------- 坐席（客服号）管理 ----------------


@app.get("/api/seats")
def list_seats(request: Request, db: Session = Depends(get_db)):
    t = current_tenant(request, db)
    users = db.query(User).filter(User.tenant_id == t.id).order_by(User.id).all()
    return [{"id": u.id, "username": u.username, "role": u.role,
             "created_at": str(u.created_at)} for u in users]


@app.post("/api/seats")
def add_seat(body: SeatCreateIn, request: Request, db: Session = Depends(get_db)):
    t = require_owner(request, db).tenant
    validate_password(body.password.strip())
    if not body.username.strip() or not body.password.strip():
        raise HTTPException(400, "账号和密码都不能为空")
    if db.query(User).filter(User.username == body.username.strip()).first():
        raise HTTPException(409, "该登录账号已被占用，请换一个")
    guard_seat_quota(db, t, 1)
    # 坐席接口只能加客服，不能加店主——否则绕过"只数 agent"的配额
    u = User(tenant_id=t.id, username=body.username.strip(),
             password_hash=hash_password(body.password.strip()),
             role="agent")
    db.add(u)
    db.commit()
    return {"id": u.id, "ok": True}


@app.delete("/api/seats/{seat_id}")
def delete_seat(seat_id: int, request: Request, db: Session = Depends(get_db)):
    t = current_tenant(request, db)
    me_user = require_owner(request, db)
    u = db.query(User).filter(User.id == seat_id, User.tenant_id == t.id).first()
    if not u:
        raise HTTPException(404, "客服号不存在")
    if u.id == me_user.id or u.role == "owner":
        raise HTTPException(400, "不能删除当前登录的账号")
    db.delete(u)
    db.commit()
    return {"ok": True}


@app.post("/api/seats/{seat_id}/password")
def reset_seat_password(seat_id:int, body:PasswordResetIn, request:Request, db:Session=Depends(get_db)):
    owner=require_owner(request,db)
    target=db.query(User).filter(User.id==seat_id, User.tenant_id==owner.tenant_id, User.role=="agent").first()
    if not target:
        raise HTTPException(404,"客服号不存在")
    validate_password(body.password)
    target.password_hash=hash_password(body.password)
    db.commit()
    return {"ok":True}


@app.post("/api/admin/tenants/{tenant_id}/owner-password")
def reset_owner_password(tenant_id:int, body:PasswordResetIn, request:Request, db:Session=Depends(get_db)):
    current = require_platform_admin(request,db)
    target=db.query(User).filter(User.tenant_id==tenant_id, User.role=="owner",User.platform_admin==False).first()
    if not target:
        raise HTTPException(404,"店主账号不存在")
    validate_password(body.password)
    target.password_hash=hash_password(body.password)
    db.commit()
    return {"ok":True}


# ---------------- 平台超管：开号 / 套餐管理 ----------------


@app.get("/api/admin/plans")
def admin_plans(request: Request, db: Session = Depends(get_db)):
    require_platform_admin(request, db)
    return [{"code": code, **p} for code, p in PLANS.items()]


@app.get("/api/admin/tenants")
def admin_tenants(request: Request, db: Session = Depends(get_db)):
    require_platform_admin(request, db)
    tenants = db.query(Tenant).order_by(Tenant.id).all()
    return [_quota(db, t) | {"id": t.id, "name": t.name, "slug": t.slug,
                             "widget_key": t.widget_key,
                             "created_at": str(t.created_at)} for t in tenants]


@app.post("/api/admin/tenants")
def admin_create_tenant(body: TenantCreateIn, request: Request,
                        db: Session = Depends(get_db)):
    require_platform_admin(request, db)
    validate_password(body.admin_password.strip())
    if not body.name.strip() or not body.slug.strip():
        raise HTTPException(400, "店铺名和标识不能为空")
    if not re.fullmatch(r"[a-z0-9-]{2,40}", body.slug.strip()):
        raise HTTPException(400, "标识只能用小写字母、数字、连字符（2–40 位）")
    if db.query(Tenant).filter(Tenant.slug == body.slug.strip()).first():
        raise HTTPException(409, "该标识已存在")
    if db.query(User).filter(User.username == body.admin_username.strip()).first():
        raise HTTPException(409, "该登录账号已被占用")

    t = Tenant(name=body.name.strip(), slug=body.slug.strip(),
               widget_key=secrets.token_hex(16),
               greeting="您好！有什么可以帮您？",
               fallback="抱歉，这个问题我暂时答不上来，已为您转接人工客服。")
    apply_plan(t, body.plan)
    db.add(t)
    db.flush()
    db.add(User(tenant_id=t.id, username=body.admin_username.strip(),
                password_hash=hash_password(body.admin_password.strip()),
                role="owner"))
    db.commit()
    return {"id": t.id, "widget_key": t.widget_key, "plan": t.plan, "ok": True}


@app.patch("/api/admin/tenants/{tenant_id}")
def admin_update_tenant(tenant_id: int, body: TenantPlanIn, request: Request,
                        db: Session = Depends(get_db)):
    require_platform_admin(request, db)
    t = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    if not t:
        raise HTTPException(404, "店铺不存在")
    if body.plan is not None:
        apply_plan(t, body.plan)
    if body.status is not None:
        if body.status not in ("active", "suspended"):
            raise HTTPException(400, "状态只能是 active 或 suspended")
        t.status = body.status
    for field in ("seat_limit", "kb_limit", "conv_limit"):
        value = getattr(body, field)
        if value is not None:
            if value < -1:
                raise HTTPException(400, f"{field} 不能小于 -1")
            setattr(t, field, value)
    db.commit()
    return {"ok": True}


# ---------------- 订单管理 API（卖家喂养"我那单"数据） ----------------


def _order_to_dict(o: Order) -> dict:
    return {
        "id": o.id, "order_no": o.order_no, "customer_ref": o.customer_ref,
        "customer_name": o.customer_name, "items": o.items, "status": o.status,
        "amount": o.amount, "logistics": o.logistics, "tracking_no": o.tracking_no,
        "placed_at": o.placed_at, "address": o.address or "",
        "address_log": o.address_log or "", "note": o.note,
    }


@app.get("/api/orders")
def list_orders(request: Request, db: Session = Depends(get_db)):
    t = current_tenant(request, db)  # 强制租户隔离
    items = db.query(Order).filter(Order.tenant_id == t.id).order_by(
        Order.created_at.desc()).all()
    return [_order_to_dict(o) for o in items]


@app.post("/api/orders")
def add_order(body: OrderIn, request: Request, db: Session = Depends(get_db)):
    t = current_tenant(request, db)
    if not body.order_no.strip():
        raise HTTPException(400, "订单号不能为空")
    dup = db.query(Order).filter(Order.tenant_id == t.id,
                                 Order.order_no == body.order_no.strip()).first()
    if dup:
        raise HTTPException(409, "该订单号已存在")
    data = body.model_dump()
    data["order_no"] = body.order_no.strip()
    o = Order(tenant_id=t.id, **data)
    db.add(o)
    db.commit()
    return {"ok": True, "id": o.id}


@app.post("/api/orders/batch")
def batch_orders(body: dict, request: Request, db: Session = Depends(get_db)):
    """批量导入：items 为订单 dict 列表；按订单号去重，返回新增/跳过数。"""
    t = current_tenant(request, db)
    raw = body.get("items") or []
    if not isinstance(raw, list):
        raise HTTPException(400, "items 必须是数组")
    existing = {r[0] for r in db.query(Order.order_no).filter(
        Order.tenant_id == t.id).all()}
    added = skipped = 0
    for it in raw:
        if not isinstance(it, dict):
            skipped += 1
            continue
        no = str(it.get("order_no") or "").strip()
        if not no or no in existing:
            skipped += 1
            continue
        fields = ("customer_ref", "customer_name", "items", "status", "amount",
                  "logistics", "tracking_no", "placed_at", "address", "note")
        row = {"order_no": no}
        for f in fields:
            row[f] = str(it.get(f) or "").strip()
        db.add(Order(tenant_id=t.id, **row))
        existing.add(no)
        added += 1
    db.commit()
    return {"added": added, "skipped": skipped}


@app.patch("/api/orders/{order_id}")
def update_order(order_id: int, body: OrderIn, request: Request,
                 db: Session = Depends(get_db)):
    t = current_tenant(request, db)
    o = db.query(Order).filter(Order.id == order_id, Order.tenant_id == t.id).first()
    if not o:
        raise HTTPException(404, "订单不存在")
    for field in ("order_no", "customer_ref", "customer_name", "items", "status",
                  "amount", "logistics", "tracking_no", "placed_at", "address", "note"):
        setattr(o, field, getattr(body, field))
    db.commit()
    return {"ok": True}


@app.delete("/api/orders/{order_id}")
def delete_order(order_id: int, request: Request, db: Session = Depends(get_db)):
    t = current_tenant(request, db)
    o = db.query(Order).filter(Order.id == order_id, Order.tenant_id == t.id).first()
    if not o:
        raise HTTPException(404, "订单不存在")
    db.delete(o)
    db.commit()
    return {"ok": True}


# ---------------- 挂件公开 API ----------------


@app.get("/api/widget/config")
def widget_config(key: str, db: Session = Depends(get_db)):
    t = db.query(Tenant).filter(Tenant.widget_key == key).first()
    if not t:
        raise HTTPException(404, "客服配置不存在，请检查挂件 Key")
    return {"name": t.name, "greeting": t.greeting,
            "logo_url": t.logo_url or "",
            "agent_name": t.agent_name or "在线客服",
            "agent_title": t.agent_title or "通常几分钟内回复",
            "theme_color": t.theme_color or "#5b8cff",
            "widget_position": t.widget_position or "right",
            "show_ai_label": t.show_ai_label if t.show_ai_label is not None else True}


def visitor_token(tenant_id: int, visitor: str) -> str:
    return hmac.new(SECRET_KEY.encode(), f"widget:{tenant_id}:{visitor}".encode(), hashlib.sha256).hexdigest()


def verify_visitor(tenant_id: int, visitor: str, token: str):
    if not re.fullmatch(r"v_[0-9a-f]{32}", visitor) or not hmac.compare_digest(visitor_token(tenant_id, visitor), token):
        raise HTTPException(401, "请刷新客服窗口再试")


@app.post("/api/widget/session")
def widget_session(body: WidgetSessionIn, request: Request, db: Session = Depends(get_db)):
    t = db.query(Tenant).filter(Tenant.widget_key == body.key, Tenant.status == "active").first()
    if not t:
        raise HTTPException(404, "客服配置不存在")
    with _write_lock:
        if not check_rate(db, f"session:{t.id}:{request.client.host if request.client else 'unknown'}", 30):
            raise HTTPException(429, "请求过多")
    visitor = "v_" + secrets.token_hex(16)
    return {"visitor_id":visitor,"session_token":visitor_token(t.id,visitor)}


@app.post("/api/widget/chat")
def widget_chat(request: Request, body: WidgetChatIn, db: Session = Depends(get_db)):
    """访客主动发消息才触发；双维度限流 + 人工兜底。"""
    t = db.query(Tenant).filter(Tenant.widget_key == body.key).first()
    if not t:
        raise HTTPException(404, "客服配置不存在")
    verify_visitor(t.id, body.visitor_id, body.session_token)
    if body.channel != "widget":
        raise HTTPException(400, "请刷新客服窗口再试")
    if len(body.message) > 4000:
        raise HTTPException(400, "消息太长")
    if not body.message.strip():
        raise HTTPException(400, "消息不能为空")
    if (t.status or "active") != "active":
        return JSONResponse(status_code=403, content={
            "answer": "客服系统维护中，请稍后再试。", "handoff": False})

    # visitor_id 客户端可控，IP 服务端可控，两个维度一起限。
    # 独立站常挂在 CDN/反代后，优先取 X-Forwarded-For 首段拿到真实访客 IP。
    client_ip = request.client.host if request.client else "unknown"
    # 归属地查询放锁外（有 2 秒超时），绝不持锁打外部 API 拖住其他访客。
    # 带进程内缓存，同一 IP 只查一次；查不到留空，不影响咨询。
    visitor_country = country_of(client_ip) if os.getenv("CS_ENABLE_IP_GEO") == "1" else ""
    with _write_lock:
        # 月会话配额：统计本自然月会话数，按租户粒度拦截
        if t.conv_limit is not None and t.conv_limit >= 0:
            month = time.strftime("%Y-%m", time.gmtime())
            conv_used = db.query(func.count(Conversation.id)).filter(
                Conversation.tenant_id == t.id,
                func.strftime("%Y-%m", Conversation.created_at) == month,
            ).scalar()
            existing = db.query(Conversation.id).filter(
                Conversation.tenant_id == t.id,
                Conversation.visitor_id == body.visitor_id,
                Conversation.channel == body.channel,
                Conversation.status != "closed",
            ).first()
            if not existing and conv_used >= t.conv_limit:
                return JSONResponse(status_code=429, content={
                    "answer": "本月咨询服务量已达上限，请稍后再试或联系商家。",
                    "handoff": False})
        if not check_rate(db, f"v:{t.id}:{body.visitor_id}", t.rate_limit_per_min):
            return JSONResponse(
                status_code=429,
                content={"answer": "您说得有点快，请稍等一下再发，谢谢理解。",
                         "handoff": False},
            )
        if not check_rate(db, f"ip:{t.id}:{client_ip}", t.rate_limit_per_min * 8):
            return JSONResponse(
                status_code=429,
                content={"answer": "咨询过于频繁，请稍后再试，谢谢理解。",
                         "handoff": False},
            )

        conv = db.query(Conversation).filter(
            Conversation.tenant_id == t.id,
            Conversation.visitor_id == body.visitor_id,
            Conversation.channel == body.channel,
            Conversation.status != "closed",
        ).order_by(Conversation.updated_at.desc()).first()
        if not conv:
            conv = Conversation(tenant_id=t.id, visitor_id=body.visitor_id,
                                channel=body.channel, client_ip=client_ip,
                                country=visitor_country)
            db.add(conv)
            db.flush()

        # 人工已接管的会话，AI 永久闭嘴：不再抢答，也不把状态改回 bot。
        # 访客后续消息照常记录，但用 sys 提示代替 AI 答复，避免每句都刷同一句兜底；
        # 挂件收到 waiting_human 后启动轮询，真人回复走 /api/widget/poll。
        if conv.status == "human":
            text = "您的消息已收到，人工客服稍后回复您。"
            db.add(Message(conversation_id=conv.id, role="user",
                           content=body.message.strip()))
            db.add(Message(conversation_id=conv.id, role="sys", content="访客追问，等待人工回复"))
            db.commit()
            return {"answer": text, "handoff": True, "conversation_id": conv.id,
                    "reason": "人工已接管", "waiting_human": True}

        conv_id = conv.id
        db.add(Message(conversation_id=conv_id, role="user",
                       content=body.message.strip()))
        # 必须在出锁前提交，释放 SQLite 写锁；否则下一个请求持有 Python 锁
        # 等 DB 锁，本请求又持有 DB 锁等 Python 锁，直接死锁。
        db.commit()

    # LLM 调用放锁外，避免一个慢请求堵住所有访客
    text, source_ids, handoff, status, reason = answer(
        db, t, body.message.strip(), conv_id,
        order_no=body.order_no, customer_ref=body.customer_ref,
    )

    with _write_lock:
        db.expire_all()
        conv = db.query(Conversation).filter(Conversation.id == conv_id).first()
        if conv.status == "closed":
            return {"answer":"本次会话已结束。如仍需帮助，请再次发起咨询。","handoff": False,
                    "conversation_id": conv_id, "conversation_closed": True}
        if conv.status != "bot":
            return {"answer":"您的消息已收到，人工客服稍后回复您。","handoff": True,
                    "conversation_id": conv_id,"reason":"人工已接管","waiting_human":True}
        db.add(Message(conversation_id=conv_id, role="assistant", content=text,
                       source_ids=",".join(map(str, source_ids))))
        conv.status = status
        db.commit()

    return {"answer": text, "handoff": handoff, "conversation_id": conv.id,
            "reason": reason}


# ---------------- 平台适配器 webhook ----------------


@app.post("/api/adapter/ozon/webhook/{tenant_key}")
async def ozon_webhook(tenant_key: str, request: Request, db: Session = Depends(get_db)):
    """Ozon 卖家聊天消息回调。

    tenant_key 是租户随机 widget_key，不可猜；生产必须配置 OZON_WEBHOOK_SECRET
    开启 HMAC 验签。未拿到卖家官方授权前，本接口只能跑沙箱/联调，不能真发消息。
    """
    tenant = db.query(Tenant).filter(Tenant.widget_key == tenant_key).first()
    if not tenant:
        raise HTTPException(404, "租户不存在")

    if tenant.status != "active" or tenant.slug != os.getenv("OZON_TENANT_SLUG"):
        raise HTTPException(403, "未配置此租户的 Ozon 接入")
    from adapters.ozon import OzonAdapter

    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 1024*1024:
            raise HTTPException(413, "webhook payload too large")
    raw = bytes(raw)
    try:
        import json
        payload = json.loads(raw)
    except Exception:
        raise HTTPException(400, "非法 JSON")

    adapter = OzonAdapter(db, tenant, {
        "client_id": os.getenv("OZON_CLIENT_ID", ""),
        "api_key": os.getenv("OZON_API_KEY", ""),
        "webhook_secret": os.getenv("OZON_WEBHOOK_SECRET", ""),
    })
    headers = {k.lower(): v for k, v in request.headers.items()}
    result = adapter.handle(payload, headers=headers, body=raw)
    if not result.get("ok"):
        raise HTTPException(403, str(result.get("error", "处理失败")))
    return result


@app.get("/api/conversations/{conv_id}/whatsapp")
def whatsapp_status(conv_id: int, request: Request, db: Session = Depends(get_db)):
    tenant = current_tenant(request, db)
    conv = db.query(Conversation).filter_by(id=conv_id, tenant_id=tenant.id, channel="whatsapp").first()
    if not conv:
        raise HTTPException(404, "会话不存在")
    return whatsapp_inbox.controls(db, conv)


class WhatsAppReply(BaseModel):
    reply_to: int
    content: str
    confirm_send: StrictBool = False


@app.post("/api/conversations/{conv_id}/whatsapp")
def whatsapp_reply(conv_id: int, body: WhatsAppReply, request: Request, db: Session = Depends(get_db)):
    tenant = current_tenant(request, db)
    conv = db.query(Conversation).filter_by(id=conv_id, tenant_id=tenant.id, channel="whatsapp").first()
    if not conv:
        raise HTTPException(404, "会话不存在")
    if not body.confirm_send:
        raise HTTPException(409, "须先确认回复的客户与内容。")
    if not check_rate(db, f"whatsapp-agent:{tenant.id}:{conv.visitor_id}", tenant.rate_limit_per_min):
        raise HTTPException(429, "发送过于频繁，请稍后核实会话。")
    return whatsapp_inbox.reply(db, conv, body.reply_to, body.content.strip(), _write_lock)


@app.get("/api/adapter/whatsapp/webhook/{tenant_key}")
def whatsapp_webhook_verify(tenant_key: str, request: Request, db: Session = Depends(get_db)):
    expected = os.getenv("WHATSAPP_VERIFY_TOKEN", "")
    params = request.query_params
    tenant = db.query(Tenant).filter_by(widget_key=tenant_key).first()
    if (tenant and whatsapp_inbox.bound_phone(tenant) and params.get("hub.mode") == "subscribe"
            and expected and hmac.compare_digest(params.get("hub.verify_token", "").encode(), expected.encode())
            and params.get("hub.challenge")):
        return Response(content=params["hub.challenge"], media_type="text/plain")
    raise HTTPException(403, "webhook 校验失败")


@app.post("/api/adapter/whatsapp/webhook/{tenant_key}")
async def whatsapp_webhook(tenant_key: str, request: Request, background: BackgroundTasks,
                           db: Session = Depends(get_db)):
    if len(request.headers.getlist("x-hub-signature-256")) != 1:
        raise HTTPException(403, "需要唯一 WhatsApp 签名")
    tenant = db.query(Tenant).filter_by(widget_key=tenant_key).first()
    if not tenant:
        raise HTTPException(404, "租户不存在")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 1024 * 1024:
            raise HTTPException(413, "webhook payload too large")
        raw.extend(chunk)
    return await run_in_threadpool(whatsapp_inbox.receive, db, tenant, dict(request.headers),
                                   bytes(raw), _write_lock, check_rate, background)


# ---------------- 静态资源 ----------------


@app.get("/onboarding.js")
def serve_onboarding():
    return Response((FRONTEND / "onboarding.js").read_text(encoding="utf-8"),
                    media_type="application/javascript", headers={"Cache-Control":"no-store"})


@app.get("/widget.js")
def serve_widget():
    path = WIDGET / "widget.js"
    if not path.exists():
        raise HTTPException(404, "挂件脚本不存在")
    return Response(path.read_text(encoding="utf-8"), media_type="application/javascript")


@app.get("/chat", response_class=HTMLResponse)
def customer_chat_page(key: str = "", db: Session = Depends(get_db)):
    if not db.query(Tenant.id).filter(Tenant.widget_key==key,Tenant.status=="active").first():
        raise HTTPException(404,"客服配置不存在")
    return HTMLResponse((FRONTEND/"customer-chat.html").read_text(encoding="utf-8"),
                        headers={"Cache-Control":"no-store"})


@app.get("/widget-demo.html", response_class=HTMLResponse)
def serve_widget_demo():
    path = FRONTEND / "widget-demo.html"
    if not path.exists():
        raise HTTPException(404, "演示页不存在")
    return HTMLResponse(path.read_text(encoding="utf-8"), headers={"Cache-Control":"no-store"})


@app.get("/admin", response_class=HTMLResponse)
@app.get("/", response_class=HTMLResponse)
def serve_admin():
    path = FRONTEND / "index.html"
    if not path.exists():
        raise HTTPException(404, "后台页面不存在")
    return HTMLResponse(path.read_text(encoding="utf-8"), headers={"Cache-Control":"no-store"})
