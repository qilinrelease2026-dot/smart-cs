"""手机端访问支持：局域网地址发现、扫码页、二维码、PWA 资源。

设计原则：
- 手机端打开的是「商家后台」（看数据/回消息/管订单），买家端本来就是挂件。
- 不套壳做 APK：同一套页面手机浏览器打开即可，PWA 可添加到主屏幕。
- 局域网地址只用于本机展示，不写入数据库、不对外上报。
"""
import io
import socket

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

router = APIRouter()


def lan_ips():
    """列出本机局域网 IPv4，失败时返回空列表（不影响主服务）。"""
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.3)
        s.connect(("8.8.8.8", 80))  # 只选路，不发数据
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith(("127.", "169.254.")):  # 169.254 是网卡自动地址，手机连不上
            ips.append(ip)
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith(("127.", "169.254.")) and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return ips


def lan_urls(request: Request):
    port = request.url.port or 8765
    return [f"http://{ip}:{port}" for ip in lan_ips()]


@router.get("/api/mobile/info")
def mobile_info(request: Request):
    """给启动脚本/扫码页用：列出手机在同 WiFi 下可访问的地址。"""
    return {"urls": lan_urls(request), "local": f"http://localhost:{request.url.port or 8765}"}


@router.get("/api/mobile/qr.png")
def mobile_qr(url: str = ""):
    """把指定地址渲染成二维码 PNG。仅接收本机/局域网 http 地址，防滥用。"""
    import qrcode
    from PIL import Image, ImageDraw

    if not url or len(url) > 200 or not url.startswith("http://"):
        return Response(status_code=400)
    clean = url.split("?")[0].rstrip("/")
    host = clean[7:].split(":")[0].split("/")[0]
    if host not in ("localhost", "127.0.0.1") and not (
        host.startswith("192.168.") or host.startswith("10.")
        or host.startswith("172.")
    ):
        return Response(status_code=400)

    img = qrcode.make(clean)
    # 给二维码加白边，扫码更稳
    canvas = Image.new("RGB", (img.size[0] + 40, img.size[1] + 40), "white")
    canvas.paste(img.convert("RGB"), (20, 20))
    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return Response(buf.getvalue(), media_type="image/png",
                    headers={"Cache-Control": "no-store"})


