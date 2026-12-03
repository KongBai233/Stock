<div align="center">

# 📈 Stock · A 股 / 港股 AI 看盘与决策工作台

[![CI](https://github.com/KongBai233/Stock/actions/workflows/ci.yml/badge.svg)](https://github.com/KongBai233/Stock/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![Node.js 20+](https://img.shields.io/badge/node-20%2B-5FA04E.svg)](https://nodejs.org/)

> 面向 A 股 / 港股自选股的实时看盘与 AI 决策工作台：今日总览看盘台、个股技术工作台、热点题材联动、策略问股、模拟盘与告警闭环。

[**快速开始**](#-快速开始) · [**功能模块**](#-功能模块) · [**核心配置**](#-核心配置) · [**目录结构**](#-目录结构) · [**文档**](#-文档) · [**致谢与开源协议**](#-致谢与开源协议)

</div>

---

## 📖 项目简介

Stock 是一套本地优先的股票分析与看盘系统：后端为 FastAPI（Python 3.10+），前端为 React 19 + Vite + Tailwind 的 Web 工作台，另提供 Electron 桌面端（`apps/dsa-desktop`）。

它解决三件事：

1. **看得清** —— 今日总览把 A 股 / 港股自选股按分组铺开，实时行情、涨跌幅、盘面涨跌家数、持仓与告警状态一屏可见；点进个股工作台即可查看日 K、均线、成交量、RSI、MACD 等技术指标。
2. **想得清** —— 接入任意大模型后，可对自选股做批量 AI 分析与决策分析、Agent 多轮策略问股，并在「AI 建议」页沉淀可跟踪的决策信号。
3. **做得住** —— 提供模拟盘下单、策略回测、告警规则与通知推送，以及用量统计与系统设置，形成「选股 → 分析 → 模拟 → 告警」的完整闭环。

> 本项目基于开源项目 [ZhuLinsen/daily_stock_analysis](https://github.com/ZhuLinsen/daily_stock_analysis)（MIT License）二次定制与功能扩展，详见文末[致谢与开源协议](#-致谢与开源协议)。

---

## ✨ 功能模块

### 1. 顶部通栏导航与今日总览看盘台（`/today`）

- **全宽吸顶分组导航**：桌面端为 11 个入口横向排列并以分隔线分成 3 组，移动端切换为紧凑顶栏 + 左侧抽屉。
- **顶部紧凑状态栏**：CN / HK 交易时段、优先事项、实盘投资组合、生效告警、模拟盘概览。
- **自选分组看盘**：A 股与港股分组列表，红涨绿跌徽章、盘面涨跌家数与领涨领跌标的，支持即时搜索、分组筛选、表头排序。
- **持仓联动**：实盘 / 模拟盘持仓徽章（含数量与浮动盈亏百分比），并提供「仅看持仓」一键筛选。
- **页内快捷操作**：内联表单添加自选（6 位 A 股 / ETF 或 5 位港股代码，可填分组与备注），按分组发起批量 AI 分析（提交前有确认步骤）。
- **盘中自动刷新**：行情自动刷新间隔可选 `关闭 / 30 秒 / 60 秒`（默认关闭，浏览器本地记住选择），仅在交易时段且页面可见时静默轮询；盘后 / 休市自动暂停并提示「盘后已暂停」。

### 2. 批量行情与真实时效 / 复权口径

- `POST /api/v1/stocks/quotes/batch`：批量行情接口，单次最多 50 只、自动去重并保持顺序，**单只失败不阻断整批返回**。
- A 股与场内 ETF 走腾讯 / 新浪直连取数，服务端带 25 秒内存缓存与防击穿锁，避免自选较多时整页等待。
- 行情时间取数据源真实上报时间并按**东八区**展示；基于交易所交易日历区分盘中 / 盘后判断行情是否过期，无可靠时间戳时明确显示「时效未知」。
- 日线的复权口径（前复权 / 不复权等）透明展示在界面上，数据源切换时口径随实际参数变化，不做美化。

### 3. 个股工作台（`/securities/:market/:symbol`）

- **图表**：日 K 线叠加 MA5 / MA10 / MA20 / MA60 均线，副图提供成交量、RSI 14、MACD(12, 26, 9)，区间支持近 30 / 60 / 120 日与全部切换。
- **辅助信息**：多模型共识结论、关联新闻、持仓与风险提示。
- **跨页联动**：头部可直达「AI 问股」（自动带出标的与名称）、「首页分析」（预填代码但不自动触发扣费）、「模拟盘下单」（自动展开新建提案）。
- **告警**：工作台内可原地一键新建告警规则（价格突破 / 涨跌幅、方向、阈值默认带入参考价），并查看该标的生效中的规则与最近触发记录。

### 4. A 股热点联动与 Sequoia-X 策略候选复盘（`/screening`）

- **热点题材**：展示最多 5 个 A 股热点，支持同交易日同来源快照的**热度变化对比**。
- **自选命中与放量异动**：题材详情可筛选自选命中标的与量比 ≥ 2 的放量异动标的。
- **采样策略**：总览页支持原地手动刷新，也可开启「盘中自动采样」（默认关闭，开启后仅在 A 股交易时段且页面可见时每 5 分钟抓取一次可比快照，盘后暂停采样、不发起外网请求）。
- **Sequoia-X 候选**：支持导入收盘后导出的 CSV（自动去重）、查看入选理由、忽略 / 恢复、加入自选，并基于已保存日线做 1 / 3 / 5 个交易日涨跌幅复盘。

### 5. AI 决策分析、策略问股与完整工作流

| 页面 | 路由 | 用途 |
|------|------|------|
| 决策仪表盘 | `/` | 手动分析自选股，查看评分、趋势、买卖点位、风险警报与催化因素 |
| 策略问股 | `/chat` | Agent 多轮追问，支持均线、缠论、波浪、趋势、热点、事件等内置策略 |
| 投资组合与风险 | `/portfolio` | 实盘持仓、成本与浮动盈亏、组合风险暴露 |
| AI 建议 | `/decision-signals` | 决策信号建议池与后验跟踪 |
| 模拟盘 | `/paper-trading` | 模拟下单、持仓跟踪与收益统计 |
| 回测 | `/backtest` | 策略回测与结果对比 |
| 告警中心 | `/alerts` | 告警规则管理、触发记录与通知结果 |
| 用量统计 | `/usage` | Token 用量与成本统计 |
| 系统设置 | `/settings` | 模型、通知、数据源、选股等配置 |

---

## 🚀 快速开始

### 方式一：Windows 本地运行（免 Docker，推荐日常使用）

```powershell
# 1. 克隆仓库
git clone https://github.com/KongBai233/Stock.git
cd Stock

# 2. 创建虚拟环境并安装依赖
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt

# 3. 准备环境变量（至少填写模型 API Key 与自选股列表）
copy .env.example .env
notepad .env

# 4. 首次构建前端（构建产物输出到仓库根目录 static/）
cd apps\dsa-web
npm install
npm run build
cd ..\..
```

然后启动服务：

```powershell
.\.venv\Scripts\python.exe main.py --serve-only --host 127.0.0.1 --port 8000
```

启动后访问 **<http://127.0.0.1:8000/today>**（今日总览看盘台）。

> **日常复启**：前端已构建完成且未改动前端源码时，可跳过自动构建，让启动更快：
> ```powershell
> $env:WEBUI_AUTO_BUILD = 'false'
> .\.venv\Scripts\python.exe main.py --serve-only --host 127.0.0.1 --port 8000
> ```
> `WEBUI_AUTO_BUILD` 默认为 `true`，此时后端启动会检查前端产物并在需要时自动编译；改为 `false` 后只校验已有产物，不再自动构建。改动过 `apps/dsa-web/` 源码时，请重新执行 `npm run build` 或把该变量改回 `true`。

### 方式二：CLI / Docker Compose / GitHub Actions（可选）

**命令行**

```powershell
# 直接跑一轮分析并按配置推送
.\.venv\Scripts\python.exe main.py

# 指定标的 / 仅看大盘复盘 / 只跑不推送 / 定时任务
.\.venv\Scripts\python.exe main.py --stocks 600519,hk00700
.\.venv\Scripts\python.exe main.py --market-review
.\.venv\Scripts\python.exe main.py --dry-run
.\.venv\Scripts\python.exe main.py --schedule

# 回测
.\.venv\Scripts\python.exe main.py --backtest --backtest-code 600519 --backtest-days 60
```

**Docker Compose**（需要本机已安装 Docker）

```powershell
# 仅启动 Web/API 服务
docker compose -f docker/docker-compose.yml up -d server

# 定时分析 + Web/API 服务
docker compose -f docker/docker-compose.yml up -d analyzer server
```

**GitHub Actions**

- `.github/workflows/00-daily-analysis.yml`：工作日 18:00（北京时间）自动执行分析并推送，也可在 Actions 页手动触发。
- `.github/workflows/ci.yml`：拉取请求到 `main` 时触发 CI（前端单测、桌面端单测、后端离线测试与 lint）。

> 定时任务与推送所需的环境变量、渠道配置请查阅 [完整配置与部署指南](docs/full-guide.md)。

---

## ⚙️ 核心配置项

全部可配置项见 `.env.example`，下表为最常用的几类（均为可选，按需填写）：

| 类别 | 变量 | 说明 |
|------|------|------|
| 大模型 | `DEEPSEEK_API_KEY`、`OPENAI_API_KEY` + `OPENAI_BASE_URL`、`GEMINI_API_KEY`、`ANTHROPIC_API_KEY` | 至少配置一个才能使用 AI 分析与策略问股；更多渠道见 [LLM 配置指南](docs/LLM_CONFIG_GUIDE.md) |
| 自选股 | `STOCK_LIST` | 逗号分隔，如 `600519,300750,002594`；分组与备注在 Web 端维护 |
| 行情数据源 | `TUSHARE_TOKEN` | 可选，A 股历史行情稳定性更高 |
| 行情数据源 | `LONGBRIDGE_OAUTH_CLIENT_ID`、`LONGBRIDGE_OAUTH_TOKEN_CACHE_B64` | 可选，补齐港股 / 美股量比、换手率、PE 等字段 |
| 新闻搜索 | `TAVILY_API_KEYS`、`SERPAPI_API_KEYS`、`BRAVE_API_KEYS`、`BOCHA_API_KEYS`、`MINIMAX_API_KEYS`、`SEARXNG_BASE_URLS` | 可选，影响舆情、公告与催化因素质量 |
| 通知推送 | `WECHAT_WEBHOOK_URL`、`FEISHU_WEBHOOK_URL`、`TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`、`DISCORD_BOT_TOKEN`、`SLACK_BOT_TOKEN` + `SLACK_CHANNEL_ID`、`EMAIL_SENDER` + `EMAIL_PASSWORD` | 可选，渠道细节见 [通知能力基线](docs/notifications.md) |
| 选股引擎 | `SCREENING_ENABLED` | 默认 `false`，开启后 `/screening` 入口与 API 可用 |
| Web 服务 | `WEBUI_ENABLED`、`WEBUI_HOST`、`WEBUI_PORT`、`WEBUI_AUTO_BUILD` | 本地 WebUI 开关与前端自动构建策略 |

> 未配置 token 型数据源时，系统使用内置的免费行情源（AkShare、Efinance、Baostock、YFinance、腾讯 / 新浪直连等）运行；免费源受上游限流与接口变动影响，稳定性不作保证。

---

## 📁 目录结构

```
Stock/
├── api/                  # FastAPI 应用与 v1 路由（/api/v1/...）
│   └── v1/endpoints/    # stocks、screening、monitoring、alerts、paper 等端点
├── src/                  # 核心业务：分析、行情获取、LLM、通知、组合、选股、交易
├── data_provider/        # 行情数据源适配层（akshare、efinance、tushare、tencent 等）
├── apps/
│   ├── dsa-web/          # React + Vite 前端（构建产物输出到 ../../static）
│   └── dsa-desktop/      # Electron 桌面端外壳
├── docker/               # Dockerfile 与 docker-compose.yml
├── docs/                 # 文档中心（见下方文档索引）
├── tests/                # 后端 pytest 测试
├── scripts/              # 运维与环境检查脚本
├── static/               # 前端构建产物
├── main.py               # 命令行入口（分析 / 调度 / WebUI 服务）
└── .env.example          # 环境变量模板
```

## 🧪 本地开发与测试

```powershell
# 后端测试
.\.venv\Scripts\python.exe -m pytest

# 前端（在 apps/dsa-web 下执行）
cd apps\dsa-web
npm run lint
npx vitest run
npm run build
```

---

## 📚 文档

| 文档 | 内容 |
|------|------|
| [文档中心](docs/INDEX.md) | 按场景查找全部文档的入口 |
| [完整配置与部署指南](docs/full-guide.md) | 环境准备、运行方式、配置说明与常见问题 |
| [Stock Desk 监控与运维指南](docs/stock-desk-monitoring.md) | 今日总览 / 个股工作台、监控调度、告警与发件箱机制 |
| [选股引擎](docs/screening-engine.md) | 选股代码边界、配置、热点与 Sequoia-X 候选 |
| [LLM 配置指南](docs/LLM_CONFIG_GUIDE.md) | 大模型渠道与多层配置方式 |
| [市场支持边界](docs/market-support.md) | 各市场覆盖范围与数据源能力边界 |
| [数据源稳定性与故障处理](docs/data-source-stability.md) | 各数据源的适用场景与 fallback 链路 |
| [模型裁决共识机制](docs/model-consensus.md) | 多模型共识的实现与边界 |
| [实时告警中心](docs/alerts.md) | 告警规则、状态机与通知投递 |
| [DecisionSignal 决策信号](docs/decision-signals.md) | AI 建议池字段语义与联动 |
| [模拟盘](docs/paper-trading.md) | 模拟下单与持仓跟踪 |
| [投资组合账本](docs/portfolio-ledger.md) | 持仓、成本与风险口径 |
| [通知能力基线](docs/notifications.md) | 各推送渠道配置说明 |
| [部署指南](docs/DEPLOY.md) | 服务器、Docker、systemd 等部署方式 |
| [桌面端打包说明](docs/desktop-package.md) | Electron 桌面端与 Web 产物打包 |
| [FAQ](docs/FAQ.md) | 常见运行与配置问题 |
| [更新日志](docs/CHANGELOG.md) | 版本变化与迁移说明 |

> `docs/README_EN.md` 与 `docs/README_CHT.md` 仍是上游基线版本，尚未同步本次功能改造。

---

## 🙏 致谢与开源协议

本项目基于开源项目 **[ZhuLinsen/daily_stock_analysis](https://github.com/ZhuLinsen/daily_stock_analysis)**（MIT License）二次定制与功能扩展，并在其基础上新增了今日总览看盘台、个股工作台、批量行情接口、真实行情时效与复权口径、热点联动与 Sequoia-X 候选复盘等能力。

- 本仓库沿用原项目的 MIT 许可证，许可证全文见 [LICENSE](LICENSE)，版权归属原项目作者 ZhuLinsen。
- 二次开发过程中引用的第三方组件已在 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 中单独声明（含选股模块参考的 AlphaSift，Apache License 2.0）。
- 原项目版权归其作者所有；本仓库仅在原项目授权范围内进行修改与扩展。

## ⚠️ 免责声明

本项目仅供学习和研究使用，不构成任何投资建议。所有行情、模型输出与复盘结果均由数据源与大模型生成，可能存在延迟、缺失或错误。股市有风险，投资需谨慎。使用者需自行判断并承担使用本项目产生的全部后果。
