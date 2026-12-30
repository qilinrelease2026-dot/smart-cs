"""WhatsApp 翻译+自动回复 回归测试。

纯函数与 mock 测试，不需要真实 Meta 账号 / 密钥 / 网络。
运行：.venv/Scripts/python.exe _whatsapp_test.py
"""
import hashlib
import hmac
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from translate import detect_lang, translate, to_chinese, from_chinese
from adapters.whatsapp import WhatsAppAdapter, AI_LABEL, VOICE_FALLBACK

PASS, FAIL = 0, 0


def check(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


class FakeTenant:
    id = 1
    rate_limit_per_min = 20
    fallback = "我已转接人工，请稍候"
    show_ai_label = True
    name = "测试店铺"
    agent_name = "小助手"


def make_adapter(secret="", **cfg):
    c = {"app_secret": secret, **cfg}
    return WhatsAppAdapter(None, FakeTenant(), c)


print("\n=== A. 语言检测 ===")
check(detect_lang("你好，请问怎么发货") == "zh", "中文识别")
check(detect_lang("Hello, when will my order ship") == "en", "英文识别")
check(detect_lang("Здравствуйте, где мой заказ") == "ru", "俄文识别")
check(detect_lang("12345 !!!") == "en", "纯数字/符号默认 en")
check(detect_lang("") == "en", "空文本默认 en")
# 混合文本：汉字占优判 zh
check(detect_lang("你好 hello 谢谢") == "zh", "中英混合汉字占优判 zh")
# 俄英混合：西里尔占优判 ru
check(detect_lang("привет order заказ") == "ru", "俄英混合西里尔占优判 ru")
# 验收P1回归：英文为主夹个别汉字，必须判 en（否则英文客户收到中文回复）
check(detect_lang("Where is my order 你好") == "en", "英文为主夹汉字判en")
check(detect_lang("where is my 订单 你好") == "zh", "汉字密度高(4字x4>11字母)判zh")
check(detect_lang("Please ship 你好 谢谢") == "zh", "汉字密度高仍判zh")

print("\n=== B. 翻译降级（无 Key 不崩、不假装成功）===")
old_key = os.environ.get("ZHIPUAI_API_KEY")
os.environ.pop("ZHIPUAI_API_KEY", None)
# llm 模块在 import 时读 key，这里直接测 translate 对空 key 的降级路径
out, ok = translate("hello", "zh", "en")
check(out == "hello" and ok is False, "无Key时返回原文且标记未翻译", f"got {(out, ok)}")
out2, ok2 = to_chinese(" Здравствуйте ", "ru")
check(out2.strip() == "Здравствуйте" and ok2 is False, "无Key时俄语原文保留")
out3, ok3 = translate("", "zh", "en")
check(out3 == "" and ok3 is False, "空文本不调用翻译")
out4, ok4 = translate("你好", "zh", "zh")
check(out4 == "你好" and ok4 is False, "同语言不翻译")
if old_key is not None:
    os.environ["ZHIPUAI_API_KEY"] = old_key

print("\n=== C. Webhook HMAC-SHA256 验签 ===")
body = b'{"entry":[{"changes":[]}]}'
secret = "test_secret_123"
sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
a = make_adapter(secret)
check(a.verify_signature({"X-Hub-Signature-256": sig}, body) is True, "正确签名通过")
check(a.verify_signature({"x-hub-signature-256": sig}, body) is True, "小写头名也通过")
check(a.verify_signature({"X-Hub-Signature-256": "sha256=deadbeef"}, body) is False, "错误签名拒绝")
check(a.verify_signature({}, body) is False, "无签名头拒绝")
check(a.verify_signature({"X-Hub-Signature-256": sig}, body + b"x") is False, "body被篡改拒绝")
check(a.verify_signature({"X-Hub-Signature-256": "md5=abc"}, body) is False, "非sha256算法拒绝")
a_no = make_adapter("")
check(a_no.verify_signature({"X-Hub-Signature-256": sig}, body) is False, "未配密钥默认拒绝")
a_dbg = make_adapter("", allow_unsigned_debug=True)
check(a_dbg.verify_signature({}, body) is True, "沙箱显式放行")

print("\n=== D. Webhook 消息解析 ===")
a = make_adapter()
text_payload = {"entry": [{"changes": [{"value": {
    "messages": [{"from": "12345", "type": "text", "text": {"body": "  Where is my order?  "}}],
    "contacts": [{"profile": {"name": "DEMO-CUSTOMER"}}],
}}]}]}
uid, txt = a.parse_message(text_payload)
check(uid == "12345" and txt == "Where is my order?", "文本消息解析+去空白", f"got {(uid, txt)}")

voice_payload = {"entry": [{"changes": [{"value": {
    "messages": [{"from": "67890", "type": "audio", "audio": {"id": "MEDIA_ID_1"}}],
}}]}]}
uid, txt = a.parse_message(voice_payload)
check(uid == "67890" and txt == "__VOICE__:MEDIA_ID_1", "语音消息解析为媒体标记", f"got {(uid, txt)}")

ack_payload = {"entry": [{"changes": [{"value": {"messages": [], "statuses": [{"id": "x"}]}}]}]}
uid, txt = a.parse_message(ack_payload)
check(uid == "" and txt == "", "回执类事件忽略，不惊动大模型")

check(a.parse_message({}) == ("", ""), "空payload不报错")
check(a.parse_message(None) == ("", ""), "None payload不报错")
# 多条消息取第一条（Meta 一般一次一条）
multi = {"entry": [{"changes": [{"value": {"messages": [
    {"from": "a", "type": "text", "text": {"body": "first"}},
    {"from": "b", "type": "text", "text": {"body": "second"}},
]}}]}]}
uid, txt = a.parse_message(multi)
check(uid == "a" and txt == "first", "多条消息取第一条")

print("\n=== E. AI 标识（合规：明示AI，可配置关闭）===")
a = make_adapter()
check(a._with_label("您好", "zh") == f"{AI_LABEL['zh']} 您好", "中文回复带AI标识")
check(a._with_label("Hello", "en") == f"{AI_LABEL['en']} Hello", "英文回复带AI标识")
check(a._with_label("Привет", "ru") == f"{AI_LABEL['ru']} Привет", "俄文回复带AI标识")
class NoLabelTenant(FakeTenant):
    show_ai_label = False
a2 = WhatsAppAdapter(None, NoLabelTenant(), {})
check(a2._with_label("纯回复", "zh") == "纯回复", "显式False时不加前缀")
# 历史数据 None 必须视为开启（与 main.py 一致，海外合规不能漏标）
class NoneLabelTenant(FakeTenant):
    show_ai_label = None
a2b = WhatsAppAdapter(None, NoneLabelTenant(), {})
check(a2b._with_label("您好", "zh") == f"{AI_LABEL['zh']} 您好", "None视为开启,不漏标AI标识")
class BareTenant:  # 完全没有 show_ai_label 字段的租户对象
    id = 99
a2c = WhatsAppAdapter(None, BareTenant(), {})
check(a2c._with_label("您好", "zh") == f"{AI_LABEL['zh']} 您好", "字段缺失视为开启")

print("\n=== F. 凭据缺失时不假装成功 ===")
a3 = make_adapter("", access_token="", phone_number_id="")
try:
    a3.send_reply("123", "测试")
    check(False, "缺凭据应抛错")
except RuntimeError as e:
    check("WHATSAPP_ACCESS_TOKEN" in str(e), "缺access token抛明确错误")

print("\n=== G. 转人工信号在原文/译文上都生效 ===")
from llm import handoff_reason
check(handoff_reason("我要转人工") != "", "中文转人工识别")
check(handoff_reason("I want to talk to a human agent") != "", "英文转人工识别")
check(handoff_reason("позовите оператора") != "", "俄文转人工识别")
check(handoff_reason("这什么破东西，气死我了") == "客户情绪激动", "情绪激动识别仍生效")
check(handoff_reason("请问怎么发货") == "", "正常咨询不误转")

print(f"\n{'='*40}")
print(f"结果：{PASS} PASS / {FAIL} FAIL")
print("=" * 40)
sys.exit(1 if FAIL else 0)
