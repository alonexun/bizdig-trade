---
name: bizdig-trade
description: BizDig 贸易分析工具使用技能——9 个 bt_ 工具的选用时机、典型调用链、拉取额度、置信度标注与降级处理
version: 1.2.1
author: alonexun
---

# BizDig Trade 工具使用技能

> 归属：BizDig Trade MCP 工具服务。工具只提供确定性数据；推理、分析结论、行业知识与联网信息收集由宿主 Agent 承担，平台不调用大模型、不联网检索。
> 另有 3 份方法论技能（出口市场调研 / 货源与供应链 / 客户开发与地缘风险）规定详细分析步骤，按问题主题加载。

## 可用工具

| 工具 | 用途 | 关键参数 |
|---|---|---|
| `bt_hs_match` | 产品关键词 → HS 编码列表（字面/税则/语义三通道），结果附中国税则中文品名；无匹配或置信度低时给出改写建议 | `keyword`：产品关键词（中文/英文）或 4/6 位 HS 编码 |
| `bt_hs_browse` | 按层级浏览中国《进出口税则》中文品名，供关键词未命中时逐层比对 | `chapter`：2 位章节码或中文（如 "85"）；`heading`：可选 4 位品目（如 "8507"） |
| `bt_market_screen` | WDI 宏观指标预筛选候选出口市场，附生命周期阶段与确定性评分 | `hs_code`；`region`（可选，中文名或区域代码）；`min_gdp`（可选，美元） |
| `bt_trade_curves` | 贸易双曲线：目标国自华进口 + 中国全球出口的季度趋势、滚动 4 季同比（yoy_growth_rate）与生命周期 | `hs_code`；`country`：ISO alpha-2（如 VN/US/JP） |
| `bt_bilateral` | 目标国自华年度进口额（镜像口径，比中国自报出口更完整可靠），年份自动回退 | `hs_code`；`country` |
| `bt_industry_map` | 产品关键词 → 行业分类 + 该行业各城市的完整园区数排名（含城市坐标与主要园区名称、级别、简介） | `keyword`；`top_n`（可选，只要前 N 名） |
| `bt_cbam` | 欧盟碳关税测算：是否被覆盖、默认排放值、碳价、每吨成本区间、风险等级、政策版本 | `hs_code`；`country`；`weight_tons`（可选，吨）；`actual_intensity`（可选，吨 CO2/吨产品） |
| `bt_report` | 出口市场报告：双曲线/市场排名图数据、双边额、碳关税、关键指标、产业集群排名与单文件 HTML 报告 | `hs_code`；`country`（传则为单市场报告）；`region`（可选）；`top_n`（可选） |
| `bt_validate` | 对结论（集群城市/商家名单）做本地交叉验证，输出综合置信度评分 | `hs_code`；`country`；`metrics`：待验证指标字典 |

## 选用时机（快速判断）

- 问"产品 → HS 编码" → `bt_hs_match`（**一切分析的起点**，不要自行编造 HS 编码）；选编码前核对结果里的"税则品名"，置信等级为"低"时向用户确认
- `bt_hs_match` 无匹配或拿不准 → **改用编码而不是放弃**：`bt_hs_browse` 逐层查看税则品名（章节 → 品目 → 子目），选定后把 `hs_code` 传给其他工具
- 问"出口去哪些国家/市场" → `bt_market_screen`
- 问"趋势/增长/生命周期/季度" → `bt_trade_curves`
- 问"某国从中国买了多少/年度金额" → `bt_bilateral`（年度金额优先走双边额，不走双曲线）
- 问"货源在哪/哪些城市生产/某行业园区排名" → `bt_industry_map`；园区的入驻企业和产品不在平台数据里，由宿主 Agent 取得园区名称后联网检索并标注来源
- 问"碳关税/出口欧盟的碳成本/CBAM" → `bt_cbam`（成本与风险等级以它为准，不用检索结果替代）
- 问"出一份报告/市场分析报告/对比几个市场" → 先补齐 `bt_trade_curves`、`bt_bilateral`，再调用 `bt_report`；返回的 `html_report` 可保存为 .html 文件交给用户
- 给出结论前需要核验 → `bt_validate`

## 典型调用链

- 完整市场调研：`bt_hs_match` → `bt_market_screen` → 对重点国家 `bt_trade_curves` + `bt_bilateral` + `bt_cbam` → `bt_report` → `bt_validate`
- 单市场报告：`bt_hs_match` → `bt_trade_curves` → `bt_bilateral` → `bt_cbam` → `bt_report(country=…)`
- 货源与园区：`bt_hs_match` → `bt_industry_map` → 宿主 Agent 联网检索园区企业（标注来源）→ `bt_validate`
- 地缘风险：`bt_bilateral` → `bt_cbam` → 宿主 Agent 联网检索各国贸易政策、关税与制裁（每条标注来源链接与日期）

## 额度规则（未命中收费）

- **读取已入库的数据免费**：平台已拉取过的贸易数据长期保存，`data_source="cache"` 的调用不消耗拉取额度。
- **触发外部拉取消耗 1 次拉取额度**：平台尚未存有该产品的贸易数据时，需要向 UN Comtrade 拉取，这次调用消耗该 API Key 1 次拉取额度（免费 Key 默认每日 3 次）。拉取到的数据入库后，任何人再查同一数据都免费。
- 同一数据拉取一次可能较慢：返回"响应缓慢"说明拉取仍在后台进行，稍后重试即可直接读库，**不会重复消耗额度**。
- 返回 `fetch_quota.error = "fetch_quota_exceeded"` 表示当日拉取额度已用完：如实告知用户，并转述返回中的联系方式；`incomplete: true` 表示返回的是未重新核对的库内数据，引用时要注明。

## 置信度铁律

- 高置信：`data_source` 为 `comtrade` 或 `cache`（均为 UN Comtrade 官方统计，前者本次拉取、后者已入库）；
- 中置信：二次计算的指标（yoy_growth_rate、评分、中国份额）、`incomplete: true` 的数据、按默认排放值估算的碳关税成本；
- 低置信：估算值与联网检索到的公开信息，**必须向用户明示**并标注来源与日期。

## 降级处理

工具不抛异常。返回含 `degraded: true` 时（数据不可得、拉取额度用完、响应超时或触发 UN Comtrade 每日配额软限），按返回中的中文说明向用户如实告知缺口和补齐办法，不要编造数字补位。`bt_report` 的"缺失数据"会列出还缺哪几项以及应先调用的工具。

## 联网分工

MCP 工具不联网收集情报。最新关税政策、地缘动态、园区入驻企业等实时信息由宿主 Agent 用原生搜索能力补充，每条结论标注来源链接与日期；涉及欧盟碳关税的成本与风险等级以 `bt_cbam` 为准。
