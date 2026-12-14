# 平台接入指南（官方通道版 · 国内 + 海外）

这套系统坚持的是「合规自动化」，不是「规避检测」。所以每个平台都只走官方开放平台提供的客服消息接口：拿卖家自己的授权、用平台发的消息回调、调平台给的回复接口。这样平台的风控看到的是一个正常的、经过授权的客服应用——不是异常登录，也不是外挂。

> 下面列的是接入路径和能力说明。具体接口地址、字段名、权限包名以各平台**当前官方文档**为准（平台每年都会改版，接入前务必核对最新版）。

## 各平台官方通道

| 平台 | 开放平台 | 需要的能力 | 接入方式 |
|---|---|---|---|
| 淘宝 / 天猫 | 淘宝开放平台（阿里开放平台） | 客服消息 API、订单 API | 卖家授权 isv，订阅消息回调，官方 API 回复 |
| 京东 | 京东开放平台（宙斯） | 客服消息、京东咚咚开放接口 | 商家授权，回调 + 官方回复接口 |
| 拼多多 | 拼多多开放平台 | 消息推送、客服回复 | 店铺授权，webhook + 官方 API |
| 抖音电商 | 抖音开放平台 / 抖店 | 客服消息、飞鸽开放接口 | 店铺授权，回调 + 官方回复 |
| 小红书 | 小红书开放平台 | 客服/私信接口（以实际开放范围为准） | 商家授权，回调 + 官方 API |
| 快手小店 | 快手开放平台 | 客服消息接口 | 店铺授权，回调 + 官方 API |
| 微信小店 / 视频号 | 微信开放平台 / 视频号小店 | 客服消息接口 | 授权 + 官方客服消息接口 |
| 独立站 | 本系统自带挂件 | 无需平台授权 | 贴一段 JS 即可，已实现 |

## 海外平台（重点：Ozon）

> 先说实话：**当前只有一个适配器骨架，没有真机联调，不能对外宣称已接入 Ozon。**
> 真正能用，必须拿到卖家自己的 Ozon 官方授权；没有授权就是无米之炊，跟系统写得再好无关。

| 平台 | 官方通道 | 当前状态 | 需要什么才能真接 |
|---|---|---|---|
| Ozon | Ozon Seller API（卖家后台 API Key + Chat API） | 适配器骨架已写，未联调 | 卖家 Client-Id / Api-Key、订阅聊天 webhook、按当前官方文档核对字段 |
| Wildberries | Wildberries Seller API / 聊天接口（以官方文档为准） | 未实现 | 卖家授权 token + 官方回调 |
| Amazon | Selling Partner API（Messages API） | 未实现 | AWS 应用授权 + SP-API 角色 |
| Shopify | Admin API / Customer Conversations | 未实现 | 店铺 access token + webhook |
| TikTok Shop | TikTok Shop Open API（客服消息） | 未实现 | 店铺授权 + 官方消息回调 |
| eBay / Etsy / AliExpress | 各自开放平台客服/消息接口 | 未实现 | 逐个申请官方权限 |

**为什么不能一键全接：** 每个平台接口协议、签名算法、权限审核、回调格式都不同，且必须逐个用卖家账号授权。
承诺"一键接通所有平台"的，要么是骗，要么在走灰色通道——后者会封号，也会让运营者承担责任。

### Ozon 接入步骤（拿到授权后照做）

1. 卖家登录 Ozon Seller 后台 → 创建 API Key，记下 `client_id` 与 `api_key`。
2. 在 `.env`（或服务器环境变量）配置：
   ```bash
   OZON_CLIENT_ID=卖家client_id
   OZON_API_KEY=卖家api_key
   OZON_WEBHOOK_SECRET=自定义随机串   # 用于 HMAC 验签，务必填
   ```
3. 在后台「店铺设置/概览」复制本租户的 widget_key，拼出 webhook 地址：
   `https://你的域名/api/adapter/ozon/webhook/{widget_key}`
4. 到 Ozon 卖家后台订阅聊天消息 webhook，指向上一步地址。
5. **按 Ozon 当前官方文档**核对 `backend/adapters/ozon.py` 里的 `SEND_MESSAGE_PATH`、
   请求字段名和签名头，改掉 TODO 占位；在沙箱跑通再切生产。
6. 客户发消息 → Ozon 推 webhook → 系统验签 → 复用 Answer() → 官方 API 回写。
   客户信息、限流、转人工与独立站完全同一套逻辑。

