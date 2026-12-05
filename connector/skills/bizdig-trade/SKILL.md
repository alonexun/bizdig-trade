---
name: bizdig-trade
description: BizDig 贸易分析工具使用技能——7 个 bt_ 工具的选用时机、典型调用链、置信度标注与降级处理
version: 1.0.0
author: alonexun
---

# BizDig Trade 工具使用技能

> 归属：BizDig Trade MCP 工具服务。工具只提供确定性数据；推理、行业知识与联网信息收集由宿主 Agent 承担。
> 另有 3 份方法论技能（出口市场调研 / 货源与供应链 / 客户开发与地缘风险）规定详细分析步骤，按问题主题加载。

## 可用工具

| 工具 | 用途 | 关键参数 |
|---|---|---|
| `bt_hs_match` | 产品关键词 → HS 编码列表（字面/税则/语义三通道），结果附中国税则中文品名；无匹配或置信度低时给出改写建议 | `keyword`：产品关键词（中文/英文）或 4/6 位 HS 编码 |
| `bt_hs_browse` | 按层级浏览中国《进出口税则》中文品名，供关键词未命中时逐层比对 | `chapter`：2 位章节码或中文（如 "85"）；`heading`：可选 4 位品目（如 "8507"） |
| `bt_market_screen` | WDI 宏观指标预筛选候选出口市场，附生命周期阶段与确定性评分 | `hs_code`；`region`（可选，中文名或区域代码）；`min_gdp`（可选，美元） |
| `bt_trade_curves` | 贸易双曲线：目标国自华进口 + 中国全球出口的季度趋势、CAGR 与生命周期 | `hs_code`；`country`：ISO alpha-2（如 VN/US/JP） |
| `bt_bilateral` | 目标国自华年度进口额（镜像口径，比中国自报出口更完整可靠），年份自动回退 | `hs_code`；`country` |
| `bt_industry_map` | 产品关键词 → 行业分类 + 国内产业集群城市列表与集聚统计 | `keyword` |
| `bt_validate` | 对结论（集群城市/商家名单）做本地交叉验证，输出综合置信度评分 | `hs_code`；`country`；`metrics`：待验证指标字典 |

## 选用时机（快速判断）

- 问"产品 → HS 编码" → `bt_hs_match`（**一切分析的起点**，不要自行编造 HS 编码）；选编码前核对结果里的"税则品名"，置信等级为"低"时向用户确认
- `bt_hs_match` 无匹配或拿不准 → `bt_hs_browse` 逐层查看税则品名（章节 → 品目 → 子目），选定后把 `hs_code` 传给其他工具
- 问"出口去哪些国家/市场" → `bt_market_screen`
- 问"趋势/增长/生命周期/季度" → `bt_trade_curves`
- 问"某国从中国买了多少/年度金额" → `bt_bilateral`（年度金额优先走双边额，不走双曲线）
- 问"货源在哪/哪些城市生产" → `bt_industry_map`
- 给出结论前需要核验 → `bt_validate`

## 典型调用链

完整市场调研：`bt_hs_match` → `bt_market_screen` → 对重点国家 `bt_trade_curves` + `bt_bilateral` → `bt_industry_map` → `bt_validate`。

## 置信度铁律

- 高置信：`data_source=comtrade`（官方统计直接命中）；
- 中置信：`data_source=cache`（缓存/推导）；
- 低置信：估算值，**必须向用户明示**。

## 降级处理

工具不抛异常。返回含 `degraded: true` 时（数据不可得或触发 UN Comtrade 每日配额软限），按返回中的中文说明向用户如实告知数据延迟或缺口，不要编造数字补位。

## 联网分工

MCP 工具不联网收集情报。最新关税政策、地缘动态等实时信息由宿主 Agent 用原生搜索能力补充。
