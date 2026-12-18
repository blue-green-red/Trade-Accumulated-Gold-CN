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
| Claude（兼容配置） | Anthropic API 或本机 Claude Code | 仅维护既有兼容配置时准备 API key 或 Claude CLI 登录 |

当前私人看板的模型控制和 Windows 启动脚本以 Codex 为运行入口；Claude 说明用于代码保留的兼容配置，不是当前默认流程或 Windows 自动挂撤后端。

### 安装并登录 Codex CLI

**使用 Codex AI 分析时，必须在实际运行 `monitor` 的机器上安装 Codex CLI，并由运行监控的同一操作系统用户完成登录。** Windows 本机分析装在该电脑，Linux 服务端分析装在该服务器；只采集和查看页面时可不安装。

安装方式以 [官方 CLI 指南](https://developers.openai.com/codex/cli) 为准。已经安装 Node.js／npm 时，可采用官方提供的 npm 安装方式；以下是 Linux／通用终端示例，Windows PowerShell 将 `npm` 写成 `npm.cmd` 可避免 npm 的 PowerShell 包装脚本受执行策略影响：

```bash
npm install -g @openai/codex@latest
```

Linux 也可用官方独立可执行文件方式，不必仅为运行后端安装前端构建环境。安装后重新打开终端，在运行监控的同一用户下检查和登录：

```bash
codex --version
codex login
codex login status
```

验收应能看到 CLI 版本且登录状态有效。只安装桌面应用或浏览器能登录 ChatGPT，不应据此假定运行监控的终端已能调用 `codex`。程序会按需启动 CLI，无需一直开着一个交互式 Codex 窗口。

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

`GOLD_CODEX_MODEL` 留空时使用 CLI 默认模型；显式填写的模型需当前账号与 CLI 支持。私人看板「分析 → 模型控制」的 Codex 卡片也可选择并保存模型：网页设置保存在当前数据库，优先于启动配置，重启后保留；选择「使用 CLI 默认模型」则不向 CLI 传入 `-m`。可选列表来自运行后端用户的 Codex 模型缓存，列表缺失时仍可保留当前配置或选择默认模型；模型名称本身不赋予访问权限。

模型切换从下一轮完整分析生效，不打断在途分析，不立即触发新分析，不改变已有建议、条件单或模型启停状态。页面分开显示保存的后续模型、本轮模型和最近完成的模型。Linux 与 Windows 使用各自数据库和运行用户的模型列表。

同机桌面应用与独立 CLI 可能共用 `CODEX_HOME/models_cache.json`，旧版客户端会覆盖新版模型列表。项目在同目录的 `gold-monitor-models-cache.json` 中独立保留同一账号、较新 CLI 的可见列表，避免新模型反复消失；账号身份变化或同版本的新列表仍会更新，不把已移除模型永久合并回来。不会借此切换当前模型或触发分析；升级 CLI 后须先让新版 CLI 刷新模型目录。

核对某一轮实际使用的模型时，以本轮模型和分析归档 `request.model` 为准；服务启动日志显示的是初始化配置，可能与数据库保存后实际选用的模型不同。

CLI 不在 PATH 时，设置 `GOLD_CODEX_CLI` 或 `GOLD_CLAUDE_CLI` 为可执行文件绝对路径。systemd 的 PATH 与交互终端可能不同。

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

### 手机微信开通 PushPlus

**接收通知的手机也必须完成 PushPlus 微信接收端的开通。** 本项目使用 PushPlus 的 `wechat` 公众号渠道，只有电脑填 token 还不能保证手机收到。

1. 在接收通知的手机微信中关注官方服务号「pushplus 推送加」，也可从 [PushPlus 官网](https://www.pushplus.plus/) 的入口扫码关注。
2. 用该微信登录 PushPlus 个人中心，确认当前账号绑定的是要接收通知的微信；取这个账号自己的 token，填入运行机器 `.env` 的 `PUSHPLUS_TOKEN`。
3. 按平台要求完成账号开通与实名认证。官方目前要求实名后才能调用发送接口，具体流程和额度以个人中心为准。见 [官方接收排查说明](https://www.pushplus.plus/doc/help/message.html)。
4. 在服务号菜单「功能 → 个人中心 → 功能设置」（或「消息开关」）确认允许发送、接收消息，见 [官方收发设置](https://www.pushplus.plus/doc/function/setting.html)。
5. 在微信中打开该服务号的设置，进入「通知消息管理」，开启「接收通知」及需要的通知类别。菜单名称以当前微信界面为准；如需锁屏或声音提醒，还要检查手机系统给微信的通知权限。
6. 完成本项目下述订阅和发送设置后，先查看发送记录，再在手机服务号里核对消息。若要独立验证渠道，可本人使用 PushPlus 官网的「试一试」，不必用真实交易测试通知。

改用 Server酱时，应在 [Server酱官网](https://sct.ftqq.com/) 按所选通道绑定接收微信，并填写该账号的 SendKey；PushPlus 的手机关注与 token 不替代另一渠道的绑定。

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
| `GOLD_JD_DESKTOP_SECONDS` | 60 | Windows 每轮采集结束到下轮的间隔秒数，最低 15。浙商每轮会打开持仓明细再返回主页 |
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

`GOLD_JD_DESKTOP_AUTO_PREPARE` 控制即时买卖克重预填；`GOLD_JD_DESKTOP_AUTO_LIMIT_ORDERS` 决定首次初始化自动挂撤的默认值，两者默认关闭。自动挂撤保存到数据库后，以[前端开关](windows.md#前端自动挂撤开关)为准，重启保留，环境默认不覆盖已保存选择；这是数据库控制项，不套用上面的环境变量优先级。两种桌面模式互斥。支付凭据添加步骤只维护在 [Windows 支付凭据](windows.md#支付凭据)。

## 凭据保存范围

`.env`、运行数据库和浏览器配置受 `.gitignore` 排除；Windows 支付密码只从当前用户的普通凭据读取。更换操作系统用户、换机或使用另一服务账户时，需要分别配置模型登录、京东登录和支付凭据。数据库备份不包含这些登录材料。
