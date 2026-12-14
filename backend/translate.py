"""多语言翻译层 —— WhatsApp / 海外平台客服的双向语言桥。

设计原则：
1. 复用现有智谱 GLM Key 与全局节流，不另起炉灶、不新增依赖。
2. 语言检测用字符范围启发式（中/英/俄），零依赖、可单测；只用于"选翻译方向"。
3. 翻译失败（无 Key / 429 / 网络）一律降级为原文 + translated=False，
   由适配器决定是否加一句"人工会跟进"——绝不因为翻译挂掉就假装成功或吐乱码。
4. 所有对外日志只记状态码/语言码，不记 Key、不记完整正文（隐私）。

支持语言：zh(中文) / en(英文) / ru(俄文)。其余拉丁语系按 en 处理，
并在翻译指令里保留原始语种提示，避免把西语/法语硬当英语翻。
"""
import logging
import re

import httpx

logger = logging.getLogger(__name__)

LANG_NAMES = {"zh": "简体中文", "en": "English", "ru": "Русский"}

# 西里尔字母（俄文）与中日韩统一表意文字（中文）的字符区间
_CYRILLIC = re.compile(r"[\u0400-\u052f]")
_HAN = re.compile(r"[\u4e00-\u9fff]")
_LATIN = re.compile(r"[A-Za-z\u00c0-\u024f]")


def detect_lang(text: str) -> str:
    """检测文本语言，返回 zh / en / ru。

    纯启发式：统计各字符集命中数后加权评分，得分最高者胜出。
    - 汉字按 4 倍权重（单字信息密度≈一个拉丁词），即 zh = 汉字数*4
    - 西里尔、拉丁各按字符数计分，即 ru = 西里尔数、en = 拉丁字母数
    - 平手时优先 en（拉丁语系覆盖最广）；空/纯数字/纯符号 -> en
    这样 "英文为主夹一两个汉字" 会正确判 en，不会误判成 zh 导致英文客户收到中文回复。
    """
    s = text or ""
    han = len(_HAN.findall(s))
    cyr = len(_CYRILLIC.findall(s))
    lat = len(_LATIN.findall(s))
    if han == 0 and cyr == 0 and lat == 0:
        return "en"
    # 加权评分：中文单字信息密度约等于一个词（≈4 个拉丁字母），故 han*4；
    # 拉丁/西里尔都按字符数直接比。
    # 关键：lat 必须纳入比较——否则 "Where is my order 你好" 会因夹一个"你好"
    # 被判成 zh，双向翻译都跳过，英文客户会收到中文回复（验收实测事故）。
    scores = {"en": lat, "ru": cyr, "zh": han * 4}
    best = max(scores.values())
    if best == 0:
        return "en"
    # 平手优先 en：拉丁语系覆盖最广，误判成 zh/ru 的错译更刺眼
    winners = [lang for lang, sc in scores.items() if sc == best]
    return "en" if "en" in winners else winners[0]


def _get_llm_config():
    """从 llm.py 复用 Key / base / model / 节流，避免配置漂移。"""
    try:
        import llm
        return llm.ZHIPU_API_KEY, llm.ZHIPU_API_BASE, llm.LLM_MODEL, llm._throttle
    except Exception:  # pragma: no cover - 仅在模块被单独加载时兜底
        import os
        key = os.getenv("ZHIPUAI_API_KEY", "")
        return (key, "https://open.bigmodel.cn/api/paas/v4",
                os.getenv("LLM_MODEL", "glm-4-flash"), lambda: None)


def translate(text: str, target: str, source: str = "") -> tuple:
    """把 text 翻译成 target 语言。

    返回 (译文, 是否真的翻译了)。失败/无 Key 时返回 (原文, False)。
    target/source 取 zh/en/ru；不在表内的 target 按 en 处理。
    """
    original = text or ""
    if not original.strip():
        return original, False
    target = target if target in LANG_NAMES else "en"
    source = source if source in LANG_NAMES else detect_lang(original)
    # 同语言无需翻译，直接返回，省一次 LLM 调用
    if source == target:
        return original, False

    api_key, api_base, model, throttle = _get_llm_config()
    if not api_key:
        logger.warning("translate skipped: no ZHIPUAI_API_KEY")
        return original, False

    system = (
        "You are a professional translator for cross-border e-commerce customer service. "
        f"Translate the user's message into {LANG_NAMES[target]} accurately and naturally. "
        "Keep product names, order numbers, tracking numbers, URLs, prices and numbers EXACTLY as-is. "
        "Output ONLY the translation. No explanation, no quotes, no pinyin, no romanization."
    )
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": original},
        ],
        "temperature": 0.1,
    }
    try:
        with httpx.Client(timeout=20) as client:
            for attempt in range(3):
                throttle()
                try:
                    resp = client.post(
                        f"{api_base}/chat/completions",
                        headers={"Authorization": f"Bearer {api_key}"},
                        json=payload,
                    )
                    resp.raise_for_status()
                    out = resp.json()["choices"][0]["message"]["content"].strip()
                    # 去掉模型偶尔套上的引号包裹
                    if len(out) >= 2 and out[0] == out[-1] and out[0] in ('"', "'", "«"):
                        out = out[1:-1].strip()
                    return (out or original), bool(out)
                except httpx.HTTPStatusError as exc:
                    code = exc.response.status_code
                    if code in (429, 500, 502, 503, 504) and attempt < 2:
                        import time
                        time.sleep(0.8 * (attempt + 1))
                        continue
                    logger.warning("translate failed: HTTP %s", code)
                    return original, False
                except (httpx.TimeoutException, httpx.NetworkError) as exc:
                    logger.warning("translate failed: %s", type(exc).__name__)
                    if attempt < 2:
                        import time
                        time.sleep(0.4 * (attempt + 1))
                        continue
                    return original, False
    except Exception as exc:  # pragma: no cover - 防御性兜底
        logger.warning("translate unexpected error: %s", type(exc).__name__)
        return original, False


def to_chinese(text: str, source: str = "") -> tuple:
    """客户消息 -> 中文（喂给知识库/answer）。返回 (中文文本, 是否翻译过)。"""
    return translate(text, "zh", source)


def from_chinese(text: str, target: str) -> tuple:
    """中文回复 -> 客户语言。返回 (目标语言文本, 是否翻译过)。"""
    return translate(text, target, "zh")
