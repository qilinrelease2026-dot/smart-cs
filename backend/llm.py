"""AI 应答引擎：知识召回 + 智谱 GLM。

设计原则：
1. 先召回知识，再让 LLM 只基于知识作答 —— 杜绝胡编乱造。
2. 没有配置 API Key 时自动降级为模板答案，保证产品开箱即用。
3. 命中不了 / 客户喊转人工时，走兜底话术，人工接管。
"""
import logging
import os
import random
import re
import threading
import time

import httpx
from sqlalchemy.orm import Session

from db import Knowledge, Message, Order, Tenant
from actions import try_address_change

ZHIPU_API_KEY = os.getenv("ZHIPUAI_API_KEY", "")
ZHIPU_API_BASE = "https://open.bigmodel.cn/api/paas/v4"
LLM_MODEL = os.getenv("LLM_MODEL", "glm-4-flash")
# 免费档 GLM 有 QPS 硬限（实测 20 并发全过、30 并发起掉 429），光靠重试扛不住。
# 全局最小发出间隔：把并发请求均匀铺开，避免瞬时挤爆被限流。
# 只控制"发出节奏"，不限制在途数量，慢请求不会串行拖垮其他访客。
# 注意：这是进程内节流，多进程/多机部署需换 Redis 令牌桶。
ZHIPU_MIN_INTERVAL = float(os.getenv("ZHIPU_MIN_INTERVAL", "0.25"))
_throttle_lock = threading.Lock()
_last_emit = 0.0


def _throttle():
    global _last_emit
    with _throttle_lock:
        now = time.monotonic()
        wait = ZHIPU_MIN_INTERVAL - (now - _last_emit)
        if wait > 0:
            time.sleep(wait)
        _last_emit = time.monotonic()

STOP = set("的了吗呢啊吧呀哦嗯请问一下我想这个那个什么怎么如何是否吗呀")
# 疑问词二元组不是"问题真的被命中"的证据，必须滤掉，
# 否则「今天天气怎么样」会因为一个「怎么」命中所有带「怎么」的 FAQ。
QUERY_STOP_BIGRAMS = {
    "怎么", "什么", "如何", "是否", "可以", "多少", "能否", "请问",
    "为什么", "哪个", "哪里", "有没有", "一下", "这个", "那个",
}
logger = logging.getLogger(__name__)


class ZhipuError(Exception):
    """对外只承载可安全落日志的信息（状态码/异常类型），绝不携带 Key 或响应体。"""


# —— 合规转人工信号（对标 GB/T 47746—2026《顾客联络服务 人工与智能客户服务协同要求》）——
# 国标要求：客户明确要求、问题复杂/低频、知识库无明确答案、涉人身财产安全、
# 多次来访且明显不满、老年人/未成年人、情绪激动扬言极端行为时，应优先转人工。
# 下面按「关键词命中即转」实现可直接落地的几类；其余（情绪深度感知）留给后续模型。
# 中文 + 英文 + 俄文，覆盖海外买家明确要求人工的说法。
# 英文只收"明确要真人"的短语，不收 help 这类会误伤的词。
HANDOFF_KEYWORDS = (
    "转人工", "人工客服", "真人", "找人工", "人工服务",
    "human agent", "real person", "talk to a person", "speak to a human",
    "live agent", "customer service agent", "let me talk to someone",
    "человек", "оператор", "живой сотрудник", "позовите оператора",
)
COMPLAINT_KEYWORDS = (
    "投诉", "举报", "曝光", "差评", "骗人", "骗子", "欺诈", "虚假",
    "消协", "12315", "工信部", "律师函", "起诉", "退款不到账", "我要告",
    "complaint", "scam", "fraud", "refund dispute",
    "жалоба", "мошенник", "обман",
)
RISK_KEYWORDS = (
    "人身安全", "财产安全", "泄露隐私", "信息泄露", "被盗", "盗刷",
    "自残", "自杀", "极端行为", "报警", "警方", "中毒", "过敏",
)
ELDER_KEYWORDS = ("老年人", "老人不会", "我年纪大", "看不清字")
MINOR_KEYWORDS = ("未成年人", "我是小孩", "我今年十几岁", "学生党买")
URGENT_KEYWORDS = ("超时", "等太久", "半天没回复", "急用", "很着急", "加急")

