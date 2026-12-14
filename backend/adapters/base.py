"""适配器基类：统一消息入口 + 合规约束。

平台接入的标准动作只有三种：
1. 接收平台官方推送的客户消息（webhook）
2. 调用本系统的 answer() 得到回复
3. 通过平台官方 API 把回复发回去

系统永远不会做的动作：主动群发、模拟人工操作、绕过频率限制。
把这条写进代码注释，是为了让后续任何二次开发都不越线。
"""
from abc import ABC, abstractmethod

from sqlalchemy.orm import Session

from db import Tenant


class PlatformAdapter(ABC):
    """所有平台适配器的统一契约。"""

    channel = "base"

    def __init__(self, db: Session, tenant: Tenant, config: dict):
        self.db = db
        self.tenant = tenant
        self.config = config

    @abstractmethod
    def verify_signature(self, headers: dict, body: bytes) -> bool:
        """校验平台 webhook 签名，拒绝伪造请求。"""

    @abstractmethod
    def parse_message(self, payload: dict):
        """从平台回调里提取 (external_user_id, text)。"""

    @abstractmethod
    def send_reply(self, external_user_id: str, text: str):
        """通过平台官方 API 把回复发给客户。"""

    def handle(self, payload: dict, headers: dict = None, body: bytes = b""):
        """模板方法：验签 -> 解析 -> 生成回复 -> 回写平台。"""
        if headers is not None and not self.verify_signature(headers, body):
            return {"ok": False, "error": "签名校验失败"}

        external_user_id, text = self.parse_message(payload)
        if not text or not text.strip():
            return {"ok": True, "ignored": True}

        # 复用独立站同一套会话 / 知识库 / 限流 / 转人工逻辑
        from main import Conversation, Message, answer, check_rate

        if not check_rate(self.db,
                          f"{self.channel}:{self.tenant.id}:{external_user_id}",
                          self.tenant.rate_limit_per_min):
            return {"ok": False, "error": "触发频率限制"}

        conv = self.db.query(Conversation).filter(
            Conversation.tenant_id == self.tenant.id,
            Conversation.visitor_id == external_user_id,
            Conversation.channel == self.channel,
            Conversation.status != "closed",
        ).order_by(Conversation.updated_at.desc()).first()
        if not conv:
            conv = Conversation(tenant_id=self.tenant.id,
                                visitor_id=external_user_id,
                                channel=self.channel)
            self.db.add(conv)
            self.db.flush()

        if conv.status == "human":
            reply = self.tenant.fallback or "已为您转接人工客服，人工同事会尽快回复您。"
            self.send_reply(external_user_id, reply)
            return {"ok": True, "handoff": True, "reply": reply}

        self.db.add(Message(conversation_id=conv.id, role="user", content=text.strip()))
        self.db.flush()
        reply, source_ids, handoff, status, reason = answer(
            self.db, self.tenant, text.strip(), conv.id
        )
        self.db.add(Message(conversation_id=conv.id, role="assistant", content=reply,
                            source_ids=",".join(map(str, source_ids))))
        conv.status = status
        self.db.commit()

        self.send_reply(external_user_id, reply)
        return {"ok": True, "handoff": handoff, "reply": reply}