> 安全：webhook 地址带随机 tenant_key（不可猜）；未配置 `OZON_WEBHOOK_SECRET`
> 时验签默认拒绝，只有显式 `allow_unsigned_debug=True` 才放行本地调试请求。

## WhatsApp Business（翻译 + 自动回复，已实现）

面向外贸卖家最痛的**语言关**：客户用英文/俄文发文字或语音，系统自动译成中文走知识库应答，
再把回复译回客户语言；AI 回复带明示标识，命中投诉/情绪/转人工信号立刻交真人。

| 项目 | 说明 |
|---|---|
| 通道 | Meta 官方 WhatsApp Business Cloud API（不用任何协议号 / 非官方客户端） |
| 能力 | 文字翻译双向、语音消息下载转写后走同一应答链、语种自动识别（中/英/俄） |
| 合规 | HMAC-SHA256 验签（默认拒绝未签名）、明示 AI 标识、只回主动咨询、租户级限流 |
| 状态 | 代码已实现并回归测试；**需使用者自己的 Meta 账号与号码授权才能真发消息** |

> 先说实话：系统不代申请 Meta 账号、不代买号码、不预置任何客户凭据。
> 没有 Meta Business 后台的 App Secret / 长期 token / 电话号码 ID，接口会直接报错，不会假装接通。

### WhatsApp 接入步骤（拿到 Meta 授权后照做）

1. 使用者自己在 Meta Business 后台：建应用 → 添加 WhatsApp 产品 → 买号码 →
   创建系统用户并生成**长期 access token**，记下 App Secret、Phone Number ID。
2. 在 `.env`（或服务器环境变量）配置：
   ```bash
   WHATSAPP_APP_SECRET=你的AppSecret          # webhook 验签，必填
   WHATSAPP_ACCESS_TOKEN=你的长期token        # 下载语音 + 发消息
   WHATSAPP_PHONE_NUMBER_ID=你的号码ID
   WHATSAPP_VERIFY_TOKEN=自定义校验串         # 订阅握手用
   WHATSAPP_ASR_ENDPOINT=                    # 可选：语音转写端点，不填则语音引导改文字
   WHATSAPP_ASR_KEY=
   ```
3. 在后台复制本租户 widget_key，拼出 webhook 地址：
   `https://你的域名/api/adapter/whatsapp/webhook/{widget_key}`
4. 到 Meta Business → WhatsApp → Configuration 订阅 webhook，填入上面地址与 Verify Token，
   勾选 `messages` 字段；Meta 会发 GET 握手，token 匹配即完成订阅。
5. 客户发消息 → Meta 推 webhook → 验签 → 译中 → 统一 answer() → 回译 → 官方 API 回写。
6. 语音转写端点需为 OpenAI 兼容格式（`POST multipart`，返回 `{"text": "..."}`）；
   未配置时系统发多语言提示引导客户改发文字，**绝不假装听懂**。

> 费用：Meta 自 2026-10 起按已送达消息条数计费，每号每月约 1000 条 service 类消息免费，
> 具体免费额度与费率以 Meta 当期政策为准；营销类模板消息通常不免费。费用由使用者自担。

## 为什么这样不会被平台判违规

平台风控针对的是这几类行为，本系统**全部不做**：

1. 模拟买家/客服登录网页端批量操作
2. 绕过官方 API 的频率限制或权限校验
3. 主动向未咨询的用户群发消息
4. 伪造设备指纹、IP 规避检测

反过来，官方开放平台给的是「正规军通行证」：授权来自卖家本人、调用留痕、权限可审计。这才是能长期稳定运行的做法。

## 接入一个平台的标准步骤

1. 在对应开放平台创建应用，申请客服消息相关权限
2. 让卖家完成店铺授权，拿到 access_token（平台保管，定期刷新）
3. 在本系统「店铺设置」里填入该平台的授权信息（加密存储）
4. 配置 webhook 地址指向 `/api/adapter/<平台>/webhook`
5. 在 `backend/adapters/` 下按 `base.py` 的契约实现三个方法：
   - `verify_signature()` — 校验平台回调签名
   - `parse_message()` — 提取客户 ID 和消息文本
   - `send_reply()` — 调官方 API 回写
6. 用平台提供的沙箱环境跑通再上线

## 合规红线（写进软件许可协议）

- 不提供任何「防检测 / 防封号 / 模拟人工」功能
- 不主动群发，只响应客户发起的会话
- 每个访客有频率上限，超限自动限流
- 转人工关键词命中或连续答不上来，立即停止 AI 应答
- 客户信息按平台规则存储，不用于二次营销
