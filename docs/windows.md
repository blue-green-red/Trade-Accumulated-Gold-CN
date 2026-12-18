# Windows 安装与运行

[返回 README](../README.md) · [共用配置](configuration.md) · [使用说明](usage.md) · [排障](operations.md)

## 客户端必须保持的状态

**京东金融必须保持运行，完成登录，并停在「浙商积存金」的新版主页面。** 这里指能显示浙商实时金价和持仓、并有买入／卖出／条件单入口的产品主页，不是京东金融总首页、旧版积存金页或 K 线详情页。

采集与操作运行在当前已登录的 Windows 用户会话。客户端最小化时，连接层会尝试恢复窗口；最小化恢复不等于支持锁屏、注销、不可交互的后台服务或远程桌面断开后的所有情况。长期运行应保持会话可交互并避免电脑休眠。

启动前由本人进入上述新版主页。浙商每轮采集会自动打开「持仓克重」旁的「明细」，读取「浙商持仓克重」后返回主页。默认约每分钟往返一次，短暂跳转属于正常现象。如果控件调用无效，连接层会尝试将京东窗口切到前台，点击已识别的明细入口。只看主页可能遇到金价在更新、持仓仍停留在成交前的情况。

挂撤单和采集在同一个连接层中依次执行。采集期间可能打开买入或待成交页面，核实完成后返回主页。日常使用请停在该主页，执行期间避免手动切换银行、产品、版本或操作同一张表单。若明细无法读取、返回失败或重读后克重仍不一致，本轮不更新账户快照，下一轮重新核对。

浙商采集前会关闭已识别且已过保护期的遗留买卖面板，确认面板消失后再打开明细。未知弹窗保留待核实。主页未单列可卖克重时，使用核对后的总持仓作为可卖克重，无需打开卖出页。已有条件单占用的克重仍单独核对。其他银行保留原有读取方式。

若客户端叠加多个同一银行的条件单页，连接层会使用唯一的「返回」按钮逐层恢复主页，每次确认层数减少后才继续，最多处理八层。返回无效、混入其他银行、按钮不唯一或多层页面存在弹窗时会停止并报告失败，不以底层主页可见冒充采集成功。

五类条件单提交成功后也复用这套恢复流程，先关闭已识别的成功弹窗，再逐层返回并核实主页。返回失败不会重提订单，执行记录保留“已提交成功”并单独说明返回失败；后续仍以最新待成交明细核实委托。

本文默认使用浙商。启动脚本也接受 `minsheng`，需进入对应银行新版主页并单独配置凭据，不能把浙商参数或余额借给其他银行使用。

## 首次安装

