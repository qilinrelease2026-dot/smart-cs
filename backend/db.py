"""数据库层：多租户模型、初始化与演示数据。

租户隔离是整个 SaaS 的地基：所有业务表都带 tenant_id，
任何查询都必须先按 tenant_id 过滤，绝不允许跨租户串数据。
"""
import os
import secrets
from datetime import datetime
from pathlib import Path

from sqlalchemy import (Boolean, Column, DateTime, Float, ForeignKey, Integer,
                        String, Text, create_engine, text)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("CS_DATA_DIR", str(BASE_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)

DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DATA_DIR / 'smartcs.db'}")
engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False, "timeout": 30},
    pool_size=20,       # 默认 5 太小，并发请求会全卡在等连接
    max_overflow=40,
    pool_timeout=30,
)

if DATABASE_URL.startswith("sqlite"):
    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _connection_record):
        """WAL 让读写并行，busy_timeout 让写冲突等待而不是直接抛错。"""
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.close()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
Base = declarative_base()

# 套餐档位。-1 表示不限。价格单位：元/月（私有部署为一次性起价）。
# 这是卖钱的依据，改这里就能调档位，不用动代码逻辑。
PLANS = {
    "trial": {"name": "体验版", "price": 99, "seats": 1, "kb": 100, "conv": 500},
    "standard": {"name": "标准版", "price": 399, "seats": 3, "kb": 2000, "conv": 10000},
    "pro": {"name": "专业版", "price": 999, "seats": 10, "kb": 20000, "conv": -1},
    "private": {"name": "私有部署", "price": 8000, "seats": -1, "kb": -1, "conv": -1},
}


def now():
    return datetime.utcnow()


class Tenant(Base):
    """租户 = 一个卖家 / 一个店铺。"""
    __tablename__ = "tenants"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    slug = Column(String(50), unique=True, index=True, nullable=False)
    widget_key = Column(String(64), unique=True, index=True, nullable=False)
    greeting = Column(Text, default="您好！有什么可以帮您？")
    fallback = Column(Text, default="抱歉，这个问题我暂时答不上来，已为您转接人工客服。")
    handoff_threshold = Column(Integer, default=2)
    rate_limit_per_min = Column(Integer, default=20)

    # 套餐与配额
    plan = Column(String(20), default="trial")           # trial/standard/pro/private
    seat_limit = Column(Integer, default=1)               # 可开客服号(坐席)数量，-1 不限
    kb_limit = Column(Integer, default=100)               # 自动回复(知识条目)上限，-1 不限
    conv_limit = Column(Integer, default=500)             # 每自然月会话上限，-1 不限
    status = Column(String(10), default="active")         # active/suspended

    # 独立站挂件的品牌化配置
    logo_url = Column(Text, default="")            # data URL，独立站免跨域、免图床
    agent_name = Column(String(50), default="在线客服")
    agent_title = Column(String(100), default="通常几分钟内回复")
    theme_color = Column(String(20), default="#5b8cff")
    widget_position = Column(String(10), default="right")  # right / left
    # 合规：欢迎语是否显示「AI 智能助手」标识。默认开；独立站如需可自行关闭。
    show_ai_label = Column(Boolean, default=True)

    created_at = Column(DateTime, default=now)

    users = relationship("User", back_populates="tenant")
    knowledge = relationship("Knowledge", back_populates="tenant")
    conversations = relationship("Conversation", back_populates="tenant")
    orders = relationship("Order", back_populates="tenant")


class User(Base):
    """卖家后台账号。"""
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False)
    username = Column(String(50), nullable=False)
    password_hash = Column(String(100), nullable=False)
    role = Column(String(20), default="owner")  # owner / agent
    platform_admin = Column(Boolean, default=False)  # 平台超管，可开号/改套餐
    created_at = Column(DateTime, default=now)

    tenant = relationship("Tenant", back_populates="users")


class Knowledge(Base):
    """知识条目：一问一答，卖家喂养的核心资产。"""
    __tablename__ = "knowledge"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False)
    question = Column(Text, nullable=False)
    answer = Column(Text, nullable=False)
    category = Column(String(50), default="通用")
    enabled = Column(Boolean, default=True)
    created_at = Column(DateTime, default=now)

    tenant = relationship("Tenant", back_populates="knowledge")