# —— 情绪激动识别（对标国标「情绪激动扬言极端行为应优先转人工」）——
# 只收明确带攻击性/极端否定的表达，避免"不好/不太满意/退一步"这类误伤正常咨询。
# 三语覆盖：中文 + 英文 + 俄文，与海外买家语种一致。
ANGER_KEYWORDS = (
    # 中文：极端否定 / 侮辱 / 情绪失控
    "气死我了", "气死", "太气人", "我很生气", "很生气", "好生气", "真生气",
    "什么破", "破东西", "烂透了", "垃圾东西",
    "什么垃圾", "你们垃圾", "无赖", "流氓", "狗屁", "见鬼", "疯了吧", "搞什么鬼",
    "忍无可忍", "受够了", "再也不买", "我要曝光", "等着瞧",
    # 英文
    "furious", "outrageous", "ridiculous", "unacceptable", "disgusting",
    "scam", "fraud", "what a joke", "never buying", "worst ever", "sue you",
    "you idiots", "ridiculous service",
    # 俄文
    "возмутительно", "мошенники", "обман", "ужас",
    "ни за что", "позор", "хамство",
)
# 误伤护栏：这些词出现时，即便句子里有情绪词也先不转（多为咨询/转述/否定式）
ANGER_GUARD = (
    "不垃圾", "不是垃圾", "不烂", "别生气", "不用生气", "不要生气", "开玩笑", "哈哈",
    "不是说", "听说过", "别人说", "不代表", "don't worry", "just kidding", "not angry",
)


# 全大写怒吼必须搭配负面词才转——否则 "API TOKEN EXPIRED" 这类技术/system 消息会被误判。
UPPER_ANGER_WORDS = (
    "terrible", "awful", "ridiculous", "unacceptable", "furious", "outrageous",
    "disgusting", "useless", "worst", "horrible", "scam", "fraud", "joke",
    "angry", "upset", "stupid", "idiots", "sue", "refund", "never", "disappointed",
    "fed up", "unhappy", "bad service", "poor service",
)


def _emotional_intensity(query: str) -> bool:
    """识别强烈的情绪信号：连续感叹号、整句英文大写怒吼。

    注意：传入的必须是**原始未 lower** 的文本，否则大写检测恒失效。
    问号不作为情绪信号——"WHERE IS MY ORDER???" 是正常催单，不是发怒。
    """
    s = (query or "").strip()
    # 连续 3 个及以上感叹号（中英文）—— 正常咨询极少这样写
    if re.search(r"[!！]{3,}", s):
        return True
    # 纯英文陈述句且全大写怒吼（如 "THIS IS RIDICULOUS"）。
    # 三重护栏防误伤：①带问号=正常催单 ②全大写 ③必须命中负面词。
    # 这样 "API TOKEN EXPIRED"（技术陈述）不会被当情绪。
    if "?" in s or "？" in s:
        return False
    letters = re.findall(r"[A-Za-z]", s)
    words = re.findall(r"[A-Za-z]+", s)
    if (len(letters) >= 10 and len(words) >= 2
            and sum(c.isupper() for c in letters) / len(letters) >= 0.8
            and any(w in s.lower() for w in UPPER_ANGER_WORDS)):
        return True
    return False


def handoff_reason(query: str) -> str:
    """返回触发转人工的原因；空串表示不需要转。"""
    raw = (query or "").strip()
    q = raw.lower()
    for label, words in (
        ("明确要求人工", HANDOFF_KEYWORDS),
        ("投诉/维权意向", COMPLAINT_KEYWORDS),
        ("人身财产安全/风险", RISK_KEYWORDS),
        ("老年客户", ELDER_KEYWORDS),
        ("未成年客户", MINOR_KEYWORDS),
        ("客户催促/超时", URGENT_KEYWORDS),
    ):
        if any(w in q for w in words):
            return label
    # 情绪激动：命中情绪词且无护栏词，或有强标点/大写信号。
    # 放在最后，避免"我要投诉你们这些骗子"被优先标成情绪而非投诉。
    guard_hit = any(g in q for g in ANGER_GUARD)
    if not guard_hit:
        angry_word = any(w.strip() in q for w in ANGER_KEYWORDS)
        if angry_word or _emotional_intensity(raw):
            return "客户情绪激动"
    return ""


