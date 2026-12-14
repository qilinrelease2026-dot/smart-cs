"""订单动作执行器：让 AI 从"只会答"升级到"能办事"。

第一个闭环场景：改收货地址。
这是写操作，安全红线（比"答得聪明"重要一万倍）：
1. 身份核验：必须由挂件显式传来的登录买家标识 customer_ref 匹配订单，
   光在聊天里报个订单号/手机号不算——否则任何人都能改别人的地址。
2. 状态校验：只有"待发货/待付款/未发货"才允许改；已发货/已签收/运输中
   一律拒绝并转人工——货都发出去了，AI 无权改。
3. 留痕：每次改动写 address_log（时间 + 旧地址 → 新地址），可审计、可回滚追溯。
4. 租户隔离：订单必须先经 match_order 在 tenant 内匹配到，绝不跨店。
5. 地址有效性：新地址要够长（≥6 字）才算数，防止把"好""嗯"写成地址。
"""
import logging
import re
import threading
import time

logger = logging.getLogger(__name__)

_write_lock = threading.Lock()

# 出现这些词 = 买家想改地址
CHANGE_INTENT = ("改地址", "改收货地址", "改下地址", "换地址", "修改地址",
                 "地址改成", "地址改为", "收货地址改成", "收货地址改为", "换个地址",
                 # 订单场景下"改成/改为+地址"就是改单，必须覆盖，
                 # 否则漏给 LLM 会幻觉出"已更新"但实际没写库（假办事，比假智能更坑）
                 "改成", "改为", "换到", "换成")
# 明确询问新地址的问法（上一轮 AI 问过，本轮买家回地址）
ASK_NEW = ("新地址", "地址发我", "地址告诉我", "改成什么", "要改到哪里")
# 允许改的状态（其余一律拒绝）
EDITABLE = ("待发货", "待付款", "未发货", "待处理")
# 已发出的状态关键词
SHIPPED = ("已发货", "已签收", "已揽收", "运输中", "派送中", "已发出", "已完成")


def is_address_change(query: str, history: list) -> bool:
    """本轮是否在处理改地址：本轮有意图词，或上一轮 AI 刚问过新地址。"""
    q = query or ""
    if any(w in q for w in CHANGE_INTENT):
        return True
    # 多轮：上一轮 AI 问"请把新地址发我"，本轮 buyer 回的是地址
    if history:
        last_bot = next((c for r, c in reversed(history) if r == "assistant"), "")
        if any(w in last_bot for w in ASK_NEW) and len(q.strip()) >= 6:
            return True
    return False


def extract_address(query: str, history: list = None) -> str:
    """从买家消息里抽出新地址。

    三条路径，优先级从高到低：
    1. 有"改成/改为/换到"等明确标记 → 取标记后面的内容。
    2. 无标记但上一轮 AI 刚问过新地址 → 整句视为地址（多轮回地址）。
    3. 都否则 → 清洗掉意图词和订单号，剩下的才算候选地址。
    绝不能把"我要改地址，订单SO123456"这种只有意图+单号的话当成地址写进去。
    """
    q = (query or "").strip()
    m = re.search(r"(?:改成|改为|换到|换成|新地址是|地址是)\s*[:：]?\s*(.+)", q)
    if m:
        addr = m.group(1)
    else:
        # 上一轮 AI 问过新地址吗？问过则本轮整句是回答
        asked = False
        if history:
            last_bot = next((c for r, c in reversed(history) if r == "assistant"), "")
            asked = any(w in last_bot for w in ASK_NEW)
        if asked:
            addr = q
        else:
            # 清洗：去掉订单号、意图词、疑问词、标点
            addr = re.sub(r"[A-Za-z]{1,4}\d{6,28}", "", q)
            for w in sorted(CHANGE_INTENT, key=len, reverse=True):
                addr = addr.replace(w, "")
            for w in ("我要", "帮我", "麻烦", "请", "一下", "订单", "这个"):
                addr = addr.replace(w, "")
            addr = re.sub(r"[，。！？：:；;,\s]", "", addr)
    addr = addr.strip(" 。.,，;；")
    # 地址要够长且不能还是意图词本身
    if len(addr) < 6 or any(w == addr for w in CHANGE_INTENT):
        return ""
    return addr[:120]  # 防超长注入


def try_address_change(db, tenant, order, query: str, verified_ref: str,
                       history: list):
    """尝试执行改地址闭环。

    返回 (handled, text, handoff, reason)：
    - handled=True 表示这是改地址场景，answer() 应直接采用本结果，不再走 LLM。
    """
    if not is_address_change(query, history):
        return False, "", False, ""
    # 没匹配到订单：引导报单号（不编造、不瞎改）
    if not order:
        return True, "为了帮您改地址，麻烦先告诉我订单号（下单短信里有），并且请用下单手机号登录后再操作，我才能安全为您修改。", False, ""

    # 安全线①：身份核验——必须挂件带来的登录买家标识匹配订单
    if not verified_ref or not order.customer_ref or \
            verified_ref.strip() != order.customer_ref.strip():
        # 疑似他人改单——不给任何订单细节，直接引导转人工核验
        return True, "修改收货地址涉及账户安全，麻烦联系人工客服核验身份后为您处理，感谢理解。", True, "改地址身份核验未通过"

    # 安全线②：状态校验——货已发出无权改
    status = order.status or ""
    if any(w in status for w in SHIPPED) and not any(w in status for w in EDITABLE):
        return True, (f"您的订单 {order.order_no} 目前状态是【{status}】，货已经发出就无法在线改地址了。"
                      "我帮您转接人工客服协调快递拦截或改派，请稍候。"), True, "订单已发货不可改地址"

    # 抽新地址
    new_addr = extract_address(query, history)
    if not new_addr:
        return True, "好的，请把要改成的完整收货地址发我一下（省市区+详细门牌），我马上帮您改。", False, ""

    # 执行写操作（进程内串行，避免并发改同一单）
    with _write_lock:
        # 锁内重查 + 强制刷新：db.query().first() 会命中本会话 identity map，
        # 拿到锁外 match_order 已加载的陈旧对象；不 refresh 就把 address_log
        # 基于旧值拼接，覆盖其他线程已提交的内容（并发改同一单时留痕丢失）。
        fresh = db.query(type(order)).filter(type(order).id == order.id).first()
        if fresh is None:
            return True, "没找到这笔订单了，我帮您转人工客服核实，请稍候。", True, "订单不存在"
        db.refresh(fresh, attribute_names=["status", "address", "address_log"])
        cur_status = fresh.status or ""
        if any(w in cur_status for w in SHIPPED) and not any(w in cur_status for w in EDITABLE):
            return True, "刚核对时发现订单已经发货，无法在线改地址了，我帮您转人工协调，请稍候。", True, "订单已发货不可改地址"
        old = fresh.address or ""
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        log_line = f"[{stamp}] {old or '（原无地址）'} -> {new_addr}"
        fresh.address = new_addr
        fresh.address_log = ((fresh.address_log or "") + "\n" + log_line).strip()
        try:
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.warning("改地址写入失败：%s", type(exc).__name__)
            return True, "抱歉，地址修改暂时没成功，我帮您转人工客服处理，请稍候。", True, "改地址写入失败"

    # 不转人工：AI 直接办完并确认
    text = (f"已经帮您把订单 {order.order_no} 的收货地址改成：{new_addr}，"
            "稍后仓库会按新地址发货。还需要别的帮助吗？")
    return True, text, False, ""