class Order(Base):
    """店铺订单：让客服能读懂"我那单到哪了"这类下单后问题。

    这是与平台通用 AI 客服拉开差距的核心资产：平台机器人只懂平台规则，
    "这家店这个买家这一单"的状态只有卖家自己喂得进来。
    所有查询强制 tenant_id 隔离；order_no / customer_ref 加索引加速匹配。
    """
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False, index=True)
    order_no = Column(String(64), nullable=False, index=True)      # 订单号
    customer_ref = Column(String(64), default="", index=True)      # 买家标识：手机号/会员ID/下单手机号
    customer_name = Column(String(50), default="")  # 虚构演示称呼，例如 DEMO-CUSTOMER
    items = Column(Text, default="")                               # 商品摘要
    status = Column(String(30), default="")                        # 订单状态：待发货/已发货/已签收/退款中等
    amount = Column(String(30), default="")                        # 金额
    logistics = Column(String(50), default="")                     # 快递公司
    tracking_no = Column(String(64), default="")                   # 运单号
    placed_at = Column(String(40), default="")                     # 下单时间（文本，免解析）
    address = Column(Text, default="")                             # 收货地址：AI 改地址闭环写入这里
    address_log = Column(Text, default="")                         # 改地址留痕：who/when/old→new，可审计
    note = Column(Text, default="")                                # 备注：如"已催客户确认收货地址"
    created_at = Column(DateTime, default=now)

    tenant = relationship("Tenant", back_populates="orders")


class Conversation(Base):
    """一次访客会话。channel 标记来源平台，便于后续接适配器。"""
    __tablename__ = "conversations"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False)
    visitor_id = Column(String(64), nullable=False)
    channel = Column(String(30), default="widget")
    status = Column(String(20), default="bot")  # bot / human / closed
    # 访客来源：独立站可看到 IP 及归属国家/地区，帮卖家了解客户在哪
    client_ip = Column(String(64), default="")       # 服务端看到的 IP（含 X-Forwarded-For 首段）
    country = Column(String(60), default="")          # 国家/地区名，如"中国""美国"；未知留空
    created_at = Column(DateTime, default=now)
    updated_at = Column(DateTime, default=now, onupdate=now)

    tenant = relationship("Tenant", back_populates="conversations")
    messages = relationship(
        "Message", back_populates="conversation", cascade="all, delete-orphan"
    )


class Message(Base):
    """会话里的单条消息。"""
    __tablename__ = "messages"

    id = Column(Integer, primary_key=True, index=True)
    conversation_id = Column(Integer, ForeignKey("conversations.id"), nullable=False)
    role = Column(String(10), nullable=False)  # user / assistant / system
    content = Column(Text, nullable=False)
    source_ids = Column(String(200), default="")  # 命中的知识条目 id，逗号分隔
    created_at = Column(DateTime, default=now)

    conversation = relationship("Conversation", back_populates="messages")


class WhatsAppRecord(Base):
    """Signed incoming event or a reserved reply. Retained across retries/restarts."""
    __tablename__ = "whatsapp_records"

    message_id = Column(Integer, ForeignKey("messages.id"), primary_key=True)
    tenant_id = Column(Integer, ForeignKey("tenants.id"), nullable=False)
    phone_id = Column(String(32), nullable=False)
    contact = Column(String(20), nullable=False)
    provider_id = Column(String(512), unique=True)
    inbound_at = Column(Integer)  # Meta UTC seconds. NULL for replies.
    reply_key = Column(String(64), unique=True)  # one reply per role and incoming message
    state = Column(String(16), nullable=False)


class WhatsAppEarlyReceipt(Base):
    """Transient signed status for an exact pending reservation, never a send job."""
    __tablename__ = "whatsapp_early_receipts"

    reservation_id = Column(Integer, ForeignKey("whatsapp_records.message_id"), primary_key=True)
    provider_id = Column(String(512), primary_key=True)
    state = Column(String(16), nullable=False)
    created_at = Column(DateTime, nullable=False, default=now, index=True)


class RateEvent(Base):
    """限流事件落库，让多进程 / 多实例共享计数。

    客户端可以换 visitor_id，但换不了服务端看到的 IP；两个维度一起限。
    """
    __tablename__ = "rate_events"

    id = Column(Integer, primary_key=True, index=True)
    scope = Column(String(200), index=True, nullable=False)
    ts = Column(Float, nullable=False, index=True)