def _content_bigrams(text: str):
    """提取有实义的中文二元组。"""
    han = re.sub(r"[^一-龥]", "", (text or "").lower())
    return {han[i:i + 2] for i in range(len(han) - 1)} - QUERY_STOP_BIGRAMS


def _tokens(text: str):
    """中文按单字 + 二元组，英文按词切分 —— 零依赖的轻量召回。"""
    text = (text or "").lower()
    words = set(re.findall(r"[a-z0-9]+", text))
    han = re.sub(r"[^一-龥]", "", text)
    chars = set(han) - STOP
    bigrams = {han[i:i + 2] for i in range(len(han) - 1)}
    return words | chars | bigrams


def retrieve(db: Session, tenant_id: int, query: str, top_k: int = 4):
    """从该租户知识库里召回最相关的若干条。tenant_id 强制隔离。"""
    items = db.query(Knowledge).filter(
        Knowledge.tenant_id == tenant_id,
        Knowledge.enabled == True,
    ).all()
    if not items:
        return [], ""

    q = _tokens(query)
    qb = _content_bigrams(query)
    scored = []
    for item in items:
        k = _tokens(item.question + " " + item.category + " " + item.answer)
        if not q or not k:
            continue
        # 硬门槛：问句必须有实义二元组交集，单字碰巧重合不算命中。
        # 查询全是疑问词/英文时 qb 为空，跳过门槛，退回原评分。
        item_qb = _content_bigrams(item.question)
        if qb and not (qb & item_qb):
            continue
        score = len(q & k) / (len(q) ** 0.5)
        score += len(qb & item_qb) * 2.0  # 实义问句命中额外加权
        if score > 0:
            scored.append((score, item))

    scored.sort(key=lambda x: x[0], reverse=True)
    top = scored[:top_k]
    context = "\n".join(
        f"[{i + 1}] 问：{it.question}\n    答：{it.answer}"
        for i, (_, it) in enumerate(top)
    )
    return [it for _, it in top], context


# "我这一单"的强意图词——出现这些才认为买家在问自己订单的进度，
# 未匹配到订单时必须引导报单号，绝不能拿通用发货规则冒充具体物流。
OWN_ORDER_PATTERNS = (
    "我那单", "我的单", "我的订单", "我这个单", "我买的", "我拍的",
    "单子", "查单", "查一下单", "运单", "到哪了", "什么时候到",
    "什么时候发货", "我的快递", "签收了吗", "改地址", "改我那个",
)


def match_order(db: Session, tenant_id: int, query: str,
                order_no: str = "", customer_ref: str = ""):
    """从买家问题里认出订单：优先用挂件显式传来的订单号/买家标识，
    其次从消息文本里按识别规则抽取订单号或客户提供的 11 位手机号。
    强制 tenant_id 隔离，绝不跨店串单。
    返回 (Order|None, is_own_order 是否在问"我这一单")。"""
    q = query or ""
    # 显式传入的精确匹配（挂件可把当前登录买家的订单号带上来）
    if order_no:
        o = db.query(Order).filter(Order.tenant_id == tenant_id,
                                   Order.order_no == order_no.strip()).first()
        if o:
            return o, True
    if customer_ref:
        o = db.query(Order).filter(Order.tenant_id == tenant_id,
                                   Order.customer_ref == customer_ref.strip()).order_by(
            Order.created_at.desc()).first()
        if o:
            return o, True
    # 文本里出现的订单号：字母+数字编号。不用 \b——中文也算 \w，会让
    # "订单SO123456" 这种紧贴中文的单号匹配失败。改用宽松匹配，逐个查库验证：
    # 查库本身就是最严校验，误匹配也查不到，不会串单。
    for cand in re.findall(r"[A-Za-z]{1,4}\d{6,28}", q):
        o = db.query(Order).filter(Order.tenant_id == tenant_id,
                                   Order.order_no == cand).first()
        if o:
            return o, True
    # 文本里出现的手机号（同样不用 \b，兼容紧贴中文）
    for cand in re.findall(r"1\d{10}", q):
        o = db.query(Order).filter(Order.tenant_id == tenant_id,
                                   Order.customer_ref == cand).order_by(
            Order.created_at.desc()).first()
        if o:
            return o, True
    # 没匹配到订单：区分"在问自己这一单"和泛指发货规则。
    # 只有强意图词才算 is_own_order，触发"请报订单号"引导，绝不编造单号。
    is_own = any(w in q for w in OWN_ORDER_PATTERNS)
    return None, is_own


