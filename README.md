# SmartCS — Open-source AI Customer Service (v0.1)

> Language / 语言: **English** · [简体中文](README.zh-CN.md)

An open-source AI customer-service system for e-commerce sellers. Paste one snippet into your standalone store and it just works; for marketplaces, connect through official open APIs. Feed your product info, policies and FAQs into the knowledge base, and the assistant answers from that data. When it can't answer — or the customer asks for a human — the conversation is handed off to a live agent immediately.

**Core principle: compliance.** It only responds to conversations customers start. No mass messaging, no impersonating humans, no bypassing platform risk controls — only the automation platforms actually allow.

---

## About the author / Business inquiries

- **Author**: JAY MA
- **Email**: majiaao@kylinmake.cn (custom development, private deployment, official platform integrations — usually answered the same day)
- **Source**: https://github.com/qilinrelease2026-dot/smart-cs

Free and open source. For **paid custom work, private deployment, multi-platform official API integrations, or technical support**, use the email above.

---

## 1. Get it running

### Option A: One-click install on Windows (recommended for non-developers)

Double-click `一键安装.bat` — it creates the environment, installs dependencies, initializes the database and adds a desktop shortcut (SmartCS). After that, double-click the desktop shortcut to start, `停止客服系统.bat` to stop, and `卸载.bat` to uninstall (business data is kept).

### Option B: Command line

Requirements: Python 3.10+ (tested on 3.13).

```bash
cd smart-cs/backend
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt     # Windows
.venv/Scripts/python.exe -m uvicorn main:app --host 0.0.0.0 --port 8765
```

Open `http://localhost:8765/admin`. Demo account:

- Username `admin`, password `admin123`

Optional: set the `ZHIPUAI_API_KEY` environment variable to enable LLM answers; without it, lightweight knowledge retrieval is used — the product still works end to end.

> Key safety: when `CS_SECRET_KEY` is not set, the system generates a random 64-character key and saves it to `backend/data/secret.key` (stable across restarts). There is no forgeable default key. In production, set `CS_SECRET_KEY` explicitly and never commit `data/secret.key`.

### Opening it on a phone (PWA, no native app needed)

The phone opens the **merchant console** (view data, reply to messages, manage orders). The buyer side is the chat widget, already responsive.

1. The service listens on `0.0.0.0:8765`. On the computer, open `http://localhost:8765/mobile` — it shows a QR code.
2. Scan it with the phone camera → the console opens in the phone browser → use "Add to Home Screen" to make it behave like an app.

**Need it to work away from the same WiFi? Two options (for agents who only carry a phone):**

| Option | How | Can the PC be off? | Cost |
|---|---|---|---|
| A · Tailscale (free, try first) | Run `setup-remote-access.bat`; install Tailscale on PC and phone, sign in to the same account. Works remotely while the PC stays on | No — PC must stay on | Free |
| B · Cloud server (complete) | Deploy to a 24/7 VPS + domain + HTTPS, follow `DEPLOY.md` | **Yes — PC can be off** | ~$5–9/month |

`/mobile` auto-detects Tailscale: once installed and signed in, refresh and the remote-access QR code appears. The "How to use" page in the console has the same guide.

Both the console and the widget are mobile-friendly: single-column narrow layout, horizontally scrollable tables, 16px inputs to prevent iOS zoom; the widget panel goes full-width on phones. The console top bar switches between **中 / EN / RU** (remembered), and the widget greeting follows the selected language.

---

## 2. What's included

