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
    """给启动脚本/扫码页用：同 WiFi 地址 + Tailscale 异地地址。"""
    port = request.url.port or 8765
    ts = tailscale_ip()
    data = {
        "urls": lan_urls(request),
        "local": f"http://localhost:{port}",
        "tailscale": f"http://{ts}:{port}" if ts else "",
    }
    return data


@router.get("/api/mobile/qr.png")
def mobile_qr(url: str = ""):
    """把指定地址渲染成二维码 PNG。仅接收本机/局域网 http 地址，防滥用。"""
    import qrcode
    from PIL import Image, ImageDraw

    if not url or len(url) > 200 or not url.startswith("http://"):
        return Response(status_code=400)
    clean = url.split("?")[0].rstrip("/")
    host = clean[7:].split(":")[0].split("/")[0]
    # 放行本机、局域网、Tailscale(100.64.0.0/10) 与自定义公网域名。
    # 二维码只是把字符串画成图片，不发起请求，无 SSRF 风险；
    # 这里限制长度与协议，防止被用来生成诱导扫码的钓鱼长链接。
    import ipaddress
    allowed = host in ("localhost", "127.0.0.1") or host.endswith(".ts.net")
    if not allowed:
        try:
            addr = ipaddress.ip_address(host)
            allowed = addr.is_private or ipaddress.ip_address(host) in ipaddress.ip_network("100.64.0.0/10")
        except ValueError:
            allowed = False  # 普通域名（如自建公网域名）暂不放行，避免滥用
    if not allowed:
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
    port = request.url.port or 8765
    ts_ip = tailscale_ip()
    ts_url = f"http://{ts_ip}:{port}" if ts_ip else ""
    cards = "".join(
        f'<a class="addr" href="{u}" target="_blank" rel="noopener">{u}</a>' for u in urls
    ) or '<div class="addr muted">未检测到局域网地址，请检查网络后刷新</div>'

    if ts_url:
        # 已装 Tailscale：直接给异地二维码，手机走 4G 也能连回这台电脑
        remote_block = f"""
<div class="remote ok">
  <div class="rtitle">✅ 检测到异地通道已就绪（Tailscale）</div>
  <p>下面这个码，手机用流量（4G/5G）在任意地方都能扫开，<b>前提：这台电脑保持开机联网</b>。</p>
  <div class="qrwrap"><img class="qr" alt="异地访问二维码" src="/api/mobile/qr.png?url={ts_url}"></div>
  <div class="addr">{ts_url}</div>
</div>"""
    else:
        # 没装：给出两条真实可行的路，不再让用户干等
        remote_block = """
<div class="remote">
  <div class="rtitle">🌍 手机离开这个 WiFi 还想用？两条路</div>
  <div class="opt">
    <b>方案 A · 免费：装 Tailscale（推荐先试）</b>
    <p>这台电脑装一个 Tailscale 客户端，手机也装、登同一个账号。相当于拉了根加密网线，手机用流量在天涯海角都能连回这台电脑。<b>代价：电脑得开着。</b></p>
    <p class="callout">装好后刷新本页，这里会自动出现异地二维码。不会装？双击运行安装包里的 <code>setup-remote-access.bat</code>（即「一键配置远程访问」），或发邮件问技术支持。</p>
  </div>
  <div class="opt">
    <b>方案 B · 彻底：部署到云服务器</b>
    <p>把整套系统放到一台 24 小时开机的云服务器上（约 30–60 元/月），配好域名和 HTTPS。手机在任何地方、连电脑都能关。<b>这是"下班只带手机"的终局方案。</b></p>
    <p class="callout">按安装包里的 <code>DEPLOY.md</code>（《云服务器部署指南》）一步步做，或发邮件让技术支持帮你部署。</p>
  </div>
</div>"""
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
.remote{{text-align:left;background:#eef4ff;border:1px solid #cfe0ff;border-radius:14px;padding:18px 20px;margin-top:18px}}
.remote.ok{{background:#eafaf2;border-color:#bfe9d6}}
.rtitle{{font-size:15px;font-weight:700;color:#28458c;margin-bottom:10px}}
.remote.ok .rtitle{{color:#12734e}}
.remote p{{color:#5a6678;font-size:13px;line-height:1.75;margin:6px 0}}
.opt{{background:#fff;border:1px solid #e4e9f2;border-radius:10px;padding:12px 14px;margin-top:10px}}
.opt b{{color:#1e2733;font-size:13px}}
.opt .callout{{background:#fff8e8;border-radius:8px;padding:8px 10px;color:#8a6200;font-size:12px}}
.remote .qrwrap{{margin:12px auto 8px}}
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
{remote_block}
<div class="foot">本系统由 <b>JAY MA® · KYLINT®</b> 开源 · <a href="https://kylinmake.cn">kylinmake.cn</a><br>卡住了？发邮件到 <a href="mailto:majiaao@kylinmake.cn">majiaao@kylinmake.cn</a>，一般当天回复。</div>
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
