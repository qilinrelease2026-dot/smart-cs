"""WhatsApp Business Cloud API 适配器 —— 翻译 + 自动回复（官方通道版）。

能力：
1. 客户发外语（英/俄等）-> 译成中文 -> 复用本系统知识库/防幻觉/转人工应答 -> 译回客户语言。
2. 客户发语音 -> 通过 Meta 官方 API 下载媒体 -> 转写 -> 走同一条翻译应答链。
3. AI 回复带可配置标识（合规：不冒充人工）；命中转人工信号时停止 AI 抢答。
4. 只回客户主动发起的会话，不主动群发；频率限制复用租户统一逻辑。

合规铁律（与 Ozon / 独立站完全一致）：
- 只走 Meta 官方 WhatsApp Business Cloud API，不用任何"协议号 / 非官方客户端 / 逆向"。
- webhook 必须 HMAC-SHA256 验签（X-Hub-Signature-256），未配 App Secret 默认拒绝全部请求。
- 只处理客户主动发来的消息；24 小时客服窗口之外的模板消息不在本适配器范围内。
- 不模拟人工、不绕频率限制、不主动给未咨询用户发消息。

配置（全部走环境变量，无硬编码密钥）：
- WHATSAPP_APP_SECRET     : Meta App Secret，用于 webhook 验签（必填，否则验签拒绝）
- WHATSAPP_ACCESS_TOKEN   : 系统用户 / 长期 access token，用于下载媒体与发消息
- WHATSAPP_PHONE_NUMBER_ID: 发消息用的电话号码 ID
- WHATSAPP_VERIFY_TOKEN   : webhook 订阅时的自定义校验串（Meta 首次订阅 GET 握手用）

说明：Meta Cloud API 的账号/号码/权限由使用者自己在 Meta Business 后台申请，
本适配器不代申请、不代授权，也不预设任何客户凭据。
"""
import hashlib
import hmac
import os
import httpx

from .base import PlatformAdapter

def graph_base():
    import re
    version = os.getenv("WHATSAPP_GRAPH_VERSION", "")
    if not re.fullmatch(r"v[1-9][0-9]{0,2}\.[0-9]{1,2}", version):
        raise RuntimeError("请明确配置当前有效的 WHATSAPP_GRAPH_VERSION")
    return "https://graph.facebook.com/" + version

# AI 标识：多语言，默认开启；租户可用 show_ai_label 关闭（合规后果由租户自担）。
AI_LABEL = {
    "zh": "[AI 智能助手]",
    "en": "[AI Assistant]",
    "ru": "[AI-помощник]",
}

# 语音转写降级提示（转写服务未配置/失败时发给客户，引导改发文字或转人工）
VOICE_FALLBACK = {
    "zh": "我暂时无法听懂语音消息，麻烦您改用文字发送，或稍等人工同事跟进，谢谢！",
    "en": "Sorry, I can't process voice messages right now. Please type your message, or a human agent will follow up shortly.",
    "ru": "Извините, я пока не могу распознать голосовое сообщение. Пожалуйста, напишите текстом — сотрудник подключится позже.",
}