def _order_context(order) -> str:
    """把订单拼成给 LLM 的事实上下文，绝不写推测值。"""
    if not order:
        return ""
    lines = [
        "【该买家订单（真实数据，只准据此回答，不得编造）】",
        f"订单号：{order.order_no}",
        f"买家称呼：{order.customer_name or '客户'}",
        f"商品：{order.items}",
        f"订单状态：{order.status or '未标注'}",
    ]
    for label, val in (("金额", order.amount), ("快递公司", order.logistics),
                       ("运单号", order.tracking_no), ("下单时间", order.placed_at),
                       ("备注", order.note)):
        if val:
            lines.append(f"{label}：{val}")
    return "\n".join(lines)


def _order_fallback(order) -> str:
    """无 LLM Key 时的订单答复：把真实字段拼成人话，不照抄 FAQ。"""
    name = (order.customer_name or "").rstrip("先生女士")
    who = (order.customer_name or "您好")
    parts = [f"{who}，帮您查到订单 {order.order_no}（{order.items}）："]
    if order.status:
        parts.append(f"目前状态是【{order.status}】。")
    if order.logistics and order.tracking_no:
        parts.append(f"{order.logistics}运单号 {order.tracking_no}，可在官网跟踪。")
    elif order.status and "待发货" in order.status:
        parts.append("我们正在备货，会尽快安排发出，发出后第一时间把单号发您。")
    elif order.note:
        parts.append(order.note)
    parts.append("还需要我帮您做点别的吗？")
    return "".join(parts)


def _fallback_answer(query: str, top, tenant: Tenant, order=None, is_own_order=False):
    """无 LLM Key / 调用失败时的降级：订单优先，其次命中知识，最后兜底。"""
    if order:
        return _order_fallback(order), []
    if is_own_order:
        # 问自己这单但没匹配到：绝不拿通用发货规则冒充具体物流，一律引导报单号
        return "为了帮您查到准确进度，麻烦把订单号发我一下（在下单短信或订单详情里能找到），我马上帮您查。", []
    if not top:
        return tenant.fallback or "抱歉，我暂时无法回答，正在为您转接人工客服。", []
    best = top[0]
    # 轻微拟人化：加称呼与引导，不照抄也可读
    text = f"{best.answer} 请问还有什么可以帮您的吗？"
    return text, [best.id]


