# Linux 安装与部署

[返回 README](../README.md) · [共用配置](configuration.md) · [使用说明](usage.md) · [排障](operations.md)

Linux 通过京东专用网页登录会话读取账户，不运行 Windows 桌面连接层，不提交真实买卖或条件单。模型、建议、看板和通知使用共用模块。

## 准备环境

以下命令以 Debian／Ubuntu、仓库 `/root/Trade-Accumulated-Gold-CN` 为例；使用其他用户或路径时同步修改服务配置。需 Python 3.10+。系统发行版自带版本不足时先安装合适解释器。

```bash
sudo apt-get update
sudo apt-get install -y git python3 python3-venv python3-pip
git clone https://github.com/blue-green-red/Trade-Accumulated-Gold-CN.git
cd Trade-Accumulated-Gold-CN
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
test -f .env || cp .env.example .env
chmod 600 .env
```

已有仓库直接进入目录，不重复克隆。运行服务器看板不需要 Node.js；仓库包含已构建页面。修改前端时按 [前端构建](development.md#前端构建与发布) 安装构建环境。

按 [共用配置](configuration.md) 配好模型、代理、密码和可选微信渠道。本文统一使用后端端口 18080，以匹配仓库 HTTPS 模板；关键示例：

```dotenv
GOLD_MONITOR_DB=/root/Trade-Accumulated-Gold-CN/monitor/data/monitor.db
GOLD_JD_LIVE_SOURCE=web
GOLD_AI_TRADING_MODE=live_only
GOLD_AI_ANALYSTS=codex
GOLD_WEB_HOST=127.0.0.1
GOLD_WEB_PORT=18080
```

默认端口实际为 8080；若保留默认值，应修改后续转发和 HTTPS upstream。三个 Python 进程必须使用同一个数据库和同一份配置。

## 启用银行

首次部署显式指定要采集的银行。以下只启用浙商；历史记录保留，停用银行不再进入当前采集和模型输入：

```bash
.venv/bin/python -c "from monitor.config import Settings; from monitor.store import Store; from monitor.jd_live_readonly import ensure_schema,set_enabled_banks; s=Store(Settings().db_path); ensure_schema(s.conn); set_enabled_banks(s.conn,['zheshang']); s.conn.close()"
```

需要两家时把列表改为 `['zheshang','minsheng']`。账户启用状态持久化，不必每次启动重设；银行登录与产品状态仍需单独核实。

## 前台检查

**使用 Codex 分析时，需要在 Linux 服务器本身安装 CLI**，并由之后运行服务的同一用户登录，在配置中提供可找到的 CLI 路径。个人电脑安装和登录不能替代服务器设置；步骤见[共用安装说明](configuration.md#安装并登录-codex-cli)。分别在三个终端、同一个仓库根目录运行：

```bash
.venv/bin/python -m monitor --dry-run
.venv/bin/python -m monitor.web
.venv/bin/python -m monitor.jd_live_sync
```

主监控仍会运行启用模型；`--dry-run` 只关闭推送。第一次没有京东会话时，账户显示需登录是正常的，按下节恢复。

本机用 `http://127.0.0.1:18080/` 打开看板。通过 SSH 从个人电脑访问，可在个人电脑另开终端：

```bash
ssh -L 18081:127.0.0.1:18080 root@SERVER_IP
```

把 `SERVER_IP` 换为服务器地址，保持终端连接，再访问 `http://127.0.0.1:18081/`。网页有密码时用户名可填 `gold`。前台运行用 Ctrl+C 停止，确认退出后再启动 systemd，避免同时运行两套监控。

## 安装常驻服务

三个模板默认使用 `/root/Trade-Accumulated-Gold-CN` 与系统 Python。安装模板：

```bash
sudo install -m 644 deploy/gold-{monitor,web,jd-sync}.service /etc/systemd/system/
```

分别执行 `sudo systemctl edit gold-monitor`、`sudo systemctl edit gold-web`、`sudo systemctl edit gold-jd-sync` 添加覆盖配置。以监控为例：

```ini
[Service]
WorkingDirectory=/root/Trade-Accumulated-Gold-CN
ExecStart=
ExecStart=/root/Trade-Accumulated-Gold-CN/.venv/bin/python -m monitor
Environment="PATH=/usr/local/bin:/usr/bin:/bin"
```

`gold-web` 的最后一个模块改成 `monitor.web`，`gold-jd-sync` 改成 `monitor.jd_live_sync`。`ExecStart=` 空行用于清除原命令，必须保留。模型 CLI 装在其他目录时把其目录加入监控服务 PATH，或在 `.env` 配置绝对路径。

使用其他运行用户时还需覆盖 `User`、监控模板中的 `HOME`，并保证仓库、数据库、模型登录和京东配置属于该用户。不要只修改交互终端的 PATH 而遗漏 systemd。

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now gold-monitor gold-web gold-jd-sync
systemctl status gold-monitor gold-web gold-jd-sync --no-pager
journalctl -u gold-monitor -u gold-jd-sync -n 80 --no-pager
```

模板包含内存限制和重启策略。低内存机器仍应观察模型与京东浏览器资源竞争，不要通过反复重启绕过正常等待。

## 京东首次登录与会话恢复

网页采集使用仓库专用 Chrome 配置，不能直接复用个人电脑浏览器登录。需要 `/usr/bin/google-chrome` 可执行文件，以及临时远程浏览器依赖：

```bash
sudo apt-get install -y xvfb x11vnc novnc websockify nginx
.venv/bin/python -m playwright install chromium
```

Google Chrome 需另外安装并确认 `/usr/bin/google-chrome --version` 可运行；Playwright 的 Chromium 安装不替代代码中使用的 Google Chrome 路径。

安装手动登录服务及可选自动维护服务：

```bash
sudo install -m 644 deploy/gold-jd-readonly.service deploy/gold-jd-login-auto.service /etc/systemd/system/
```

对这两个服务分别执行 `systemctl edit`，按当前仓库和虚拟环境覆盖 `WorkingDirectory` 与 `ExecStart`。保留参数，但把模板中的示例 IP 换成自己的服务器地址：

```ini
[Service]
WorkingDirectory=/root/Trade-Accumulated-Gold-CN
ExecStart=
ExecStart=/root/Trade-Accumulated-Gold-CN/.venv/bin/python -m monitor.jd_remote_browser --port 1455 --ttl 1800 --public-host SERVER_IP --dashboard-auth
```

```bash
sudo systemctl daemon-reload
sudo systemctl start gold-jd-readonly
```

手动流程：

1. 安全组仅为临时入口放行 TCP 1455，打开 `https://SERVER_IP:1455/`。自签证书提示时核对服务器地址。
2. 用户名 `jd`，密码沿用 `GOLD_WEB_PASSWORD`；在页面内本人完成京东扫码、验证码或身份验证。
3. 进入已启用银行的积存金页面，等待后台同步。临时浏览器仅允许已验证的只读业务请求，不在其中交易或签约。
4. 回看账户页的持仓、余额、报价和待成交状态；完成后执行 `sudo systemctl stop gold-jd-readonly`，默认也会在约 30 分钟后退出。

内部 1456、5905、9225 只监听回环，不需对公网开放。配置保存在 `monitor/data/jd-remote-browser/chrome-profile`，不导出 Cookie。

只用 SSH 的方式：去掉服务的 `--public-host` 与 `--dashboard-auth` 参数，重载后启动；个人电脑运行 `ssh -L 1455:127.0.0.1:1455 root@SERVER_IP`，在服务器读取 `/run/gold-jd-readonly/access.txt`，按其方式打开本机入口并输入临时 VNC 口令。不要把口令贴入聊天或日志。

“京东登录失效与自动登录入口”是独立通知订阅。安装 `gold-jd-login-auto` 后，由监控定期检查并按需启动，**不要 enable 这两个临时浏览器服务开机常驻**。自动入口登录恢复后会提前关闭；网络超时或采集未完成不应直接当作登录过期。

## 更新、停止与重启

更新前确认模型和临时登录浏览器空闲，按 [运维指南](operations.md#备份与压缩传输) 备份数据库。

```bash
sudo systemctl stop gold-monitor gold-web gold-jd-sync
git status --short
git pull --ff-only
.venv/bin/python -m pip install -r requirements.txt
sudo systemctl start gold-monitor
sudo systemctl start gold-web gold-jd-sync
```

任一更新命令失败应先修复，不继续发布半完成版本；本地改动或分叉需先合并，勿强制覆盖。若修改服务文件或 override，先 `daemon-reload`。前端修改需额外按构建流程发布；仅更新 `.env` 不会自动重载。

共用建议、复评或采集代码更新时同时重启 `gold-monitor` 与 `gold-jd-sync`。只改网页代码重启 `gold-web`；修改通知渠道后重启监控和网页。更新后复做 [首次验收](../README.md#首次运行验收)。

域名、公私页面边界与证书续期见 [HTTPS 部署](https.md)。已有服务器上还运行其他服务时，先核对端口归属再修改代理。