| Module | Status | Notes |
|---|---|---|
| Multi-tenant console | ✅ | Tenants fully isolated, no data crossover |
| Knowledge base | ✅ | Add single entries / bulk paste / enable-disable / delete / search |
| Order management | ✅ | Add single / JSON bulk import / edit / delete, tenant-isolated |
| Order-aware answers | ✅ | Recognizes "where's my order", reports real status/courier/tracking; structured answers even with no API key |
| Knowledge-gap discovery | ✅ | Auto-collects questions the bot couldn't answer, add them back in one click |
| Conversion dashboard | ✅ | AI resolution rate / handoff rate / lead inquiries / top questions / 14-day trend |
| Human-like replies | ✅ | Natural tone, light small talk, guides next steps, never pretends to be a human (while the widget clearly labels itself as AI, for compliance) |
| AI answers | ✅ | Zhipu GLM + knowledge retrieval + order context; graceful downgrade without a key |
| Human-handoff fallback | ✅ | Keywords / complaint intent / risk scenarios / **emotional intensity** / repeated failures trigger handoff, with the reason reported |
| AI-identity label toggle | ✅ | Shows "AI Assistant" by default (complies with labeling rules); sellers can turn it off in the console |
| AI address change | ✅ | After identity verification, the AI edits the order address: rejects already-shipped orders, keeps an audit trail, no lost writes under concurrency |
| Visitor IP / country insight | ✅ | Records standalone-store visitor IPs (detects CDN forwarding), resolves the country, shows distribution on the dashboard |
| Rate limiting | ✅ | Per-tenant + per-visitor limits, friendly message when exceeded |
| Conversation log | ✅ | Full history, with source platform and hit knowledge entries |
| Store settings | ✅ | Greeting, fallback text, thresholds, rate limits — all live-editable |
| Standalone-site widget | ✅ | Self-contained `widget.js`, paste one line |
| Marketplace adapters | 🟡 Skeleton | `backend/adapters/base.py` contract + integration docs |
| WhatsApp translation + auto-reply | ✅ | Meta official Cloud API: Chinese/English/Russian text & voice auto-translation and replies, explicit AI label; requires the operator's own Meta authorization |
| Plans & quotas | ✅ | Four tiers; seat / auto-reply / conversation limits per tier, blocked automatically when exceeded |
| Platform account provisioning | ✅ | Super admin creates stores, changes plans, enables/disables |
| Seat management | ✅ | Each store can open multiple agent seats with independent logins; the owner doesn't occupy a seat |

---

## 3. Plans & quotas

### Built-in plans and actual quotas (defined in `PLANS` in `backend/db.py`, editable)

| Tier | Seats (excl. owner) | Auto-replies | Conversations |
|---|---|---|---|
| trial | 1 | 100 | 500 / month |
| standard | 3 | 2,000 | 10,000 / month |
| pro | 10 | 20,000 | unlimited |
| private | unlimited | unlimited | unlimited |

> The table lists capabilities and quotas only — **no prices**. Pricing is left to whoever deploys it; edit `PLANS` to change limits.

**Notes**

- A "seat" is a support agent who can sign into the console independently; the store owner doesn't occupy a seat.
- Over-limit is blocked gracefully: knowledge-base full → new entries rejected; seats full → new agents rejected; monthly conversations exhausted → visitors get a friendly message. No 500 errors.
- Provisioning: sign in as super admin (default `admin`) → "🏢 Platform Management" in the sidebar. After creating a store, paste the generated widget key into the seller's site.
- Plan changes apply immediately: edit the numbers in `PLANS` and restart, or let the super admin override a single store's limits in the console.
- Recommended store count: under 100 per SQLite instance; move to PostgreSQL for larger scale — the quota logic doesn't change.

### Multi-tenancy & white-label

Each tenant is one seller account (`Tenant` table). To build a white-label version:
1. Add a `whitelabel` table for customer domain, logo and colors
2. Read widget styles from tenant config instead of hard-coding them in `widget.js`
3. Detect the tenant by domain on the login page and show that customer's branding

---

## 3.4 How this differs from built-in marketplace AI assistants

Marketplace bots (Taobao Xiaomi, Pinduoduo, etc.) only know **generic platform rules** — shipping windows, refund policies. When a buyer asks "**where is my order**" or "can I change my address", they can't answer, or just repeat generic rules. This product upgrades support from "answering knowledge" to "**a store assistant that knows orders and speaks like a human**":

