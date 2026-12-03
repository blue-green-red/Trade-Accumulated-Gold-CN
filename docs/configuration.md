# 共用配置

[返回 README](../README.md) · [Windows](windows.md) · [Linux](linux.md)

## 配置文件与优先级

程序从仓库根目录读取 `.env`。首次复制 [`.env.example`](../.env.example)，保留原有配置，勿用示例覆盖已使用的密钥。

优先级为：**进程环境变量 > `.env` > 代码默认值**。支持 `KEY=VALUE`、引号及行尾注释。修改 `.env` 后重启读取这些配置的进程；网页模型开关和通知订阅存入数据库，保存后生效。

Windows 启动脚本会设置数据源、数据库、模型名单、执行模式和网页端口，因此这些项目以启动参数为准，具体见 [脚本覆盖项](windows.md#启动参数与配置覆盖)。同一 PowerShell 中手动设置过的 `$env:...` 也优先于 `.env`，排障时应检查当前终端环境。

## 模型准备

| 模型 | 本项目的调用方式 | 需要准备 |
|---|---|---|
| Codex | 本机 Codex CLI | 运行监控的操作系统用户已完成 CLI 登录，程序能找到可执行文件 |
| Claude | Anthropic API 或本机 Claude Code | API key，或对应用户已登录的 Claude CLI |

Codex 安装方式以 [官方 CLI 指南](https://developers.openai.com/codex/cli) 为准。安装后在运行监控的同一用户下检查：

```bash
codex --version
codex login
codex login status
```

无浏览器服务器可按 [官方认证指南](https://developers.openai.com/codex/auth) 使用 `codex login --device-auth`，可用性取决于账户设置。本项目的京东临时登录入口也使用 1455 端口，勿同时占用该端口进行不同登录流程。

Claude API 模式设置 `ANTHROPIC_API_KEY` 和 `GOLD_AI_BACKEND=api`；CLI 模式按 [Claude Code 官方安装说明](https://code.claude.com/docs/en/setup) 安装、登录，设置 `GOLD_AI_BACKEND=claude_code`。`auto` 在有 API key 时选择 API，否则尝试 CLI。未使用的模型无需安装。

可配置的最小示例（不要把尖括号占位符原样用于运行）：

```dotenv
GOLD_AI_TRADING_MODE=live_only
GOLD_AI_ANALYSTS=codex
GOLD_CODEX_MODEL=gpt-6.2-sol
GOLD_WEB_PASSWORD=<至少12位的看板密码>
PUSHPLUS_TOKEN=<自己的PushPlus token>
```

`GOLD_CODEX_MODEL` 留空时使用 CLI 默认模型；显式填写的模型需当前账号与 CLI 支持。模型名称配置本身不赋予访问权限。CLI 不在 PATH 时，设置 `GOLD_CODEX_CLI` 或 `GOLD_CLAUDE_CLI` 为可执行文件绝对路径。systemd 的 PATH 与交互终端可能不同。

`GOLD_AI_ANALYSTS` 决定初始化哪些后端，网页模型开关决定这些后端是否参与分析。两者都满足才能运行。Windows 脚本的 `-EnableAI` 固定选择 Codex。

## 数据库、账户与网页

| 参数 | 默认值／作用 |
|---|---|
| `GOLD_MONITOR_DB` | `monitor/data/monitor.db`；建议手动启动和 systemd 均用绝对路径 |
| `GOLD_AI_TRADING_MODE` | `live_only`，当前使用真实账户研究与公众内容 |
| `GOLD_JD_LIVE_SOURCE` | `web`；Windows 脚本固定为 `desktop` |
| `GOLD_WEB_HOST` | `127.0.0.1`，仅监听本机 |
| `GOLD_WEB_PORT` | `8080`；Windows 脚本固定为 `18080` |
| `GOLD_WEB_PASSWORD` | 看板 Basic 登录密码，用户名可填 `gold` |
| `GOLD_WEB_MIN_PASSWORD_LENGTH` | 默认 12，下限 8；对外访问须设置合格密码 |

支持浙商 `zheshang` 和民生 `minsheng`。**支持某银行不代表已经启用或已有有效登录。** Windows 用 `-Bank` 选择一家并持久化。Linux 首次设置银行的方法见其平台指南。两个进程指向不同数据库时，会出现“采集成功、网页没数据”等现象。

仓库与现有服务器的端口可能不同：默认网页为 8080，Windows 脚本为 18080，现有 HTTPS 模板也转发至 18080。部署时须统一后端、反向代理和数据库配置。

## 通知渠道

在 `.env` 配置 `PUSHPLUS_TOKEN` 或 `SERVERCHAN_SENDKEY`，都填写时优先 PushPlus。token 从自己的服务账号获取；不要写入代码、前端、截图或提交记录。

配置渠道后仍需在看板通知页开启对应模型的真实银行建议或分析摘要订阅。Windows 还需启动时带 `-EnableNotifications`；Linux 的常驻命令不得带 `--dry-run`。完整规则及发送结果解释见 [微信通知](usage.md#微信通知)。

## 代理与网络

采集与通知默认直连。监控进程会清除继承的常见 HTTP 代理变量；模型和宏观采集使用专门配置：

| 参数 | 作用 |
|---|---|
| `GOLD_TRADING_HTTP_PROXY` | 仅模型 CLI 子进程／模型 API 客户端；默认 `http://127.0.0.1:7890` |
| `GOLD_MACRO_HTTP_PROXY` | TradingView 宏观报价和日历的可选代理 |

本机没有 7890 代理且模型可直连时，显式设置 `GOLD_TRADING_HTTP_PROXY=`。Linux 的 `127.0.0.1` 指服务器自己，不是个人电脑。代理配置变更后重启相应进程。

## 采集与分析参数

以下为代码默认值，部署可自行覆盖。它们控制采集或复评调度，不是要求 AI 按该时间持仓。

| 参数 | 默认值 | 作用 |
|---|---:|---|
| `GOLD_MONITOR_TICK_SECONDS` | 60 | 主监控轮询秒数 |
| `GOLD_JD_DESKTOP_SECONDS` | 60 | Windows 首页采集秒数，最低 15 |
| `GOLD_JD_LIVE_QUOTE_SECONDS` | 60 | 网页来源报价采集，最低 60 秒 |
| `GOLD_JD_LIVE_REFRESH_SECONDS` | 300 | 网页来源账户和挂单采集，最低 60 秒 |
| `GOLD_JD_LIVE_HISTORY_SECONDS` | 1800 | 网页来源历史首页，不能快于账户采集 |
| `GOLD_AI_SCHEDULE` | `08:40,20:45` | 工作日定时分析，北京时间 |
| `GOLD_AI_PERIODIC_MIN_MOVE_PCT` | 0.4 | 相对上次分析输入价的金价变化复评阈值 |
| `GOLD_AI_SHORT_REVIEW_MINUTES` | 0 | 周期复查最小间隔；0 不限制，负数关闭该周期复查 |
| `GOLD_AI_REVIEW_MAX_IDLE_MINUTES` | 240 | 交易时段无显著变化时的最长等待 |
| `GOLD_AI_MAX_RUNS_PER_DAY` | 120 | 每模型每日调用上限，成功／失败／取消均计数 |
| `GOLD_AI_URGENT_RESERVE` | 2 | 留给重大事件的调用额度 |
| `GOLD_AI_INFLIGHT_MAX_MOVE_PCT` | 0.4 | 分析期间明显异动时使旧行动结果失效并排队复查 |
| `GOLD_AI_DECISION_MAX_AGE_MINUTES` | 15 | 分析输入保鲜校验，不是建议固定有效期 |
| `GOLD_AI_MAX_SEARCHES` | 2 | 每模型每轮公开搜索预算；CLI 与 API 的限制方式不同 |
| `GOLD_AI_HISTORY_MAX_QUERIES` | 6 | 每模型每轮只读历史查询次数 |
| `GOLD_AI_PAGE_FETCH_MAX_CALLS` | 2 | 本轮补抓网页正文的上限，补搜关闭时也停用 |
| `GOLD_JD_RESEARCH_MAX_REQUESTS_PER_DAY` | 10 | 京东辅助资金／挂单参考接口共享日预算，0 关闭 |

桌面余额与待成交明细按需补采，不使用网页来源的固定 5 分钟账户轮询。模型开始前的刷新、失败恢复与订单后刷新详见 [使用说明](usage.md#采集与分析)。

## 费率与桌面执行

桌面实时金价同时作为本行买价和卖价。常规卖费默认 0.4%，桌面两行分别使用 `GOLD_JD_DESKTOP_ZHESHANG_SELL_FEE_RATE`、`GOLD_JD_DESKTOP_MINSHENG_SELL_FEE_RATE`。公开参考和兼容模拟模块还有自己的费用口径，不能通过修改一个模拟参数假定真实账户费用已经改变。

`GOLD_JD_DESKTOP_AUTO_PREPARE` 控制即时买卖克重预填；`GOLD_JD_DESKTOP_AUTO_LIMIT_ORDERS` 控制自动条件单，两者默认关闭。通常用 Windows 启动参数选择，不直接叠加环境开关。支付凭据添加步骤只维护在 [Windows 支付凭据](windows.md#支付凭据)。

## 凭据保存范围

`.env`、运行数据库和浏览器配置受 `.gitignore` 排除；Windows 支付密码只从当前用户的普通凭据读取。更换操作系统用户、换机或使用另一服务账户时，需要分别配置模型登录、京东登录和支付凭据。数据库备份不包含这些登录材料。