def hash_password(password: str) -> str:
    import bcrypt
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, hashed: str) -> bool:
    import bcrypt
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:
        return False


def bootstrap_password() -> str:
    configured = os.getenv("CS_ADMIN_PASSWORD", "")
    if configured:
        if not 12 <= len(configured.encode("utf-8")) <= 72 or configured in ("admin123", "password1234"):
            raise ValueError("CS_ADMIN_PASSWORD must be 12–72 bytes and not a known default")
        return configured
    secret_path = DATA_DIR / "admin-initial-password.txt"
    if not secret_path.exists():
        try:
            fd = os.open(secret_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(secrets.token_urlsafe(24))
        except FileExistsError:
            pass
    return secret_path.read_text(encoding="utf-8").strip()


def seed_demo():
    """首次启动种一个演示租户，开箱即可体验。"""
    db = SessionLocal()
    try:
        if db.query(Tenant).count() > 0:
            # Database-scoped migration marker, so bcrypt scans occur only once.
            db.execute(text("CREATE TABLE IF NOT EXISTS cs_migrations (version VARCHAR(100) PRIMARY KEY)"))
            migrated = db.execute(text("SELECT version FROM cs_migrations WHERE version='bootstrap-v2'")).first()
            if not migrated:
                for user in db.query(User).all():
                    if verify_password("admin123", user.password_hash):
                        user.password_hash = hash_password(bootstrap_password() if user.platform_admin else secrets.token_urlsafe(32))
                db.execute(text("INSERT INTO cs_migrations(version) VALUES ('bootstrap-v2')"))
            db.commit()
            return
        tenant = Tenant(
            name="演示店铺",
            slug="demo",
            widget_key=secrets.token_hex(16),
            greeting="您好！我是智能客服，请问有什么可以帮您？",
            fallback="抱歉，这个问题我需要转接人工客服为您处理，请稍候。",
        )
        db.add(tenant)
        db.flush()
        db.add(User(
            tenant_id=tenant.id,
            username="admin",
            password_hash=hash_password(bootstrap_password()),
            role="owner",
            platform_admin=True,   # 演示账号即平台超管，可开新号/改套餐
        ))
        # 演示租户给专业版额度，方便体验，不受试用限额影响
        tenant.plan = "pro"
        tenant.seat_limit = 10
        tenant.kb_limit = 20000
        tenant.conv_limit = -1
        demo_kb = [
            ("你们的支持时间？", "周一至周日 9:00-21:00，非工作时间留言我们会在次日回复。", "服务"),
            ("怎么发货？", "默认圆通快递，付款后 48 小时内发出，偏远地区顺延 1-2 天。", "物流"),
            ("可以退换货吗？", "支持 7 天无理由退换，商品需保持完好、不影响二次销售。", "售后"),
            ("怎么联系人工客服？", "您说「转人工」即可，我会立即为您接入人工客服。", "服务"),
            ("产品质保多久？", "质保一年，非人为损坏免费维修。", "售后"),
            ("支持哪些支付方式？", "支持支付宝、微信支付、银行卡，企业采购可走对公转账。", "交易"),
        ]
        for q, a, c in demo_kb:
            db.add(Knowledge(tenant_id=tenant.id, question=q, answer=a, category=c))
        db.execute(text("CREATE TABLE IF NOT EXISTS cs_migrations (version VARCHAR(100) PRIMARY KEY)"))
        db.execute(text("INSERT INTO cs_migrations(version) VALUES ('bootstrap-v2')"))
        db.commit()
    finally:
        db.close()


def seed_demo_orders():
    """给演示租户幂等种几条示例订单，开箱即可体验"查订单"能力。"""
    db = SessionLocal()
    try:
        demo = db.query(Tenant).filter(Tenant.slug == "demo").first()
        if not demo or db.query(Order).filter(Order.tenant_id == demo.id).count() > 0:
            return
        demo_orders = [
            dict(order_no='DEMO-ORDER-001', customer_ref='DEMO-CUSTOMER-001',
                 customer_name='虚构测试买家 1', items="铝合金脱模剂 5L × 2桶",
                 status="已发货", amount="286.00", logistics="圆通速递",
                 tracking_no='DEMO-NOT-A-SHIPMENT-001', placed_at="2026-12-13 10:24",
                 address='DEMO ONLY（虚构地址，不可用于配送）', address_log="",
                 note='虚构演示订单，不含真实客户信息'),
            dict(order_no='DEMO-ORDER-002', customer_ref='DEMO-CUSTOMER-002',
                 customer_name='虚构测试买家 2', items="混凝土脱模剂 20L × 1桶",
                 status="待发货", amount="520.00", logistics="",
                 tracking_no='', placed_at="2026-12-14 09:05",
                 address='DEMO ONLY（虚构地址，不可用于配送）', address_log="",
                 note='虚构演示订单，不含真实客户信息'),
            dict(order_no='DEMO-ORDER-003', customer_ref='DEMO-CUSTOMER-003',
                 customer_name='虚构测试买家 3', items="脱模剂试用装 1L × 1瓶",
                 status="已签收", amount="39.00", logistics="圆通速递",
                 tracking_no='DEMO-NOT-A-SHIPMENT-003', placed_at="2026-12-09 15:40",
                 address='DEMO ONLY（虚构地址，不可用于配送）', address_log="",
                 note='虚构演示订单，不含真实客户信息'),
        ]
        for o in demo_orders:
            db.add(Order(tenant_id=demo.id, **o))
        db.commit()
    finally:
        db.close()


def _migrate_tenants():
    """轻量迁移：老库补品牌化 + 套餐字段，避免 create_all 不加列的坑。"""
    from sqlalchemy import inspect, text

    insp = inspect(engine)
    tenant_cols = {c["name"] for c in insp.get_columns("tenants")}
    tenant_additions = {
        "logo_url": "TEXT DEFAULT ''",
        "agent_name": "VARCHAR(50) DEFAULT '在线客服'",
        "agent_title": "VARCHAR(100) DEFAULT '通常几分钟内回复'",
        "theme_color": "VARCHAR(20) DEFAULT '#5b8cff'",
        "widget_position": "VARCHAR(10) DEFAULT 'right'",
        "plan": "VARCHAR(20) DEFAULT 'trial'",
        "seat_limit": "INTEGER DEFAULT 1",
        "kb_limit": "INTEGER DEFAULT 100",
        "conv_limit": "INTEGER DEFAULT 500",
        "status": "VARCHAR(10) DEFAULT 'active'",
        "show_ai_label": "BOOLEAN DEFAULT 1",
    }
    try:
        with engine.begin() as conn:
            for col, ddl in tenant_additions.items():
                if col not in tenant_cols:
                    conn.execute(text(f"ALTER TABLE tenants ADD COLUMN {col} {ddl}"))
            # 老库的演示租户升级为专业版额度，别让历史数据卡在试用限额
            conn.execute(text(
                "UPDATE tenants SET plan='pro', seat_limit=10, kb_limit=20000, "
                "conv_limit=-1 WHERE slug='demo' AND plan='trial'"
            ))
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("租户表迁移失败：%s", type(exc).__name__)

    conv_cols = {c["name"] for c in insp.get_columns("conversations")}
    conv_additions = {
        "client_ip": "VARCHAR(64) DEFAULT ''",
        "country": "VARCHAR(60) DEFAULT ''",
    }
    try:
        with engine.begin() as conn:
            for col, ddl in conv_additions.items():
                if col not in conv_cols:
                    conn.execute(text(f"ALTER TABLE conversations ADD COLUMN {col} {ddl}"))
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("会话表迁移失败：%s", type(exc).__name__)

    order_cols = {c["name"] for c in insp.get_columns("orders")}
    order_additions = {
        "address": "TEXT DEFAULT ''",
        "address_log": "TEXT DEFAULT ''",
    }
    try:
        with engine.begin() as conn:
            for col, ddl in order_additions.items():
                if col not in order_cols:
                    conn.execute(text(f"ALTER TABLE orders ADD COLUMN {col} {ddl}"))
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("订单表迁移失败：%s", type(exc).__name__)

    user_cols = {c["name"] for c in insp.get_columns("users")}
    if "platform_admin" not in user_cols:
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE users ADD COLUMN platform_admin BOOLEAN DEFAULT 0"
                ))
                # 老 demo 租户的 admin 提升为平台超管
                conn.execute(text(
                    "UPDATE users SET platform_admin=1 WHERE username='admin'"
                ))
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning("用户表迁移失败：%s", type(exc).__name__)


def init_db():
    Base.metadata.create_all(bind=engine)
    _migrate_tenants()
    seed_demo()
    seed_demo_orders()
