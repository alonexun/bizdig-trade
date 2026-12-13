# BizDig Trade 工具响应样例（脱敏）

生成于 2026-12-13，服务版本 v1.2.4。样例为真实返回（无个人数据、无凭据），
覆盖正常返回、降级返回与兜底返回；金额单位 USD，`data_as_of` 为数据最近核对时间（UTC），
`yoy_growth_rate` 为滚动 4 季同比（非复利年化 CAGR）。
v1.2.4 起回退、兜底与估算结果带机器可读标识：`used_hs_code` / `hs_fallback` / `数据溯源`（各序列实际编码、
取值策略 `aggregation_method`、来源层、增长率口径）、`is_estimate` / `estimate_flags`、`lifecycle_basis`、`排名类型`。
逐工具的数据来源、统计口径与标识词汇表见仓库 `docs/DATA_SOURCES.md`。

## bt_hs_match

条件：中文关键词命中税则通道（锂电池）

```json
{
  "关键词": "锂电池",
  "匹配数量": 7,
  "匹配结果": [
    {
      "hs_code": "850760",
      "描述": "Electric accumulators; lithium-ion, including separators, whether or not rectangular (including square)",
      "税则品名": "锂离子蓄电池",
      "章节": "机器、机械器具、电气设备及其零件；录音机及放声机、电视图像、声音的录制和重放设备及其零件、附件",
      "置信度": 0.75,
      "置信等级": "高",
      "匹配通道": "语义",
      "匹配得分": 15
    },
    {
      "hs_code": "851762",
      "描述": "Communication apparatus (excluding telephone sets or base stations); machines for the reception, conversion and transmission or regeneration of voice, images or other data, including switching and routing apparatus",
      "税则品名": "其他发送或接收声音、图像或其接收、转换并且发送或再生声数字式程控电话或电报交换局用电话交换机；长途电话交换机；电报交换机；其他发送或接收声音、图像或其接收、转换并且发送或再生声数字式程控电话或电报交换移动通信交换机；其他发送或接收声音、图像或其接收、转换并且发送或再生声数字式程控电话或电报交换其他电话交换机",
      "章节": "机器、机械器具、电气设备及其零件；录音机及放声机、电视图像、声音的录制和重放设备及其零件、附件",
      "置信度": 0.65,
      "置信等级": "中",
      "匹配通道": "语义",
      "匹配得分": 13
    },
    {
      "hs_code": "840810",
      "描述": "Engines; for marine propulsion, compression-ignition internal combustion piston engines (diesel or semi-diesel engines)",
      "税则品名": "船舶发动机",
      "章节": "机器、机械器具、电气设备及其零件；录音机及放声机、电视图像、声音的录制和重放设备及其零件、附件",
      "置信度": 0.55,
      "置信等级": "中",
      "匹配通道": "语义",
      "匹配得分": 11
    },
    {
      "hs_code": "840820",
      "描述": "Engines; compression-ignition internal combustion piston engines (diesel or semi-diesel engines), of a kind used for the propulsion of vehicles of chapter 87",
      "税则品名": "用于第八十七章所列车辆的发输出功率在132.39千瓦（180马力）及以上；用于第八十七章所列车辆的发其他",
      "章节": "机器、机械器具、电气设备及其零件；录音机及放声机、电视图像、声音的录制和重放设备及其零件、附件",
      "置信度": 0.55,
      "置信等级": "中",
      "匹配通道": "语义",
      "匹配得分": 11
    },
    {
      "hs_code": "850780",
      "描述": "Electric accumulators; other than lead-acid, nickel-cadmium, nickel-metal hydride and lithium-ion, including separators, whether or not rectangular (including square)",
      "税则品名": "其他蓄电池：全钒液流电池；其他蓄电池：其他",
      "章节": "机器、机械器具、电气设备及其零件；录音机及放声机、电视图像、声音的录制和重放设备及其零件、附件",
      "置信度": 0.55,
      "置信等级": "中",
      "匹配通道": "语义",
      "匹配得分": 11
    },
    {
      "hs_code": "382499",
      "描述": "Chemical products, mixtures and preparations; n.e.c. heading 3824",
      "税则品名": "5-基）甲基]甲基膦酸酯（阻燃剂其他：杂醇油；5-基）甲基]甲基膦酸酯（阻燃剂其他：除墨剂、蜡纸改正液及类似品；5-基）甲基]甲基膦酸酯（阻燃剂其他：增碳剂",
      "章节": "化学工业及其相关工业的产品",
      "置信度": 0.5,
      "置信等级": "中",
      "匹配通道": "税则",
      "匹配得分": 10,
      "匹配依据": "10位商品编号品名：锂离子电池用再生黑粉原料"
    },
    {
      "hs_code": "850650",
      "描述": "Cells and batteries; primary, lithium",
      "税则品名": "锂的",
      "章节": "机器、机械器具、电气设备及其零件；录音机及放声机、电视图像、声音的录制和重放设备及其零件、附件",
      "置信度": 0.5,
      "置信等级": "中",
      "匹配通道": "税则",
      "匹配得分": 10,
      "匹配依据": "10位商品编号品名：其他锂的原电池及原电池组"
    }
  ],
  "建议": [],
  "税则数据截至": "2026-12-05"
}
```

## bt_hs_browse

条件：章节列表（chapter 留空，输出截取前 2 章）

```json
{
  "章节列表": [
    {
      "章节": "01",
      "章名": "第一章 活动物",
      "品目数": 6
    },
    {
      "章节": "02",
      "章名": "第二章 肉及食用杂碎",
      "品目数": 10
    }
  ],
  "说明": "请先选择章节（传 chapter，如 \"85\"），再逐层缩小到品目和子目（样例仅截取前 2 章）",
  "税则数据截至": "2026-12-05"
}
```

## bt_market_screen

条件：区域筛选：东南亚，HS 850760（贸易数据未入库的国家 进口规模_usd=null）

```json
{
  "hs_code": "850760",
  "市场数量": 10,
  "市场列表": [
    {
      "国家代码": "ID",
      "国家": "印度尼西亚",
      "GDP_usd": 1371166925749.88,
      "人均GDP_usd": 4876.2992959843,
      "GDP增长率_pct": 5.04883117855516,
      "进口规模_usd": null,
      "进口规模年度": null,
      "进口规模取值策略": null,
      "生命周期阶段": "unknown",
      "lifecycle_basis": null,
      "used_hs_code": null,
      "hs_fallback": false,
      "is_estimate": false,
      "estimate_flags": [],
      "评分": 0.565
    },
    {
      "国家代码": "PH",
      "国家": "菲律宾",
      "GDP_usd": 437055627245.138,
      "人均GDP_usd": 3804.08274131718,
      "GDP增长率_pct": 5.51894967856043,
      "进口规模_usd": null,
      "进口规模年度": null,
      "进口规模取值策略": null,
      "生命周期阶段": "unknown",
      "lifecycle_basis": null,
      "used_hs_code": null,
      "hs_fallback": false,
      "is_estimate": false,
      "estimate_flags": [],
      "评分": 0.452
    },
    {
      "国家代码": "VN",
      "国家": "越南",
      "GDP_usd": 433805036898.465,
      "人均GDP_usd": 4322.82572261566,
      "GDP增长率_pct": 4.97865959483225,
      "进口规模_usd": null,
      "进口规模年度": null,
      "进口规模取值策略": null,
      "生命周期阶段": "unknown",
      "lifecycle_basis": null,
      "used_hs_code": null,
      "hs_fallback": false,
      "is_estimate": false,
      "estimate_flags": [],
      "评分": 0.45
    },
    {
      "国家代码": "MY",
      "国家": "马来西亚",
      "GDP_usd": 399949418752.657,
      "人均GDP_usd": 11386.0395636528,
      "GDP增长率_pct": 3.5370638041057,
      "进口规模_usd": null,
      "进口规模年度": null,
      "进口规模取值策略": null,
      "生命周期阶段": "unknown",
      "lifecycle_basis": null,
      "used_hs_code": null,
      "hs_fallback": false,
      "is_estimate": false,
      "estimate_flags": [],
      "评分": 0.331
    },
    {
      "国家代码": "TH",
      "国家": "泰国",
      "GDP_usd": 517013369475.121,
      "人均GDP_usd": 7210.54130832685,
      "GDP增长率_pct": 2.24883437970568,
      "进口规模_usd": null,
      "进口规模年度": null,
      "进口规模取值策略": null,
      "生命周期阶段": "unknown",
      "lifecycle_basis": null,
      "used_hs_code": null,
      "hs_fallback": false,
      "is_estimate": false,
      "estimate_flags": [],
      "评分": 0.242
    },
    {
      "国家代码": "SG",
      "国家": "新加坡",
      "GDP_usd": 511181761243.76,
      "人均GDP_usd": 86382.5900499252,
      "GDP增长率_pct": 1.45026775889565,
      "进口规模_usd": null,
      "进口规模年度": null,
      "进口规模取值策略": null,
      "生命周期阶段": "unknown",
      "lifecycle_basis": null,
      "used_hs_code": null,
      "hs_fallback": false,
      "is_estimate": false,
      "estimate_flags": [],
      "评分": 0.177
    },
    {
      "国家代码": "MM",
      "国家": "MM",
      "GDP_usd": 0,
      "人均GDP_usd": 0,
      "GDP增长率_pct": 0,
      "进口规模_usd": null,
      "进口规模年度": null,
      "进口规模取值策略": null,
      "生命周期阶段": "unknown",
      "lifecycle_basis": null,
      "used_hs_code": null,
      "hs_fallback": false,
      "is_estimate": false,
      "estimate_flags": [],
      "评分": 0.0,
      "gdp_is_estimate": true
    },
    {
      "国家代码": "KH",
      "国家": "KH",
      "GDP_usd": 0,
      "人均GDP_usd": 0,
      "GDP增长率_pct": 0,
      "进口规模_usd": null,
      "进口规模年度": null,
      "进口规模取值策略": null,
      "生命周期阶段": "unknown",
      "lifecycle_basis": null,
      "used_hs_code": null,
      "hs_fallback": false,
      "is_estimate": false,
      "estimate_flags": [],
      "评分": 0.0,
      "gdp_is_estimate": true
    },
    {
      "国家代码": "LA",
      "国家": "LA",
      "GDP_usd": 0,
      "人均GDP_usd": 0,
      "GDP增长率_pct": 0,
      "进口规模_usd": null,
      "进口规模年度": null,
      "进口规模取值策略": null,
      "生命周期阶段": "unknown",
      "lifecycle_basis": null,
      "used_hs_code": null,
      "hs_fallback": false,
      "is_estimate": false,
      "estimate_flags": [],
      "评分": 0.0,
      "gdp_is_estimate": true
    },
    {
      "国家代码": "BN",
      "国家": "BN",
      "GDP_usd": 0,
      "人均GDP_usd": 0,
      "GDP增长率_pct": 0,
      "进口规模_usd": null,
      "进口规模年度": null,
      "进口规模取值策略": null,
      "生命周期阶段": "unknown",
      "lifecycle_basis": null,
      "used_hs_code": null,
      "hs_fallback": false,
      "is_estimate": false,
      "estimate_flags": [],
      "评分": 0.0,
      "gdp_is_estimate": true
    }
  ],
  "说明": "区域=东南亚（10 国）；4 个国家的 GDP 为平台内置估算值（gdp_is_estimate=true，非 WDI 统计）"
}
```

