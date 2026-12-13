# BizDig 贸易分析 — MCP 工具服务

中国外贸出口分析的 MCP 工具服务：9 个确定性、只读的数据工具，供支持 MCP Streamable HTTP 的宿主（如 DeepSeek Harness）调用。平台不调用大模型、不做联网检索；分析结论由宿主 Agent 依据工具返回的数据撰写。

> 本仓库只包含**接口与数据口径文档**（工具定义、响应样例、来源与统计口径）。服务以托管方式提供，不随服务提供源码。

## 接入

| 项 | 值 |
|---|---|
| 服务地址 | `https://des-hy.com/mcp` |
| 传输 | Streamable HTTP |
| 鉴权 | 请求头 `X-API-Key: <你的 Key>` |
| 工具数量 | 9 个（`bt_` 前缀，全部只读，MCP `readOnlyHint=true`） |

## 申请 API Key

在 <https://des-hy.com/signup> 提交申请。公共实例是**人工审核制**：填写邮箱或微信，审核通过后由服务方通过它发送 Key。

每个 Key 每日 20 次工具调用、3 次贸易数据拉取（平台已入库的数据不限），UTC 0 点重置；目前不提供付费档。

## 工具一览

| 工具 | 用途 | 关键参数 |
|---|---|---|
| `bt_hs_match` | 产品关键词 → HS 编码列表，附中国税则中文品名 | `keyword` |
| `bt_hs_browse` | 按章节、品目、子目逐层浏览中国税则品名 | `chapter`、`heading` |
| `bt_market_screen` | 按宏观指标筛选候选出口市场，附生命周期阶段 | `hs_code`、`region`、`min_gdp` |
| `bt_trade_curves` | 目标国自华进口与中国全球出口的季度趋势、滚动 4 季同比 | `hs_code`、`country` |
| `bt_bilateral` | 目标国自华年度进口额（镜像口径） | `hs_code`、`country` |
| `bt_industry_map` | 产品关键词 → 行业 + 各城市园区数排名 | `keyword`、`top_n` |
| `bt_cbam` | 欧盟碳关税测算 | `hs_code`、`country`、`weight_tons`、`actual_intensity` |
| `bt_report` | 出口市场报告（图表数据 + 单文件 HTML） | `hs_code`、`country`、`region`、`top_n` |
| `bt_validate` | 对 Agent 结论做本地交叉验证 | `hs_code`、`country`、`metrics` |

## 文档

- [数据来源与统计口径](docs/DATA_SOURCES.md)：逐工具的数据来源、统计口径、时间范围、单位与缺失值处理，以及降级、兜底与估算结果的机器可读标识。
- [工具定义（tools/list）](connector-dsh/samples/tools-schema.json)：9 个工具的完整入参定义。
- [响应样例](connector-dsh/samples/responses.md)：正常、降级与兜底三种返回的真实样例（无个人数据、无凭据）。

## 结果怎么读

- 数据不可得时数值为 `null`、`degraded=true`，原因写在"说明"里；不会用示例值或估计值冒充统计结果。
- 用了比请求更宽口径的编码、回退取值算法或兜底排名时，结果带机器可读标识：`is_estimate`、`estimate_flags`、`used_hs_code` 与"数据溯源"、`排名类型`。带标识的结果是近似值或兜底值，不是请求对象的精确统计，引用时须一并注明。

## 运营与条款

公共实例由**德斯氢能科技(苏州)有限公司**运营。[服务条款](https://des-hy.com/terms)与[隐私说明](https://des-hy.com/privacy)适用；联系邮箱 <cz.xun@xinotec.com>（额度调整、私有化部署与数据授权、问题反馈）。

## 数据来源与署名

工具输出的数据本身遵循各数据提供方的条款：

- **贸易数据**：UN Comtrade Plus API（comtradeplus.un.org，联合国统计司 UNSD），遵守 [UN Comtrade License Agreement](https://comtradeplus.un.org/LicenseAgreement)。
- **宏观指标**：世界银行 World Development Indicators（© World Bank，worldbank.org），CC BY 4.0。
- **中国《进出口税则》**：国务院关税税则委员会公布的税则。
- **产业园区明细**：运营方自行整理。
- **欧盟 CBAM**：欧盟官方法规文件；证书价格以欧盟委员会官网公布值为准。

逐项说明见[数据来源与统计口径](docs/DATA_SOURCES.md)。