def _call_zhipu(tenant: Tenant, query: str, context: str, history: list,
                order_context: str = ""):
    system = (
        f"你是「{tenant.name}」店铺的在线客服，名字叫{tenant.agent_name or '小助手'}。"
        "你在跟真实买家聊天，像一个熟悉本店业务、耐心又利落的真人客服，"
        "而不是冷冰冰的问答机器。\n\n"
        "【怎么回答】\n"
        "1. 用自然口语、亲切但不油腻；可适当用语气词和简短寒暄，别每句都像机器人。\n"
        "2. 先直接回应买家的问题，别绕弯子；必要时顺着问一句引导下一步"
        "（如「还需要帮您安排别的吗？」），但别连珠炮式追问。\n"
        "3. 买家问订单/物流/发货进度时，优先依据下面的【该买家订单】如实回答，"
        "带上真实的状态、快递和单号；订单里没有的信息绝不编造，"
        "可以说「这个我帮您确认一下」或引导报订单号。\n"
        "4. 一般知识问题依据【知识库】回答，禁止编造知识库里没有的价格、承诺或规则。\n"
        "5. 若知识库和订单都不足以回答，只回复一句：「抱歉，这个问题我需要转接人工客服为您处理。」\n"
        "6. 【禁止假办事】你无权修改任何订单信息（地址/手机号/商品/金额）。"
        "买家说『改成XX地址』『帮我改地址』时，绝不能说『已改好/已更新/已安排』——"
        "真正改地址由系统动作执行，只有系统明确改成功才会发确认；"
        "你只回复『好的，请把新地址和下单手机号发我核验后为您修改』，或引导转人工。\n"
        "7. 回复控制在 3 句以内，不要用 Markdown，不要输出分析过程，不要自称 AI 或机器人。\n\n"
        f"【知识库】\n{context or '（暂无知识库内容）'}\n\n"
        f"{order_context}"
    )
    messages = [{"role": "system", "content": system}]
    for role, content in history[-6:]:
        messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": query})

    payload = {"model": LLM_MODEL, "messages": messages, "temperature": 0.3}
    # 免费档 GLM 有 QPS 限额，并发咨询会撞 429；对可恢复错误做有上限的退避重试，
    # 避免本该由 AI 回答的咨询掉进模板兜底（那是"假智能"，卖点上不能忍）。
    # 只重试 429 / 5xx / 网络抖动，4xx 参数错误重试无意义，立即失败。
    with httpx.Client(timeout=20) as client:
        for attempt in range(3):
            _throttle()  # 每次发出都过节流，重试也一样，避免重试潮再次撞限流
            try:
                resp = client.post(
                    f"{ZHIPU_API_BASE}/chat/completions",
                    headers={"Authorization": f"Bearer {ZHIPU_API_KEY}"},
                    json=payload,
                )
                resp.raise_for_status()
                data = resp.json()
                return data["choices"][0]["message"]["content"].strip()
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code
                if code in (429, 500, 502, 503, 504) and attempt < 2:
                    # 抖动打散同步重试潮：多个请求同时撞限流时，别整齐划一地一起重试
                    time.sleep(0.8 * (attempt + 1) + random.uniform(0, 0.5))
                    continue
                # 只暴露状态码，不碰 Key / 响应体，避免日志泄密
                raise ZhipuError(f"HTTP {code}") from exc
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                if attempt < 2:
                    time.sleep(0.4 * (attempt + 1))
                    continue
                raise ZhipuError(type(exc).__name__) from exc


def _is_apology(text: str) -> bool:
    return "抱歉" in (text or "") or "转接人工" in (text or "") or "转人工" in (text or "")


# 价格类问题：知识库没明确报价时绝不允许 LLM 编数字（编价会坑死卖家，比死板严重得多）
PRICE_PATTERNS = ("多少钱", "什么价", "价格", "价钱", "报价", "几块", "几个钱", "售价", "卖多少")


def _is_price_question(query: str) -> bool:
    q = (query or "").lower()
    return any(w in q for w in PRICE_PATTERNS)


def _context_has_price(context: str) -> bool:
    """知识库命中内容里是否有明确价格数字（含元/块/¥/数字+货币语境）。"""
    if not context:
        return False
    return bool(re.search(r"(\d+(?:\.\d+)?\s*(元|块|块钱|rmb|¥)|[¥￥]\s*\d+)",
                          context, re.I))


def _is_price_hallucination(text: str) -> bool:
    """答复里是否出现了具体价格数字——用于兜底检测。"""
    return bool(re.search(r"(\d+(?:\.\d+)?\s*(元|块|块钱|rmb|¥)|[¥￥]\s*\d+)",
                          text or "", re.I))