## bt_industry_map

条件：关键词：锂电池，top_n=2（附园区数据精确账目块）

```json
{
  "关键词": "锂电池",
  "HS匹配数量": 7,
  "主要行业": "机械设备",
  "行业章节": "XVI",
  "产业集群": [
    {
      "rank": 1,
      "cluster_city": "青岛",
      "cluster_province": "山东",
      "park_count": 33,
      "city_lon": 120.32,
      "city_lat": 36.3,
      "主要园区": [
        {
          "name": "青岛科技大学国家大学科技园",
          "level": "国家级",
          "intro": "货运站距离：距离青岛北站2公里高铁距离：距离青岛站13公里港口距离：距离青岛前湾港码头10公里机场距离：距离青岛流亭国际机场12公里区位介绍：青岛地区昔称胶澳。…"
        },
        {
          "name": "青岛高科技园",
          "level": "国家级",
          "intro": "货运站距离：距离青岛北站10公里高铁距离：距离青岛站18公里港口距离：距离青岛前湾港码头16公里机场距离：距离青岛流亭国际机场16公里区位介绍：青岛地区昔称胶澳…"
        },
        {
          "name": "大新世纪言鼎（青岛）医疗产业园",
          "level": "省级",
          "intro": "货运站距离：距离青岛站91公里高铁距离：距离青岛北站78公里港口距离：距离青岛前湾港码头88公里机场距离：距离青岛流亭国际机场67公里区位介绍：青岛地区昔称胶澳…"
        },
        {
          "name": "胶南经济开发区",
          "level": "省级",
          "intro": "货运站距离：距离黄岛货运站29公里高铁距离：距离青岛站37公里，距离青岛北站52公里港口距离：距离青岛港26公里机场距离：距离青岛流亭国际机场65公里区位介绍：…"
        },
        {
          "name": "胶州市营海工业园",
          "level": "省级",
          "intro": "货运站距离：距离青岛站33公里高铁距离：距离青岛北站35公里港口距离：距离青岛前湾港码头33公里机场距离：距离青岛流亭国际机场36公里区位介绍：青岛地区昔称胶澳…"
        }
      ],
      "industry": "机械设备",
      "confidence": "high"
    },
    {
      "rank": 2,
      "cluster_city": "天津",
      "cluster_province": "天津",
      "park_count": 25,
      "city_lon": 117.18,
      "city_lat": 39.15,
      "主要园区": [
        {
          "name": "北辰高端装备产业园",
          "level": "省级",
          "intro": "货运站距离：1.2高铁距离：1.3港口距离：1.3机场距离：1.15区位介绍：天津市西青区大寺镇位于天津市区南部，紧邻市中心。市政府8公里，区政府35公里，天津…"
        },
        {
          "name": "四川雅安经济开发区",
          "level": "省级",
          "intro": "货运站距离：16.2公里高铁距离：103公里港口距离：96.5公里机场距离：123.1公里区位介绍：四川雅安芦天宝飞地产业园区（雅安经济开发区）位于成雅高速公路…"
        },
        {
          "name": "天津医药医疗器械工业园",
          "level": "省级",
          "intro": "货运站距离：1.5高铁距离：1.1港口距离：1.45机场距离：1.15区位介绍：天津市区10公里，北京90公里，天津港45公里，北京首都国际机场90公里，天津机…"
        },
        {
          "name": "天津大港经济开发区",
          "level": "省级",
          "intro": "货运站距离：距天津市交通局汉沽货运站73.1公里高铁距离：距滨海火车站39.7公里港口距离：距天津港34公里机场距离：距塘沽机场27.2公里区位介绍：大港区地处…"
        },
        {
          "name": "天津蓟州区经济开发区",
          "level": "省级",
          "intro": "货运站距离：1.15高铁距离：1.3港口距离：1.3机场距离：1.15区位介绍：津南经济开发区（东区）坐落于津南区双桥河镇界内，津南经济开发区（西区）地处天津市…"
        }
      ],
      "industry": "机械设备",
      "confidence": "high"
    }
  ],
  "集聚统计": {
    "total_parks": 58,
    "total_clusters": 2,
    "top_province": "山东",
    "top_city": "青岛"
  },
  "园区数据": {
    "构建日期": "2026-12-05",
    "园区总数": 45524,
    "参与排名园区数": 9354,
    "未归属行业园区数": 36167,
    "无城市归属行数": 2,
    "名称含联系方式已丢弃行数": 1,
    "口径": "园区总数 = 参与排名园区数 + 未归属行业园区数 + 无城市归属行数 + 名称含联系方式已丢弃行数；park_count 为城市内产业标签归属该行业的园区数，仅参与排名园区计入各行业统计"
  },
  "城市排名来源": "cluster_counts.json",
  "排名类型": "city_ranking",
  "排名粒度": "city",
  "is_fallback": false,
  "degraded": false,
  "说明": "",
  "建议": [
    "园区入驻企业、主导产品、龙头企业等信息不在平台数据中：请用返回的园区名称和城市自行联网检索，并为每条信息标注来源链接与日期"
  ]
}
```

## bt_industry_map

条件：全国占位示例：未能识别行业的关键词（排名类型=national_placeholder，degraded=true）

