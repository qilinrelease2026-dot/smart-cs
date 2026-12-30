"""手机端访问支持：局域网地址发现、扫码页、二维码、PWA 资源。

设计原则：
- 手机端打开的是「商家后台」（看数据/回消息/管订单），买家端本来就是挂件。
- 不套壳做 APK：同一套页面手机浏览器打开即可，PWA 可添加到主屏幕。
- 局域网地址只用于本机展示，不写入数据库、不对外上报。
"""
import io
import os
from html import escape
from urllib.parse import urlsplit, urlencode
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


def public_base():
    value = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
    try:
        parsed = urlsplit(value)
        if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password and not parsed.path and not parsed.query and not parsed.fragment:
            return value
    except ValueError:
        pass
    return ""


def lan_urls(request: Request):
    public = public_base()
    if public:
        return [public + "/admin"]
    # Local development only. No URL is ever derived from inbound Host.
    port = int(os.getenv("CS_PORT", "8765"))
    return [f"http://{ip}:{port}/admin" for ip in lan_ips()]


def tailscale_ip():
    """检测 Tailscale 虚拟网卡 IP（100.64.0.0/10）。没装返回空串。

    Tailscale 让手机即便走 4G，也能通过加密隧道连回这台电脑，
    前提是电脑保持开机。检测失败绝不影响主服务。
    """
    import ipaddress
    import subprocess

    candidates = []
    # 优先问命令行，最快最准
    for exe in ("tailscale",
                r"C:\Program Files\Tailscale\tailscale.exe"):
        try:
            out = subprocess.run([exe, "ip", "-4"], capture_output=True,
                                 text=True, timeout=2)
            if out.returncode == 0 and out.stdout.strip():
                candidates.append(out.stdout.strip().splitlines()[0].strip())
                break
        except Exception:
            continue
    # 兜底：扫本机网卡
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            candidates.append(info[4][0])
    except Exception:
        pass
    for ip in candidates:
        try:
            if ipaddress.ip_address(ip) in ipaddress.ip_network("100.64.0.0/10"):
                return ip
        except Exception:
            continue
    return ""


@router.get("/api/mobile/info")
def mobile_info(request: Request):
    return {"urls":lan_urls(request), "local": f"http://localhost:{int(os.getenv('CS_PORT','8765'))}", "tailscale":""}


@router.get("/api/mobile/qr.png")
def mobile_qr(request: Request, url: str = ""):
    import qrcode
    # Only canonical configured destination or detected local network destinations.
    if url not in lan_urls(request):
        return Response(status_code=400)
    buf = io.BytesIO()
    qrcode.make(url).save(buf, format="PNG")
    return Response(buf.getvalue(), media_type="image/png", headers={"Cache-Control":"no-store"})


@router.get("/mobile", response_class=HTMLResponse)
def mobile_page(request: Request):
    urls = lan_urls(request)
    public = public_base()
    qr = f'<img width="220" height="220" alt="后台访问二维码" src="/api/mobile/qr.png?{urlencode({"url": urls[0]})}">' if urls else ""
    cards = "".join(f'<p><a href="{escape(u,quote=True)}">{escape(u)}</a></p>' for u in urls)
    warning = "" if public else "<p><b>仅本地测试：</b>HTTP 不加密。不要在开放网络使用真实数据，正式使用须配置 PUBLIC_BASE_URL 为 HTTPS 域名。</p>"
    return HTMLResponse(f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><title>智能客服 · 跨平台使用</title>
<style>body{{font:16px system-ui,sans-serif;margin:0;background:#eef3fc;color:#172b4d}}main{{max-width:550px;margin:auto;padding:24px;background:#fff}}a{{color:#1750ac;overflow-wrap:anywhere}}li{{margin:12px 0;line-height:1.6}}</style>
<main><h1>智能客服 · 四端访问</h1><p><a href="/admin">打开商家后台 →</a></p>{qr}{cards}{warning}
<h2>添加到主屏幕 / 安装</h2><ul>
<li>iPhone：Safari 打开 HTTPS 地址 → 分享 → 添加到主屏幕</li>
<li>Android：Chrome 菜单 → 添加到主屏幕 / 安装应用（若浏览器提供）</li>
<li>Windows、Mac：Chrome/Edge 等现代浏览器访问；如出现安装菜单即可使用独立窗口</li>
</ul><p>在线网页应用，不是原生 App。聊天必须连接服务器；离线无法处理真实消息。首次设置请使用部署时设定的密码。</p></main></html>""",headers={"Cache-Control":"no-store"})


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

SW = """const CACHE='cs-static-v3';
const ASSETS=['/manifest.webmanifest','/icon-192.png','/icon-512.png','/offline.html'];
self.addEventListener('install',e=>{e.waitUntil(caches.open(CACHE).then(c=>c.addAll(ASSETS)).then(()=>self.skipWaiting()))});
self.addEventListener('activate',e=>{e.waitUntil(caches.keys().then(ks=>Promise.all(ks.filter(k=>k==='cs-shell-v1'||(k.startsWith('cs-static-')&&k!==CACHE)).map(k=>caches.delete(k)))).then(()=>self.clients.claim()))});
self.addEventListener('fetch',e=>{
  const u=new URL(e.request.url);
  if(e.request.method!=='GET'||u.origin!==location.origin)return;
  if(e.request.mode==='navigate' && ['/admin','/mobile','/chat'].includes(u.pathname)){e.respondWith(fetch(e.request).catch(()=>caches.match('/offline.html')));return;}
  if(u.search||!ASSETS.includes(u.pathname))return;
  e.respondWith(fetch(e.request).catch(()=>caches.match(e.request)));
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


@router.get("/offline.html", response_class=HTMLResponse)
def offline_page():
    return HTMLResponse("""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>智能客服 · 离线</title><main style="font:16px system-ui;max-width:400px;margin:36px auto;padding:20px"><h1>当前离线 / Offline</h1><p>实时聊天需要连接服务器。我们不会在设备上缓存客户消息或后台敏感数据。</p><p>重新连接网络后点击重试。</p><button onclick="location.reload()" style="padding:14px;font:inherit">重试 / Retry</button></main></html>""")
