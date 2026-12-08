# 运维与排障

[返回 README](../README.md) · [Windows 进程管理](windows.md#停止与重启) · [Linux 服务管理](linux.md#更新停止与重启)

## 先确认在检查哪套运行环境

Linux 和 Windows 使用独立进程、独立登录和独立数据库。先核对访问的看板地址，再核对实际进程的仓库路径、配置来源与数据库。远端已有新记录不代表本机已经同步；`git pull` 只更新代码。

| 环境 | 默认数据位置 | 日志 |
|---|---|---|
| Windows 启动脚本 | `monitor/data/desktop/monitor.db` | 同目录 `monitor.err.log`、`jd-desktop.err.log`、`web.err.log`、`frontend.err.log` 等 |
| Windows 重启脚本 | 同一桌面数据库，开关与模型选择继续使用已保存值 | `restart-<UTC时间>-monitor*.log`／`.err.log`，按脚本打印前缀定位 |
| Linux | `GOLD_MONITOR_DB`，默认 `monitor/data/monitor.db` | `journalctl -u gold-monitor`、`-u gold-jd-sync`、`-u gold-web` |

人工启动或临时修复可能使用带日期的日志名，以实际启动参数为准。Python logging 通常写入标准错误，`.err.log` 中的 INFO 不等于程序报错。虚拟环境 Python 在 Windows 可能表现为父子两个进程，不要只按进程数量判断重复服务。

## 常见问题

| 现象 | 优先检查 | 处理顺序 |
|---|---|---|
| Windows 无法采集 | 京东是否运行、已登录且停在**浙商积存金新版主页面**；当前用户会话是否可交互 | 先恢复正确主页，再账户刷新，查看采集状态和日志 |
| 窗口最小化后失败 | 是否已恢复可读页面、是否还有未知弹窗／锁屏／休眠 | 手动恢复并回新版主页，查看重试结果；不要无限重启 |
| 在条件单页或买入弹窗卡住 | 是否仍处于执行／支付阶段、是否是可识别窗口 | 已识别的订单确认／成功弹窗可关闭后返回主页；密码、验证码及未知弹窗由本人处理；再刷新完整账户 |
| 余额未知 | 电子户余额采集时间与状态，不是绑定银行卡余额 | 发起账户刷新，等待买入页补采；未知不能当成 0 或沿用另一银行资金 |
| 余额核实时间较早 | 最近一次读取的金额与原始核实时间 | 余额不设时间有效期，持续保留最近已核实金额；发现持仓、交易等账户变化时失效并重新采集，分析前仍按需补采 |
| 总览显示“上次 N 笔 · 待核实” | 账户是否可用、明细是否完整及实际采集是否失败 | 完整待成交明细不设时间有效期，保留最近核实记录及时间；真实失败或列表不完整仍需刷新，不能把未核实当成零笔 |
| 主页面有收益或均价，看板仍未取得 | 连接层是否已加载支持“整仓均价／持仓均价”和正数 `+` 的解析代码 | 更新后由用户重启连接层，等待下一次主页采集；页面未提供的冻结克重仍不填 0，持仓收益不替代累计卖出收益 |
| 待成交明细未核实 | 是否新鲜、完整、列表数量一致 | 刷新完整列表，再复评；不要根据旧快照重复补单 |
| Linux 提示登录失效 | 专用京东会话，不是本机浏览器登录 | 按 Linux 临时浏览器流程续期，再核对采集 |
| AI 一直不启动 | 模型是否在启动名单中、网页开关、CLI 登录、每日预算、资源与输入准备状态 | 先查诊断和模型日志；Windows 确认带 `-EnableAI` |
| 重启后手动分析仍 `queued` | 是否已有自动分析运行、输入补采是否完成、请求 ID 是否仍是同一条 | 按[手动请求状态](usage.md#手动分析与排队状态)跟踪，不能拿前一轮结果当成该请求结果 |
| 重启脚本提示未加载安全握手 | 运行中的连接层是否仍是旧版本 | 仅首次升级在空闲时手动重启一次；后续按 [Windows 指南](windows.md#停止与重启)执行，不反复强杀 |
| 重启脚本超时或有服务提前退出 | 停在运行锁、连接层握手还是新服务就绪；本次 PID／日志 | 先确定哪些后台仍在线，勿重复启动；新服务就绪前不会追加手动分析 |
| AI 提示连接代理失败 | 模型代理是否错误指向不存在的本机 7890 | 按配置修正代理并重启监控 |
| 网页有报价却无余额或订单 | 进程数据库是否一致、是否只完成首页采集 | 核对数据路径，手动刷新完整账户 |
| 有买入候选却无新买单 | 是 `needs_review`、正式新单，还是“保留已有买单” | 已有有效买单且本轮明确保留时不重复挂；其余按使用说明区分观察与执行 |
| 已有买单却提示“推荐评估缺少同参数限价买单” | 当前报告和分析进程是否仍来自旧校验；现有单是否新鲜完整、本轮是否明确 `keep` | 更新并重启后查看新一轮分析；价格、剩余克重或期限确实不匹配时仍需核实，不为消除告警而重挂一张相同单 |
| 有正式建议但没挂上 | 启动模式、报告是否晚于启动、校验警告、支付凭据、桌面执行状态、两单名额 | 先看具体阻断原因及最新待成交；旧报告被替换后不补挂 |
| 同价冲突或修正后仍未挂单 | 最新建议的 `checks`、`order_repair` 与同轮 `order_plan_repair_*` 归档 | 桌面 Codex 发布前最多修正一次；查看具体错误、额度或状态变化。仍失败保留原阻断，不清去重记录、不硬改价绕过；撤旧换新仍须撤成后的新分析 |
| 两笔建议只出现一笔 | 第一笔是否已核实，第二笔是否被新报告替换或最新校验阻止 | 查看批次状态、第二笔参数和停止原因；完整批次规则见使用说明 |
| 撤单后没有新单 | 是否核实移出待成交、换单意图是否传给后续分析、是否产生有效正式新单 | 对照 `next_orders` 与新一轮结论；意图需要新快照重验，不能直接补提旧参数 |
| 已输入密码但看板仍待核实 | 京东是否接受、刷新是否完成 | 对照提交回执、返回主页和完整待成交，不仅看密码窗口 |
| 已提交成功但没返回主页 | `order_submitted`、`returned_home` 和同请求的最新待成交核实 | 返回失败不等于提交失败；先恢复主页和补采，不重复提交，按[弹窗恢复](#条件单弹窗恢复)检查 |
| 未收到微信 | 手机关注／绑定／接收通知、渠道账号状态、token、订阅、实际发送开关、建议有效性与发送回执 | 按[手机开通步骤](configuration.md#手机微信开通-pushplus)核对，再看发送记录；没有事件与发送失败分别处理 |
| 端口 18080／5173 被占用 | 是否仍有上次启动的本项目服务或其他软件 | 查 PID 与命令行归属，按平台指南停止，勿批量结束所有 Python／Node |
| `database is locked` | 重复写进程、长事务、并发备份方式 | 核对进程与日志；复用在线 backup，不删 WAL 强行解锁 |
| 公众页没有新报告 | 本轮公众内容是否通过发布校验、模型是否开启 | 私人分析可能已成功；不从私人摘要补造公众内容 |

## 安全的状态检查

看板「诊断」与账户页面是首选入口。需要命令行时，在仓库根目录使用虚拟环境解释器。以下 `python` 指 Windows 的 `.\.venv\Scripts\python.exe` 或 Linux 的 `.venv/bin/python`，请替换命令开头。

下面命令只读指定数据库，输出采集、分析、桌面流程的状态与时间；不会发起分析、采集或下单。最后一个路径按实际数据库调整：

```bash
python -c "import sqlite3,json,sys; from pathlib import Path; p=Path(sys.argv[1]).resolve(); c=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True); keys=('jd_live_sync_status','jd_live_preflight','ai_runtime:codex','ai_manual:codex','jd_desktop_review','jd_desktop_auto_orders_control','jd_desktop_execution_runtime'); rows=c.execute('SELECT key,value FROM state WHERE key IN (?,?,?,?,?,?,?)',keys); print([(k,{f:v[f] for f in ('id','status','running','at','requested_at','started_at','finished_at','run_id','view_id','advice_id','order_submitted','returned_home','enabled','generation','mode') if f in v}) for k,raw in rows for v in [json.loads(raw)]]); c.close()" "monitor/data/desktop/monitor.db"
```

Linux 日志检查：

```bash
systemctl status gold-monitor gold-jd-sync gold-web --no-pager
journalctl -u gold-monitor -u gold-jd-sync -u gold-web -n 100 --no-pager
```

Windows 日志检查：

```powershell
Get-Content monitor/data/desktop/monitor.err.log -Tail 60
Get-Content monitor/data/desktop/jd-desktop.err.log -Tail 60
# 如果刚使用重启脚本，换成该次打印的日志文件名，例如：
Get-Content 'monitor/data/desktop/restart-<实际UTC时间>-monitor.err.log' -Tail 60
```

向他人反馈时提供时间、环境、建议编号、状态及脱敏错误即可，不上传 `.env`、支付凭据、Cookie、浏览器配置或整库。

## 条件单弹窗恢复

重复提交会在打开表单前检查，提交前仍保留最终校验。确认页校验失败后只关闭弹窗，不点击确认、不重放订单；关闭图标没有 UIA InvokePattern 时，连接层核对唯一弹窗、标题及右上角关闭图标的位置，再在京东前台窗口内点击关闭入口。关闭后须重新读取页面，确认弹窗消失、条件单页退出并回到积存金主页。

常规采集也会先恢复遗留条件单页。无法安全关闭时，记录首页恢复失败并将账户标为待核实；已读取明细但清理失败的完整刷新显示部分完成，不把它当作全部成功。密码／验证码和未知弹窗不自动处理，不因此清空历史提交或去重记录。

五类条件单读到提交成功后也使用同一套恢复流程。若记录为 `order_submitted=true`、`returned_home=false`，应分开处理委托核实与页面恢复；`confirmation_requested` 状态名本身不能说明失败。可导出的请求、核实及快照证据见[桌面执行证据流水](development.md#桌面执行证据流水)。

## 备份与压缩传输

SQLite 使用 WAL。运行中只复制 `monitor.db` 可能遗漏已提交数据，**先用 SQLite 在线 backup 生成一致副本，再压缩副本**。

下面两条中的 `python` 使用上节对应虚拟环境解释器。示例源为 Windows 库，Linux 改为真实数据库路径。目标文件名中的日期仅为示例，重复备份请换名，命令拒绝覆盖已有目标。

```bash
python -c "import sqlite3,sys; from pathlib import Path; src=Path(sys.argv[1]).resolve(); dst=Path(sys.argv[2]).resolve(); assert src.is_file() and src!=dst; dst.parent.mkdir(parents=True,exist_ok=True); dst.open('xb').close(); a=sqlite3.connect(src.as_uri()+'?mode=ro',uri=True); b=sqlite3.connect(dst); a.backup(b,pages=256,sleep=0.1); print(b.execute('PRAGMA quick_check').fetchone()[0]); b.close(); a.close()" "monitor/data/desktop/monitor.db" "monitor/data/backups/monitor-20261203.db"
python -c "import gzip,shutil,sys; a=open(sys.argv[1],'rb'); b=gzip.open(sys.argv[2],'xb'); shutil.copyfileobj(a,b); b.close(); a.close()" "monitor/data/backups/monitor-20261203.db" "monitor/data/backups/monitor-20261203.db.gz"
```

确认校验输出为 `ok`，再传 `.db.gz`。不要把失败留下的空白或半成品当作有效备份。

远端数据需要补到本机时，优先检查已有历史副本，只读核对后补必要范围，避免整库重复下载。确需传库，在远端执行上述 backup 和 gzip，再从个人电脑执行（替换服务器地址和实际备份路径）：

```bash
scp root@SERVER_IP:/root/Trade-Accumulated-Gold-CN/monitor/data/backups/monitor-20261203.db.gz ./monitor/data/backups/
```

下载前创建本地目标目录；使用不与已有文件冲突的文件名。压缩后的备份仍含私人账户和分析数据，应按私有数据保管。备份不包含 `.env`、模型登录、京东浏览器会话或 Windows 支付凭据。

## 解压与恢复

先解压到一个新的独立文件，不直接覆盖当前运行库：

```bash
python -c "import gzip,shutil,sys; a=gzip.open(sys.argv[1],'rb'); b=open(sys.argv[2],'xb'); shutil.copyfileobj(a,b); b.close(); a.close()" "monitor/data/backups/monitor-20261203.db.gz" "monitor/data/backups/monitor-20261203-restored.db"
python -c "import sqlite3,sys; from pathlib import Path; c=sqlite3.connect(Path(sys.argv[1]).resolve().as_uri()+'?mode=ro',uri=True); print(c.execute('PRAGMA quick_check').fetchone()[0]); c.close()" "monitor/data/backups/monitor-20261203-restored.db"
```

校验为 `ok` 后按以下顺序恢复：

1. 停止会访问该库的监控、采集、网页及独立诊断／导出任务，确认进程已退出。
2. 把当前库和同名 `-wal`、`-shm` 文件作为一组另存保留；不要把旧 WAL 留在新库旁，也不要在运行时删 WAL。
3. 将已校验恢复副本放到预期路径，设置正确文件权限与运行用户，并确认三个入口均指向该路径。
4. 核对恢复副本中的银行、模型和自动挂撤开关；恢复会带回备份当时的保存值，不一定等于恢复前的选择。若需要仅采集验收，由本人明确关闭自动挂撤并核实应用，不以重启为由静默改开关。登录客户端、刷新真实账户后再按新分析运行，备份里的旧状态不等于京东当前状态。

Windows 启动脚本固定数据库路径；仅修改 `.env` 的 `GOLD_MONITOR_DB` 不能改变脚本选择。用于离线复盘时无需替换运行库，直接向工具传 `--db` 指定副本。

## 升级与回退原则

按平台指南确认空闲、备份、停止、更新依赖并重启。没有新代码时无需重复重启；有本地修改时先检查差异，不强行覆盖。

前端源码／静态资源更新、Python 服务加载新代码和新一轮分析生成是三个独立步骤。只发布前端不会更换运行中分析进程的校验逻辑；历史建议和归档也不会因升级而自动改写。修复后用新一轮分析核对，不能靠清空历史告警来证明修复生效。

数据库结构可能随新版初始化扩展，回退代码不保证旧版能读取新库。保留升级前副本与提交号，隔离核对后再恢复。前端与后端同时变化时先完成后端初始化和兼容验证，再发布新前端。

历史交易、建议与归档保留；不要靠删除数据库、重置模型开关或删执行认领记录解决“单没挂上”，这会破坏审计和去重依据。
