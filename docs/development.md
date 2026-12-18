# 开发、验证与历史复盘

[返回 README](../README.md) · [配置](configuration.md) · [运维](operations.md) · [公众页面](public-site.md)

私人看板后续页面结构、执行状态与代码拆分见[前端重构设计草案](frontend-redesign.md)。

## 代码职责

Linux 与 Windows 是同一项目的两种运行方式。新功能应优先扩展共用输入、校验和存储，只把平台交互放入各自适配层。

| 文件／模块 | 职责 |
|---|---|
| `monitor/__main__.py` | 共用监控、事件消费、模型队列与通知调度 |
| `monitor/config.py` | `.env`、环境变量与默认配置 |
| `monitor/ai.py`、`monitor/codex_runtime.py` | 模型调用、结构化输出和提示词组装 |
| `monitor/ai_inputs.py`、`monitor/history_tool.py` | 输入精简与模型只读查询工具 |
| `monitor/jd_live_sync.py` | 共用采集入口，按 `web/desktop` 选择来源；桌面工作串行处理 |
| `monitor/jd_live_readonly.py` | 银行启用、账户快照、时效、版本和模型输入 |
| `monitor/jd_live_advice.py` 及 `jd_live_*` | 建议结构、策略、风险、路径、订单与复评校验 |
| `monitor/jd_plan_repair.py` | 桌面 Codex 委托校验失败后、发布前最多一次的账户方案修正，不执行订单 |
| `monitor/jd_live_entry.py`、`jd_order_terms.py` | 新买单／已保留买单的评估匹配、剩余数量及订单显示精度比较 |
| `monitor/jd_exit_layers.py` | 不同仓位退出价的数量归属校验，与路径复评共用 |
| `monitor/jd_replacement_intents.py` | 拟换方案存储、撤后输入衔接及新分析的沿用／改动记录，不提交委托 |
| `monitor/jd_desktop.py` | Windows 窗口、UI 读取、导航及请求处理 |
| `monitor/jd_desktop_recovery.py`、`jd_desktop_input.py` | 已知订单弹窗关闭与共用前台控件点击；不提交订单、不处理未知认证窗口 |
| `monitor/jd_desktop_limit_buy.py` | 五类桌面条件单的共用预填与确认校验 |
| `monitor/jd_desktop_cancel.py` | 精确识别待成交与撤销指定委托 |
| `monitor/jd_desktop_auto_orders.py` | 自动挂撤调度、提交认领和刷新核对 |
| `monitor/jd_desktop_control.py` | 前端自动挂撤开关、连接层运行状态及提交前代际校验 |
| `monitor/jd_desktop_batch.py` | 同轮两笔新单的串行延续与中止判断 |
| `monitor/jd_desktop_credentials.py` | 当前 Windows 用户的普通凭据读取 |
| `monitor/jd_execution_journal.py`、`jd_desktop_trade.py` | 追加操作及订单观察证据，解析主页明确展示的成功交易 |
| `monitor/desktop_restart.py`、`desktop_lifecycle.py` | Windows 进程归属、空闲暂停握手、就绪检查；复用共用手动分析入口 |
| `monitor/manual_ai.py` | 网页和重启脚本共用的手动请求校验、去重、认领及完成状态 |
| `monitor/jd_remote_browser.py`、`jd_readonly_probe.py` | Linux 登录恢复与独立只读诊断 |
| `monitor/jd_live_notice*.py`、`notification_control.py` | 真实建议通知、两小时提醒和订阅 |
| `monitor/web.py` | 私人认证、页面 API、公共接口与静态资源 |
| `frontend/src/` | 私人 Vue 看板 |
| `frontend/public-app/` | 公众 Vue 页面，独立构建 |
| `scripts/start_desktop.ps1`、`scripts/restart_desktop.ps1`、`deploy/` | 平台启动、重启入口与服务部署，不另写交易策略 |

两个平台共用 SQLite 表、建议结构、费用与资金规则、复评、通知和前端。Windows 不应复制一套交易策略，Linux 不应依赖 Windows UI；订单类型与参数应与 Schema、提示词、连接层同步。

## 提示词与数据输入

`live_only` 完整分析在 `monitor/ai.py` 组装四层：任务与优先级、信息输入、交易策略、输出要求。真实账户文字常量在 `monitor/jd_live_advice.py`，公众提示和 Schema 在 `monitor/public_ai.py`。桌面自动条件单能力通过专用策略／输出规则加入，避免复制共用策略。

策略按防踏空、防卖飞、止亏、止盈比较机会及费用后的结果；风险预算是参考，不代替买入优势。真实账户日线研究由模型自行选择证据跨度与交易日数，不把采集频率当持仓期限。

