# 云服务器部署指南 —— 手机在外面随时能用，电脑可以关

这份文档解决一个问题：**客服下班只带手机，电脑关机，手机照样能进后台。**

局域网扫码（`http://192.168.x.x`）只在同一个 WiFi 下有效；手机走 4G 就找不到你家的电脑。
想彻底解决，只有把这套系统放到一台**24 小时开机的云服务器**上。本指南从零到能扫码，照抄即可。

---

## 先说成本与前提

| 项目 | 说明 |
|---|---|
| 服务器 | 腾讯云轻量 / 阿里云轻量，2核2G、30–60 元/月，选 Ubuntu 22.04 |
| 域名 | 一个你自己买的域名（`.com` / `.cn` 都行，约 10–60 元/年） |
| HTTPS | 用 Let's Encrypt 免费证书，本指南已包含自动配置 |
| 总耗时 | 第一次约 40 分钟，熟了 10 分钟 |

> 只想先免费试、电脑能一直开着？用 `setup-remote-access.bat`（Tailscale），不花一分钱，电脑关机则不适用。

---

## 第 1 步：买服务器并放行端口

1. 腾讯云轻量应用服务器 / 阿里云轻量，镜像选 **Ubuntu 22.04**，地域随便（国内用户选国内节点）。
2. 防火墙（安全组）放行这三个端口：`22`（SSH）、`80`（HTTP）、`443`（HTTPS）。
3. 记下服务器的**公网 IP**，下面用 `1.2.3.4` 代替。

## 第 2 步：域名解析

到你的域名服务商，加一条 A 记录：

```
主机记录：cs       （即 cs.你的域名.com）
记录类型：A
记录值：  1.2.3.4   （你的服务器公网 IP）
```

解析生效要几分钟，可用 `ping cs.你的域名.com` 验证，能 ping 通 IP 就对了。

## 第 3 步：登录服务器装环境

在你自己的电脑上开 PowerShell（Windows）或终端（Mac），SSH 登录：

```bash
ssh root@1.2.3.4
```

上去后依次执行（整段复制，一次粘贴）：

```bash
apt update && apt upgrade -y
apt install -y python3 python3-venv python3-pip nginx certbot python3-certbot-nginx git
```

## 第 4 步：上传项目代码

在你自己电脑上，把 `smart-cs` 整个文件夹传到服务器。Windows 可用 `scp`：

```bash
scp -r ./smart-cs root@1.2.3.4:/opt/
```

服务器上确认到位：

```bash
ls /opt/smart-cs/backend/main.py
```

## 第 5 步：建虚拟环境、装依赖、初始化数据库

```bash
cd /opt/smart-cs/backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 -c "import sys;sys.path.insert(0,'.');import db;db.init_db();print('DB ready')"
```

> 智谱 Key 可先不填，系统会用知识召回降级应答。要填就 `export ZHIPUAI_API_KEY=你的key`，
> 或写进 `/opt/smart-cs/backend/.env`（参考 `.env.example`）。

## 第 6 步：用 systemd 让它开机自启、崩了自动拉起

创建服务文件：

```bash
cat > /etc/systemd/system/smartcs.service <<'EOF'
[Unit]
Description=SmartCS Customer Service
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/opt/smart-cs/backend
Environment=PATH=/opt/smart-cs/backend/.venv/bin
ExecStart=/opt/smart-cs/backend/.venv/bin/uvicorn main:app --host 127.0.0.1 --port 8765
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable smartcs
systemctl start smartcs
systemctl status smartcs
```

看到 `active (running)` 就成功。测试一下：`curl http://127.0.0.1:8765/mobile` 有 HTML 返回即正常。

> 注意这里 uvicorn 只监听 `127.0.0.1`，由 nginx 对外，避免把服务直接暴露到公网。

## 第 7 步：nginx 反向代理 + 免费 HTTPS 证书

创建站点配置（把域名换成你自己的）：

```bash
cat > /etc/nginx/sites-available/smartcs <<'EOF'
server {
    listen 80;
    server_name cs.你的域名.com;

    location / {
        proxy_pass http://127.0.0.1:8765;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_http_version 1.1;
        proxy_read_timeout 120s;
    }
}
EOF

ln -s /etc/nginx/sites-available/smartcs /etc/nginx/sites-enabled/
nginx -t && systemctl reload nginx
```

申请免费证书（自动改 nginx 配置、自动续期）：

```bash
certbot --nginx -d cs.你的域名.com
```

按提示填邮箱、同意条款。成功后 nginx 会自动跳到 HTTPS。

## 第 8 步：手机扫码使用

1. 电脑浏览器打开 `https://cs.你的域名.com/mobile`，页面上有二维码。
2. 手机（任意网络，4G 也行）扫码 → 打开后台 → 登录。
3. 浏览器菜单选「添加到主屏幕」，以后点图标进，跟 App 一样。
4. **现在电脑可以关机了**，服务器 24 小时替你跑。

---

## 常用运维命令

```bash
systemctl restart smartcs      # 重启服务
systemctl status smartcs       # 看状态
journalctl -u smartcs -f       # 看实时日志
certbot renew                  # 手动续证书（其实会自动）
```

## 安全提醒（别省）

1. **改默认密码**：装好后第一件事登录后台，把 `admin / admin123` 改掉。
2. **不要关 HTTPS**：客户在公网输账号密码，走 HTTP 等于裸奔。
3. **定期备份数据库**：数据库在 `/opt/smart-cs/backend/data/`，打包丢到别处即可。
4. **密钥别传 GitHub**：`backend/data/secret.key` 和 `.db` 已在 `.gitignore` 排除。

## 出问题了

按这个顺序自查：

| 症状 | 检查 |
|---|---|
| 手机打不开 | 服务器安全组 443 是否放行、域名解析是否生效、`systemctl status smartcs` |
| 证书报错 | `certbot renew --dry-run` 看报错；域名必须已解析到本机 |
| 502 Bad Gateway | uvicorn 没起来：`journalctl -u smartcs -f` 看日志 |
| 登录进不去 | 数据库是否初始化（第 5 步）、密码是否被改过 |

还不行就发邮件到 **majiaao@kylinmake.cn**，把上面命令的输出截图一起发，一般当天回。
