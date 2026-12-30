# Cross-platform candidate / 跨平台候选版
One responsive browser application on iPhone Safari, Android Chrome, Windows and macOS browsers. Install via browser controls when available; no native App Store APK/IPA or OS integrations. HTTPS + configured PUBLIC_BASE_URL required for secure remote access. /mobile offers QR only for that configured origin, or locally detected LAN development addresses. No live message data is cached offline; reconnect before sending. After successful HTTPS installation the service worker serves a static offline notice on navigation failure.

## Setup
Windows: existing install/start scripts. macOS/Linux: python3 then `bash start.sh`.
Fresh database: admin password from CS_ADMIN_PASSWORD (unique 12–72 bytes) or generated in backend/data/admin-initial-password.txt, which is not published/served. Set environment variables on host (example file is not automatically loaded). Before upgrading, privately back up database and secret.key. Existing accounts using the old public bootstrap password are rotated at startup; platform admin uses configured/generated bootstrap password, other affected accounts require a secure reset by the owner or platform admin using authenticated POST /api/seats/{id}/password or /api/admin/tenants/{id}/owner-password. Existing admin and seat tokens become invalid when their password changes; no current production database was touched. Signed-in sessions expire after 12 hours; existing visitor sessions must reload widget.
Browser support is capability-based; physical devices and external messaging provider production integrations remain untested. Anonymous customer order data access/address mutation disabled pending verified merchant identity integration. External provider credentials bind to a single configured tenant via OZON_TENANT_SLUG / WHATSAPP_TENANT_SLUG; validate official provider credentials and sandbox before enabling. WhatsApp Business manual replies require explicit configuration and verified incoming messages. See [inbox setup](WHATSAPP_INBOX.zh-CN.md). Use the official client for other external channels. Optional IP geo lookup disabled by default; configured AI/translation services can receive message content, review disclosure and provider agreement before enabling them.

## Verification
Run `PYTHONPATH=backend .venv/bin/python tests/test_candidate.py -v`; optional browser smoke: install Playwright and Chromium then `python tests/browser_smoke.py`. Run backend test commands in tests/ and test on synthetic data. Do not expose development HTTP credentials over untrusted networks.

## 中文快速使用
- 四端：商家后台 `/admin`；聊天挂件可放入自有网站，或发送 `/chat?key=商家挂件Key` 独立聊天链接。
- 手机请打开 HTTPS /mobile 下载安装提示；Mac/Linux 用 bash start.sh。
- 安全升级：真实订单自助查改关闭，需人工核验；未配置绑定的外部渠道不能使用。
- 注意：未实测四台真机；浏览器自动测试需本地安装 Chromium；生产部署和 SDK 实际接入均未执行。