真实账户按同一总资产口径向模型提供现仓 `position_pct`、待买预留 `new_buy_capacity_at_input.buy_cost_pct` 和剩余现金 `free_cash_pct`。`cash_after_buy_orders_cny` 已扣除完整列表的待买占用，部分成交只预留未成交量。目标仓位由模型独立选择。发布时再按通过检查的方案计算 `position_path.coverage.buy_first_committed_pct` 和 `cash_after_all_buys_cny`，不计未成交卖单回款，不预支撤单释放的现金，也不把 `next_orders` 当成已生效的委托。

模型可在预算内补搜公开资料、核实网页并调用只读历史工具。当前真实账户历史取证重点为浙商当天分时与黄金 9999 已完成日 K，查询结果有单次及单轮体积上限；不把本地逐笔报价整库塞入提示词。历史取证、风险检查和执行参数分别处理。

### 黄金历史数据来源

`monitor/jd_public_history.py` 请求京东金融网页版的公开行情接口，Origin／Referer 为 `https://jdjr.jd.com`，不附带京东账户 Cookie：

| AI 查询序列 | 数据与请求 |
|---|---|
| `sge_au9999_daily` | `https://ms.jr.jd.com/gw2/generic/CaiFuPC/pc/m/getCandleDotsByNumsUseUniqueCode`，POST 指定 `uniqueCode=SGE-Au99.99`、`kType=day`、`afType=AF_NO`；读取开、高、低、收 |
| `jd_zheshang_intraday` | `https://ms.jr.jd.com/gw2/generic/CreatorSer/pc/m/pcQueryGoldProduct`，GET 的 `reqData` 指定 `goldType=2`，校验浙商产品编号后读取当天分时 |

这些是京东网页使用的内部公开查询路径，稳定性不由本项目保证。黄金 9999 品种为京东提供的行情，不是连接层从 Windows 图像识别出来的 K 线，也不是本地逐笔采样拼成的官方日 K。

`query_market_history` 让模型自选起止范围。日 K 请求一次向前取最多约 1000 根候选，再过滤查询范围与未完成当日，默认聚合为最多 36 个区段，可选择最多 80 个；单次返回不超过 8 KiB，每轮总计不超过 32 KiB，必要时合并相邻区段，仍可缩小范围细查。模型初始输入提供查询目录，实际查了什么以该轮工具归档为准。当前成交估算仍使用桌面／账户实时银行买卖价和费率。

修改前先查现有层次，优先替换或精简规则。仅变更调度或状态机时，无需追加 AI 提示。动态校验、资金、订单上限与回执应由程序完成；不能靠提示词保证实际执行成功。

### 保留买单与换单的校验边界

`limit_buy_reviews.recommend` 可匹配本轮新草稿，也可匹配新鲜完整明细中唯一、有效且本轮明确 `keep` 的已有买单。后者按已知剩余数量和 `expires_at_precision` 比较，程序派生 `retained_order_key`；该字段不加入 AI 输出 Schema，也不是新增下单授权。未知部分成交数量、过期、歧义或撤改意图不能被当成有效保留。

买入评估确认归属后再检查新单起购量：已保留的部分成交余量不重新套用新单最低数量，真正新增的委托仍须检查。`buy_sizing` 从既有待买敞口中扣除当前评估自身的那一笔后再合并测算，其他待买占用保留；`signature` 仍只把有效新草稿计作新买入方案，不能因评估通过而生成重复委托。

