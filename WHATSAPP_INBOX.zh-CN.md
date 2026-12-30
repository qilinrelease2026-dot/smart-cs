# WhatsApp 商业客服接入与验收

本功能接收客户文字和语音通知。默认只收件，按本地配置决定是否开放人工回复或自动回复。适用单进程、单店铺、单商业号码。客服消息接入与语音通话接入相互独立。

## 先验证收件

1. 在 Meta 使用自己获授权的 WhatsApp Business 测试号码。为测试环境单独建店并备份数据库。启动时会新增 whatsapp_records 和 whatsapp_early_receipts 两张表，旧会话只保留查看权限。
2. 从服务进程环境注入 WHATSAPP_TENANT_SLUG、WHATSAPP_PHONE_NUMBER_ID、WHATSAPP_APP_SECRET、WHATSAPP_VERIFY_TOKEN。前两项分别为店铺 slug 和商业电话号码 ID。两项密钥独立设置，禁止放入前端或提交到仓库。示例文件仅供参考，启动脚本不保证自动加载。
3. 使用 HTTPS 订阅 [Meta 官方 Cloud API](https://www.postman.com/meta/whatsapp-business-platform/overview) 的 messages 通知。回调路径为 `/api/adapter/whatsapp/webhook/{widget_key}`。在反向代理和应用访问日志中屏蔽订阅查询串，防止记录校验令牌。请勿暴露开发服务器。用约定测试号码主动发一条不含客户数据的文字。
4. 后台「会话记录」查看配置状态及来信。重复推送按消息 ID 去重。语音在收件模式仅显示通知。未支持的图片、视频等内容请在官方渠道核对。
5. 在本地结案后，历史记录保留，再次来信建立新会话。结案本身不会向客户发送消息，也不会更改官方客户端状态。

## 需要发送时再开启

| WHATSAPP_SEND_MODE | 行为 |
|---|---|
| 留空或其他值 | 仅收件。不会调用下载、语音转写、翻译或发送接口。 |
| manual | 坐席确认联系人与原文后提交。人工文本按原文发送。 |
| auto | 额外允许新会话自动应答。多条同批来信全部存档，只为该会话最新一条生成回复。人工接管后停止自动应答。模型故障转人工。 |

发送还需配置 WHATSAPP_ACCESS_TOKEN 和 Meta 应用当前支持的 WHATSAPP_GRAPH_VERSION（格式 v数字.数字）。先在测试号验证凭据、授权及服务器时钟，缺项时只收。开启 auto 前检查商家话术、外部模型数据处理范围和媒体授权，配置相应翻译与语音服务。语音转写需独立的 WHATSAPP_ASR_KEY 和 HTTPS 的 WHATSAPP_ASR_ENDPOINT，下载按[所属号码核验](https://www.postman.com/meta/whatsapp-business-platform/request/ptjyi84/retrieve-media-url)。未支持的媒体主机或超出 16 MiB 的媒体转人工。此前只收件或已转人工的会话保持人工状态。

点击会话，核对客户号码和原文，点「确认并回复 WhatsApp」。只有已验签的客户来信允许回复，采用[最近一条来信后 24 小时的服务窗口](https://whatsappbusiness.com/resources/resource-library/travel-solution-guide/)，过期等客户再次来信。本版本只提交文本，不发模板。每条最新来信至多保留一次人工提交、一次自动提交。任一提交尚未确认结果时，两者均不可重复提交。

点击左侧会话刷新回执。[平台受理](https://www.postman.com/meta/whatsapp-business-platform/request/8gvd47s/send-text-message)后继续等待[已发出、已送达或已读通知](https://www.postman.com/meta/whatsapp-business-platform/http-request/13382743-6716a047-77e9-470c-af51-8a4f70f90ac3)。没有回执时不能推定已送达。超时或网络中断需先在官方渠道核查，不自动重发。后台接管不能撤销已提交的请求。

## 运行边界

- 仍按单进程部署。会话写锁和自动草稿任务属于当前进程，进程中断会使未完成的草稿停止，来信仍可查看。
- 若已验签的回执先于平台提交响应到达，系统只为同店、同商业号码、同联系人的在途回复暂存候选回执。每条回复最多保留 32 个不同的消息 ID，重复回执仅保留进度更高的状态。收件进程退出并重启后，共用同一本机 SQLite 文件的发信进程仍可读取已提交的候选回执。
- 只有平台返回的消息 ID 与候选回执一致时，才会在同一事务中登记送达进度并清除该回复的候选项。候选项有效期 5 分钟，过期项在后续回执或回复写入时清理。超限或过期可能造成状态滞后。
- 发信进程若在取得并写入消息 ID 之前中断，系统无法靠联系人判断哪条消息已送达。请先核对官方消息记录，切勿清除数据库或反复点击重发。跨机器、断电恢复及多进程完整业务流程仍需独立验收。
- 本机测试通过签名模拟来信和模拟上游响应完成。真实授权、官方回调、消息送达及费用需在目标环境另行验证。商户测试号验证完成且已获授权后再启用业务流量。

在项目目录执行离线测试，使用已安装 backend/requirements.txt 的 Python 环境。

```sh
PYTHONPATH=backend python -m unittest discover -s tests -v
```