@router.get("/mobile", response_class=HTMLResponse)
def mobile_page(request: Request):
    """电脑上打开这个页面，手机扫码即可进后台。"""
    urls = lan_urls(request)
    first = urls[0] if urls else "http://电脑IP:8765"
    cards = "".join(
        f'<a class="addr" href="{u}" target="_blank">{u}</a>' for u in urls
    ) or '<div class="addr muted">未检测到局域网地址，请检查网络后刷新</div>'
    return HTMLResponse(f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>手机扫码进后台</title>
<link rel="manifest" href="/manifest.webmanifest">
<style>
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;background:#f4f6fa;color:#1e2733;
font-family:system-ui,-apple-system,"Microsoft YaHei",sans-serif;display:flex;align-items:center;
justify-content:center;padding:20px}}.box{{width:100%;max-width:500px;background:#fff;
border:1px solid #e4e9f2;border-radius:20px;padding:30px 26px;text-align:center;box-shadow:0 12px 40px rgba(35,60,110,.08)}}
h1{{font-size:24px;margin:0 0 6px}}.lead{{color:#6b7688;font-size:15px;line-height:1.7;margin:0 0 22px}}
.qrwrap{{background:#fff;border:2px solid #d9e4ff;border-radius:16px;padding:14px;width:250px;margin:0 auto 8px}}
.qr{{width:100%;height:auto;display:block;border-radius:8px}}
.hintline{{color:#12a06e;font-size:14px;font-weight:600;margin:14px 0 4px}}
.steps{{text-align:left;background:#f3f6fb;border-radius:14px;padding:18px 20px;margin:20px 0}}
.steps .s{{display:flex;gap:12px;align-items:flex-start;margin-bottom:14px;font-size:14px;line-height:1.6}}
.steps .s:last-child{{margin-bottom:0}}
.steps .num{{flex:0 0 28px;height:28px;border-radius:50%;background:#3f6fe8;color:#fff;display:flex;
align-items:center;justify-content:center;font-weight:700;font-size:14px}}
.steps b{{color:#1e2733}}.steps span{{color:#6b7688}}
.addr{{display:block;padding:11px;border:1px solid #e4e9f2;border-radius:10px;color:#3f6fe8;
font-size:13px;margin-bottom:8px;word-break:break-all;text-decoration:none}}
.muted{{color:#6b7688;font-size:13px}}
.warn{{background:#fff8e8;border:1px solid #ffe3a8;border-radius:12px;padding:14px 16px;
color:#8a6200;font-size:13px;line-height:1.8;text-align:left;margin-top:16px}}
.foot{{border-top:1px solid #e4e9f2;margin-top:20px;padding-top:16px;color:#6b7688;font-size:13px;line-height:1.8}}
.foot a{{color:#3f6fe8;font-weight:600}}
</style></head><body><div class="box">
<h1>📱 手机扫码进后台</h1>
<p class="lead">照着下面 3 步做，30 秒就能在手机上用。</p>
<div class="qrwrap"><img class="qr" alt="扫码地址" src="/api/mobile/qr.png?url={first}"></div>
<div class="hintline">✓ 已自动生成专属二维码</div>
<div class="steps">
  <div class="s"><div class="num">1</div><div><b>手机连上电脑所在的 WiFi</b><br><span>手机和电脑必须在同一个网络，否则扫不开。</span></div></div>
  <div class="s"><div class="num">2</div><div><b>用手机相机扫上面的码</b><br><span>微信或浏览器扫码都行，扫完会在手机浏览器打开。</span></div></div>
  <div class="s"><div class="num">3</div><div><b>输入账号密码登录</b><br><span>和电脑端一样。演示账号 admin / admin123（正式使用前请在「店铺设置」改密码）。想当 App 用，浏览器菜单里点「添加到主屏幕」。</span></div></div>
</div>
{cards}
<div class="warn">⚠️ 电脑关机、或手机换成流量（4G/5G）就打不开了。要在外面随时用，需要部署到服务器——不会弄发邮件问我。</div>
<div class="foot">卡住了？发邮件到 <a href="mailto:majiaao@kylinmake.cn">majiaao@kylinmake.cn</a>，一般当天回复。</div>
</div></body></html>""")


MANIFEST = """{
  "name": "智能客服 · 商家后台",
  "short_name": "智能客服",
  "start_url": "/admin",
  "display": "standalone",
  "background_color": "#f4f6fa",
  "theme_color": "#3f6fe8",
  "icons": [
    {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
    {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"}
  ]
}"""

SW = """const CACHE='cs-shell-v1';
const SHELL=['/admin','/manifest.webmanifest','/icon-192.png','/icon-512.png'];
self.addEventListener('install',e=>{e.waitUntil(caches.open(CACHE).then(c=>c.addAll(SHELL)).then(()=>self.skipWaiting()))});
self.addEventListener('activate',e=>{e.waitUntil(caches.keys().then(ks=>Promise.all(ks.filter(k=>k!==CACHE).map(k=>caches.delete(k)))).then(()=>self.clients.claim()))});
self.addEventListener('fetch',e=>{
  const u=new URL(e.request.url);
  if(e.request.method!=='GET'||u.pathname.startsWith('/api/'))return;
  e.respondWith(fetch(e.request).then(r=>{
    if(r&&r.status===200){const copy=r.clone();caches.open(CACHE).then(c=>c.put(e.request,copy))}
    return r;
  }).catch(()=>caches.match(e.request)));
});
"""


def _app_icon(size: int):
    """纯 PIL 画一个对话气泡图标，无外部素材依赖。"""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = int(size * 0.04)
    d.rounded_rectangle([pad, pad, size - pad, size - pad],
                        radius=int(size * 0.22), fill=(91, 140, 255, 255))
    bx = int(size * 0.20)
    by = int(size * 0.25)
    bw = int(size * 0.60)
    bh = int(size * 0.42)
    d.rounded_rectangle([bx, by, bx + bw, by + bh],
                        radius=int(size * 0.13), fill=(255, 255, 255, 255))
    d.polygon([(bx + int(bw * 0.22), by + bh - 2),
               (bx + int(bw * 0.18), by + bh + int(size * 0.13)),
               (bx + int(bw * 0.43), by + bh - 2)], fill=(255, 255, 255, 255))
    for i in range(3):
        cx = bx + int(bw * (0.30 + i * 0.20))
        cy = by + int(bh * 0.5)
        r = int(size * 0.035)
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(91, 140, 255, 255))
    return img


@router.get("/manifest.webmanifest")
def serve_manifest():
    return Response(MANIFEST, media_type="application/manifest+json")


@router.get("/sw.js")
def serve_sw():
    return Response(SW, media_type="application/javascript",
                    headers={"Cache-Control": "no-cache"})


@router.get("/icon-{size}.png")
def serve_icon(size: int):
    if size not in (192, 512):
        return Response(status_code=404)
    buf = io.BytesIO()
    _app_icon(size).save(buf, format="PNG")
    return Response(buf.getvalue(), media_type="image/png")