def answer(db: Session, tenant: Tenant, query: str, conversation_id: int,
           already_human: bool = False, order_no: str = "", customer_ref: str = ""):
    """返回 (答复文本, 命中知识 id 列表, 是否需要转人工, 会话状态, 转人工原因)。

    already_human=True 表示会话已被人工接管，AI 必须闭嘴，不许再抢答。
    order_no / customer_ref 由挂件显式带来，用于精确匹配该买家的订单。
    """
    if already_human:
        text = tenant.fallback or "已为您转接人工客服，人工同事会尽快回复您。"
        return text, [], True, "human", "人工已接管"

    top, context = retrieve(db, tenant.id, query)
    # Public visitor identifiers and message text do not authenticate order ownership.
    # Until a verified merchant identity integration exists, fail closed for all channels.
    if order_no or customer_ref or any(w in query for w in OWN_ORDER_PATTERNS) or re.search(r"[A-Za-z]{1,4}\d{6,28}|1\d{10}|改地址|收货地址|change.*address|track.*order|my order", query, re.I):
        return "订单查询或修改须由人工客服验证身份后协助。", [], True, "human", "订单身份验证"
    order, is_own_order = None, False
    order_context = _order_context(order)
    history = [
        (m.role, m.content)
        for m in db.query(Message)
        .filter(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.asc())
        .all()
    ]

    # 能办事闭环①：改收货地址。写操作，安全红线在 actions.py 里校验
    # （登录买家标识匹配 + 待发货状态 + 留痕）。handled 时直接返回，不走 LLM。
    handled, act_text, act_handoff, act_reason = try_address_change(
        db, tenant, order, query, customer_ref, history)
    if handled:
        if act_handoff:
            return act_text, [], True, "human", act_reason
        return act_text, [], False, "bot", ""

    # 防编造铁律①：问"我这一单"但没匹配到订单 → 引导报单号，不让 LLM 编物流
    # 防编造铁律②：问价格但知识库没有明确报价 → 兜底转人工，不让 LLM 编价格数字
    price_no_fact = _is_price_question(query) and not _context_has_price(context) and not order
    if is_own_order and not order:
        text, source_ids = _fallback_answer(query, top, tenant, None, True)
    elif price_no_fact:
        text, source_ids = _fallback_answer(query, [], tenant, None, False)
    elif ZHIPU_API_KEY:
        try:
            text = _call_zhipu(tenant, query, context, history, order_context)
            source_ids = [it.id for it in top]
        except Exception as exc:
            # ZhipuError 只装状态码/异常类型；其余异常只记类名。绝不记 Key / 响应体。
            detail = str(exc) if isinstance(exc, ZhipuError) else type(exc).__name__
            logger.warning("智谱调用失败，降级为知识召回：%s", detail)
            text, source_ids = _fallback_answer(query, top, tenant, order, is_own_order)
    else:
        text, source_ids = _fallback_answer(query, top, tenant, order, is_own_order)

    reason = handoff_reason(query)
    handoff = bool(reason)
    # 兜底话术一旦出现就立刻转人工，别让客户干等。
    # 判据用"答复本身是不是兜底/道歉"，而不是"top 有没有命中"——
    # 因为"你们公司团建去哪"会因"你们"误命中 FAQ，但答复仍是兜底，必须转。
    # 价格无依据走兜底也属于这种情况，一并覆盖。
    if (not order) and _is_apology(text):
        handoff = True
        reason = reason or ("价格信息缺失" if price_no_fact else "知识库无明确答案")
    else:
        # 有命中但 LLM 连续说答不上来：阈值 N 意味着第 N 次就转，不是第 N+1 次
        need_prev = max(0, (tenant.handoff_threshold or 2) - 1)
        recent_bot = ([c for r, c in history if r == "assistant"][-need_prev:]
                      if need_prev else [])
        if len(recent_bot) == need_prev and all(_is_apology(c) for c in recent_bot):
            handoff = True
            reason = reason or "连续多次未能解答"

    if handoff:
        text = tenant.fallback or "正在为您转接人工客服，请稍候。"
        source_ids = []  # 兜底话术不许冒充知识命中
        conversation_status = "human"
    else:
        conversation_status = "bot"

    return text, source_ids, handoff, conversation_status, reason