| Dimension | Generic marketplace AI | This product |
|---|---|---|
| Order progress | Can't see the seller's orders, only repeats rules | With orders loaded, reports real status, courier and tracking |
| Recognition | Doesn't know who the buyer is | With `customer_ref`, identifies the buyer's most recent order |
| Tone | Mechanical FAQ repetition | Natural tone, small talk, next-step guidance, no human impersonation (while the widget clearly labels itself as AI) |
| Without an LLM key | Most stop working | Orders and knowledge still get structured answers — works out of the box |
| Branding | Platform's own image | Logo / assistant name / theme color / position all configurable, white-label ready |

**Three ways to feed orders to the assistant**:
1. Console → "📦 Order Management" → add one manually;
2. Same page → "Bulk Import" → paste a JSON array (each needs at least `order_no`);
3. The buyer types an order number or phone number in chat — the system matches it to that store's orders automatically.

**Recognizing logged-in buyers on a standalone store**: add `data-customer-ref="buyer phone or member ID"` (or `data-order-no="order number"`) to the widget snippet. When a logged-in buyer opens the page, the assistant knows their order without them typing a number.

**Never hand off a made-up answer (the trust bottom line, and the most expensive feature in competitors)**: almost every AI-support failure is hallucination — inventing a tracking number or quoting a price on the spot. This product hard-codes two rules: ① if a buyer asks about "my order" but it isn't in the system, ask for the order number — never fake it with generic shipping rules; ② if a buyer asks about price but the knowledge base has no explicit quote, hand off to a human — never invent a number. Leading products (Fin, Taotian) spend heavily on hallucination control; we block it at the answer layer with rules, and it passed dual-agent cross-validation.

---

## 3.5 Aligned with national standard GB/T 47746—2026

Effective 2026-09-01, 《顾客联络服务 人工与智能客户服务协同要求》 is the industry's first national standard for human-AI customer service coordination. Regulators and consumers are paying attention. This product implements several hard requirements:

| Standard requirement | How this product implements it |
|---|---|
| Human entry point clear and prominent, never hidden | Always-on "Hand off to human" button in the widget header, one tap |
| Explicit requests / complaint intent / risks to personal or property safety / low-frequency complex issues go to a human first | `handoff_reason()` in `llm.py` recognizes seven signal groups (including CN/EN/RU emotional phrases, all-caps shouting, repeated exclamation marks), hands off and reports the reason |
| After a threshold of failed AI responses, hand off automatically | After N consecutive failures, hand off (threshold configurable in the console) |
| Human-AI switch syncs identity and history, no repeating yourself | Conversation log kept; "history synced" prompt on switch |
| AI-generated content must be labeled | Greeting prefixed with "【AI Assistant】" |
| The enterprise is responsible for AI replies | Answers stay inside the knowledge base; no fabricated promises; no answer → hand off, never improvise |

---

## 4. Compliance boundaries

By design, this project:

1. Provides **no** feature to bypass platform risk controls, simulate human actions, or forge device information
2. Never mass-messages — only replies after a customer starts the conversation
3. Rate-limits: each visitor has a per-minute cap, with a friendly message when exceeded
4. Human fallback: handoff keywords / repeated failures stop AI replies immediately
5. Data isolation: tenant data is strictly isolated; customer information is never used for secondary marketing
6. Platform integrations use **only official open APIs**; credentials are stored encrypted

See `backend/adapters/PLATFORMS.md` for the list of official channels.

---

## 5. What's next

By priority:

1. **Get 1–2 platforms running end to end**: Taobao (largest volume) and Douyin (fast growth) recommended, strictly through official open-platform authorization
2. **Live agent takeover**: real-time agent replies in the console after handoff (currently handoff prompt + conversation log)
3. **More actions that get things done**: refunds and address changes are done; next are compensation coupons and shipping-expedite tickets, all requiring official API authorization
4. **Smart knowledge import**: extract Q&A from Excel / PDF / product-detail URLs
5. **Multi-instance deployment**: in-process throttling doesn't span processes; move rate-limit counters, conversation storage and throttle tokens to Redis/PostgreSQL at scale
6. **Billing loop**: plans are in place; payment integration and expiry reminders pending

---

## 6. Directory structure