`next_orders` 和 `exit_layers` 是模型提供的结构；`replacement_review`、`retained_order_key`、`layer_boundaries` 是校验或存储阶段产生的关联信息。完整业务行为见[共用条件单规则](usage.md#自动条件单规则)，不在 Windows 和 Linux 各维护一套匹配或资金逻辑。

### 发布前委托修正

`jd_plan_repair` 仅用于 Codex、`live_only`、桌面来源且账户／报价／完整待成交已核实的输入。预检和最终发布共用 `jd_live_advice.validate_order_plan`，覆盖结构、数量与资金、名额、两腿触发价、风险情景、买入评估及路径规则；最终发布仍保留行情、时效、账户版本和买入优势等独立检查。

校验失败才追加一条简短修正指令，并复用现有策略／输出常量，不扩充正常提示词。修正沿用同一模型及快照，关闭搜索、历史／网页工具和会话续接，只接收账户 Schema；仅合并出错银行通过复核的委托方案，保留原研究和其他银行结果。即时动作、克重、入场字段、判断周期及有效期不能由修正改写。没有可执行替代方案或仍不合规时保留原阻断，最多调用一次。修正前后检查模型代际、账户版本和行情保护，变化即弃用；不主动刷新桌面或调用交易连接层。

额外调用在 `ai_runs` 独立计普通额度，不占紧急预留；token 合并在父轮统计，子行用 `tokens_reported_in_parent` 标识，避免重复计费统计。发布的账户建议保存 `order_repair`，总报告保存 `_order_plan_repairs`，状态区分 `resolved / unresolved / deferred / skipped / discarded / failed`。同一压缩归档保存 `order_plan_repair_feedback`、`order_plan_repair_output`（已返回时）、`order_plan_repair_result` 以及这次实际请求与响应；旧分析不回填修正结果。

## 前端构建与发布

构建环境用 Node.js 22.12+，安装依赖后可分别构建私人页或两套页面：

```bash
npm --prefix frontend ci
npm --prefix frontend test
npm --prefix frontend run build
# 要同时更新公众页时，改用：npm --prefix frontend run build:all
```

构建产物先进入 `frontend/dist/` 与 `frontend/dist-public/`。后端 API 同时变化时，先升级后端、完成表结构初始化并验证兼容接口，然后发布：

```bash
python scripts/deploy_frontend.py
```

这里的 `python` 使用相应平台虚拟环境。脚本默认发布私人构建；如果公众构建目录存在，也一并发布。若只构建私人页但留有旧 `dist-public`，不要误以为旧目录是这次新构建。也可用 `--source`、`--target` 显式发布单套，示例见 [公众页发布](public-site.md#构建与发布)。

发布先复制带指纹的资源，最后原子替换入口并保留旧代码块，避免已打开标签页切页时丢资源。不要手改构建后的 JS，也不要把生产服务指向 Vite 开发服务器。

Windows 使用 Vite 开发服务时直接读取前端源码，仍需正确运行后端；前端热更新不重载 Python 调度与连接层。

## 自动化验证

在仓库根目录，用虚拟环境解释器执行 Python 测试。以下 `python` 替换为 Windows `.\.venv\Scripts\python.exe` 或 Linux `.venv/bin/python`：

```bash
python -m playwright install chromium
python -m unittest discover -s tests -v
npm --prefix frontend test
```

周末或非交易时段跑依赖开市 fixture 的整套业务用例，可使用：

```bash
python tests/run_open_market.py
```

该入口为普通执行 fixture 模拟开市，专门的时段边界用例仍测试真实规则。桌面自动订单回归使用临时数据库和模拟 UI 提交，不把真实挂单作为单元测试；验证凭据时不要输出密码。

针对保留买单、换单意图、分层退出、返回主页及重启握手，可单独运行以下离线回归；在仓库根目录执行，Windows 解释器替换为 `.\.venv\Scripts\python.exe`：

```bash
python -m unittest discover -s tests -p test_live_retained_buy.py
python -m unittest discover -s tests -p test_jd_plan_repair.py
python -m unittest discover -s tests -p test_live_order_improvements.py
python -m unittest discover -s tests -p test_jd_desktop_return.py
python -m unittest discover -s tests -p test_desktop_restart.py
```

重启测试替换实际进程操作；Windows PowerShell 互操作用例也用桩函数代替停止进程。运行重启脚本本身不属于测试，`-Plan` 才是只读预检。前端已有买单的展示优先级由 `frontend/tests/retained-buy.test.js` 覆盖。

`python -m monitor --once` 或 `--once --ai-now` 属于运行命令，可能联网、调用模型并写运行状态，不是离线单元测试。`--dry-run` 仅控制通知。`monitor.benchmark_ai` 和带 `--run` 的研究审计可能调用真实模型、消耗额度，执行前先查看对应模块说明，不能当作免费验证。

## 完整分析归档

正式分析保存原始与精简输入、系统提示、用户消息、实际 Schema、模型配置、代码哈希、工具参数／返回、模型结果、耗时和 token 统计。归档在 SQLite 的 `ai_analysis_archives`／`ai_analysis_artifacts`，gzip 压缩；未完成轮次保留运行／失败状态，不当作成功样本。

归档只覆盖应用实际发送与收到的内容，不包含模型服务内部提示或未返回网页全文。旧轮缺失字段不可用今天的提示词补造。环境凭据不作为模型研究输入，归档会做字段与已配置凭据脱敏，但导出的研究和账户信息仍属私有数据。

只读导出时显式指定数据库，尤其 Windows 库与默认路径不同：

```bash
python -m monitor.analysis_archive --db monitor/data/desktop/monitor.db --analyst codex --output monitor/data/training/analyses.jsonl
```

目标文件必须尚不存在，导出不联网或调用模型。Linux 路径按实际修改。执行标签是事后关联结果，应与当时模型输入分开，不把模型回答一律当作正确交易样本。

## 历史复盘

优先复用已有本地历史副本并立即运行现有工具。远端有更新时只读核对和补必要数据，或直接在远端出结果，避免整库重复下载。需要迁移时按 [压缩备份](operations.md#备份与压缩传输) 操作。

`monitor.jd_live_buy_audit` 只读 `Settings().db_path`，**没有 `--db` 参数**。通过进程环境选择副本，下面命令也可用于读取当前库但不会触发模型或真实交易：

```powershell
# Windows PowerShell：在专用复盘终端设置，路径换为已有历史副本
$env:GOLD_MONITOR_DB='C:\gold-history\monitor.db'
.\.venv\Scripts\python.exe -m monitor.jd_live_buy_audit --bank zheshang --model codex --limit 50
```

```bash
# Linux：环境变量只作用于本次命令
GOLD_MONITOR_DB=/path/to/history.db .venv/bin/python -m monitor.jd_live_buy_audit --bank zheshang --model codex --limit 50
```

支持 `--as-of` 带时区历史截止时间、`--grams` 假设克数，`--limit` 最多 500。Windows 复盘后关闭专用终端，避免把副本路径带入后续手动启动。

策略复盘以原建议自选周期和实际挂撤、成交生命周期为主；2 小时、4 小时、1 个交易日仅作辅助，15 分钟仅诊断短期波动。统一费用与有效银行报价，列出可估值样本；期限未到、报价缺失、采样不连续、资金未知和不满足起购量保留未知，不补造收益。重复分析点不能当独立交易累加收益。

输入的 `previous_advice[].trade_lifecycle` 按模型回溯同一持仓与最近成交提示的连续评估，保留最早评估时间、原周期、最新周期及已等待时长。目标或周期改变不重置起点；成交提示改变或持仓明显变化才另起一段。它是观察到的评估起点，不冒充真实成交时间；历史受限时明确标记，旧记录缺失时保持未知。

提示词调整的收益验证须给新旧两组相同的历史证据、模型、费用及执行假设，并禁用实时搜索和交易接口。单轮冻结对照只能检验建议敏感性，不能代替更新虚拟账户与后续决策的完整回测，也不能把事后最高价当成可执行收益。归档成交横幅缺少单价、手续费时，不用金额除克重补造实际盈亏。

桌面自动挂撤启用时，账户输入带 `order_replacement_mode=cancel_then_reanalyse`。校验拒绝直接 `replace`，包括只给改单、不含新单的报告也进入已有的一次方案修正；正确换单使用 `cancel` 加完整 `next_orders`。撤后仍须新分析，修正失败不把未执行的修改当作已落实。

`monitor.backtest` 是旧规则的历史回测，可能使用行情缓存与外部历史数据，不等同于复现当前模型自主研究。早期性能测量和已停用账户仅供 [历史资料](../README.md#历史资料与来源) 追溯。

### 桌面执行证据流水

`jd_execution_journal` 追加保存桌面请求、操作阶段、委托核实、完整待成交快照及主页明确展示的成功交易，关联请求和分析编号；只保存白名单字段，不保存支付凭据。同一证据重复采集不会重复记账，旧快照不能覆盖较新的订单观察。当前订单视图仍为 `jd_live_orders`。

待成交消失只记为原因未知；匹配的撤成回执才可标记撤销。主页成功交易横幅可证明显示的方向、克重和金额，但缺少成交单价、手续费时保持未知，不能由金额除克重补造单价，也不能由持仓变化推定已成交。横幅无年份，其日期按采集时最近的过去日期解析；不足以恢复完整成交明细或实现盈亏。

只读导出本机流水：

```powershell
.\.venv\Scripts\python.exe scripts/jd_execution_history.py --db monitor/data/desktop/monitor.db --since 2026-12-03T00:00:00+08:00 --output monitor/data/desktop/execution-history.json
```

输出文件须尚不存在。加 `--backfill` 可从已有压缩分析归档补入历史待成交观察，仅追加流水，不改账户快照、建议、去重或自动挂撤开关，也不触发模型和交易。旧归档缺失的成交、撤成回执不能补造；历史观察不冒充实时待成交。Linux 替换解释器和数据库路径即可复用同一工具。

换单意图在 `jd_replacement_intents` 中按银行、模型、分析编号及订单标识保存，只有对应撤单经新鲜完整列表核实移除后，才进入下一轮输入。新分析仍独立决定是否沿用；已展示意图的复核结果保留变化依据，不直接重放旧委托。不同持仓批次的退出分配由 `jd_exit_layers` 校验，无分层字段的旧报告保持兼容。
