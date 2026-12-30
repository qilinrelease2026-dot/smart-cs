"""Real Chromium viewport smoke; no physical phone or native Safari claims."""
import os, subprocess, sys, tempfile, time
from pathlib import Path
from playwright.sync_api import sync_playwright
import urllib.request
root=Path(__file__).resolve().parents[1]
base='http://127.0.0.1:18765'
with tempfile.TemporaryDirectory() as tmp:
 env=os.environ|{'CS_DATA_DIR':tmp,'DATABASE_URL':'sqlite:///'+tmp+'/test.db','CS_ADMIN_PASSWORD':'Synthetic-Test-Password-2026','ZHIPUAI_API_KEY':'','CS_ENABLE_IP_GEO':'0'}
 server=subprocess.Popen([str(root/'.venv/bin/python'),'-m','uvicorn','main:app','--host','127.0.0.1','--port','18765'],cwd=root/'backend',env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
 try:
  for _ in range(100):
   try:
    urllib.request.urlopen(base+'/admin',timeout=1).close();break
   except Exception:time.sleep(.1)
  else: raise RuntimeError('server not available')
  with sync_playwright() as p:
   browser=p.chromium.launch(args=['--no-sandbox'])
   for label,w,h,touch in [('iPhone-sized',390,844,True),('Android-sized',360,800,True),('Windows-sized',1366,768,False),('Mac-sized',1440,900,False)]:
    ctx=browser.new_context(viewport={'width':w,'height':h},has_touch=touch,is_mobile=touch,device_scale_factor=1)
    page=ctx.new_page()
    page.goto(base+'/admin')
    page.locator('#loginPass').fill(env['CS_ADMIN_PASSWORD'])
    page.locator('#loginPass').press('Enter')
    if not page.locator('#app').is_visible(): page.locator('#login button').first.click()
    page.locator('#app').wait_for(state='visible')
    page.locator('#shopName').wait_for()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 3'),label+' horizontal overflow'
    page.goto(base+'/mobile')
    assert page.locator('h1').is_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 3'),label+' mobile page overflow'
    page.goto(base+'/admin')
    page.locator('#app').wait_for(state='visible')
    print(label,'login/mobile/PWA responsive OK')
    ctx.close()
   browser.close()
 finally:
  server.terminate();server.wait(timeout=5)
