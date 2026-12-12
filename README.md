# BizDig Trade

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11+-3776AB.svg)](https://www.python.org/)
[![Tests](https://img.shields.io/badge/Tests-passing-brightgreen.svg)](#六本地开发)

Deterministic MCP tool service for China export analysis / 外贸出口分析的 MCP 工具服务。

**定位**：9 个确定性数据工具（`bt_*`，MCP Server）+ 3 份方法论技能文档（`skills/`），为宿主 AI（如 WorkBuddy）提供外贸出口分析的数据底座与分析方法。所有工具均为纯确定性计算（本地字典 + UN Comtrade 官方数据），**平台不调用大模型、也不做联网检索**；推理、分析结论、行业知识与联网信息收集由宿主 AI 承担。

当前版本 **v1.2.3**（变更说明见下方「版本说明」）。

```
bizdig-trade/
├── server/            # MCP Server（Streamable HTTP）+ 9 个 bt_ 工具注册 + /signup /terms /privacy 公开页
├── tools/             # 确定性计算核心（Comtrade 客户端/贸易数据库/HS 匹配/市场筛选/碳关税/报告）
├── data/export/       # 本地数据字典（HS2022/宏观指标/产业集群/税则品名/园区排名/碳关税；内部数据，不随仓库分发）
├── data/cache/        # 每日配额计数与碳价日缓存（gitignore，仅存在于部署机）
├── skills/            # 3 份方法论 SKILL.md（供宿主 Agent 加载）
├── docs/              # 公开文档（DATA_SOURCES.md：逐工具数据来源与统计口径）
├── metering/          # API Key 生成与提额、自助申请、用量统计、每日调用额度与拉取额度
├── connector/         # WorkBuddy Connector 市场发布包
├── connector-dsh/     # DeepSeek Harness 连接器描述符与提交说明
├── deploy/            # systemd + nginx 部署工件与手册
└── tests/             # pytest 测试套件（默认不发起任何真实外部请求；无数据字典时依赖数据的模块自动跳过）
```

> **公共实例**：`https://des-hy.com/mcp`，API Key 可在 <https://des-hy.com/signup> 自助申请（每个 Key 每日 20 次免费调用、3 次免费拉取）。公共实例由**德斯氢能科技(苏州)有限公司**运营，[服务条款](https://des-hy.com/terms)与[隐私说明](https://des-hy.com/privacy)适用；逐工具的数据来源与统计口径见 [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md)。

### 版本说明（v1.2.3）

**BREAKING：`bt_trade_curves` 的 `CAGR` 字段改名为 `yoy_growth_rate`**

- 该字段实际计算的是滚动 4 季同比：（近 4 季合计 − 上 4 季合计）/ 上 4 季合计（YoY），并非复利年化的 CAGR，原命名有误导性，故按口径改名；计算公式与 null 条件不变。
- `bt_industry_map` 的"园区数据"块补齐精确账目：园区总数（45,524）= 参与排名（9,354）+ 未归属行业（36,167）+ 无城市归属（2）+ 名称含联系方式已丢弃（1），并随返回给出恒等式口径说明。
- docs/DATA_SOURCES.md 新增「逐工具权限与副作用审计」表（网络访问 / 写入副作用 / 鉴权），覆盖全部 9 个工具，供宿主与目录审核方核对。

### 版本说明（v1.2.2）

**机器可读的数据溯源字段（对应连接器目录核验要求）**

- `bt_trade_curves` / `bt_bilateral` 返回新增 `unit`（金额单位，一律 USD）、`data_as_of`（库内该数据最近一次核对的 UTC 时间）、`source`（原始来源归属 UN Comtrade）；数据不可得时金额为 `null`（不再是 0，避免"进口额为零"误读）。
- `bt_market_screen`：未入库市场的进口规模为 `null`；字典外国家的 GDP 为平台内置估算值，条目带 `gdp_is_estimate=true` 并在说明中注明数量。
- `bt_industry_map` 返回"园区数据"块（构建日期 / 园区总数 / 参与排名园区数 / 未归属园区数）：排名仅计入产业标签可归属行业的园区（9,354 个），标签为"其他/空"的园区不参与，避免把覆盖率误读为全量统计。
- `bt_hs_match` / `bt_hs_browse` 返回"税则数据截至"（税则字典构建日期）；`bt_report` 双曲线图数据附"数据截至"。
- 增长率不可比时不再记 100%：`_calc_growth_rate` 在样本不足 4 季或上期合计为 0 时返回 `null`，生命周期判定随之如实标 `unknown`。

**只读声明与合规页面**

- 全部 9 个工具向 MCP 客户端声明 `readOnlyHint=true`（不声明 destructive），宿主与验收器可据此识别只读工具。
- 公共实例新增公开静态页 `/terms`（服务条款：运营主体、数据来源与上游使用条款、使用限制、免责声明）与 `/privacy`（隐私说明：收集内容、用途、存储、第三方传输），申请页页脚已加链接。

**文档与描述符**

- 新增 [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md)：逐工具的数据来源、统计口径、时间范围、单位与缺失值处理。
- UN Comtrade 数据再分发依据 UNSD《Policy on Use and Re-dissemination of UN Comtrade Data》（2014 年 2 月修订）：免费的可视化与分析类应用免再分发费，免费数据提取类应用在单次查询上限不超过 UN Comtrade 自身的前提下允许再分发；本服务为免费分析类应用并提供来源署名（详见「License & Data Attribution」）。

### 版本说明（v1.2.1）

**拉取额度只在真实拉取时扣除**

- `bt_trade_curves` / `bt_bilateral` 收到非法的 HS 编码或国家码时，直接返回降级结果与原因，**不消耗拉取额度**；所需时期都已核对过（包括核对后确无数据的时期）时同样不消耗。
- 拉取中部分请求失败时：库内已有数据则返回并标明 `incomplete: true` 与 `request_failures`（失败请求的个数）；没有取到数据则说明是**请求失败**，不再表述为"无该产品数据"。
- 库内没有 6 位编码的数据、改用 4 位（或 2 位）编码的数据时，结果给出实际使用的 `used_hs_code` 并在"说明"中注明。

**并发与稳定性**

- 工具与自助申请在工作线程中执行：等待 UN Comtrade 等慢调用不再阻塞服务的其他请求；并发调用下每日额度、拉取额度与申请防刷的计数精确。
- 申请页提交期间按钮禁用，避免重复提交；申请接口对畸形请求体返回 400。

**BREAKING：gen_key 新建密钥必须带标签**

- `python -m metering.gen_key` 不带标签时打印用法并以状态码 2 退出，不再签发"未命名"密钥；`--key` 提额的用法不变。

**修正与增强**

- 碳关税：8 位或 10 位编码不在基准值表时按前 6 位回退取基准值；编码中的全角数字按半角处理。
- 报告数字按类型格式化：金额保留 2 位小数并加千分位、增长率与中国份额显示为百分比、园区数等整数不带小数位、成本区间显示为"下限 ~ 上限"。
- `bt_hs_match`：规范化后为空的关键词（如只有标点）返回 0 条匹配并说明；超过 30 个字符的关键词按前 30 个字符匹配并注明。
- `python -m tools.build_cn_tariff crawl10` 结束时输出本轮抓取失败（品名为空）的编号统计。

### 版本说明（v1.2.0）

**新增工具（7 → 9）**

- `bt_cbam`：欧盟碳关税测算——是否被覆盖、默认排放值、碳证书价格、每吨成本区间、风险等级、政策版本；可传入出口重量与实际排放值计算总成本。
- `bt_report`：出口市场报告——单市场（双曲线图数据、双边额、碳关税、关键指标、产业集群排名）或多市场对比（市场评分排名图数据、产业集群排名），并返回一份不依赖外网脚本和样式的单文件 HTML 报告。

**增强**

- `bt_industry_map` 由"每行业前 5 个城市"改为返回该行业各城市的完整园区数排名（可用 `top_n` 限定前 N 名），并附城市坐标与主要园区的名称、级别、简介。
- 贸易数据按时期长期入库：已拉取过的数据之后免费读，只补拉缺失的时期和超过 7 天未核对的最近两个时期；旧的临时缓存首次启动时自动导入。
- `python -m metering.stats` 增加每个工具的最大耗时、95 分位耗时、超过 5 秒的调用次数，以及拉取额度用完的用户列表。
- 工具等待 UN Comtrade 的时间上限可由 `BIZDIG_FETCH_BUDGET_SEC` 配置（默认 20 秒，范围 5–120）。

**行为变化：未命中收费**

- **读已入库的数据免费**：`bt_hs_match`、`bt_hs_browse`、`bt_market_screen`、`bt_industry_map`、`bt_validate`、`bt_cbam`、`bt_report`，以及查询平台已存有的贸易曲线和双边额（返回 `data_source: "cache"`），只占用每日免费调用次数，不消耗拉取额度。
- **需要外部拉取时计次**：`bt_trade_curves` / `bt_bilateral` 查询的数据尚未入库时，平台需要向 UN Comtrade 拉取，这一次调用消耗该 API Key **1 次拉取额度**（免费 Key 默认每日 3 次，可单独调高）。一次拉取可能向接口发出多个请求，但只计 1 次。
- **拉取额度用完时**：库内已有数据则返回并标明 `incomplete: true`（数据未重新核对）；没有数据则返回降级结果。两种情况都附说明和联系邮箱，不会报错。
- **数据越用越便宜**：拉取到的数据长期入库，之后任何人查询同一数据都免费。
- **同一数据不会重复计次**：拉取超时后在后台继续，稍后重试直接读库，不再消耗额度。
- 现有工具与字段保持兼容：只新增工具和字段，不删除、不改名。

---

## 一、WorkBuddy 个人用户接入指引

### 1. 添加 MCP Server

1. 使用公共实例（见下方公共实例地址），或由实例提供方给出两个信息：服务地址（形如 `https://<你的域名>/mcp`）与 API Key（`X-API-Key` 请求头的值，由服务方通过 `python -m metering.gen_key "标签"` 生成，或在 <https://des-hy.com/signup> 自助申请）。本仓库只公开代码和方法，`data/export/` 下的数据字典不随仓库分发，自行部署前需要自备这些文件；
2. 在 WorkBuddy 的 MCP 连接设置中新增连接，类型选择 **Streamable HTTP**；
3. 地址填写 `https://<你的域名>/mcp`；
4. 请求头添加 `X-API-Key: <你的key>`；
5. 保存并启用连接，确认工具列表中出现 9 个 `bt_` 开头的工具。

也可以直接在 WorkBuddy Connector 市场搜索并安装 **BizDig Trade** 连接器（Connector 包见 [`connector/`](connector/README.md)），按表单填入服务地址与 API Key 即可，无需手工配置请求头。

### 2. 把 SKILL.md 提供给 Agent

MCP 只负责"给数据"，"怎么分析"由 3 份方法论文档规定。任选一种方式把 `skills/` 下的 SKILL.md 内容交给 WorkBuddy 的 Agent：

- **粘贴**：对话开始时把对应主题的 SKILL.md 全文粘贴进对话；
- **附件**：把 SKILL.md 文件作为附件上传到当前对话；
- **知识库**：把 3 份文件加入 WorkBuddy 知识/知识库，Agent 按需检索。

三份文档各有"触发条件"一节，说明什么问题该用哪份方法：
- 问题偏"出口去哪个市场、趋势如何" → `SKILL_出口市场调研.md`
- 问题偏"货源、产业集群、内外贸" → `SKILL_货源与供应链.md`
- 问题偏"客户类型、开发渠道、地缘风险" → `SKILL_客户开发与地缘风险.md`

### 3. 首次验证

接入完成后问一句：**"燃料电池出口东南亚怎么样？"**

正常表现：Agent 先调用 `bt_hs_match` 匹配 HS 编码，再调用 `bt_market_screen` 粗筛东南亚候选市场，然后对重点国家调用 `bt_trade_curves` / `bt_bilateral`，最终给出带 HS 编码、国家列表、六维评分与数据来源说明的分析。若收到 401，检查 `X-API-Key` 是否正确；若工具不可见，检查地址是否以 `/mcp` 结尾。

---

## 二、工具一览

| 工具 | 用途 | 关键参数 |
|---|---|---|
| `bt_hs_match` | 产品关键词 → HS 编码列表（字面/税则/语义三通道匹配：显式编码、中国进出口税则中文品名、英文词义），无匹配或置信度低时给出改写建议 | `keyword`：产品关键词（中文/英文）或 4/6 位 HS 编码 |
| `bt_hs_browse` | 按层级浏览中国《进出口税则》中文品名，供 Agent 在关键词未命中时逐层比对 | `chapter`：2 位章节码或中文（如 "85"）；`heading`：可选 4 位品目（如 "8507"） |
| `bt_market_screen` | 基于 WDI 宏观指标（GDP/人均 GDP/增长率）预筛选候选出口市场，附生命周期阶段与确定性评分 | `hs_code`：HS 编码；`region`：可选区域（中文名如"东南亚"或区域代码）；`min_gdp`：可选最低 GDP 门槛（美元） |
| `bt_trade_curves` | 贸易双曲线：目标国自华进口 + 中国全球出口的季度趋势、滚动 4 季同比（`yoy_growth_rate`）与生命周期阶段。数据已入库时直接读库；否则向 UN Comtrade 拉取（消耗 1 次拉取额度）并长期入库 | `hs_code`：HS 编码；`country`：目标国 ISO alpha-2 代码（如 VN/US/JP） |
| `bt_bilateral` | 目标国自华年度进口额（镜像口径，比中国自报出口更完整可靠），年份自动回退，结果入库 | `hs_code`：HS 编码；`country`：目标国 ISO alpha-2 代码 |
| `bt_industry_map` | 产品关键词 → 行业分类 + 该行业各城市的完整园区数排名（含城市坐标与主要园区名称、级别、简介）；字典缺失时回退为前 5 个城市 | `keyword`：产品关键词（也可传 HS 编码）；`top_n`：可选，只返回前 N 名 |
| `bt_cbam` | 欧盟碳关税测算：是否被覆盖、所属品类、默认排放值、碳证书价格、每吨成本区间、风险等级、政策版本与下次复核时间 | `hs_code`；`country`：目标国 ISO alpha-2 代码；`weight_tons`：可选出口重量（吨）；`actual_intensity`：可选实际排放强度（吨 CO2/吨产品） |
| `bt_report` | 出口市场报告：单市场返回双曲线图数据、双边额、碳关税结果、关键指标与产业集群排名；多市场返回市场评分排名图数据与产业集群排名；附单文件 HTML 报告。只读已入库数据，不触发拉取 | `hs_code`；`country`：可选目标国（传入即单市场）；`region`：可选区域；`top_n`：可选产业集群前 N 名 |
| `bt_validate` | 对 Agent 生成的结论（集群城市/商家名单）做本地交叉验证，输出综合置信度评分 | `hs_code`：HS 编码；`country`：目标国 ISO alpha-2 代码；`metrics`：待验证指标字典（`industry_clusters`/`merchants`） |

所有工具不抛异常：数据不可得、触发 UN Comtrade 每日配额软限（450 次）、拉取额度用完或超出每日免费调用次数时，返回 `degraded: true` 与中文说明，由宿主 Agent 降级处理。

### 贸易数据长期入库与拉取额度

UN Comtrade 接口有每日调用限额，且年度、季度数据属于历史事实。因此拉取到的贸易数据按时期存入部署机的 SQLite 数据库（`data/trade_cache.sqlite`）：

- 已入库的时期不再拉取，查询直接读库（`data_source: "cache"`，不消耗拉取额度）；
- 只拉取尚未入库的时期，以及最近两个超过 7 天未核对的时期（数据可能被上报国修订）；
- 候选年份内查不到数据的"编码 + 国家"组合记录 24 小时，期间不重复查询；
- 首次启动 v1.2.0 时自动导入旧版 JSON 临时缓存，之后停用。

拉取额度（未命中收费）的规则见上方「版本说明」；按 Key 调高用 `python -m metering.gen_key --key <Key> --fetch-limit N`。

### 税则字典更新（每年一次）

`data/export/cn_tariff.json` 来自国务院关税税则委员会每年 12 月发布的次年《中华人民共和国进出口税则》。更新时下载新税则 PDF，在项目根目录依次执行：

```
python -m tools.build_cn_tariff parse <进出口税则PDF>
python -m tools.build_cn_tariff crawl10
python -m tools.build_cn_tariff build
```

三步分别完成：解析 8 位税则号列与品名、抓取 10 位海关商品编号品名、合并生成字典并清理中间文件。

### 数据文件

`data/export/` 下的全部数据字典属于内部数据，已加入 `.gitignore`，不随公开仓库分发。代码在没有数据字典时可以启动，但匹配类工具会返回空结果，完整数据只存在于部署机。维护者更新字典后，需要单独把 `data/export/` 同步到部署机，同步步骤见 [deploy/DEPLOY.md](deploy/DEPLOY.md)。

除税则字典外，v1.2.0 另有两个由离线脚本生成的数据文件（构建需要 pandas / openpyxl，服务运行时不需要）：

```
python -m tools.build_cluster_counts    # 产业园明细 → cluster_counts.json（城市 × 行业园区数排名）
python -m tools.build_cbam_data         # 碳关税来源文件 → cbam_codes.json（覆盖清单与默认排放值）
```

`cluster_counts.json` 不包含园区联系人的姓名和电话；入驻企业、主导产品等信息不在平台数据里，由宿主 agent 联网检索。

### 碳关税季度复核清单

欧盟碳关税的覆盖范围、默认排放值和证书价格来源可能调整。**每季度首月**对照欧盟官方来源复核一次，逐项填写结果（复核记录保存在 `data/cbam_sources/sources.json` 的 `verification` 里，每条含结论、出处链接、核对日期、是否已核对）：

1. **覆盖范围**：Regulation (EU) 2023/956 附件一及其后续修订是否有增删（新增商品类别、排除项、"ex" 限定）；适用国家是否有变化（挪威、冰岛自 2027-01-01 起适用，届时需重新生成数据文件）。
2. **默认排放值与基准值**：委员会现行默认值表是否被新的实施条例替换或更正（现行：Commission Implementing Regulation (EU) 2025/2621，附件一与附件四经 (EU) 2026/1740 更正）；按出口国别（中国表）的数值和加成比例（水泥、钢铁、铝、氢 2026 年 10%、2027 年 20%、2028 年起 30%；化肥 1%）是否变化；免费配额调整用的 CBAM 基准值表（Commission Implementing Regulation (EU) 2025/2620）是否更新，以及逐年递减的 CBAM 调整系数、跨行业修正系数是否有变。
3. **证书价格来源**：委员会"Price of CBAM certificates"页面最新公布的季度价格，与价格接口返回值比对；接口格式或署名要求是否变化（2027 年起委员会改为按周公布价格，届时需确认接口是否仍可用）。
4. **处理方式**：
   - 有变化 → 更新 `data/cbam_sources/` 下的来源文件与 `sources.json` 中的核对记录，运行 `python -m tools.build_cbam_data --policy-version <年份>Q<季度>`，把生成的 `data/export/cbam_codes.json` 同步到部署机并重启服务；`bt_cbam` 的返回会标明新的政策版本。
   - 无变化 → 运行 `python -m tools.build_cbam_data --confirm-reviewed`，刷新复核时间，下次复核时间顺延一个季度。
5. 未能核对的项目在 `verification` 中标为未核对，不得当作事实使用。

`bt_cbam` 给出的每吨成本已扣除欧盟免费配额调整：计费排放强度 = max(0, 排放强度 − 当年 CBAM 调整系数 × 跨行业修正系数 × 该商品的 CBAM 基准值)，调整前的成本同时保留在返回里。仍**未扣除已在出口国支付的碳价**（取决于企业实际支付情况，需进口商举证）。CBAM 调整系数逐年递减（2026 年 97.5%，2034 年起为 0），基准值取自 Commission Implementing Regulation (EU) 2025/2620，都是季度复核时要核对的内容。

---

## 三、SKILL.md 使用说明

`skills/` 下 3 份方法论文档（中文）规定了宿主 Agent 的分析框架，每份均包含：触发条件（含例句）、角色与目标、方法论步骤（每步的 bt_ 工具、参数与返回解读）、工具组合建议（典型调用链）、输出结构（结论先行/六维评分/数据表格/置信度标注）、置信度标注要求（高=官方统计直接命中、中=推导/缓存、低=估算且必须明示）、边界与降级（degraded 措辞与联网分工）。

要点：
- **工具是数据、技能是方法**：Agent 应先按 SKILL.md 的步骤调用工具取数，再按其模板组织输出；
- **置信度铁律**：官方数据（data_source=comtrade）、缓存/推导（cache）、估算三类数字必须区分标注，低置信必须明示；
- **联网分工**：平台不调用大模型，也不做联网检索；最新关税政策、地缘动态、园区入驻企业等实时信息由宿主 Agent 用其原生搜索能力补充，并为每条结论标注来源链接与日期（《SKILL_客户开发与地缘风险》内附逐国检索步骤与 checklist）。涉及欧盟碳关税的成本与风险等级以 `bt_cbam` 的结果为准；
- **分析结论由宿主 Agent 撰写**：`bt_report` 给出图表数据与关键指标（进口与出口增长率、生命周期阶段、中国份额、双边额、碳关税成本、集群规模），"关键成功要素"等结论由宿主 Agent 依据这些指标撰写，并写明每条结论引用了哪些指标；
- 用户要"一份完整出口报告"时，按 7 段式（货品概览/货源集聚/内外贸对比/目标市场推荐/营销策略建议/场景策略/行动建议）联合三份技能完成。

---

## 四、权限声明与用量计量

- 本服务仅访问**部署机上的本地数据文件**、**UN Comtrade 公共 API**（comtradeapi.un.org，仅在查询的数据尚未入库时拉取）以及**碳证书价格接口**（`bt_cbam` 使用，每天最多请求一次）；平台不调用大模型，不做联网检索；
- 不读写用户本地文件，不访问其他任何网络资源；
- `X-API-Key` 仅用于服务端请求鉴权与**额度计量**（每 Key 每日默认 20 次工具调用；查询未入库的贸易数据时另计拉取额度，默认每日 3 次）；
- 服务端在 SQLite 中记录调用日志（时间、key、工具名、耗时、缓存命中、Comtrade 消耗、错误码），仅用于配额管理与用量统计，不含对话内容、查询关键词或返回结果；日志不对外提供；
- 收集与处理详情见公共实例的[隐私说明](https://des-hy.com/privacy)（自部署实例以部署方说明为准）；

---

## 五、卸载说明

个人用户在 WorkBuddy 中**移除 MCP 连接即完成卸载**，客户端无本地残留。服务端不向用户设备写入任何文件；如需彻底停用某用户，服务方删除（或从 `BIZDIG_API_KEYS` 中移除）对应 API Key 即可。

---

## 六、本地开发

### 环境要求

Python 3.11+（仅需标准库 + 下方依赖；无数据库、无其他服务）。

### 安装与配置

```powershell
pip install -r requirements.txt   # requests / pytest / mcp[cli]
```

在项目根目录创建 `.env`（参考 `.env.example`）：

```
COMTRADE_API_KEY=<你的 UN Comtrade API Key，不配则实时拉取类工具降级>
BIZDIG_PORT=<监听端口，默认 8800>
BIZDIG_API_KEYS=<逗号分隔的 X-API-Key 白名单，不配则全放行>
BIZDIG_DAILY_LIMIT_PER_KEY=<每 Key 每日工具调用上限，默认 20；<=0 不限制>
BIZDIG_FETCH_LIMIT_PER_KEY=<每 Key 每日拉取次数上限，默认 3；<=0 不限制>
BIZDIG_CONTACT_EMAIL=<拉取额度用完时提示的联系邮箱，不配则提示联系服务方>
BIZDIG_FETCH_BUDGET_SEC=<等待 UN Comtrade 拉取的时间上限（秒），默认 20，范围 5-120>
BIZDIG_TRADE_DB=<贸易数据库路径，默认 data/trade_cache.sqlite>
BIZDIG_CACHE_DIR=<运行时目录，默认 data/cache/（已 gitignore）>
BIZDIG_SIGNUP_ENABLED=<自助申请开关，默认关闭；填 1 开放 /signup>
BIZDIG_SIGNUP_IP_PER_DAY=<同一 IP 每日申请上限，默认 3>
BIZDIG_SIGNUP_DAILY_CAP=<全部用户每日申请总上限，默认 50>
BIZDIG_SIGNUP_URL=<额度用完时提示的申请/提额地址，不配则不提示>
```

> **额度**：每个 API Key 每日默认 20 次工具调用（超出当日返回 `degraded` 降级结果，UTC 0 点重置）；读取已入库数据不消耗拉取额度，需要向 UN Comtrade 拉取未入库数据时每次消耗 1 次拉取额度（默认每日 3 次）。额度说明注入在每个工具的描述中，Agent 会在首次调用时向用户转述。公共实例务必保持限额——服务端共享单个 Comtrade key（每日 450 次软限）。私有部署可设 `<=0` 放开。

### 启动与测试

```powershell
python -m server.main        # 启动 MCP Server（Streamable HTTP，0.0.0.0:BIZDIG_PORT，路径 /mcp）
python -m pytest tests -v    # 运行测试套件（默认不发起任何真实外部请求，不消耗每日额度）
```

测试与每日额度：默认运行 `pytest` 时，任何发往外部主机的真实请求都会使测试失败（`tests/conftest.py` 护栏）；涉及每日调用次数和拉取次数的测试全部使用临时数据库。确需验证真实接口时，设置 `BIZDIG_REAL_API=1` 并在环境中提供 `COMTRADE_API_KEY`，此时真实接口冒烟测试会先读取当日已用额度（剩余不足 50 次则跳过），并把单次运行的真实接口调用限制在 20 次以内。

### API Key 管理

```powershell
python -m metering.gen_key "用户标签"                                  # 生成新的 X-API-Key（默认额度）
python -m metering.gen_key "付费用户" --limit 500 --fetch-limit 50      # 新签发时指定每日调用次数与拉取次数
python -m metering.gen_key --key bt_xxx --limit 500                     # 给已有 Key 提高调用次数（0 = 不限）
python -m metering.gen_key --key bt_xxx --fetch-limit 50                # 给已有 Key 提高拉取次数（0 = 不限）
python -m metering.gen_key --key bt_xxx --fetch-limit default           # 拉取次数恢复默认
python -m metering.stats                                               # 调用统计 + 工具耗时 + 免费额度/拉取额度用完的用户
```

某个 Key 自己的限额优先于全局默认；提额只改限额，不动标签与创建时间。`metering.stats` 报告里的「免费额度撞顶信号」列出每日调用次数用完的用户，「拉取额度」一节列出拉取次数用完的用户及其联系方式——这两类用户是最直接的提额与付费意向。

Linux 服务器部署（systemd + nginx + HTTPS）参见 [deploy/DEPLOY.md](deploy/DEPLOY.md)。

---

## 七、数据来源与更新频率

| 数据 | 来源 | 更新方式与频率 |
|---|---|---|
| 双边贸易额/贸易双曲线 | UN Comtrade Plus API（官方统计） | 数据尚未入库时向接口拉取，并按时期长期存入部署机的 `data/trade_cache.sqlite`（已入库的时期不再拉取；最近两个时期超过 7 天重新核对）。接口每日配额软限 450 次（计数持久化，重启不归零）。年度数据有 12–18 个月发布滞后，工具按候选年份链（近 4 年）自动回退 |
| 欧盟碳关税覆盖清单与默认排放值 | 欧盟官方法规：Regulation (EU) 2023/956 附件一（覆盖范围）、Commission Implementing Regulation (EU) 2025/2621 及其更正条例 (EU) 2026/1740（正式期默认值表，按出口国别取值）。来源文件与逐条核对记录见 `data/cbam_sources/sources.json`（内部数据） | 每季度复核一次，见下方「碳关税季度复核清单」 |
| 碳证书价格 | 欧盟委员会公布的 CBAM 证书季度价格；`bt_cbam` 通过第三方接口 `https://cbamguide.com/api/cbam-price` 读取（`cbam_codes.json` 的 `price_source.type` 标为 `third_party`），与委员会官网公布值核对一致 | 每天最多请求一次，失败时使用最近一次成功获取的价格并标明过期 |
| 产业集群园区排名 | 产业园明细（四万余个园区）汇总的"城市 × 行业"园区数 | `python -m tools.build_cluster_counts` 离线生成，园区数据更新后重新生成 |
| 宏观指标（GDP/人均 GDP/增长率） | 世界银行 WDI | 存于 `data/export/market_profiles.json`（内部数据，不随仓库分发），版本化更新 |
| HS 编码字典/行业关键词/产业集群分布/税则品名 | 本地 `data/export/*.json`（HS2022 章节 + 产业园分布 + 进出口税则） | 内部数据，不随仓库分发，由维护者更新后同步到部署机 |

---

## 八、自助申请 API Key

公共实例开放了公开的申请页 **<https://des-hy.com/signup>**（自部署默认关闭，设 `BIZDIG_SIGNUP_ENABLED=1` 开启）：

1. 打开申请页，联系方式选填（邮箱或微信，便于后续沟通提额），点「申请」；
2. 页面显示一个 `bt_` 开头的 Key——**只显示这一次**，请立即保存；服务端不提供查询已有 Key 的接口；
3. 用 `https://des-hy.com/mcp` + 请求头 `X-API-Key: <你的 Key>` 接入任一支持 Streamable HTTP 的宿主。

签发的 Key 立即生效，按默认免费额度（每日 20 次）计量。额度用完时，工具返回里会带上申请页地址。

**防刷**：自助申请默认关闭，开启后同一 IP 每日最多 3 次、全体用户每日最多 50 个（均可由环境变量调整）。公共实例共享单个 Comtrade key 的 450 次/日软限，放开申请不限流等于让批量刷 Key 绕过免费额度，所以这两道闸在公共实例上不要随意调大。

**自己部署时**：`/signup` 是唯一不要求 `X-API-Key` 的路径，其余路径鉴权不变。它依赖 nginx 透传 `X-Real-IP` 做限流，站点配置里须带上（见 `deploy/nginx-bizdig-trade.conf`）。

---

## 九、DeepSeek Harness 接入指引

**方式一：从 MCP 连接器市场安装（推荐）**

在 DeepSeek Harness 中安装 `dsh-mcp-connector` 插件，打开「MCP 连接器」市场，在「调研分析」分类下找到 **BizDig 贸易分析**，点击卡片上的「获取 API Key」去 <https://des-hy.com/signup> 申请，回到卡片填入即可。工具以 `mcp__bizdig-trade__bt_*` 的形式出现。

卡片描述符源文件与上架流程见 [`connector-dsh/`](connector-dsh/README.md)。该市场由社区维护，收录不代表 DeepSeek 或企查查的官方背书。

**方式二：手动配置 mcpServers**

不经市场，把服务地址和请求头写进 DeepSeek Harness 的 MCP 配置（`dsh-mcp-connector` 支持直接导入 `mcpServers` JSON）。核心就是 `url` 与 `headers` 两项，`type` 等字段的写法以你所用宿主版本的文档为准：

```json
{
  "mcpServers": {
    "bizdig-trade": {
      "url": "https://des-hy.com/mcp",
      "headers": { "X-API-Key": "<你的Key>" }
    }
  }
}
```

**首次验证**：接入后问一句 **"燃料电池出口东南亚怎么样？"**，预期 Agent 依次调用 `bt_hs_match` → `bt_market_screen` → `bt_trade_curves` / `bt_bilateral`，回答带 HS 编码、国家列表与数据来源说明。

---

## License & Data Attribution

代码以 [Apache License 2.0](LICENSE) 开源发布。

第三方数据归属（数据本身遵循各自提供方的条款，不随本仓库的代码许可证重新授权）：

- 双边贸易数据运行时经 **UN Comtrade Plus API**（comtradeplus.un.org，联合国统计司）获取，使用时请遵守 [UN Comtrade License Agreement](https://comtradeplus.un.org/LicenseAgreement)。再分发依据：UNSD《Policy on Use and Re-dissemination of UN Comtrade Data》（2014 年 2 月修订，刊于 UNSD International Trade Statistics Newsletter [Number 31](https://unstats.un.org/unsd/trade/ITSB-newsletter%20MarJun2014v3.pdf)）——免费的可视化与分析类应用豁免再分发费；免费的数据提取类应用在单次查询上限不超过 UN Comtrade 自身的前提下允许再分发。本服务为免费分析类应用（免费额度、限速、来源署名），如 UNSD 认定超出该政策范围，将按要求停止再分发；
- 宏观指标（GDP/人均 GDP/增长率）编译自世界银行 **World Development Indicators (WDI)**，数据文件按 **CC BY 4.0** 使用（© World Bank，worldbank.org）；
- 中国《进出口税则》整理自国务院关税税则委员会公布税则；10 位商品编号品名整理自 hsciq.com 公开编码页（前 8 位已与官方税则逐条核对）；
- 产业园区明细由运营方自行整理（仅名称/级别/简介摘要/坐标，不含联系方式）；
- CBAM 覆盖清单与默认值整理自欧盟官方法规文件（逐条核对记录见内部 `data/cbam_sources/sources.json`）；证书价格经 cbamguide.com 第三方接口转发，以欧盟委员会官网公布值为准；
- HS2022 编码字典、行业关键词与产业集群映射由本项目维护。

逐工具的口径细节见 [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md)。公共实例的服务条款见 <https://des-hy.com/terms>。
