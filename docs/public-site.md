# 公众页面

[返回 README](../README.md) · [HTTPS 部署](https.md) · [开发与验证](development.md)

## 入口与页面

部署示例为 [金析AI 公众页](https://gold.goalgoal.fun/public/)。本机 Windows 后端入口为 `http://127.0.0.1:18080/public/`。私人看板使用根路径及原有密码，公众页匿名只读。

| 页面 | 内容 |
|---|---|
| 行情 `#market` | 金价、分时范围、快讯、经济日历、市场指标 |
| AI 分析 `#analysis` | 最新／历史观点、驱动、风险、关注价位和引用依据 |
| 仓位推荐 `#recommendations` | 0% 至 100% 共 11 档参考、共用取舍、情景与复评条件 |

仓位指黄金市值占“黄金市值＋为黄金投资预留现金”的比例，不是家庭总资产比例。参考情景与条件方案不提交真实订单。切换仓位读取同轮已保存结果，不为每位访客新跑模型。

公众页面与私人页共用主题偏好，但不导入私人账户组件或请求私人 API。浏览器只持久保存主题和所选仓位等界面偏好，不录入私人余额或成本。

## 内容如何更新

公众研究与 11 档建议由既有模型同轮生成，保存到 `public_ai_reports`，不额外调用一轮模型。内容需通过结构与隐私校验，不从私人摘要或训练归档拼出公众观点。

公众方案最多参考四小时；公共京东价相对输入变化达到 0.4%、报价缺失或休市等会显示过期／待核实，触及报告的复评价格或时间可显示 `review_due`。这些是公众展示规则，与私人建议有效性、真实订单截止和实际模型调度分别管理。

点击公众页“刷新”仅读取已有数据，不发起采集或分析。页面会缓存合并读取、保留已加载历史，并在隐藏时暂停轮询。旧观点不能因浏览器缓存刷新变成新分析。

公众内容缺失时，可能是本轮未提供、隐私校验拒绝、行情失效或模型关闭；私人分析仍可能正常保存。私人研究页可预览公众结果，不能据私人分析成功就假定公众发布也成功。

## 公共接口

| 接口 | 用途／主要参数 |
|---|---|
| `GET /api/public/ai` | 当前报告；`model=primary`／`secondary`，可选 `position_pct=0..100` 的 10 整数档 |
| `GET /api/public/ai/history` | 历史；`model`、`days`、`limit`、`before`，或 `report_id` 读取单轮 |
| `GET /api/public/market` | `view=quote/history/news/calendar/indicators`；history 支持 `range=1d/7d/30d` |

历史查询最多 30 天、每页最多 20 条。匿名结果只返回已批准的公共字段；不包含账户金额、私人挂单、私有运行 ID、完整输入归档或通知信息。公共 API 不触发外部取数与真实操作，支持 ETag 校验。

公众模型别名与私人模型开关关联；关闭模型会隐藏其公众当前与历史输出。源公共数据缺失时显示缺失，不借私人账户报价填入公共情景。

## 构建与发布

代码位于 `frontend/public-app/`，构建到 `frontend/dist-public/`，发布目录为 `monitor/public_static/`。私人前端分别为 `frontend/src/`、`frontend/dist/` 和 `monitor/static/`。

使用 Node.js 22.12+，在仓库根目录：

```bash
npm --prefix frontend ci
npm --prefix frontend run build:all
python scripts/deploy_frontend.py
```

`python` 使用平台虚拟环境。仅更新公众页面时显式指定目录，避免误发布另一套旧构建：

```bash
npm --prefix frontend run build:public
python scripts/deploy_frontend.py --source frontend/dist-public --target monitor/public_static
```

发布后核对公众页和私人根路径、公共 API 匿名权限及私人 API 认证要求。共用后端有变更时先完成后端升级与初始化，再发布新前端。静态发布会保留旧指纹资源，已打开浏览器的用户可继续切换页面。

微信小程序不是本仓库的已发布运行入口；早期品牌与迁移资料不代表已具备小程序备案、发布或交易接入。