class WhatsAppAdapter(PlatformAdapter):
    """把 WhatsApp 消息接进统一应答链：验签 -> 解析 -> 翻译 -> answer -> 回译 -> 官方回写。"""

    channel = "whatsapp"

    # ---------- PlatformAdapter 契约 ----------

    def verify_signature(self, headers: dict, body: bytes) -> bool:
        secret = self.config.get("app_secret") or os.getenv("WHATSAPP_APP_SECRET", "")
        low = {str(k).lower(): v for k, v in (headers or {}).items()}
        sig = low.get("x-hub-signature-256", "")
        if not secret:
            # 无密钥默认拒绝（与 Ozon 一致）；仅本地沙箱显式放行。
            return bool(self.config.get("allow_unsigned_debug", False))
        if not sig or not sig.startswith("sha256="):
            return False
        expected = "sha256=" + hmac.new(
            secret.encode("utf-8"), body or b"", hashlib.sha256
        ).hexdigest()
        return sig.isascii() and hmac.compare_digest(sig, expected)

    def parse_message(self, payload: dict):
        """从 Meta webhook 提取 (wa_id, 文本语音标记)。

        语音消息返回文本 "__VOICE__:<media_id>"，由 handle() 识别后下载转写。
        无文本的系统事件（已读回执等）返回空文本，交给基类按 ignored 处理。
        """
        if not isinstance(payload, dict):
            return "", ""
        entries = payload.get("entry") or []
        for entry in entries:
            for change in (entry.get("changes") or []):
                value = change.get("value") or {}
                messages = value.get("messages") or []
                contacts = value.get("contacts") or []
                contact_name = ""
                if contacts and isinstance(contacts[0], dict):
                    contact_name = (contacts[0].get("profile") or {}).get("name", "")
                for msg in messages:
                    if not isinstance(msg, dict):
                        continue
                    wa_id = str(msg.get("from", ""))
                    mtype = msg.get("type", "")
                    if mtype == "text":
                        text = (msg.get("text") or {}).get("body", "")
                        return wa_id, (text or "").strip()
                    if mtype in ("audio", "voice") or (mtype == "document" and
                                                       str((msg.get("document") or {}).get("mime_type", "")).startswith("audio/")):
                        payload_audio = msg.get("audio") or msg.get("voice") or msg.get("document") or {}
                        media_id = str(payload_audio.get("id", ""))
                        if media_id:
                            # 附带联系人姓名，仅用于日志/人工识别，不进 AI prompt（防注入）
                            return wa_id, f"__VOICE__:{media_id}"
                    # 其他类型（图片/视频/位置/按钮）暂不处理，回执类消息不惊动大模型
        return "", ""

    def send_reply(self, external_user_id: str, text: str, *, inbound=None):
        """通过 Meta Cloud API 回发文本消息。缺凭据直接报错，不假装成功。"""
        token = self.config.get("access_token") or os.getenv("WHATSAPP_ACCESS_TOKEN", "")
        phone_id = self.config.get("phone_number_id") or os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
        if not token or not phone_id:
            raise RuntimeError(
                "缺少 WhatsApp 官方凭据：请配置 WHATSAPP_ACCESS_TOKEN 与 WHATSAPP_PHONE_NUMBER_ID"
            )
        import time
        if (not inbound or inbound.state != "received" or inbound.phone_id != phone_id
                or inbound.contact != external_user_id or inbound.tenant_id != self.tenant.id
                or self.tenant.slug != os.getenv("WHATSAPP_TENANT_SLUG")
                or self.tenant.status != "active"
                or os.getenv("WHATSAPP_SEND_MODE") not in ("manual", "auto")
                or not 0 <= time.time() - inbound.inbound_at < 86400):
            raise RuntimeError("缺少有效来信或回复授权")
        url = f"{graph_base()}/{phone_id}/messages"
        body = {
            "messaging_product": "whatsapp",
            "to": external_user_id,
            "type": "text",
            "text": {"body": text},
        }
        response = httpx.post(url, json=body, headers={"Authorization": f"Bearer {token}"},
                              timeout=15, follow_redirects=False)
        response.raise_for_status()
        return response.json()

    # ---------- 语音下载 + 转写 ----------

    def _download_media(self, media_id: str) -> tuple:
        """从 Meta 官方 API 下载语音，返回 (bytes, mime_type)。失败抛异常。"""
        token = self.config.get("access_token") or os.getenv("WHATSAPP_ACCESS_TOKEN", "")
        if not token:
            raise RuntimeError("缺少 WHATSAPP_ACCESS_TOKEN，无法下载语音")
        headers = {"Authorization": f"Bearer {token}"}
        phone = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
        lookup = httpx.get(f"{graph_base()}/{media_id}", params={"phone_number_id": phone},
                           headers=headers, timeout=15, follow_redirects=False)
        lookup.raise_for_status()
        meta = lookup.json()
        url = httpx.URL(meta["url"])
        if (url.scheme != "https" or url.port not in (443, None) or url.userinfo
                or url.host not in {"lookaside.fbsbx.com", "lookaside.facebook.com", "graph.facebook.com"}):
            raise RuntimeError("不受信任的媒体地址")
        data = bytearray()
        with httpx.stream("GET", url, headers=headers, timeout=30, follow_redirects=False) as resp:
            resp.raise_for_status()
            for chunk in resp.iter_bytes():
                if len(data) + len(chunk) > 16 * 1024 * 1024:
                    raise RuntimeError("媒体文件过大")
                data.extend(chunk)
        return bytes(data), meta.get("mime_type", "audio/ogg")

    def _transcribe(self, audio_bytes: bytes, mime_type: str, lang: str = "") -> str:
        """把语音转写成文字。

        默认用智谱 GLM 的音频理解能力（若环境配了 ASR 端点则优先用端点）。
        没有可用转写通道时返回空串，由 handle() 发 VOICE_FALLBACK，绝不假装听懂。
        """
        endpoint = os.getenv("WHATSAPP_ASR_ENDPOINT", "")
        api_key = os.getenv("WHATSAPP_ASR_KEY", "")
        if not endpoint or not api_key or httpx.URL(endpoint).scheme != "https":
            return ""
        ext = "ogg"
        if "mp4" in mime_type or "m4a" in mime_type:
            ext = "m4a"
        elif "wav" in mime_type:
            ext = "wav"
        elif "mpeg" in mime_type or "mp3" in mime_type:
            ext = "mp3"
        response = httpx.post(endpoint, headers={"Authorization": f"Bearer {api_key}"},
                              data={"language": lang} if lang else {},
                              files={"file": (f"voice.{ext}", audio_bytes, mime_type)},
                              timeout=60, follow_redirects=False)
        response.raise_for_status()
        data = response.json()
        text = (data.get("text") or data.get("transcript") or "")
        if isinstance(text, dict):
            text = text.get("text", "")
        return str(text).strip()

    def handle(self, *args, **kwargs):
        # The base implementation does not enforce inbox or replay checks.
        raise RuntimeError("Use the signed WhatsApp inbox endpoint")

    def draft(self, conv, text, media_id):
        """Only invoked in opt-in automatic mode. A draft never sends a message."""
        from translate import detect_lang, to_chinese, from_chinese
        from llm import answer
        if media_id:
            if not os.getenv("WHATSAPP_ASR_KEY") or not os.getenv("WHATSAPP_ASR_ENDPOINT"):
                return self._with_label(VOICE_FALLBACK["en"], "en"), [], "human"
            audio, mime = self._download_media(media_id)
            text = self._transcribe(audio, mime).strip()
            if not text:
                return self._with_label(VOICE_FALLBACK["en"], "en"), [], "human"
        lang = detect_lang(text)
        chinese, translated = to_chinese(text, lang)
        if lang != "zh" and not translated:
            raise RuntimeError("来信翻译失败")
        reply, sources, _, status, _ = answer(self.db, self.tenant, chinese, conv.id)
        local, translated = from_chinese(reply, lang)
        if lang != "zh" and not translated:
            raise RuntimeError("回复翻译失败")
        return self._with_label(local, lang), sources, status

    def _with_label(self, text: str, lang: str) -> str:
        """按租户配置给 AI 回复加标识（合规：明示 AI，不冒充人工）。

        注意 None 与 main.py 保持一致视为 True（默认开启）——历史数据里有
        show_ai_label=None 的老租户，绝不能因此漏标（海外 EU AI Act 硬性要求）。
        只有显式 False 才允许关闭。
        """
        flag = getattr(self.tenant, "show_ai_label", True)
        if flag is False:  # 仅显式 False 关闭；None/缺失一律视为开启
            return text
        label = AI_LABEL.get(lang, AI_LABEL["en"])
        return f"{label} {text}"
