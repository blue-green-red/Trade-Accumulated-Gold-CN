# 黄金积存金 AI 分析与真实账户建议

持续采集黄金行情、宏观指标、日历和快讯，按事件与价格变化触发 AI 分析。研究、真实账户建议和公众内容在同轮生成，使用 SQLite 保存行情、账户快照、建议、执行核对与通知记录。

当前默认模式为 `live_only`。历史模拟实验已停用，旧数据保留用于离线复盘。

## 先选择运行方式

| 项目 | Windows 本机 | Linux 服务端 |
|---|---|---|
| 京东账户来源 | 已登录的京东金融桌面客户端 | 已登录的京东网页专用会话 |
| 使用前提 | **京东金融保持运行，停在浙商积存金的新版主页面；在已登录且可交互的 Windows 用户会话运行** | 首次通过临时远程浏览器手动登录，后台复用会话 |
| 账户采集 | 浙商默认每分钟打开持仓明细，返回首页核对克重并取价，持仓变化时补采余额和条件单 | 报价、账户与历史分频只读采集 |
| 即时买卖 | 可预填克重，提交与密码由本人完成 | 展示建议，由本人操作 |
| 条件单 | 显式开启后可自动提交、核对和撤销五类条件单 | 不提交真实订单 |
| 默认看板 | `http://127.0.0.1:5173/` | `http://127.0.0.1:8080/`，可接 HTTPS |
| 数据库 | `monitor/data/desktop/monitor.db` | 默认 `monitor/data/monitor.db` |
| 安装指南 | [Windows 安装与运行](docs/windows.md) | [Linux 安装与部署](docs/linux.md) |