```json
{
  "关键词": "xyzzyq",
  "HS匹配数量": 0,
  "主要行业": "未知",
  "行业章节": "",
  "产业集群": [
    {
      "cluster_city": "全国",
      "cluster_province": "",
      "park_count": 0,
      "industry": "未知",
      "confidence": "low",
      "ranking_type": "national_placeholder",
      "source": "none"
    }
  ],
  "集聚统计": {
    "total_parks": 0,
    "total_clusters": 0,
    "top_province": "",
    "top_city": "",
    "统计口径": "未识别出行业，没有产业集群统计（全国占位，不是任何城市的统计）"
  },
  "园区数据": {
    "构建日期": "2026-12-05",
    "园区总数": 45524,
    "参与排名园区数": 9354,
    "未归属行业园区数": 36167,
    "无城市归属行数": 2,
    "名称含联系方式已丢弃行数": 1,
    "口径": "园区总数 = 参与排名园区数 + 未归属行业园区数 + 无城市归属行数 + 名称含联系方式已丢弃行数；park_count 为城市内产业标签归属该行业的园区数，仅参与排名园区计入各行业统计"
  },
  "城市排名来源": "无（未识别出行业，仅全国占位）",
  "排名类型": "national_placeholder",
  "排名粒度": "nationwide",
  "is_fallback": true,
  "degraded": true,
  "说明": "未识别出行业，没有产业集群统计（全国占位，不是任何城市的统计）",
  "建议": [
    "未识别出行业，建议换用更通用的中文行业词或直接输入 HS 编码"
  ]
}
```

## bt_trade_curves

条件：数据已入库（平台静态基线，data_source=cache，0 次拉取；三条序列的实际编码与取值策略见“数据溯源”）

```json
{
  "hs_code": "870310",
  "国家代码": "MY",
  "进口季度数据": [
    400137.66,
    1345573.26,
    406643.16,
    670656.03,
    956438.6,
    2793535.26,
    2723709.74,
    798066.75,
    1176291.26,
    2077975.02,
    510780.47
  ],
  "进口季度标签": [
    "2024Q1",
    "2024Q2",
    "2024Q3",
    "2024Q4",
    "2025Q1",
    "2025Q2",
    "2025Q3",
    "2025Q4",
    "2026Q1",
    "2026Q2",
    "2026Q3"
  ],
  "中国出口季度数据": [
    525102129.0,
    782340150.0,
    826754573.0,
    650289949.0
  ],
  "中国出口季度标签": [
    "2024Q1",
    "2024Q2",
    "2024Q3",
    "2024Q4"
  ],
  "全球进口季度数据": [
    980037.31,
    1626191.06,
    473662.93,
    758375.84,
    1417648.98,
    2815692.02,
    2764029.27,
    971236.14,
    1248929.5,
    2141271.15,
    538959.58
  ],
  "yoy_growth_rate": -0.3613,
  "lifecycle_stage": "declining",
  "lifecycle_basis": "global_import",
  "growth_basis": "rolling_4q_yoy",
  "data_source": "cache",
  "used_hs_code": "870310",
  "hs_fallback": false,
  "aggregation_method": "unrecorded",
  "数据溯源": {
    "进口季度数据": {
      "used_hs_code": "870310",
      "hs_fallback": false,
      "aggregation_method": "unrecorded",
      "data_origin": "static_baseline",
      "growth_basis": "rolling_4q_yoy"
    },
    "中国出口季度数据": {
      "used_hs_code": "870310",
      "hs_fallback": false,
      "aggregation_method": "unrecorded",
      "data_origin": "static_baseline",
      "growth_basis": "half_period"
    },
    "全球进口季度数据": {
      "used_hs_code": null,
      "hs_fallback": null,
      "aggregation_method": "unrecorded",
      "data_origin": "static_baseline",
      "growth_basis": "rolling_4q_yoy"
    }
  },
  "data_origin": "static_baseline",
  "degraded": false,
  "is_estimate": true,
  "estimate_flags": [
    "half_period_growth"
  ],
  "unit": "USD",
  "data_as_of": "2026-12-05T12:50:42+00:00",
  "source": "UN Comtrade Plus API（comtradeplus.un.org，联合国统计司 UNSD）",
  "说明": "数据来自平台本地贸易基线（0 次 API 调用，不消耗拉取额度）；中国出口序列的有效季度不足 8 期，增长率为前后半程均值比较（不是滚动 4 季同比）"
}
```

## bt_trade_curves

条件：降级示例：未配置上游拉取（degraded=true，序列为空；溯源与估算标识照常给出）

```json
{
  "hs_code": "850760",
  "国家代码": "US",
  "进口季度数据": [],
  "进口季度标签": [],
  "中国出口季度数据": [],
  "中国出口季度标签": [],
  "全球进口季度数据": [],
  "yoy_growth_rate": null,
  "lifecycle_stage": "unknown",
  "lifecycle_basis": null,
  "growth_basis": null,
  "data_source": "unavailable",
  "used_hs_code": null,
  "hs_fallback": false,
  "aggregation_method": null,
  "数据溯源": {
    "进口季度数据": null,
    "中国出口季度数据": null,
    "全球进口季度数据": null
  },
  "data_origin": null,
  "degraded": true,
  "is_estimate": false,
  "estimate_flags": [],
  "unit": "USD",
  "data_as_of": "",
  "source": "UN Comtrade Plus API（comtradeplus.un.org，联合国统计司 UNSD）",
  "说明": "未配置 COMTRADE_API_KEY，无法拉取 UN Comtrade 真实数据"
}
```

## bt_trade_curves

条件：降级示例：非法 HS 编码（不消耗拉取额度）

```json
{
  "hs_code": "850",
  "国家代码": "US",
  "进口季度数据": [],
  "进口季度标签": [],
  "中国出口季度数据": [],
  "中国出口季度标签": [],
  "全球进口季度数据": [],
  "yoy_growth_rate": null,
  "lifecycle_stage": "unknown",
  "lifecycle_basis": null,
  "growth_basis": null,
  "data_source": "unavailable",
  "used_hs_code": null,
  "hs_fallback": false,
  "aggregation_method": null,
  "数据溯源": {
    "进口季度数据": null,
    "中国出口季度数据": null,
    "全球进口季度数据": null
  },
  "data_origin": null,
  "degraded": true,
  "is_estimate": false,
  "estimate_flags": [],
  "unit": "USD",
  "data_as_of": "",
  "source": "UN Comtrade Plus API（comtradeplus.un.org，联合国统计司 UNSD）",
  "说明": "HS 编码无效：去掉空格和点后必须是 4 到 10 位数字（如 8507、850760），本次不消耗拉取额度"
}
```

## bt_bilateral

条件：降级示例：数据未入库且未配置上游拉取（目标国自华进口额_usd=null）

```json
{
  "hs_code": "850760",
  "国家代码": "US",
  "目标国自华进口额_usd": null,
  "年度": "",
  "数据口径": "目标国报告自华进口（mirror：reporter=目标国, partner=156, flow=M）",
  "data_source": "unavailable",
  "unit": "USD",
  "data_as_of": "",
  "used_hs_code": "850760",
  "hs_fallback": false,
  "aggregation_method": null,
  "degraded": true,
  "is_estimate": false,
  "estimate_flags": [],
  "说明": "未配置 COMTRADE_API_KEY，无法拉取真实双边数据"
}
```

## bt_validate

条件：对 Agent 结论交叉验证（集群城市命中判定 + 置信度；披露本地集群城市取自行业词典）

```json
{
  "hs_code": "850760",
  "国家代码": "JP",
  "匹配行业": "机械设备",
  "交叉验证": {
    "match_count": 0,
    "total_ai": 2,
    "total_local": 5,
    "validation": "low_match"
  },
  "商家验证": {
    "valid_count": 1,
    "total": 1,
    "flags": []
  },
  "综合置信度": {
    "score": 0.85,
    "level": "high"
  },
  "本地集群统计": {
    "total_parks": 105,
    "total_clusters": 5,
    "top_province": "山东",
    "top_city": "青岛",
    "统计口径": "行业词典内置的主要集聚城市，园区数为词典编纂时的旧版口径，不是完整排名统计"
  },
  "本地集群排名类型": "typical_cities",
  "本地集群来源": "industry_keywords.json（行业词典内置的主要集聚城市，不是完整排名）",
  "目标国贸易缓存命中": false,
  "used_hs_code": null,
  "hs_fallback": false,
  "is_estimate": false,
  "estimate_flags": [],
  "degraded": false,
  "说明": "交叉验证=Agent 集群城市 vs 本地产业集群城市；综合置信度 0-1（>=0.8 high / >=0.5 medium / 其余 low）"
}
```

## bt_cbam

条件：HS 72085100 → 德国（默认排放值 + 免费配额调整；生成样例时未联网，碳价为缓存值 stale=true；“未核实项”逐项列出）

