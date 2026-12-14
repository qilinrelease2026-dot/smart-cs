"""Ozon Seller API 适配器骨架 —— 未真机联调，绝不冒充已接通。

接入前提（缺一不可）：
1. 卖家自己在 Ozon Seller 后台创建 API Key，拿到 client_id + api_key；
2. 在卖家后台订阅聊天消息类 webhook，指向本系统地址；
3. 按 Ozon *当前官方文档* 核对接口路径、字段名、签名算法后，改掉本文件里的 TODO 占位。

合规铁律：只走 Ozon 官方 Seller API。不模拟网页登录、不破解签名、
不绕过平台频率限制、不主动给未咨询的买家发消息。

安全说明：
- webhook 地址里的 tenant_key 是租户随机 widget_key，不可猜，等于第一道门；
- 生产环境必须配置 webhook_secret 开启 HMAC 验签；
- 只有显式 allow_unsigned_debug=True 才允许无签名请求（仅本地沙箱用）。
"""
import hashlib
import hmac
import json
import os
from urllib import request

from .base import PlatformAdapter

# TODO(按官方文档核对): Ozon Seller API 域名 / 发消息路径可能随版本调整。
OZON_API_BASE = "https://api-seller.ozon.ru"
SEND_MESSAGE_PATH = "/v2/chat/send/message"


class OzonAdapter(PlatformAdapter):
    """把 Ozon 聊天消息接进统一应答链：验签 -> 解析 -> answer() -> 官方回写。"""

    channel = "ozon"

    # ---------- PlatformAdapter 契约 ----------

    def verify_signature(self, headers: dict, body: bytes) -> bool:
        secret = self.config.get("webhook_secret") or os.getenv("OZON_WEBHOOK_SECRET", "")
        low = {str(k).lower(): v for k, v in (headers or {}).items()}
        signature = low.get("x-ozon-signature", "")

        if not secret:
            # 没配密钥时默认拒绝；仅本地调试显式打开才算通过。
            return bool(self.config.get("allow_unsigned_debug", False))

        if not signature:
            return False
        expected = hmac.new(secret.encode("utf-8"), body or b"", hashlib.sha256).hexdigest()
        return hmac.compare_digest(str(signature), expected)

    def parse_message(self, payload: dict):
        """从 webhook 负载提取 (chat_id, 文本)。

        Ozon 各版本回调结构不同，这里兼容常见嵌套；无文本的系统事件返回空文本，
        由基类 handle() 按 ignored 处理，不惊动大模型。
        """
        if not isinstance(payload, dict):
            return "", ""

        msg = payload.get("message") or payload.get("data") or payload
        if isinstance(msg, list):
            msg = msg[0] if msg and isinstance(msg[0], dict) else {}
        if not isinstance(msg, dict):
            msg = {}

        text = ""
        for key in ("text", "content", "body", "message"):
            value = msg.get(key)
            if isinstance(value, str) and value.strip():
                text = value.strip()
                break

        chat_id = (payload.get("chat_id") or payload.get("chatId")
                   or msg.get("chat_id") or msg.get("chatId")
                   or msg.get("id") or "")
        # 用 chat_id 作为会话隔离键；同一买家不同聊天各自成会话，避免串单。
        return str(chat_id), text

    def send_reply(self, external_user_id: str, text: str):
        """通过 Ozon 官方 Seller API 回写消息。

        TODO(真机联调): 接口路径 / 请求字段名 / 认证头以 Ozon Seller API 当前
        官方文档为准；本实现按通用结构占位，拿到卖家授权后需核对调整。
        """
        client_id = self.config.get("client_id") or os.getenv("OZON_CLIENT_ID", "")
        api_key = self.config.get("api_key") or os.getenv("OZON_API_KEY", "")
        if not client_id or not api_key:
            raise RuntimeError(
                "缺少 Ozon 卖家授权凭据：请配置 OZON_CLIENT_ID 与 OZON_API_KEY"
            )
        if not external_user_id:
            raise RuntimeError("缺少 chat_id，无法通过 Ozon 回复客户")

        # TODO: 按官方文档核对 SEND_MESSAGE_PATH（当前为 /v2/chat/send/message）
        url = f"{OZON_API_BASE}{SEND_MESSAGE_PATH}"
        body = {"chat_id": external_user_id, "text": text}
        req = request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Client-Id": client_id,
                "Api-Key": api_key,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw else {}