Windows 自动挂撤条件单与即时买卖预填是两种互斥模式。自动挂撤可在[账户 → 条件单](docs/windows.md#前端自动挂撤开关)中切换，保存后由连接层应用并在重启后保留。关闭开关、关闭模型或退出程序都不会自动撤销京东已经接受的条件单。

## 文档导航

| 要完成的事情 | 阅读文档 |
|---|---|
| 配置模型、通知渠道、代理、数据库与费率 | [共用配置](docs/configuration.md) |
| 本机安装、选择运行模式、添加支付凭据、停止与重启 | [Windows 指南](docs/windows.md) |
| 重启 Windows 后台并请求分析，理解脚本成功与排队状态 | [重启脚本](docs/windows.md#停止与重启) · [手动分析状态](docs/usage.md#手动分析与排队状态) |
| 安装 systemd、恢复京东网页登录、更新服务器 | [Linux 指南](docs/linux.md) |
| 使用看板、触发分析、理解挂单与通知状态 | [共用使用说明](docs/usage.md) |
| 排查采集、分析、挂单、通知故障；备份和恢复 | [运维与排障](docs/operations.md) |
| 发布域名、HTTPS 和配置证书续期 | [HTTPS 部署](docs/https.md) |
| 查看公众页面、公共 API 与发布两套前端 | [公众页面](docs/public-site.md) |
| 理解共用代码、提示词、测试、训练归档及离线复盘 | [开发与验证](docs/development.md) |

平台指南只描述该平台的安装与维护；分析、通知和订单规则集中在共用使用说明，配置默认值集中在共用配置及 [`.env.example`](.env.example)。

## 快速开始

先安装 Git，并克隆仓库：

```bash
git clone https://github.com/blue-green-red/Trade-Accumulated-Gold-CN.git
cd Trade-Accumulated-Gold-CN
```

### Windows 本机

准备 Python 3.10+、Node.js 22.12+。**先启动京东金融，完成登录，进入浙商积存金新版主页面，并保持客户端运行。** 以下命令在仓库根目录的 PowerShell 执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -X utf8 -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
npm --prefix frontend ci
.\scripts\start_desktop.ps1 -Bank zheshang
```

首次默认启动采集、后端和前端，AI 和微信发送未开启，自动挂撤初始关闭；重启时保留前端已保存的挂撤设置。**使用 AI 前须在本机安装并登录 Codex CLI**，见[安装步骤](docs/configuration.md#安装并登录-codex-cli)。按 [共用配置](docs/configuration.md) 填写 `.env`，再按 [Windows 运行模式](docs/windows.md#选择运行模式) 选择启动参数。运行中的服务应先按指南停止，避免重复启动占用端口。

已运行的新版桌面服务可使用 [`scripts/restart_desktop.ps1`](scripts/restart_desktop.ps1)：等待空闲、重启三个 Python 后台并请求一次手动分析，保留自动挂撤开关与模型选择，不重启京东客户端或 Vite。参数、首次升级限制和日志说明集中在 [Windows 重启指南](docs/windows.md#停止与重启)。

### Linux 服务端

准备 Python 3.10+、venv 与 pip；在仓库根目录执行：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
test -f .env || cp .env.example .env
chmod 600 .env
```

编辑 `.env` 后，分别在三个终端启动：

```bash
.venv/bin/python -m monitor --dry-run
.venv/bin/python -m monitor.web
.venv/bin/python -m monitor.jd_live_sync
```

`--dry-run` 仅关闭微信发送，仍可能运行已启用的 AI。京东账户首次登录、启用银行和 systemd 配置见 [Linux 指南](docs/linux.md)。服务器直接使用仓库内构建好的静态页面；修改前端后才需要 Node.js。

## 首次运行验收

1. 看板能打开，账户页展示所选银行，账户与报价时间持续更新。
2. 手动刷新后，电子户余额和待成交明细均已核实；读取失败应显示未知，不能把未知视为零。
3. 开启 AI 后，在模型控制中确认后端可用，手动触发一轮并在记录中确认成功或具体失败原因。
4. 使用微信时，先在手机关注并开通接收渠道，再完成 token 配置、前端订阅和启动时开启通知发送，详见 [手机微信开通](docs/configuration.md#手机微信开通-pushplus)。
5. 使用 Windows 自动条件单时，确认支付凭据、执行模式及京东新版主页均已就绪；以京东待成交记录核实结果。

详细步骤和状态解释见 [使用说明](docs/usage.md)，常见失败见 [排障表](docs/operations.md#常见问题)。

## 共用代码与数据

三个共用 Python 入口：

- `monitor`：行情、模型队列、分析校验和通知。
- `monitor.web`：看板、API、登录保护与静态页面。
- `monitor.jd_live_sync`：按 `web/desktop` 数据源采集启用账户；Windows 也在此进程处理桌面执行请求。

两种运行方式共用模型输入、提示词、建议结构、资金校验、账户快照和 Vue 页面。平台差异集中在采集来源、桌面连接层、进程锁及启动方式，详见 [代码职责表](docs/development.md#代码职责)。

Linux 与 Windows 各自使用自己的数据库。代码更新不会自动合并两机数据，远端重启也不会更新本机代码或停止本机程序。`.env`、数据库、浏览器会话和支付凭据均不提交 Git。

## 历史资料与来源

- [已停用模拟实验](docs/simulation-archive.md)：仅供解释历史记录。
- [旧版独立 Skill](docs/legacy-skill.md) 与 [早期规划](docs/ROADMAP.md)：兼容及历史参考。
- 重整前的技术细节、历史测速与部署记录可查 [旧 README 快照](https://github.com/blue-green-red/Trade-Accumulated-Gold-CN/blob/62c8e9f81662a226fb6f7ff9d69f2deae5da721f/README.md)，其中运行描述可能已过期，当前使用以本文档导航为准。

本仓库基于 [PlevanTem/Trade-Accumulated-Gold-CN](https://github.com/PlevanTem/Trade-Accumulated-Gold-CN) 持续开发，沿用上游 MIT 声明。AI 建议与收益情景不构成收益保证；实际挂单、成交和费用以京东及银行记录为准。