```json
{
  "hs_code": "72085100",
  "国家代码": "DE",
  "适用": true,
  "原因": "HS 编码 72085100 属于 CBAM 覆盖商品（匹配 CN 编码 720851，钢铁 / Iron and steel），且 DE 属于欧盟 CBAM 适用地区，进口该商品需履行 CBAM 义务",
  "品类": "钢铁 / Iron and steel",
  "匹配编码": "720851",
  "商品名称": "Flat-rolled products of iron or non-alloy steel, of a width >= 600 mm, not in coils, simply hot-rolled, not clad, plated or coated, of a thickness of > 10 mm, without patterns in relief",
  "默认排放值": {
    "direct": 3.187,
    "indirect": 0.0,
    "total": 3.187,
    "unit": "tCO2/t",
    "range": [
      3.187,
      3.187
    ],
    "origin": "China",
    "markup": 0.1
  },
  "排放值来源": "默认值",
  "碳价": {
    "price_eur_per_t": 82.32,
    "date": "2026-10-05",
    "quarter": "Q3 2026",
    "source": "CBAM Guide API（第三方聚合接口，转发欧盟委员会公布的 CBAM 证书季度价格）",
    "url": "https://cbamguide.com/api/cbam-price",
    "type": "third_party",
    "attribution": "Source: CBAM Guide (cbamguide.com)",
    "stale": true,
    "fetched_on": "2026-12-12",
    "note": "欧盟委员会于 2026-10-05 公布的 Q3 2026 CBAM 证书价格（适用进口期 2026-07-01 to 2026-09-30），2026 年内按进口季度适用；2026 年第 4 季度的证书价格尚未公布（每季度结束后一周内公布），暂用最近一季（Q3 2026）的价格；碳价接口暂时不可用，使用 2026-12-12 缓存的价格（可能已过期）；价格经第三方接口转发，以欧盟委员会官网公布值为准"
  },
  "每吨成本区间_eur": [
    178.63,
    282.81
  ],
  "排放强度区间_tCO2每吨": [
    3.5057,
    3.5057
  ],
  "风险等级": "中",
  "政策版本": "2026Q4",
  "下次复核时间": "2027-01-01",
  "来源": [
    {
      "title": "CBAM quarterly report structure - sheet “CN codes” (coverage list of CN codes)",
      "url": "https://taxation-customs.ec.europa.eu/carbon-border-adjustment-mechanism/cbam-legislation-and-guidance_en"
    },
    {
      "title": "Default values definitive period (Excel format) - information file for Commission Implementing Regulation (EU) 2025/2621 as corrected by Commission Implementing Regulation (EU) 2026/1740, Annexes I and IV",
      "url": "https://taxation-customs.ec.europa.eu/document/download/1c05d211-80cb-4aaa-8ef0-e08005a95d7e_en?filename=DV%20correcting%20act_final%20update_06.08.xlsx"
    },
    {
      "title": "Information notice on the application of CBAM following incorporation of CBAM in the EEA Agreement",
      "url": "https://taxation-customs.ec.europa.eu/document/download/8d8c0277-4fcb-4148-a919-7e0ed5a18b68_en?filename=Notice%20CBAM%20implementation%20following%20EEA%20agreement.pdf"
    },
    {
      "title": "Benchmarks definitive period (Excel format) - information file for the Annex to Commission Implementing Regulation (EU) 2025/2620",
      "url": "https://taxation-customs.ec.europa.eu/document/download/9877523c-2a02-4926-a211-aefae7cf6d0d_en?filename=CBAM%20Benchmarks_20260206.xlsx"
    },
    {
      "title": "CBAM 证书价格（欧盟委员会公布页）",
      "url": "https://taxation-customs.ec.europa.eu/carbon-border-adjustment-mechanism/price-cbam-certificates_en"
    },
    {
      "title": "CBAM Guide API（第三方聚合接口，转发欧盟委员会公布的 CBAM 证书季度价格）",
      "url": "https://cbamguide.com/api/cbam-price"
    },
    {
      "title": "条例原文：Commission Implementing Regulation (EU) 2025/2620 of 16 December 2025",
      "url": "http://data.europa.eu/eli/reg_impl/2025/2620/oj"
    },
    {
      "title": "CBAM 调整系数逐年取值：荷兰排放局（Nederlandse Emissieautoriteit）CBAM 说明：Verloop CBAM-factor",
      "url": "https://www.emissieautoriteit.nl/regelgeving/cbam/cbam-aangifte/cbam-aangifte-met-werkelijke-gegevens/werkelijke-ingebedde-gratis-toewijzing"
    },
    {
      "title": "条例 (EU) 2023/956 合并文本（EUR-Lex）",
      "url": "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:02023R0956-20251020"
    }
  ],
  "degraded": false,
  "说明": "排放强度取欧盟委员会正式期默认值（出口国中国）：直接排放 3.187、间接排放 0、合计 3.187 tCO2e/吨产品，按 2026 年规则加成 10%，对应的排放强度为 3.506 tCO2e/吨产品。正式期申报人可选用默认值或经核查的实际排放值申报；默认值含加成，提供经核查的实际排放值通常能降低成本。调整前每吨成本 = 排放强度 × CBAM 证书价格 82.32 欧元/吨CO2e = 288.59 欧元/吨产品。每吨成本已扣除欧盟免费配额调整：按 2026 年 CBAM 调整系数 97.5% × 跨行业修正系数 1 × 基准值 0.072–1.37 tCO2e/吨，每吨扣减 0.0702–1.33575 tCO2e（下限按最大基准值、上限按最小基准值）。未扣除已在出口国支付的碳价（条例第 9 条，需由进口商举证），实际应清缴的证书数量以欧盟进口商的申报为准。欧盟委员会于 2026-10-05 公布的 Q3 2026 CBAM 证书价格（适用进口期 2026-07-01 to 2026-09-30），2026 年内按进口季度适用；2026 年第 4 季度的证书价格尚未公布（每季度结束后一周内公布），暂用最近一季（Q3 2026）的价格；碳价接口暂时不可用，使用 2026-12-12 缓存的价格（可能已过期）；价格经第三方接口转发，以欧盟委员会官网公布值为准。",
  "数据核对日期": "2026-12-05",
  "未核实项": [
    {
      "项": "coverage_machine_readable_list",
      "说明": "未在已核对的欧盟委员会页面（CBAM legislation and guidance、CBAM sectors、CBAM definitive regime）上找到面向正式期的、可机读的 CN 编码覆盖清单；工具的覆盖清单取自附件一在委员会季度报告结构中的展开版（见 sources[0]），并按附件一排除项校验。不能据此断言官方不存在其他形式的清单。",
      "核对出处": "https://taxation-customs.ec.europa.eu/carbon-border-adjustment-mechanism/cbam-legislation-and-guidance_en"
    },
    {
      "项": "ir_2023_1773_amendments",
      "说明": "未能找到并核对任何修订实施条例 (EU) 2023/1773（过渡期报告规则）的法案编号。已核对的欧盟委员会 “CBAM legislation and guidance” 页面列有 (EU) 2023/1773 及其附件，未列出对其的修订法案。过渡期已于 2025-12-31 结束，无论是否存在修订，都不影响正式期规则。",
      "核对出处": "https://taxation-customs.ec.europa.eu/carbon-border-adjustment-mechanism/cbam-legislation-and-guidance_en"
    },
    {
      "项": "free_allocation_cscf",
      "说明": "跨行业修正系数（CSCF）：荷兰排放局称 2026 年及以后的取值尚未确定，此前为 1.00。第三方站点称 Implementing Decision (EU) 2026/1862 将其定为 2026–2030 年 100%，未能对照官方原文核对。工具按 1.0 计算。",
      "核对出处": "https://www.emissieautoriteit.nl/regelgeving/cbam/cbam-aangifte/cbam-aangifte-met-werkelijke-gegevens/werkelijke-ingebedde-gratis-toewijzing"
    },
    {
      "项": "free_allocation_adjustment",
      "说明": "应清缴证书数量需按条例第 31 条调整，以反映欧盟 ETS 对同类产品的免费配额（详细规则见实施条例 (EU) 2025/2620），并可扣除已在第三国支付的碳价（第 9 条）。工具自 2026-12-05 起按 free_allocation_formula 计入免费配额调整；第三国已付碳价取决于出口企业实际支付情况，工具仍不扣减。",
      "核对出处": "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:02023R0956-20251020"
    }
  ],
  "免费配额调整": {
    "年份": 2026,
    "cbam调整系数": 0.975,
    "跨行业修正系数": 1.0,
    "跨行业修正系数来源": "官方尚未公布该年度取值，按默认值假定（非官方数值）",
    "基准值来源": "B 列（默认值对应的基准）",
    "基准值区间_tCO2每吨": [
      0.072,
      1.37
    ],
    "每吨扣减量区间_tCO2": [
      0.0702,
      1.33575
    ],
    "调整前每吨成本区间_eur": [
      288.59,
      288.59
    ],
    "计费排放强度区间_tCO2每吨": [
      2.17,
      3.4355
    ],
    "note": "每吨成本已扣除欧盟免费配额调整：按 2026 年 CBAM 调整系数 97.5% × 跨行业修正系数 1 × 基准值 0.072–1.37 tCO2e/吨，每吨扣减 0.0702–1.33575 tCO2e（下限按最大基准值、上限按最小基准值）"
  }
}
```

