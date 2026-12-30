"""Real browser + isolated live backend. No real customer or external AI API."""
import os, tempfile, subprocess, time, urllib.request, json
from pathlib import Path
from urllib.parse import urlsplit,parse_qs
from playwright.sync_api import sync_playwright,expect
ROOT=Path(__file__).resolve().parents[1]
PYTHON=os.getenv("CS_TEST_PYTHON",str(ROOT/".venv/bin/python"))
CHROME=os.getenv("CS_TEST_CHROME") or None
BASE="http://127.0.0.1:18767"
TEST_PW="Onboarding-Browser-Test-Only-Password"
with tempfile.TemporaryDirectory() as tmp:
    env=os.environ|{"CS_DATA_DIR":tmp,"DATABASE_URL":"sqlite:///"+tmp+"/demo.db","CS_ADMIN_PASSWORD":TEST_PW,"CS_ENABLE_IP_GEO":"0","ZHIPUAI_API_KEY":"","PUBLIC_BASE_URL":""}
    server=subprocess.Popen([PYTHON,"-m","uvicorn","main:app","--host","127.0.0.1","--port","18767"],cwd=ROOT/"backend",env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        for _ in range(150):
            try:urllib.request.urlopen(BASE+"/admin",timeout=1).close();break
            except Exception:time.sleep(.15)
        else:raise RuntimeError("server start failed")
        with sync_playwright() as p:
            b=p.chromium.launch(executable_path=CHROME,args=["--no-sandbox"])
            for label,w,h in [("iPhone-small",320,740),("iPhone",390,844),("Android",412,915),("desktop",1280,800)]:
                ctx=b.new_context(viewport={"width":w,"height":h},has_touch=w<500,is_mobile=w<500)
                page=ctx.new_page();errors=[];secrets=[]
                page.on("pageerror",lambda e:errors.append(str(e)))
                page.on("request",lambda r:secrets.append(r.url) if "/api/widget/" in r.url and ("authorization" in r.headers or "session_token=" in r.url) else None)
                page.goto(BASE+"/admin");page.locator("#loginPass").fill(TEST_PW)
                page.locator("#login button").first.click()
                expect(page.locator("#onb-save")).to_be_enabled(timeout=12000)
                expect(page.locator("#onb-readiness")).to_contain_text("未配置模型密钥")
                page.locator("#onb-name").fill("DEMO-STORE");page.locator("#onb-agent").fill("DEMO-AGENT");page.locator("#onb-greeting").fill("DEMO 欢迎语")
                page.locator("#onb-save").click()
                expect(page.locator("#onb-link")).to_be_visible()
                link=page.locator("#onb-link").input_value();u=urlsplit(link)
                assert u.path=="/chat" and list(parse_qs(u.query))==["key"] and u.scheme=="http"
                expect(page.locator("#onb-share-note")).to_contain_text("HTTP")
                expect(page.locator("#onb-qr")).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 2"),label+" step 2 overflow"
                page.locator('#page-onboarding [data-onb-next="3"]').click()
                page.locator("#onb-send-demo").click()
                expect(page.locator("#onb-incoming")).to_contain_text("演练",timeout=10000)
                page.locator("#onb-send-reply").click()
                expect(page.locator("#onb-visitor-ack")).to_contain_text("已收到人工回复",timeout=10000)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 2"),label+" step 3 overflow"
                page.locator("#onb-to-close").click();page.locator("#onb-close-demo").click()
                expect(page.locator("#onb-complete")).to_be_visible(timeout=10000)
                assert not secrets,secrets
                assert page.evaluate("Object.keys(localStorage).every(k=>!k.includes('widget_session'))")
                page.locator("#onb-view-history").click()
                expect(page.locator("#agentStatus")).to_contain_text("已结束",timeout=10000)
                expect(page.locator("#agentReplyInput")).to_be_disabled()
                assert not errors,errors
                print(label,"wizard real APIs, closed record, privacy and no overflow PASS",flush=True)
                if w==1280:
                    # Separate actual customer context, not the integrated exercise.
                    guest=b.new_context(viewport={"width":390,"height":844},is_mobile=True,has_touch=True)
                    customer=guest.new_page();customer.on("pageerror",lambda e:errors.append(str(e)))
                    customer.goto(link);expect(customer.locator("#start")).to_be_enabled()
                    customer.locator("#start").click()
                    expect(customer.locator("#cs-text")).to_be_visible()
                    expect(customer.locator("#cs-msg")).to_contain_text("DEMO 欢迎语")
                    customer.locator("#cs-text").fill("【独立演练顾客】收货地址如何修改？")
                    customer.locator("#cs-send").click()
                    expect(customer.locator("#cs-msg")).to_contain_text("订单查询或修改须由人工客服")
                    page.evaluate("loadConvs()")
                    page.locator("#convList .conv-row").first.click()
                    expect(page.locator("#chatBox")).to_contain_text("独立演练顾客")
                    page.locator("#agentReplyInput").fill("【独立演练回复】处理完成")
                    page.locator("#agentSendBtn").click()
                    expect(customer.locator("#cs-msg")).to_contain_text("独立演练回复",timeout=12000)
                    page.on("dialog",lambda dialog:dialog.accept())
                    page.locator("#agentCloseBtn").click()
                    expect(customer.locator("#cs-msg")).to_contain_text("本次会话已结束",timeout=12000)
                    assert customer.evaluate("Object.keys(localStorage).every(k=>!k.includes('widget_session'))")
                    expect(page.locator("#agentStatus")).to_contain_text("已结束")
                    customer.locator("#cs-text").fill("【独立演练顾客新咨询】收货地址如何修改？")
                    customer.locator("#cs-send").click()
                    expect(customer.locator("#cs-msg")).to_contain_text("独立演练顾客新咨询")
                    assert not errors,errors
                    print("Independent customer page → actual admin reply → widget receipt → close notice and visitor credential cleanup PASS",flush=True)
                    guest.close()
                ctx.close()
            b.close()
    finally:
        server.terminate();server.wait(timeout=10)
