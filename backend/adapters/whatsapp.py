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
import json
import os
from urllib import request, error

from .base import PlatformAdapter

META_GRAPH_BASE = "https://graph.facebook.com/v21.0"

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
        return hmac.compare_digest(str(sig), expected)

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

    def send_reply(self, external_user_id: str, text: str):
        """通过 Meta Cloud API 回发文本消息。缺凭据直接报错，不假装成功。"""
        token = self.config.get("access_token") or os.getenv("WHATSAPP_ACCESS_TOKEN", "")
        phone_id = self.config.get("phone_number_id") or os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
        if not token or not phone_id:
            raise RuntimeError(
                "缺少 WhatsApp 官方凭据：请配置 WHATSAPP_ACCESS_TOKEN 与 WHATSAPP_PHONE_NUMBER_ID"
            )
        if not external_user_id:
            raise RuntimeError("缺少 wa_id，无法通过 WhatsApp 回复客户")
        url = f"{META_GRAPH_BASE}/{phone_id}/messages"
        body = {
            "messaging_product": "whatsapp",
            "to": external_user_id,
            "type": "text",
            "text": {"body": text},
        }
        req = request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw else {}

    # ---------- 语音下载 + 转写 ----------

    def _download_media(self, media_id: str) -> tuple:
        """从 Meta 官方 API 下载语音，返回 (bytes, mime_type)。失败抛异常。"""
        token = self.config.get("access_token") or os.getenv("WHATSAPP_ACCESS_TOKEN", "")
        if not token:
            raise RuntimeError("缺少 WHATSAPP_ACCESS_TOKEN，无法下载语音")
        # 第一步：拿 media_id 换临时下载 URL
        req1 = request.Request(
            f"{META_GRAPH_BASE}/{media_id}",
            headers={"Authorization": f"Bearer {token}"},
            method="GET",
        )
        with request.urlopen(req1, timeout=15) as resp:
            meta = json.loads(resp.read().decode("utf-8", errors="replace"))
        url = meta.get("url", "")
        if not url:
            raise RuntimeError("Meta 未返回媒体下载地址")
        # 第二步：下载二进制（临时 URL 也需带 token）
        req2 = request.Request(url, headers={"Authorization": f"Bearer {token}"}, method="GET")
        with request.urlopen(req2, timeout=30) as resp:
            data = resp.read()
        return data, meta.get("mime_type", "audio/ogg")

    def _transcribe(self, audio_bytes: bytes, mime_type: str, lang: str = "") -> str:
        """把语音转写成文字。

        默认用智谱 GLM 的音频理解能力（若环境配了 ASR 端点则优先用端点）。
        没有可用转写通道时返回空串，由 handle() 发 VOICE_FALLBACK，绝不假装听懂。
        """
        endpoint = os.getenv("WHATSAPP_ASR_ENDPOINT", "")
        api_key = os.getenv("WHATSAPP_ASR_KEY", "") or os.getenv("ZHIPUAI_API_KEY", "")
        if not endpoint or not api_key:
            return ""
        ext = "ogg"
        if "mp4" in mime_type or "m4a" in mime_type:
            ext = "m4a"
        elif "wav" in mime_type:
            ext = "wav"
        elif "mpeg" in mime_type or "mp3" in mime_type:
            ext = "mp3"
        boundary = "----smartcsBound"
        hint = {"zh": "Chinese", "en": "English", "ru": "Russian"}.get(lang, "")
        # 构造 multipart/form-data（标准库手写，避免新增依赖）
        parts = []
        if hint:
            parts.append(
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"language\"\r\n\r\n{hint}\r\n".encode()
            )
        parts.append(
            (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
             f"filename=\"voice.{ext}\"\r\nContent-Type: {mime_type}\r\n\r\n").encode()
            + audio_bytes + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode())
        body = b"".join(parts)
        req = request.Request(
            endpoint,
            data=body,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            method="POST",
        )
        with request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        text = (data.get("text") or data.get("transcript") or "")
        if isinstance(text, dict):
            text = text.get("text", "")
        return str(text).strip()

    # ---------- override 主流程：插入翻译两端 + 语音转写 ----------

    def handle(self, payload: dict, headers: dict = None, body: bytes = b""):
        """验签 -> 解析 -> (语音转写) -> 译中 -> answer -> 回译 -> 官方回写。

        复刻基类模板方法并在两端插入翻译；限流/会话/转人工/AI 标识逻辑保持一致。
        """
        from translate import detect_lang, to_chinese, from_chinese
        from main import Conversation, Message, answer, check_rate
        from urllib.error import URLError, HTTPError

        if headers is not None and not self.verify_signature(headers, body):
            return {"ok": False, "error": "签名校验失败"}

        wa_id, text = self.parse_message(payload)
        if not wa_id:
            return {"ok": True, "ignored": True}

        is_voice = text.startswith("__VOICE__:")
        src_lang = "zh"
        translated_in = False

        if is_voice:
            media_id = text.split(":", 1)[1]
            try:
                audio_bytes, mime = self._download_media(media_id)
                # 语音先用默认 en 猜方向；转写文本拿到后再精确检测
                transcript = self._transcribe(audio_bytes, mime, "")
                if not transcript:
                    # 转写不可用：发多语言降级提示，不惊动大模型、不假装听懂
                    fallback = VOICE_FALLBACK.get("en")
                    self.send_reply(wa_id, f"{AI_LABEL['en']} {fallback}")
                    return {"ok": True, "voice_fallback": True, "reply": fallback}
                text = transcript.strip()
            except (HTTPError, URLError, RuntimeError, ValueError, OSError) as exc:
                # Meta 媒体下载失败：只记类型，不记 URL/token
                import logging
                logging.getLogger(__name__).warning("voice download failed: %s", type(exc).__name__)
                fallback = VOICE_FALLBACK.get("en")
                self.send_reply(wa_id, f"{AI_LABEL['en']} {fallback}")
                return {"ok": True, "voice_fallback": True, "reply": fallback}

        if not text or not text.strip():
            return {"ok": True, "ignored": True}

        # 客户原文 -> 中文（喂给知识库/answer）
        src_lang = detect_lang(text)
        cn_text, translated_in = to_chinese(text, src_lang)

        if not check_rate(self.db,
                          f"{self.channel}:{self.tenant.id}:{wa_id}",
                          self.tenant.rate_limit_per_min):
            return {"ok": False, "error": "触发频率限制"}

        conv = self.db.query(Conversation).filter(
            Conversation.tenant_id == self.tenant.id,
            Conversation.visitor_id == wa_id,
            Conversation.channel == self.channel,
            Conversation.status != "closed",
        ).order_by(Conversation.updated_at.desc()).first()
        if not conv:
            conv = Conversation(tenant_id=self.tenant.id, visitor_id=wa_id,
                                channel=self.channel)
            self.db.add(conv)
            self.db.flush()

        if conv.status == "human":
            reply = self.tenant.fallback or "已为您转接人工客服，人工同事会尽快回复您。"
            local, _ = from_chinese(reply, src_lang)
            self.send_reply(wa_id, self._with_label(local, src_lang))
            return {"ok": True, "handoff": True, "reply": local}

        # 存原文（便于人工查看客户到底说了什么），但用译文调用 answer
        self.db.add(Message(conversation_id=conv.id, role="user", content=text.strip()))
        self.db.flush()
        reply_cn, source_ids, handoff, status, reason = answer(
            self.db, self.tenant, cn_text, conv.id
        )
        self.db.add(Message(conversation_id=conv.id, role="assistant", content=reply_cn,
                            source_ids=",".join(map(str, source_ids))))
        conv.status = status
        self.db.commit()

        # 中文回复 -> 客户语言
        local, translated_out = from_chinese(reply_cn, src_lang)
        final = self._with_label(local, src_lang)
        self.send_reply(wa_id, final)
        return {
            "ok": True, "handoff": handoff, "reply": local,
            "lang": src_lang, "translated_in": translated_in,
            "translated_out": translated_out,
        }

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