```
smart-cs/
├── backend/
│   ├── main.py              # API entry (auth, knowledge base, conversations, settings, widget API)
│   ├── db.py                # Multi-tenant models
│   ├── llm.py               # Knowledge retrieval + Zhipu answers + anti-hallucination + rate limiting
│   ├── actions.py           # Actions: address-change executor (identity check / status check / audit trail)
│   ├── translate.py         # Multilingual detection & translation (zh/en/ru, reuses GLM, graceful fallback without a key)
│   ├── geo.py               # Visitor IP geolocation (cache + timeout fallback)
│   ├── mobile.py            # QR page, remote (Tailscale) detection, PWA assets
│   ├── adapters/            # Platform adapters (base contract + WhatsApp translation/reply + Ozon skeleton + official integration guide)
│   ├── requirements.txt
│   └── data/                # SQLite data + random secret (generated on first run, never commit)
├── frontend/index.html      # Merchant console (single file, light UI, mobile-ready + PWA + 中/EN/RU)
├── widget/widget.js         # Standalone-site widget (self-contained, mobile-ready, multilingual greeting)
├── hosting/                 # English hosting landing page + one-click Linux deploy script
│   ├── index.html
│   └── deploy.sh
├── 一键安装.bat / 启动客服系统.bat / 停止客服系统.bat / 卸载.bat
├── setup-remote-access.bat  # One-click Tailscale setup for remote phone access (free)
├── DEPLOY.md                # Cloud deployment guide (phone anywhere, PC can be off)
├── backend/adapters/PLATFORMS.md  # Domestic + overseas official platform channels
├── .env.example             # Environment variable sample (incl. Ozon / WhatsApp official credentials)
├── LICENSE                  # GNU AGPL-3.0 (full text)
├── CONTRIBUTING.md          # Contribution guide
├── CODE_OF_CONDUCT.md       # Code of conduct
├── .github/                 # Issue templates / PR template / discussions entry
└── README.md / README.zh-CN.md
```

**Stack**: FastAPI + SQLAlchemy + SQLite + Zhipu GLM, lightweight dependencies, runs in a single process.

**Concurrency**: SQLite WAL + busy_timeout, writes serialized in-process with conflict retries, connection pools 20+40. Tested at 30 threads / 60 concurrent requests, all 200. LLM calls have extra in-process throttling (default 0.25s interval, tune with `ZHIPU_MIN_INTERVAL`) + 429/5xx backoff with jitter, so free-tier QPS limits don't silently degrade answers into templates. For serious production scale, move rate-limit counters, conversation storage and throttle tokens to Redis/PostgreSQL.

---

## 7. License

**GNU Affero General Public License v3.0 (AGPL-3.0)**, copyright JAY MA. Full text in `LICENSE`.

Compared with MIT, the key AGPL constraints:

- **Free to use, modify, deploy privately, and use commercially**
- If you **modify the source and provide it to users over a network** (e.g. run a modified SaaS), you must make your modified version's **complete source** available to those users — AGPL's "network use counts as distribution" clause (section 13), preventing a take-and-close approach
- No warranty — see the license text

> Need closed-source commercial use? Contact majiaao@kylinmake.cn about a **commercial license** (dual-licensing can avoid the AGPL source-disclosure obligation).

Only official open interfaces are used. No capability to bypass platform risk controls, simulate human actions, or mass-harass. Please comply with the target platforms' terms and local law (including AI-generated content labeling rules).

---

## 8. Contributing

Bug reports, suggestions and patches are welcome:

- 📖 **[CONTRIBUTING.md](CONTRIBUTING.md)** — dev setup, conventions, pre-commit checklist
- 🐛 **[Report a bug](.github/ISSUE_TEMPLATE/bug_report.md)** / 💡 **[Suggest a feature](.github/ISSUE_TEMPLATE/feature_request.md)** — or use the matching template on the repo's Issues page
- 🤝 **[Code of Conduct](CODE_OF_CONDUCT.md)** — friendly, inclusive, respectful
- 📧 Custom work / private deployment / commercial licensing: **majiaao@kylinmake.cn**

Open source is hard work. Even a ⭐ star or one real bug report helps a lot.
