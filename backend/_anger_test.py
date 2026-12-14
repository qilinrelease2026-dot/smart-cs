"""handoff_reason 情绪识别回归测试（纯函数，无需起服务）。"""
import sys
sys.path.insert(0, ".")
from llm import handoff_reason

# (输入, 期望原因前缀, 说明)
CASES = [
    # —— 应命中情绪激动 ——
    ("这什么破东西，气死我了！", "客户情绪激动", "中文情绪词"),
    ("太气人了你们，忍无可忍", "客户情绪激动", "中文极端否定"),
    ("THIS IS RIDICULOUS!!!", "客户情绪激动", "英文大写怒吼+标点"),
    ("what a joke, never buying again", "客户情绪激动", "英文情绪词"),
    ("возмутительно! хамство!", "客户情绪激动", "俄文情绪词"),
    ("I AM VERY UPSET ABOUT THE DELAY", "客户情绪激动", "英文大写怒吼(无关键词)"),
    ("我很生气但请帮我查订单", "客户情绪激动", "混合句:情绪优先转人工"),
    # —— 不应因情绪误伤 ——
    ("这个不好用，能退吗", "", "轻微不满=正常咨询"),
    ("别生气，我只是问一下大小", "", "护栏词:别生气"),
    ("哈哈哈 开玩笑的 不是垃圾", "", "护栏词:开玩笑/不是垃圾"),
    ("你们的产品用起来还不错", "", "正向反馈"),
    ("请问垃圾袋在哪里买", "", "名词含'垃圾'但非情绪"),
    ("垃圾分类的桶你们有吗", "", "名词含'垃圾'但非情绪2"),
    ("你们这服务真是什么垃圾", "客户情绪激动", "'什么垃圾'情绪词命中"),
    ("快递到哪了", "", "普通订单咨询"),
    ("WHERE IS MY ORDER???", "", "三连问号=正常催单不误判"),
    ("API TOKEN EXPIRED", "", "全大写技术陈述不误判"),
    # —— 既有类别仍优先 ——
    ("我要投诉你们", "投诉/维权意向", "投诉优先于情绪"),
    ("转人工", "明确要求人工", "明确要人工"),
    ("我要报警，被骗了", "人身财产安全/风险", "风险词优先于情绪"),
]

fail = 0
for text, expect, note in CASES:
    got = handoff_reason(text)
    ok = (expect and got.startswith(expect)) or (not expect and got == "")
    flag = "PASS" if ok else "FAIL"
    if not ok:
        fail += 1
    print(f"[{flag}] {note}: {text!r} -> {got!r} (expect {expect!r})")

print(f"\n{len(CASES) - fail}/{len(CASES)} passed")
sys.exit(1 if fail else 0)
