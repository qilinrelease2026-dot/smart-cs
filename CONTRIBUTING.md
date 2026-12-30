# 参与贡献 / Contributing

谢谢你有兴趣让这个项目变得更好。无论你是报一个 bug、提一个想法，还是直接改代码，都欢迎。

本项目采用 **AGPL-3.0** 开源（见 `LICENSE`）。一句话：你可以自由使用、修改、私有部署；如果把改过的版本通过网络对外提供服务，需要向用户提供你修改版的源码。商业授权可联系 majiaao@kylinmake.cn。

---

## 在开始之前：三条红线

这个项目卖点就是**合规**。任何贡献都不能突破下面三条，否则不会被合并：

1. **不做绕过平台风控、模拟人工、伪造设备信息**的功能；
2. **不主动群发/骚扰**，只响应客户主动发起的咨询；
3. **不编造数据**——物流、价格、承诺，查不到就转人工，绝不瞎编。

详见 `README.md` 的「合规红线」一节。

---

## 我能怎么贡献？

### 1. 报 Bug

用 [Bug 报告模板](.github/ISSUE_TEMPLATE/bug_report.md) 提 Issue，写清：怎么复现、期望行为、实际行为、环境（系统/Python 版本）、日志或截图。信息越全，修得越快。

### 2. 提功能建议

用 [功能建议模板](.github/ISSUE_TEMPLATE/feature_request.md) 提 Issue，说清：解决什么问题、你设想的方案、有没有替代方案。

### 3. 改代码

1. **Fork** 本仓库，从 `main` 切一个分支，命名如 `fix/xxx` 或 `feat/xxx`；
2. 按下面「开发环境」搭好环境；
3. 小步修改，写清提交信息（如 `fix: 修复xxx` / `feat: 增加xxx`）；
4. 自测通过后发 **Pull Request**，按 PR 模板填写，说明改了什么、怎么验证的。

---

## 开发环境

```bash
cd backend
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt   # Windows
# macOS/Linux: .venv/bin/python -m pip install -r requirements.txt
.venv/Scripts/python.exe -m uvicorn main:app --host 0.0.0.0 --port 8765
```

打开 `http://localhost:8765/admin`，演示账号 `admin` / `首次启动生成的独立密码（backend/data/admin-initial-password.txt）`。

- 不设 `ZHIPUAI_API_KEY` 也能跑（自动降级为知识召回应答），核心功能可测。
- 配置示例见 `.env.example`；**不要把真实密钥、`.env`、`backend/data/` 提交进来**（`.gitignore` 已排除）。
- Windows 用户可直接双击 `一键安装.bat` 一键搭环境。

---

## 代码约定

- **后端**（`backend/`）：FastAPI + SQLAlchemy，函数职责单一；新增数据表要走轻量迁移，别重建老库。
- **前端**（`frontend/index.html`）：单文件，新文案若需三语，记得同步补进 `I18N.en` / `I18N.ru` 字典。
- **挂件**（`widget/widget.js`）：自包含、零依赖，界面文案走 `L()` 多语言字典，别硬编码中文。
- **多租户**：任何查询都要带 `tenant_id` / `widget_key` 过滤，杜绝数据串号。
- **安全**：验签、鉴权、限流不能省；对外链接用 `target="_blank"` 时补 `rel="noopener"`。

---

## 提交前自查清单

- [ ] 没有提交任何密钥、`.env`、`*.db`、`backend/data/` 内容；
- [ ] 没有引入绕过平台规则、编造数据的逻辑；
- [ ] 新增/修改的功能已在本地跑通（接口 200、页面正常）；
- [ ] 涉及界面文案的，中/英/俄三语都已同步；
- [ ] 提交信息写清「改了什么、为什么」；
- [ ] 尊重其他贡献者，见 [行为准则](CODE_OF_CONDUCT.md)。

---

## 需要帮忙？

提 Issue，或发邮件到 **majiaao@kylinmake.cn**（定制开发、私有部署、平台官方授权对接也走这个邮箱）。商业合作与 bug 反馈都欢迎。