准备 Git、Python 3.10+、Node.js 22.12+ 和京东金融桌面程序。**要开启 AI 分析，还必须在这台 Windows 电脑安装并登录 Codex CLI**，步骤见[共用安装说明](configuration.md#安装并登录-codex-cli)。Node.js 用于本机 Vite 看板，也可用于安装 CLI；Python 安装时应能在终端调用。检查版本：

```powershell
git --version
python --version
node --version
npm --version
```

按 README 克隆后，在仓库根目录 PowerShell 执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -X utf8 -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
npm --prefix frontend ci
```

编辑 `.env`，按 [共用配置](configuration.md) 完成模型登录、模型名、代理及通知渠道。只采集和看页面时可暂不配置模型、通知及支付凭据。

命令直接使用虚拟环境解释器，无需执行 `Activate.ps1`。若 PowerShell 阻止运行本地脚本，可在确认仓库来源后仅为当前终端设置 `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`，再执行启动脚本，无需永久修改系统策略。

## 选择运行模式

首次启动选择下面一种初始模式。**执行前确认京东金融仍在运行，并停在浙商积存金新版主页面。** 已有服务先按 [停止与重启](#停止与重启) 关闭。

| 模式 | AI | 即时买卖 | 条件单 |
|---|---|---|---|
| 采集与看板 | 关闭 | 本人操作 | 本人操作 |
| AI 建议 | Codex | 本人操作 | 本人操作 |
| 即时买卖预填 | Codex | 自动填克重，本人提交与输密码 | 不启用自动调度 |
| 自动条件单 | Codex | 不启用即时买卖预填 | 自动挂撤并核实，需支付凭据 |

```powershell
# 采集与看板
.\scripts\start_desktop.ps1 -Bank zheshang

# AI 建议
.\scripts\start_desktop.ps1 -Bank zheshang -EnableAI

# AI + 即时买卖克重预填
.\scripts\start_desktop.ps1 -Bank zheshang -EnableAI -EnableAutoPrepare

# AI + 自动挂撤条件单 + 微信通知
.\scripts\start_desktop.ps1 -Bank zheshang -EnableAI -EnableAutoLimitOrders -EnableNotifications
```

以上是四个备选命令，不是顺序执行的步骤。`-EnableAutoPrepare` 与 `-EnableAutoLimitOrders` 不能同时使用，都要求 `-EnableAI`。`-EnableNotifications` 可添加到需要通知的模式；渠道和订阅仍须另行配置。

这些参数描述首次启动的选择。已有自动挂撤保存值时，少传 `-EnableAutoLimitOrders` 不会将其关闭；要切换为仅提供建议，应由本人在前端明确关闭自动挂撤，再核实连接层已应用。

自动执行仅处理服务启动后发布、通过校验且未被替换的 Codex 建议，不在重启时补挂旧建议。具体订单类型、先后顺序和停止条件见 [条件单规则](usage.md#自动条件单规则)。

### 前端自动挂撤开关

进入「账户 → 条件单」，在页顶操作「AI 自动挂撤单」开关。也可以从顶栏「管理」或「设置 → 自动挂撤设置」直接进入。此开关对本机全部启用银行生效。保存后由连接层在两次任务之间应用，无需重启程序。前端分别显示保存状态、连接层是否在线及是否已应用；连接层离线时设置保留，恢复后再应用。

开启后等待新发布的分析建议，不补执行此前旧报告；需要立即复评可到模型控制手动触发分析。Codex 后端及模型开关仍需可用。关闭后取消尚未开始的自动任务，提交确认前也会重查开关；已经提交或已发起确认的操作继续核对结果，不重复提交。已挂在京东的条件单保留。

该设置保存在本机数据库，重启后保留。`-EnableAutoLimitOrders`／同名环境变量仅在数据库尚未保存该设置时决定初始值；之后以前端保存值为准。切回即时买卖预填时，先在前端关闭自动挂撤，再以 `-EnableAutoPrepare` 重启，两者不会同时工作。开关与模型控制、微信订阅分别管理。

## 启动参数与配置覆盖

[启动脚本](../scripts/start_desktop.ps1) 在启动四个进程前设置以下环境：

| 项目 | 脚本行为 |
|---|---|
| 数据库 | 固定为仓库下 `monitor/data/desktop/monitor.db` |
| 数据源／模式 | 固定 `desktop`／`live_only` |
| 启用银行 | 持久化为 `-Bank` 指定的一家 |
| 模型名单 | 带 `-EnableAI` 为 `codex`，否则为 `none` |
| 桌面执行开关 | 自动挂撤的环境值只作首次默认，之后使用前端持久化值；即时买卖预填仍由启动参数控制 |
| 后端 | `127.0.0.1:18080` |
| 前端 | Vite，`127.0.0.1:5173`，`/api` 代理至 18080 |
| 微信发送 | 未带 `-EnableNotifications` 时主监控带 `--dry-run` |

因此只在 `.env` 设置 `GOLD_AI_ANALYSTS=codex` 不会取代 `-EnableAI`；自动挂撤已有保存值时也不能靠修改 `.env` 覆盖前端选择。需要自定义数据库或模型组合时，应理解这些覆盖项后使用独立进程命令，不要同时运行另一组采集器。

启动脚本打印各进程 PID；记录它们，供之后停止使用。脚本启动的进程在后台运行，关掉启动终端不代表服务已停止。

## 支付凭据

**支付密码保存在当前 Windows 用户的「凭据管理器 → Windows 凭据 → 普通凭据」中。** 浙商凭据地址为 `Trade-Accumulated-Gold-CN/JDPay/zheshang`。

仅自动条件单或连接层条件单确认功能需要。即时买卖预填的最终提交仍由本人完成。

1. 打开 Windows「控制面板 → 用户账户 → 凭据管理器」。也可运行 `control.exe /name Microsoft.CredentialManager`。
2. 选择「Windows 凭据 → 添加普通凭据」。不是添加网站凭据。
3. Internet 地址或网络地址：浙商填写 `Trade-Accumulated-Gold-CN/JDPay/zheshang`；民生为 `Trade-Accumulated-Gold-CN/JDPay/minsheng`。必须精确匹配。
4. 用户名可填便于辨认的名称；连接层不使用该字段。密码填写本人六位京东支付密码，不是登录密码。
5. 保存后，由同一 Windows 用户运行连接层。无需把密码再写进 `.env` 或源码。

程序只在已核实的银行和支付验证窗口读取凭据；缺失、格式不符、控件未识别会阻止自动完成，需检查执行进度。不要通过输出密码的方式确认读取是否成功。京东客户端接受委托后，还须读取待成交列表核实，输完密码本身不代表成功。

## 首次验收与日常使用

1. 京东金融运行、登录有效，**停在浙商积存金新版主页面**。
2. 打开 [本地看板](http://127.0.0.1:5173/)，查看真实账户的报价时间与持仓；手动刷新，核实电子户余额与完整待成交列表。
3. 如开启 AI，到模型控制确认 Codex 可用且已开启，手动触发一次，查看分析记录。首次验证不必提交真实订单。
4. 如开启通知，按 [微信通知步骤](usage.md#微信通知) 检查渠道、订阅和发送开关。
5. 如开启自动条件单，检查账户页执行记录，并与京东待成交核对；完成后客户端应回到新版主页。

公众页由后端提供：[本机公众页](http://127.0.0.1:18080/public/)。当前运行模式、日志和诊断方法见 [运维文档](operations.md)。

## 停止与重启

支持重启握手的版本可在仓库根目录手动运行：

```powershell
# 只检查进程归属与保存设置，不重启、不分析
.\scripts\restart_desktop.ps1 -Plan
# 重启网页后端、连接层和分析服务，就绪后请求一次分析
.\scripts\restart_desktop.ps1
# 只重启，不追加手动分析
.\scripts\restart_desktop.ps1 -SkipAnalysis
# 只做预检且不要求 Codex 已开启，例如仅采集模式
.\scripts\restart_desktop.ps1 -Plan -SkipAnalysis
# 将每个等待阶段的上限改为 300 秒
.\scripts\restart_desktop.ps1 -WaitSeconds 300
```

PowerShell 提示禁止运行脚本时，可仅对这次调用使用：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\restart_desktop.ps1
```

这不会永久修改系统执行策略。命令在仓库根目录运行；切换目录时使用自己实际克隆的位置，不照抄其他人的本机绝对路径。

脚本固定使用本仓库 `.venv`、`monitor/data/desktop/monitor.db` 和默认后端端口 18080，适用于三个后台均已运行且能唯一识别的桌面实例。它保留启用银行、自动挂撤设置、模型选择和模型开关，沿用原进程是否发送通知；不会安装依赖、拉取代码、重新构建前端，也不重启 Vite 或京东客户端。缺少后台或首次安装时使用启动流程，不能把重启脚本当作安装器。

自动挂撤原为开启时，重启后产生的新建议仍可进入实盘挂撤流程；脚本不会自行关闭，也不会自行开启已关闭的设置。`-SkipAnalysis` 只是不追加手动请求，**不会关闭模型、自动分析或自动挂撤**。默认追加分析要求 Codex 后端可用、模型已开启且额度允许；这些条件不满足时脚本不会替用户开启模型。

脚本复用前端的分析请求校验和去重，已有排队或运行中的手动请求会复用同一请求。服务启动后也可能先开始一轮自动分析，手动请求会随后等待；排队与完成的区分见 [手动分析状态](usage.md#手动分析与排队状态)。日志为 `monitor/data/desktop/restart-<UTC时间>-monitor*.log`／`.err.log`，以脚本打印的实际文件名前缀为准。

| 输出 | 能确认的结果 |
|---|---|
| 打印三个 PID 和日志前缀 | 启动命令已发出，仍在等待服务就绪 |
| 等待新网页、连接层及分析后端就绪 | 正在核实新服务，尚未追加手动请求 |
| 服务已就绪，自动挂撤保持开启／关闭 | 后台就绪检查已通过，保存设置没有被脚本改写 |
| 手动分析 `<请求ID>`：`queued` | 手动请求已受理，分析和订单结果仍需另行查看 |

该就绪检查不证明电子户余额、完整待成交列表或支付凭据都已核实；数据补采由正式分析前的准备流程处理。默认每个等待阶段最多 180 秒，模型锁、连接层握手和新服务就绪分别计时，总时间可能更长；`-WaitSeconds` 支持 1～900 秒。等待不等于卡死，超时按日志定位原因。

脚本先等待模型运行锁，再请求连接层在两次任务之间暂停，确认握手后才结束本仓库的确切进程。预检、进程归属或空闲确认失败时不进入停止步骤；开始停止／启动后再失败，可能已有部分服务停止或启动，应先查本次日志和 PID，不直接再开一套服务。失败不会改写开关或盲目重提分析；等待期间本人改动开关时保留新值并停止本次流程。

**首次从不支持握手的旧运行版本升级，需要在空闲时按下面步骤手动重启一次；后续支持握手的版本可直接使用脚本，不必每次先手动重启。** 脚本不会强杀旧连接层来完成首次升级。纯文档变更无需重启；Python 代码只有重启相应服务后才加载，前端热更新不能替代后端重启。

先确认没有进行中的分析、下单、支付验证或撤单，并记下京东实际待成交状态。关闭模型只停止后续分析相关活动，不等于退出后台进程或撤掉已挂订单。

停止启动脚本打印的四个根 PID。下面的 `12345` 只是占位 PID，应替换为本次启动时实际记录的值，每个根进程分别执行：

```powershell
Get-CimInstance Win32_Process -Filter 'ProcessId=12345' |
    Select-Object ProcessId, ParentProcessId, CommandLine
# 确认命令属于本仓库后，结束该进程树
taskkill /PID 12345 /T
```

仅在普通结束失败且已确认空闲时追加 `/F`。不要按 `python.exe` 或 `node.exe` 名称批量结束其他项目。若 PID 遗失，可先查看端口与 Python 进程定位：

```powershell
Get-NetTCPConnection -State Listen -LocalPort 18080,5173 -ErrorAction SilentlyContinue |
    Select-Object LocalPort, OwningProcess
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Select-Object ProcessId, ParentProcessId, CommandLine
```

按命令行中的仓库路径及 `-m monitor`、`-m monitor.web`、`-m monitor.jd_live_sync` 确认归属；前端端口属于 Vite 进程。停止后确认端口释放，再用原来选定的完整启动命令重启，避免漏掉 AI 或通知开关。

## 更新代码

1. 确认无活动分析和桌面交易流程，按上节停止本项目进程。
2. 按 [备份方法](operations.md#备份与压缩传输) 备份数据库；配置文件另行保管。
3. 检查本地改动，更新代码和依赖：

```powershell
git status --short
git pull --ff-only
.\.venv\Scripts\python.exe -X utf8 -m pip install -r requirements.txt
npm --prefix frontend ci
```

存在本地改动或分支分叉时先处理差异，不用 `reset --hard` 覆盖。回到浙商积存金新版主页，再按原运行模式启动并复做验收。更新 `.env.example` 不会自动更新私有 `.env`，新增配置需要自行核对。

桌面采集、调度或共用建议校验变更后，应同时重启 `monitor.jd_live_sync` 与 `monitor`，不要只刷新浏览器。