## bt_report

条件：单市场报告 HS 870310 → MY（只读已入库数据；html_report 截断）

```json
{
  "报告类型": "单市场",
  "标题": "出口市场报告：HS 870310 → MY",
  "报告信息": [
    "HS 编码 870310",
    "目标市场 MY",
    "生成方式：平台已入库数据，未调用大模型"
  ],
  "hs_code": "870310",
  "国家代码": "MY",
  "区域": null,
  "主要行业": "汽车工业",
  "图表数据": {
    "双曲线图": {
      "标签": [
        "2024Q1",
        "2024Q2",
        "2024Q3",
        "2024Q4",
        "2025Q1",
        "2025Q2",
        "2025Q3",
        "2025Q4",
        "2026Q1",
        "2026Q2",
        "2026Q3"
      ],
      "目标国自华进口": [
        400137.66,
        1345573.26,
        406643.16,
        670656.03,
        956438.6,
        2793535.26,
        2723709.74,
        798066.75,
        1176291.26,
        2077975.02,
        510780.47
      ],
      "中国全球出口": [
        525102129.0,
        782340150.0,
        826754573.0,
        650289949.0,
        null,
        null,
        null,
        null,
        null,
        null,
        null
      ],
      "数据截至": "2026-12-05T12:50:42+00:00"
    }
  },
  "双边贸易额": null,
  "碳关税": {
    "hs_code": "870310",
    "国家代码": "MY",
    "适用": false,
    "原因": "MY 不是欧盟成员国，欧盟 CBAM 不适用于出口至该国的商品",
    "品类": null,
    "匹配编码": null,
    "商品名称": null,
    "默认排放值": null,
    "排放值来源": "不适用",
    "碳价": null,
    "每吨成本区间_eur": null,
    "排放强度区间_tCO2每吨": null,
    "风险等级": "不适用",
    "政策版本": "2026Q4",
    "下次复核时间": "2027-01-01",
    "来源": [
      {
        "title": "CBAM quarterly report structure - sheet “CN codes” (coverage list of CN codes)",
        "url": "https://taxation-customs.ec.europa.eu/carbon-border-adjustment-mechanism/cbam-legislation-and-guidance_en"
      },
      {
        "title": "Default values definitive period (Excel format) - information file for Commission Implementing Regulation (EU) 2025/2621 as corrected by Commission Implementing Regulation (EU) 2026/1740, Annexes I and IV",
        "url": "https://taxation-customs.ec.europa.eu/document/download/1c05d211-80cb-4aaa-8ef0-e08005a95d7e_en?filename=DV%20correcting%20act_final%20update_06.08.xlsx"
      },
      {
        "title": "Information notice on the application of CBAM following incorporation of CBAM in the EEA Agreement",
        "url": "https://taxation-customs.ec.europa.eu/document/download/8d8c0277-4fcb-4148-a919-7e0ed5a18b68_en?filename=Notice%20CBAM%20implementation%20following%20EEA%20agreement.pdf"
      },
      {
        "title": "Benchmarks definitive period (Excel format) - information file for the Annex to Commission Implementing Regulation (EU) 2025/2620",
        "url": "https://taxation-customs.ec.europa.eu/document/download/9877523c-2a02-4926-a211-aefae7cf6d0d_en?filename=CBAM%20Benchmarks_20260206.xlsx"
      },
      {
        "title": "CBAM 证书价格（欧盟委员会公布页）",
        "url": "https://taxation-customs.ec.europa.eu/carbon-border-adjustment-mechanism/price-cbam-certificates_en"
      },
      {
        "title": "CBAM Guide API（第三方聚合接口，转发欧盟委员会公布的 CBAM 证书季度价格）",
        "url": "https://cbamguide.com/api/cbam-price"
      },
      {
        "title": "条例原文：Commission Implementing Regulation (EU) 2025/2620 of 16 December 2025",
        "url": "http://data.europa.eu/eli/reg_impl/2025/2620/oj"
      },
      {
        "title": "CBAM 调整系数逐年取值：荷兰排放局（Nederlandse Emissieautoriteit）CBAM 说明：Verloop CBAM-factor",
        "url": "https://www.emissieautoriteit.nl/regelgeving/cbam/cbam-aangifte/cbam-aangifte-met-werkelijke-gegevens/werkelijke-ingebedde-gratis-toewijzing"
      },
      {
        "title": "条例 (EU) 2023/956 合并文本（EUR-Lex）",
        "url": "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:02023R0956-20251020"
      }
    ],
    "degraded": false,
    "说明": "CBAM 只对进入欧盟关税领土的进口商品征收，出口到该国不产生 CBAM 证书成本。",
    "数据核对日期": "2026-12-05",
    "未核实项": [
      {
        "项": "coverage_machine_readable_list",
        "说明": "未在已核对的欧盟委员会页面（CBAM legislation and guidance、CBAM sectors、CBAM definitive regime）上找到面向正式期的、可机读的 CN 编码覆盖清单；工具的覆盖清单取自附件一在委员会季度报告结构中的展开版（见 sources[0]），并按附件一排除项校验。不能据此断言官方不存在其他形式的清单。",
        "核对出处": "https://taxation-customs.ec.europa.eu/carbon-border-adjustment-mechanism/cbam-legislation-and-guidance_en"
      },
      {
        "项": "ir_2023_1773_amendments",
        "说明": "未能找到并核对任何修订实施条例 (EU) 2023/1773（过渡期报告规则）的法案编号。已核对的欧盟委员会 “CBAM legislation and guidance” 页面列有 (EU) 2023/1773 及其附件，未列出对其的修订法案。过渡期已于 2025-12-31 结束，无论是否存在修订，都不影响正式期规则。",
        "核对出处": "https://taxation-customs.ec.europa.eu/carbon-border-adjustment-mechanism/cbam-legislation-and-guidance_en"
      },
      {
        "项": "free_allocation_cscf",
        "说明": "跨行业修正系数（CSCF）：荷兰排放局称 2026 年及以后的取值尚未确定，此前为 1.00。第三方站点称 Implementing Decision (EU) 2026/1862 将其定为 2026–2030 年 100%，未能对照官方原文核对。工具按 1.0 计算。",
        "核对出处": "https://www.emissieautoriteit.nl/regelgeving/cbam/cbam-aangifte/cbam-aangifte-met-werkelijke-gegevens/werkelijke-ingebedde-gratis-toewijzing"
      },
      {
        "项": "free_allocation_adjustment",
        "说明": "应清缴证书数量需按条例第 31 条调整，以反映欧盟 ETS 对同类产品的免费配额（详细规则见实施条例 (EU) 2025/2620），并可扣除已在第三国支付的碳价（第 9 条）。工具自 2026-12-05 起按 free_allocation_formula 计入免费配额调整；第三国已付碳价取决于出口企业实际支付情况，工具仍不扣减。",
        "核对出处": "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:02023R0956-20251020"
      }
    ]
  },
  "关键指标": [
    {
      "指标": "目标国自华进口增长率",
      "数值": -0.3613,
      "说明": "目标国自华进口的滚动 4 季同比（近 4 季对上 4 季），HS 870310"
    },
    {
      "指标": "目标国全球进口增长率",
      "数值": -0.3682,
      "说明": "目标国全球进口的滚动 4 季同比（近 4 季对上 4 季），HS 870310"
    },
    {
      "指标": "中国全球出口增长率",
      "数值": 0.1297,
      "说明": "中国全球出口的增长率为前后半程均值比较（有效季度不足 8 期，不是滚动 4 季同比），HS 870310"
    },
    {
      "指标": "生命周期阶段",
      "数值": "declining",
      "说明": "按目标国全球进口增长率判定；growing=需求扩张 / stable / declining"
    },
    {
      "指标": "目标国自华进口额（美元）",
      "数值": null,
      "说明": "尚未入库"
    },
    {
      "指标": "目标国全球进口额（美元）",
      "数值": null,
      "说明": "尚未入库"
    },
    {
      "指标": "中国份额",
      "数值": null,
      "说明": "目标国自华进口额 ÷ 目标国全球进口额（均按请求的编码）"
    },
    {
      "指标": "碳关税每吨成本区间（欧元）",
      "数值": null,
      "说明": "排放值来源：不适用；风险等级：不适用"
    },
    {
      "指标": "产业集群规模（首位城市园区数）",
      "数值": 6,
      "说明": "汽车工业；城市 × 行业园区数完整排名，排名城市数 60"
    }
  ],
  "产业集群排名": [
    {
      "rank": 1,
      "city": "天津",
      "province": "天津",
      "park_count": 6,
      "lon": 117.36,
      "lat": 39.17,
      "parks": [
        {
          "name": "临港经济区",
          "level": "国家级",
          "intro": "货运站距离：10.0高铁距离：15.0港口距离：55.0机场距离：1.天津滨海国际机场37公里，北京首都国际机场140公里 km 区位介绍：天津宝坻九园工业园区…"
        },
        {
          "name": "天津武清汽车产业园",
          "level": "国家级",
          "intro": "货运站距离： - 高铁距离： - 港口距离： - 机场距离： - 区位介绍： - 公路运输： - 铁路运输： - 园区周边房价： - 元/㎡两居室租金： - 元…"
        },
        {
          "name": "天津滨海新区综合保税区",
          "level": "国家级",
          "intro": "货运站距离：距离塘沽货运站26公里高铁距离：距离天津站20公里港口距离：距离天津港37公里机场距离：距离天津滨海国际机场15公里区位介绍：天津位于华北平原海河五…"
        },
        {
          "name": "天津航空物流区",
          "level": "省级",
          "intro": "货运站距离：10.0高铁距离：5.0港口距离：90.0机场距离：60.0区位介绍：天津宝坻塑料制品工业区坐落于宝坻区口东镇。位于天津市偏北方，距市区60公里；距…"
        },
        {
          "name": "中北电商园",
          "level": "区县级",
          "intro": "货运站距离：10公里 高铁距离：规划高铁站距离15公里港口距离：100km 机场距离：1.距首都国际机场80公里，据滨海国际机场85公里 km 区位介绍：园区拥…"
        }
      ]
    },
    {
      "rank": 2,
      "city": "广州",
      "province": "广东",
      "park_count": 6,
      "lon": 113.47,
      "lat": 23.05,
      "parks": [
        {
          "name": "广州出口加工区",
          "level": "国家级",
          "intro": "货运站距离：1.距离沙太货运站40公里 高铁距离：1.47公里港口距离：1.14公里机场距离：1.60公里区位介绍：位于广州经济技术开发区东区内，交通条件优越，…"
        },
        {
          "name": "广州花都(国际)汽车产业基地",
          "level": "区县级",
          "intro": "货运站距离：距离郭塘货运站8公里，距离广州北货运4公里高铁距离：距离广州北站4公里，距离广州东站42公里港口距离：距离花都港8公里机场距离：距离广州白云国际机场…"
        },
        {
          "name": "番山创业中心",
          "level": "乡镇级",
          "intro": "货运站距离：距离黄埔货运站30公里，距离下元货运站28公里高铁距离：距离广州东站24公里，距离广州南站15公里港口距离：距离南沙港区50公里机场距离：距离广州白…"
        },
        {
          "name": "石滩荔三产业带工业园",
          "level": "乡镇级",
          "intro": "货运站距离：距离黄埔货运站35.5公里高铁距离：距离广州东站57公里，距离广州南站64公里港口距离：距离初溪码头2.8公里机场距离：距离广州白云国际机场58.7…"
        },
        {
          "name": "南沙资讯科技园",
          "level": "其他",
          "intro": "南沙资讯科技园位於珠江三角洲的中心，临近香港和珠江三角洲各大城市，交通便捷。 地处珠江出海口，是中国当今发展最快的地区之一 珠江三角洲的几何中心。 这种独一无二…"
        }
      ]
    },
    {
      "rank": 3,
      "city": "成都",
      "province": "四川",
      "park_count": 6,
      "lon": 103.88,
      "lat": 30.72,
      "parks": [
        {
          "name": "四川新津工业园区",
          "level": "省级",
          "intro": "货运站距离： - 高铁距离： - 港口距离： - 机场距离： - 区位介绍： - 公路运输： - 铁路运输： - 园区周边房价： - 元/㎡两居室租金： - 元…"
        },
        {
          "name": "四川省双流县农业科技园",
          "level": "省级",
          "intro": "货运站距离：距离蒲阳货运站75公里高铁距离：距离成都站14公里，距离成都东站13公里港口距离：本市无港口机场距离：距离成都双流国际机场13公里区位介绍：成都位于…"
        },
        {
          "name": "成都市簇马工业园",
          "level": "省级",
          "intro": "货运站距离：距离城北联运货运站16公里高铁距离：距离成都东站19公里港口距离： - 机场距离：距离成都双流国际机场3公里区位介绍：成都，是四川省省会，西南地区唯…"
        },
        {
          "name": "成都市都江堰市工业区",
          "level": "区县级",
          "intro": "货运站距离：1.成都站 18.6km 高铁距离：1.成都东站 28.1km 2.成都北站 18.7km 3.成都南站 25.6km 港口距离：1.成都西联钢铁物…"
        },
        {
          "name": "蓬安县河舒镇工业园区",
          "level": "区县级",
          "intro": "货运站距离：距离南充现代物流园31公里高铁距离：距离南充站42公里港口距离： - 机场距离：距离南充高坪机场35公里区位介绍：南充市处在四川省东北部、嘉陵江中游…"
        }
      ]
    },
    {
      "rank": 4,
      "city": "烟台",
      "province": "山东",
      "park_count": 5,
      "lon": 121.08,
      "lat": 37.33,
      "parks": [
        {
          "name": "烟台北邮恒盛科技园",
          "level": "国家级",
          "intro": "货运站距离：距离福山货运站23公里高铁距离：距离烟台站18公里，距离烟台南站11公里港口距离：距离烟台港16公里机场距离：距离烟台蓬莱国际机场58公里区位介绍：…"
        },
        {
          "name": "山东牟平经济开发区",
          "level": "省级",
          "intro": "牟平经济开发区是经山东省人民政府批准设立的省级开发区。该区位于牟平城区西部，与老城区连为一体，规划面积6平方公里，现已开发1.5平方公里，海拔平均高度5米以上，…"
        },
        {
          "name": "招远经济开发区",
          "level": "省级",
          "intro": "货运站距离：距离莱阳站57公里高铁距离：距离烟台站107公里港口距离：距离烟台港108公里机场距离：距离烟台蓬莱国际机场70公里区位介绍：烟台是环渤海经济圈内重…"
        },
        {
          "name": "烟台中上汽车科技产业园",
          "level": "省级",
          "intro": "货运站距离：距离莱阳站90公里高铁距离：距离烟台站13公里港口距离：距离烟台港14公里机场距离：距离烟台蓬莱国际机场33公里区位介绍：烟台是环渤海经济圈内重要节…"
        },
        {
          "name": "莱阳经济开发区",
          "level": "省级",
          "intro": "货运站距离：距离马格庄货运站15公里高铁距离：距离莱阳站10公里港口距离：距离莱州港102公里机场距离：距离烟台蓬莱国际机场103公里区位介绍：莱阳经济开发区位…"
        }
      ]
    },
    {
      "rank": 5,
      "city": "广安",
      "province": "四川",
      "park_count": 4,
      "lon": 106.59,
      "lat": 30.44,
      "parks": [
        {
          "name": "四川广安思源工业园",
          "level": "省级",
          "intro": "货运站距离：距离城北联运货运站289公里高铁距离：距离成都东站280公里港口距离： - 机场距离：距离成都双流国际机场300公里区位介绍：成都，是四川省省会，西…"
        },
        {
          "name": "四川国通航空产业园",
          "level": "区县级",
          "intro": "货运站距离：距离广安汽车总站4公里高铁距离：距离广安站28公里港口距离：距离中和码头13公里机场距离：距离重庆江北机场广安候机楼40公里区位介绍：1993年7月…"
        },
        {
          "name": "广安中一装备园区",
          "level": "区县级",
          "intro": "货运站距离：距离广安汽车总站1公里高铁距离：距离广安站27公里港口距离：距离中和码头16公里机场距离：距离重庆江北机场广安候机楼42公里区位介绍：1993年7月…"
        },
        {
          "name": "广安易盛航空航天文化产业园",
          "level": "乡镇级",
          "intro": "货运站距离：距离广安汽车总站31公里高铁距离：距离广安站58公里港口距离：距离中和码头31公里机场距离：距离重庆江北机场广安候机楼11公里区位介绍：1993年7…"
        }
      ]
    },
    {
      "rank": 6,
      "city": "武汉",
      "province": "湖北",
      "park_count": 4,
      "lon": 114.18,
      "lat": 30.55,
      "parks": [
        {
          "name": "武汉临空港经济技术开发区",
          "level": "国家级",
          "intro": "武汉吴家山经济技术开发区位于湖北武汉东西湖区吴家山,园区是东西湖区重点园区，欢迎企业投资兴业！; 货运站距离：距离监利汉办货运信息部5.5公里高铁距离：距离汉口…"
        },
        {
          "name": "武汉汉南经济开发区",
          "level": "省级",
          "intro": "货运站距离：距离汉阳货运站32公里高铁距离：距离武汉站65公里，距离武昌站38公里港口距离：距离武汉港38公里机场距离：距离武汉天河国际机场64公里区位介绍：开…"
        },
        {
          "name": "武汉江岸经济开发区",
          "level": "省级",
          "intro": "货运站距离：距离丹水池货运站6公里高铁距离：距离武昌站14公里，距离武汉站19公里港口距离：距离武汉港7公里机场距离：距离武汉天河国际机场23公里区位介绍：黄浦…"
        },
        {
          "name": "武汉硚口经济开发区",
          "level": "省级",
          "intro": "货运站距离：距离汉西货运站4公里高铁距离：距离武汉站28公里，距离武昌站18公里港口距离：距离武汉港12公里机场距离：距离武汉天河国际机场28公里区位介绍：硚口…"
        }
      ]
    },
    {
      "rank": 7,
      "city": "聊城",
      "province": "山东",
      "park_count": 4,
      "lon": 116.07,
      "lat": 36.54,
      "parks": [
        {
          "name": "聊城经济开发区",
          "level": "国家级",
          "intro": "货运站距离：距离聊城北站12公里高铁距离：距离聊城站9公里港口距离：距离青岛港479公里机场距离：距离聊城军民合用机场6公里区位介绍：截至2016年，聊城市下辖…"
        },
        {
          "name": "冠县园区",
          "level": "区县级",
          "intro": "货运站距离：距离聊城北站12公里高铁距离：距离聊城站9公里港口距离：距离青岛港479公里机场距离：距离聊城军民合用机场6公里区位介绍：截至2016年，聊城市下辖…"
        },
        {
          "name": "冠县工业园",
          "level": "区县级",
          "intro": "货运站距离：距离聊城北站12公里高铁距离：距离聊城站9公里港口距离：距离青岛港479公里机场距离：距离聊城军民合用机场6公里区位介绍：截至2016年，聊城市下辖…"
        },
        {
          "name": "高唐工业园",
          "level": "区县级",
          "intro": "货运站距离：距离聊城北站12公里高铁距离：距离聊城站9公里港口距离：距离青岛港479公里机场距离：距离聊城军民合用机场6公里区位介绍：截至2016年，聊城市下辖…"
        }
      ]
    },
    {
      "rank": 8,
      "city": "重庆",
      "province": "重庆",
      "park_count": 4,
      "lon": 106.68,
      "lat": 29.46,
      "parks": [
        {
          "name": "大城县现代制造业工业园区",
          "level": "省级",
          "intro": "货运站距离：16.9公里高铁距离：99公里港口距离：35.5公里机场距离：115公里区位介绍：毗邻京津，区位优越、交通便捷。大城现代制造业工业园地处渤海之滨、京…"
        },
        {
          "name": "重庆武隆工业园区",
          "level": "省级",
          "intro": "货运站距离：160公里高铁距离：280公里港口距离：140公里机场距离：160公里区位介绍：铝产业及机械加工园紧贴319国道，距县城24公里，距乌江码头2公里，…"
        },
        {
          "name": "重庆西彭工业园区",
          "level": "省级",
          "intro": "货运站距离：72.9公里高铁距离：100公里港口距离：50.8公里机场距离：69.2公里区位介绍：重庆，简称渝或巴， [1] 是中华人民共和国中西部唯一的直辖市…"
        },
        {
          "name": "五里店工业设计中心",
          "level": "区县级",
          "intro": "货运站距离：距离磨心坡货运站31公里,距离团结村货运站21公里,距离涪陵西货运站90公里高铁距离：距离重庆站3公里,距离重庆北站3公里港口距离：距离重庆港2公里…"
        }
      ]
    },
    {
      "rank": 9,
      "city": "北京",
      "province": "北京",
      "park_count": 3,
      "lon": 116.55,
      "lat": 40.02,
      "parks": [
        {
          "name": "北京天竺综合保税区",
          "level": "国家级",
          "intro": "货运站距离：距离顺义货运站8公里高铁距离：距离北京站34公里，距离北京南站42公里，距离北京西站50公里港口距离：本市无港口机场距离：距离北京首都国际机场5公里…"
        },
        {
          "name": "北京临空经济核心区",
          "level": "省级",
          "intro": "货运站距离：距BGS货运站11.1公里高铁距离：距顺义火车站14.3公里港口距离：距天津港150公里机场距离：距北京首都国际机场5.8公里区位介绍：核心区是北京…"
        },
        {
          "name": "酷车小镇",
          "level": "其他",
          "intro": "货运站距离：29.7公里高铁距离：13.1公里港口距离：15.4公里机场距离：30.6公里区位介绍：毗邻四环和京沈高速，交通便利，商业氛围浓烈，京东成熟人文社区…"
        }
      ]
    },
    {
      "rank": 10,
      "city": "长春",
      "province": "吉林",
      "park_count": 3,
      "lon": 126.15,
      "lat": 44.04,
      "parks": [
        {
          "name": "德惠市惠发工业园区",
          "level": "区县级",
          "intro": "货运站距离：距离双阳货运站111公里,距离佳欣货运站87公里高铁距离：距离长春站80公里,距离长春南站90公里港口距离：距离大安港196公里机场距离：距离长春龙…"
        },
        {
          "name": "蛟河市鹏程园区",
          "level": "区县级",
          "intro": "货运站距离：距离吉林市龙潭货运站89公里高铁距离：距离吉林站85公里港口距离：距离吉林内陆港92公里机场距离：距离长春龙嘉国际机场185公里区位介绍：吉林省因吉…"
        },
        {
          "name": "长春专用车产业园区",
          "level": "区县级",
          "intro": "货运站距离：距离双阳货运站59公里,距离佳欣货运站13公里高铁距离：距离长春站17公里,距离长春南站8公里港口距离：距离大安港217公里机场距离：距离长春龙嘉国…"
        }
      ]
    },
    {
      "rank": 11,
      "city": "长沙",
      "province": "湖南",
      "park_count": 3,
      "lon": 113.01,
      "lat": 28.17,
      "parks": []
    },
    {
      "rank": 12,
      "city": "十堰",
      "province": "湖北",
      "park_count": 2,
      "lon": 110.97,
      "lat": 32.54,
      "parks": []
    },
    {
      "rank": 13,
      "city": "南昌",
      "province": "江西",
      "park_count": 2,
      "lon": 115.94,
      "lat": 28.52,
      "parks": []
    },
    {
      "rank": 14,
      "city": "威海",
      "province": "山东",
      "park_count": 2,
      "lon": 121.83,
      "lat": 37.15,
      "parks": []
    },
    {
      "rank": 15,
      "city": "安顺",
      "province": "贵州",
      "park_count": 2,
      "lon": 106.33,
      "lat": 26.41,
      "parks": []
    },
    {
      "rank": 16,
      "city": "景德镇",
      "province": "江西",
      "park_count": 2,
      "lon": 117.17,
      "lat": 29.26,
      "parks": []
    },
    {
      "rank": 17,
      "city": "滨州",
      "province": "山东",
      "park_count": 2,
      "lon": 117.84,
      "lat": 37.72,
      "parks": []
    },
    {
      "rank": 18,
      "city": "芜湖",
      "province": "安徽",
      "park_count": 2,
      "lon": 118.62,
      "lat": 31.14,
      "parks": []
    },
    {
      "rank": 19,
      "city": "青岛",
      "province": "山东",
      "park_count": 2,
      "lon": 120.29,
      "lat": 36.14,
      "parks": []
    },
    {
      "rank": 20,
      "city": "三明",
      "province": "福建",
      "park_count": 1,
      "lon": 117.37,
      "lat": 25.93,
      "parks": []
    },
    {
      "rank": 21,
      "city": "上海",
      "province": "上海",
      "park_count": 1,
      "lon": null,
      "lat": null,
      "parks": []
    },
    {
      "rank": 22,
      "city": "东莞",
      "province": "广东",
      "park_count": 1,
      "lon": 113.88,
      "lat": 22.87,
      "parks": []
    },
    {
      "rank": 23,
      "city": "合肥",
      "province": "安徽",
      "park_count": 1,
      "lon": 117.35,
      "lat": 31.77,
      "parks": []
    },
    {
      "rank": 24,
      "city": "商洛",
      "province": "陕西",
      "park_count": 1,
      "lon": 109.93,
      "lat": 33.87,
      "parks": []
    },
    {
      "rank": 25,
      "city": "太原",
      "province": "山西",
      "park_count": 1,
      "lon": 112.61,
      "lat": 37.74,
      "parks": []
    },
    {
      "rank": 26,
      "city": "宁德",
      "province": "福建",
      "park_count": 1,
      "lon": 120.2,
      "lat": 27.3,
      "parks": []
    },
    {
      "rank": 27,
      "city": "宜宾",
      "province": "四川",
      "park_count": 1,
      "lon": 104.89,
      "lat": 28.8,
      "parks": []
    },
    {
      "rank": 28,
      "city": "广元",
      "province": "四川",
      "park_count": 1,
      "lon": 105.72,
      "lat": 32.41,
      "parks": []
    },
    {
      "rank": 29,
      "city": "廊坊",
      "province": "河北",
      "park_count": 1,
      "lon": 116.77,
      "lat": 39.27,
      "parks": []
    },
    {
      "rank": 30,
      "city": "延边",
      "province": "吉林",
      "park_count": 1,
      "lon": 129.25,
      "lat": 42.89,
      "parks": []
    },
    {
      "rank": 31,
      "city": "德州",
      "province": "山东",
      "park_count": 1,
      "lon": 116.11,
      "lat": 37.21,
      "parks": []
    },
    {
      "rank": 32,
      "city": "德阳",
      "province": "四川",
      "park_count": 1,
      "lon": 104.41,
      "lat": 31.11,
      "parks": []
    },
    {
      "rank": 33,
      "city": "扬州",
      "province": "江苏",
      "park_count": 1,
      "lon": 119.51,
      "lat": 32.39,
      "parks": []
    },
    {
      "rank": 34,
      "city": "杭州",
      "province": "浙江",
      "park_count": 1,
      "lon": 120.17,
      "lat": 30.29,
      "parks": []
    },
    {
      "rank": 35,
      "city": "松原",
      "province": "吉林",
      "park_count": 1,
      "lon": 124.04,
      "lat": 45.0,
      "parks": []
    },
    {
      "rank": 36,
      "city": "柳州",
      "province": "广西",
      "park_count": 1,
      "lon": 109.41,
      "lat": 24.35,
      "parks": []
    },
    {
      "rank": 37,
      "city": "株洲",
      "province": "湖南",
      "park_count": 1,
      "lon": 113.19,
      "lat": 27.86,
      "parks": []
    },
    {
      "rank": 38,
      "city": "梅州",
      "province": "广东",
      "park_count": 1,
      "lon": 116.15,
      "lat": 23.79,
      "parks": []
    },
    {
      "rank": 39,
      "city": "汉中",
      "province": "陕西",
      "park_count": 1,
      "lon": 107.0,
      "lat": 33.1,
      "parks": []
    },
    {
      "rank": 40,
      "city": "沈阳",
      "province": "辽宁",
      "park_count": 1,
      "lon": 123.32,
      "lat": 41.67,
      "parks": []
    },
    {
      "rank": 41,
      "city": "泉州",
      "province": "福建",
      "park_count": 1,
      "lon": 118.08,
      "lat": 24.95,
      "parks": []
    },
    {
      "rank": 42,
      "city": "济宁",
      "province": "山东",
      "park_count": 1,
      "lon": 116.66,
      "lat": 35.39,
      "parks": []
    },
    {
      "rank": 43,
      "city": "淄博",
      "province": "山东",
      "park_count": 1,
      "lon": 118.31,
      "lat": 36.88,
      "parks": []
    },
    {
      "rank": 44,
      "city": "渭南",
      "province": "陕西",
      "park_count": 1,
      "lon": null,
      "lat": null,
      "parks": []
    },
    {
      "rank": 45,
      "city": "漳州",
      "province": "福建",
      "park_count": 1,
      "lon": 117.61,
      "lat": 24.58,
      "parks": []
    },
    {
      "rank": 46,
      "city": "甘孜州",
      "province": "四川",
      "park_count": 1,
      "lon": 100.3,
      "lat": 29.04,
      "parks": []
    },
    {
      "rank": 47,
      "city": "盐城",
      "province": "江苏",
      "park_count": 1,
      "lon": 119.77,
      "lat": 33.43,
      "parks": []
    },
    {
      "rank": 48,
      "city": "莱芜",
      "province": "山东",
      "park_count": 1,
      "lon": 117.62,
      "lat": 36.31,
      "parks": []
    },
    {
      "rank": 49,
      "city": "萍乡",
      "province": "江西",
      "park_count": 1,
      "lon": 113.87,
      "lat": 27.64,
      "parks": []
    },
    {
      "rank": 50,
      "city": "衡水",
      "province": "河北",
      "park_count": 1,
      "lon": 115.59,
      "lat": 38.25,
      "parks": []
    },
    {
      "rank": 51,
      "city": "西安",
      "province": "陕西",
      "park_count": 1,
      "lon": 108.88,
      "lat": 34.22,
      "parks": []
    },
    {
      "rank": 52,
      "city": "许昌",
      "province": "河南",
      "park_count": 1,
      "lon": 113.29,
      "lat": 34.28,
      "parks": []
    },
    {
      "rank": 53,
      "city": "资阳",
      "province": "四川",
      "park_count": 1,
      "lon": 104.64,
      "lat": 30.13,
      "parks": []
    },
    {
      "rank": 54,
      "city": "辽源",
      "province": "吉林",
      "park_count": 1,
      "lon": 125.2,
      "lat": 42.86,
      "parks": []
    },
    {
      "rank": 55,
      "city": "遂宁",
      "province": "四川",
      "park_count": 1,
      "lon": 105.6,
      "lat": 30.49,
      "parks": []
    },
    {
      "rank": 56,
      "city": "郑州",
      "province": "河南",
      "park_count": 1,
      "lon": 114.02,
      "lat": 34.71,
      "parks": []
    },
    {
      "rank": 57,
      "city": "阳泉",
      "province": "山西",
      "park_count": 1,
      "lon": 113.6,
      "lat": 37.87,
      "parks": []
    },
    {
      "rank": 58,
      "city": "马鞍山",
      "province": "安徽",
      "park_count": 1,
      "lon": 118.48,
      "lat": 31.66,
      "parks": []
    },
    {
      "rank": 59,
      "city": "黄冈",
      "province": "湖北",
      "park_count": 1,
      "lon": 114.93,
      "lat": 30.48,
      "parks": []
    },
    {
      "rank": 60,
      "city": "龙岩",
      "province": "福建",
      "park_count": 1,
      "lon": 117.0,
      "lat": 25.13,
      "parks": []
    }
  ],
  "产业集群排名类型": "city_ranking",
  "产业集群排名来源": "cluster_counts.json",
  "used_hs_code": "870310",
  "hs_fallback": false,
  "数据溯源": {
    "进口季度数据": {
      "used_hs_code": "870310",
      "hs_fallback": false,
      "aggregation_method": "unrecorded",
      "data_origin": "static_baseline",
      "growth_basis": "rolling_4q_yoy"
    },
    "中国出口季度数据": {
      "used_hs_code": "870310",
      "hs_fallback": false,
      "aggregation_method": "unrecorded",
      "data_origin": "static_baseline",
      "growth_basis": "half_period"
    },
    "全球进口季度数据": {
      "used_hs_code": null,
      "hs_fallback": null,
      "aggregation_method": "unrecorded",
      "data_origin": "static_baseline",
      "growth_basis": "rolling_4q_yoy"
    }
  },
  "is_estimate": true,
  "estimate_flags": [
    "half_period_growth"
  ],
  "估算与降级": [
    {
      "标识": "half_period_growth",
      "说明": "中国出口序列的有效季度不足 8 期，增长率为前后半程均值比较（不是滚动 4 季同比）"
    }
  ],
  "缺失数据": [
    {
      "项目": "目标国自华年度进口额",
      "应先调用": "bt_bilateral"
    },
    {
      "项目": "目标国全球进口额（用于计算中国份额）",
      "应先调用": "bt_trade_curves"
    }
  ],
  "data_source": "cache",
  "degraded": false,
  "说明": "本报告只读取平台已入库的数据，未触发任何拉取、不消耗拉取额度。关键成功要素请由宿主 agent 依据「关键指标」撰写，并逐条写明引用了哪些指标。报告含近似或兜底结果，逐项见「估算与降级」，引用时必须一并注明。",
  "html_report": "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">\n<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">\n<title>出口市场报告：HS 870310 → MY</title><style>\nbody{font-family:-apple-system,\"Segoe UI\",\"PingFang SC\",\"Microsoft YaHei\",sans-serif;\ncolor:#1f2937;max-width:860px;margin:32px auto;padding:0 20px;line-height:1.6;background:#fff}\nh1{font-size:24px;margin:0 0 4px}h2{font-siz…（截断，完整 HTML 共 9744 字符）"
}
```
