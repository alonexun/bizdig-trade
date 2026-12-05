"""bizdig-trade MCP 工具注册层
============================
7 个确定性工具（bt_*），逻辑全部委托 tools/ 包已有函数，本层只做薄封装：
参数校验、中文可读返回结构、Comtrade 配额软限降级（degraded: true，不抛异常）。

底层委托关系：
  bt_hs_match      -> export_compute.match_hs_code / match_tariff / tariff_hs6_name
  bt_hs_browse     -> export_compute.browse_tariff
  bt_market_screen -> export_compute.pre_filter_markets / analyze_lifecycle_trend
  bt_trade_curves  -> export_compute.analyze_lifecycle_trend + comtrade_client.fetch_lifecycle_batch
  bt_bilateral     -> comtrade_client.fetch_bilateral_from_china
  bt_industry_map  -> export_compute.match_hs_code / classify_industry /
                      match_industrial_parks / compute_cluster_stats
  bt_validate      -> export_compute.cross_validate / validate_merchants /
                      compute_confidence / classify_industry / match_industrial_parks
"""

from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as _TimeoutError
import threading

from metering.instrument import instrument_tool
from tools import comtrade_client
from tools.comtrade_client import (
    ALPHA2_TO_NUMERIC,
    ComtradeFetcher,
    QuotaExhausted,
    get_fetcher,
)
from tools.export_compute import (
    _calc_growth_rate,
    _load_dict,
    analyze_lifecycle_trend,
    browse_tariff,
    classify_industry,
    compute_cluster_stats,
    compute_confidence,
    cross_validate,
    match_hs_code,
    match_industrial_parks,
    pre_filter_markets,
    tariff_hs6_name,
    validate_merchants,
)


# ── Comtrade 拉取的时间预算 ──
# UN Comtrade 单个请求超时 45 秒且会按候选年份多次回退，最坏一次拉取可达数分钟，
# 期间同一会话的后续工具调用都会排队而超时。因此拉取放在工作线程里，工具最多等待
# FETCH_BUDGET_SEC 秒；超时后拉取不中断，继续在后台写入缓存，下次调用直接命中。
FETCH_BUDGET_SEC = 20
_fetch_pool = ThreadPoolExecutor(max_workers=2)
_fetch_jobs: dict[tuple, Future] = {}
_fetch_jobs_lock = threading.Lock()


def _fetch_within_budget(fetch, job_key: tuple, budget: float = FETCH_BUDGET_SEC):
    """在工作线程执行 fetch，最多等待 budget 秒，返回 (是否完成, fetch 的返回值)。
    未完成表示仍在后台拉取；同一 job_key 进行中时不重复发起。"""
    with _fetch_jobs_lock:
        fut = _fetch_jobs.get(job_key)
        if fut is None or fut.done():
            fut = _fetch_pool.submit(fetch)
            _fetch_jobs[job_key] = fut
    try:
        return True, fut.result(timeout=budget)
    except _TimeoutError:
        return False, None


_SLOW_NOTE = (f"UN Comtrade 响应缓慢，本次已等待 {FETCH_BUDGET_SEC} 秒；拉取仍在后台进行，"
              "请稍后重试，届时将直接读取本地缓存")


# ═══════════════════════════════════════════
#  1. HS 编码匹配
# ═══════════════════════════════════════════

def bt_hs_match(keyword: str) -> dict:
    """HS 编码匹配：中文/英文产品关键词 → HS 编码列表（字面 / 税则 / 语义三通道匹配）。

    参数:
        keyword: 产品关键词。支持中文（如"锂电池"、"燃料电池"）、英文（如
                 "lithium battery"），或直接输入 4/6 位 HS 编码（如
                 "8507"、"850760"）。

    返回示例:
        {"关键词": "锂电池", "匹配数量": 3, "匹配结果": [
             {"hs_code": "850760", "描述": "Lithium-ion accumulators",
              "税则品名": "铅酸蓄电池…；锂离子蓄电池", "章节": "第X类 机电设备",
              "置信度": 0.75, "置信等级": "高", "匹配通道": "税则",
              "匹配依据": "10位商品编号品名：锂离子蓄电池", "匹配得分": 15}],
         "建议": []}

    说明:
        - 匹配通道 "字面" = 输入中显式包含 HS 编码；"税则" = 关键词命中中国
          《进出口税则》的中文品名（税则号列品名或 10 位海关商品编号品名）；
          "语义" = 关键词词义匹配（中文经内置词表映射为英文检索词后子串匹配）。
        - 置信度 = min(0.99, 匹配得分/20)，纯确定性打分；置信等级：
          >=0.75 高 / >=0.5 中 / 其余 低。
        - 无匹配时不报错：匹配结果为空列表，并在"建议"中给出改写建议。
        - 仍无法确定时，调用 bt_hs_browse 按章节逐层查看税则品名。
    """
    kw = (keyword or "").strip()
    matches = match_hs_code(kw) if kw else []

    结果 = []
    for m in matches:
        source = str(m.get("source", ""))
        if source.startswith("explicit"):
            通道 = "字面"
        elif source == "tariff":
            通道 = "税则"
        else:
            通道 = "语义"
        得分 = m.get("score", 0)
        置信度 = round(min(0.99, 得分 / 20), 2)
        item = {
            "hs_code": m.get("hscode", ""),
            "描述": m.get("product_en", ""),
            "税则品名": tariff_hs6_name(m.get("hscode", "")),
            "章节": m.get("section_name_cn", ""),
            "置信度": 置信度,
            "置信等级": "高" if 置信度 >= 0.75 else ("中" if 置信度 >= 0.5 else "低"),
            "匹配通道": 通道,
            "匹配得分": 得分,
        }
        if 通道 == "税则":
            item["匹配依据"] = f"{m.get('cn_kind', '')}：{m.get('cn_name', '')}"
        结果.append(item)

    建议 = []
    if not 结果:
        建议 = [
            "未匹配到任何 HS 编码，建议：",
            "1) 换用更通用的中文行业词（如 锂电池→电池、光伏→太阳能）",
            "2) 使用英文产品关键词（如 lithium battery）",
            "3) 调用 bt_hs_browse 按章节逐层查看税则中文品名（先传章节如 85，再传品目如 8507）",
            "4) 直接输入 4 位或 6 位 HS 编码（如 8507 / 850760）",
        ]
    elif 结果[0]["置信度"] < 0.5:
        建议 = ["匹配置信度低：请核对各结果的“税则品名”，或调用 bt_hs_browse 按章节逐层查看税则品名后再确定编码"]

    return {"关键词": kw, "匹配数量": len(结果), "匹配结果": 结果, "建议": 建议}


def bt_hs_browse(chapter: str = "", heading: str | None = None) -> dict:
    """按层级浏览中国《进出口税则》中文品名，用于关键词未命中时由 Agent 逐层比对。

    参数:
        chapter: 章节标识，2 位章节码（如 "85"）或中文（如 "第八十五章"）。
                 为空时返回全部章节列表。
        heading: 可选，4 位品目号（如 "8507"）。不传时返回该章全部品目；
                 传入时返回该品目下各 HS6 子目的税则号列品名与 10 位商品编号品名。

    返回示例:
        {"章节": "85", "章名": "第八十五章 电机、电气设备…", "品目": "8507",
         "品名": "蓄电池，包括隔板…：", "子目列表": [
             {"hs_code": "850760", "品目条文": "蓄电池，包括隔板…：",
              "税则号列品名": ["锂离子蓄电池"], "10位商品编号品名": {"8507600010": "锂离子蓄电池"}}],
         "说明": "选定后把 hs_code 传给其他工具；拿不准时把品名展示给用户确认"}

    说明:
        - 典型用法：先不传参取章节列表 → 传 chapter 取品目列表 → 再传 heading
          取子目列表，逐层缩小范围，最后把选定的 hs_code 传给其他 bt_ 工具。
    """
    return browse_tariff(chapter, heading)


# ═══════════════════════════════════════════
#  2. 候选市场筛选
# ═══════════════════════════════════════════

def bt_market_screen(hs_code: str, region: str | None = None,
                      min_gdp: float | None = None) -> dict:
    """候选市场筛选：基于 WDI 宏观指标（GDP / 人均 GDP / 增长率）预筛选目标出口市场。

    参数:
        hs_code: 4/6 位 HS 编码（如 "850760"），用于关联本地缓存中的
                 目标国进口规模与生命周期阶段。
        region:  可选区域，支持中文名（"东南亚"）或区域代码
                 （"southeast_asia"）。为 None 时筛选全部市场。
        min_gdp: 可选最低 GDP 门槛（美元），如 1e12。为 None 时不过滤。

    返回示例:
        {"hs_code": "850760", "市场数量": 3, "市场列表": [
             {"国家代码": "VN", "国家": "越南", "GDP_usd": 4.3e11,
              "人均GDP_usd": 4300.0, "GDP增长率_pct": 5.0,
              "进口规模_usd": 0, "生命周期阶段": "unknown", "评分": 0.41}],
         "说明": "区域=东南亚（10 国）"}

    说明:
        - 评分（0-1，确定性公式）= 0.6*min(GDP/5万亿美元, 1)
          + 0.4*min(max(GDP增长率%,0)/5, 1)，按评分降序排列。
        - 进口规模取自本地缓存（UN Comtrade 拉取历史），无缓存时为 0。
        - 区域不存在或筛选条件过严时返回空市场列表与中文说明，不报错。
    """
    hs = (hs_code or "").strip()
    market_dict = _load_dict("market_profiles")
    regions_dict = _load_dict("market_regions")

    countries = None
    条件 = []
    if region:
        r = str(region).strip().lower()
        whitelist = None
        for entry in regions_dict.get("regions", []):
            if r == str(entry.get("code", "")).lower() or r == str(entry.get("name", "")).lower():
                whitelist = [c["code"] for c in entry.get("countries", [])]
                条件.append(f"区域={entry.get('name')}（{len(whitelist)} 国）")
                break
        if whitelist is None:
            可用区域 = "、".join(
                f"{e.get('name')}({e.get('code')})"
                for e in regions_dict.get("regions", [])
            )
            return {
                "hs_code": hs, "市场数量": 0, "市场列表": [],
                "说明": f"未找到区域 {region}。可用区域：{可用区域}",
            }
        countries = whitelist
    if min_gdp is not None:
        条件.append(f"最低GDP=${min_gdp:,.0f}")

    markets = pre_filter_markets([{"hscode": hs}], top_n=10, countries=countries)

    列表 = []
    for m in markets:
        gdp = m.get("gdp_usd", 0)
        if min_gdp is not None and gdp < min_gdp:
            continue
        profile = market_dict.get(m["country_code"], {})
        trend = profile.get("import_trend", {})
        hs_trend = trend.get(hs, {}) if isinstance(trend, dict) else {}
        增长 = m.get("gdp_growth_pct", 0) or 0
        评分 = round(0.6 * min(gdp / 5e12, 1) + 0.4 * min(max(增长, 0) / 5, 1), 3)
        列表.append({
            "国家代码": m["country_code"],
            "国家": m.get("name_cn", m["country_code"]),
            "GDP_usd": gdp,
            "人均GDP_usd": m.get("gdp_per_capita_usd", 0),
            "GDP增长率_pct": 增长,
            "进口规模_usd": hs_trend.get("annual_import_value") or 0,
            "生命周期阶段": analyze_lifecycle_trend(m["country_code"], hs).get(
                "lifecycle_stage", "unknown"),
            "评分": 评分,
        })
    列表.sort(key=lambda x: -x["评分"])

    说明 = "；".join(条件) if 条件 else "全市场 GDP 前 10"
    if not 列表:
        说明 += "。当前筛选条件下无匹配市场，建议放宽区域或降低 GDP 门槛"
    return {"hs_code": hs, "市场数量": len(列表), "市场列表": 列表, "说明": 说明}


# ═══════════════════════════════════════════
#  3. 贸易双曲线
# ═══════════════════════════════════════════

def _curves_payload(hs: str, cc: str, result: dict, source: str,
                   degraded: bool, note: str) -> dict:
    季度 = result.get("quarterly_data", [])
    cagr = round(_calc_growth_rate(季度), 4) if len(季度) >= 8 else None
    return {
        "hs_code": hs,
        "国家代码": cc,
        "进口季度数据": 季度,
        "进口季度标签": result.get("quarterly_labels", []),
        "中国出口季度数据": result.get("china_export_quarterly", []),
        "中国出口季度标签": result.get("china_export_labels", []),
        "全球进口季度数据": result.get("global_quarterly_data", []),
        "CAGR": cagr,
        "lifecycle_stage": result.get("lifecycle_stage", "unknown"),
        "data_source": source,
        "degraded": degraded,
        "说明": note + ("" if cagr is not None else "；有效季度不足 8 期，CAGR 不可得"),
    }


def _curves_unavailable(hs: str, cc: str, note: str) -> dict:
    return {
        "hs_code": hs,
        "国家代码": cc,
        "进口季度数据": [], "进口季度标签": [],
        "中国出口季度数据": [], "中国出口季度标签": [],
        "全球进口季度数据": [],
        "CAGR": None,
        "lifecycle_stage": "unknown",
        "data_source": "unavailable",
        "degraded": True,
        "说明": note,
    }


def bt_trade_curves(hs_code: str, country: str) -> dict:
    """贸易双曲线：目标国自华进口 + 中国全球出口的季度趋势、年化增长率（CAGR）与生命周期阶段。

    参数:
        hs_code: 4/6 位 HS 编码，如 "850760"。
        country: 目标国 ISO 3166-1 alpha-2 代码，如 "JP"、"US"、"VN"。

    返回示例:
        {"hs_code": "854330", "国家代码": "JP",
         "进口季度数据": [7223006.03, ...], "进口季度标签": ["2024Q1", ...],
         "中国出口季度数据": [...], "CAGR": -0.12,
         "lifecycle_stage": "declining", "data_source": "cache",
         "degraded": false, "说明": "本地缓存命中（0 次 API 调用，不消耗配额）"}

    说明:
        - data_source: "cache"=本地缓存命中（0 次 API 调用，不消耗 Comtrade
          配额）；"comtrade"=本次实时拉取 UN Comtrade；"unavailable"=无数据。
        - CAGR 为进口季度序列的年化增长率（近4季和 vs 上4季和，YoY 口径），
          有效季度不足 8 期时为 null。
        - lifecycle_stage: growing（需求扩张）/ stable / declining / unknown。
        - 未配置 COMTRADE_API_KEY 或触发每日配额软限（450 次）时返回
          degraded=true 与中文说明，不抛异常。
    """
    hs = (hs_code or "").strip()
    cc = (country or "").strip().upper()
    if not hs or not cc:
        return _curves_unavailable(hs, cc, "hs_code 与 country 均不能为空")

    # 路径 A：本地缓存命中（纯读 JSON，0 次 API 调用，不消耗配额）
    result = analyze_lifecycle_trend(cc, hs)
    if result.get("quarterly_data") and result.get("data_source") == "UNComtrade_API":
        return _curves_payload(hs, cc, result, "cache", False,
                               "本地缓存命中（0 次 API 调用，不消耗 Comtrade 配额）")

    # 路径 B：缓存未命中 → 需要 Comtrade API
    fetcher = get_fetcher()
    if not fetcher.api_key:
        return _curves_unavailable(
            hs, cc, "未配置 COMTRADE_API_KEY，无法拉取 UN Comtrade 真实数据")
    if comtrade_client._daily_call_count >= ComtradeFetcher.DAILY_QUOTA_SOFT_LIMIT:
        return _curves_unavailable(
            hs, cc,
            f"今日 Comtrade 配额已达软限（{ComtradeFetcher.DAILY_QUOTA_SOFT_LIMIT} 次/日），"
            "本次拉取已降级跳过，请改用已有缓存数据或明日重试")
    try:
        done, _ = _fetch_within_budget(
            lambda: fetcher.fetch_lifecycle_batch(hs, [cc]), ("curves", hs, cc),
            budget=FETCH_BUDGET_SEC)
    except QuotaExhausted:
        return _curves_unavailable(
            hs, cc, "Comtrade 每日配额已耗尽，本次拉取已降级跳过，不抛出异常")

    result = analyze_lifecycle_trend(cc, hs)
    if result.get("quarterly_data"):
        return _curves_payload(hs, cc, result, "comtrade", False,
                               "本次实时拉取 UN Comtrade（已消耗配额）")
    if not done:
        return _curves_unavailable(hs, cc, _SLOW_NOTE)
    return _curves_unavailable(
        hs, cc, "UN Comtrade 候选年份链（近 4 年）内无该产品数据")


# ═══════════════════════════════════════════
#  4. 双边贸易额
# ═══════════════════════════════════════════

def _bilateral_payload(hs: str, cc: str, value: float, year: str,
                       source: str, degraded: bool, note: str) -> dict:
    return {
        "hs_code": hs,
        "国家代码": cc,
        "目标国自华进口额_usd": value,
        "年度": year,
        "数据口径": "目标国报告自华进口（mirror：reporter=目标国, partner=156, flow=M）",
        "data_source": source,
        "degraded": degraded,
        "说明": note,
    }


def bt_bilateral(hs_code: str, country: str) -> dict:
    """双边贸易额：目标国自华年度进口额（镜像数据，比中国自报出口更完整可靠）。

    参数:
        hs_code: 4/6 位 HS 编码，如 "850760"。
        country: 目标国 ISO 3166-1 alpha-2 代码，如 "VN"、"US"。

    返回示例:
        {"hs_code": "850760", "国家代码": "VN",
         "目标国自华进口额_usd": 23980184.0, "年度": "2023",
         "数据口径": "目标国报告自华进口（mirror...）",
         "data_source": "comtrade", "degraded": false, "说明": "..."}

    说明:
        - 年度数据自动按年份候选链回退（默认去年起向前 4 年），避开
          UN Comtrade 年度数据 12-18 个月的发布滞后。
        - data_source: "comtrade"=实时拉取成功；"unavailable"=无数据/降级。
        - 未配置 COMTRADE_API_KEY、触发配额软限（450 次/日）或候选年份链
          内无数据时返回 degraded=true 与中文说明，不抛异常。
    """
    hs = (hs_code or "").strip()
    cc = (country or "").strip().upper()
    if cc not in ALPHA2_TO_NUMERIC:
        return _bilateral_payload(
            hs, cc, 0, "", "unavailable", True,
            f"未知国家代码 {cc}，请使用 ISO alpha-2 代码（如 US/VN/JP）")

    fetcher = get_fetcher()
    if not fetcher.api_key:
        return _bilateral_payload(
            hs, cc, 0, "", "unavailable", True,
            "未配置 COMTRADE_API_KEY，无法拉取真实双边数据")
    if comtrade_client._daily_call_count >= ComtradeFetcher.DAILY_QUOTA_SOFT_LIMIT:
        return _bilateral_payload(
            hs, cc, 0, "", "unavailable", True,
            f"今日 Comtrade 配额已达软限（{ComtradeFetcher.DAILY_QUOTA_SOFT_LIMIT} 次/日），"
            "本次拉取已降级跳过，请改用已有缓存数据或明日重试")

    done, result = _fetch_within_budget(
        lambda: fetcher.fetch_bilateral_from_china(hs, [cc]), ("bilateral", hs, cc),
        budget=FETCH_BUDGET_SEC)
    if not done:
        return _bilateral_payload(
            hs, cc, 0, "", "unavailable", True,
            f"UN Comtrade 响应缓慢，本次已等待 {FETCH_BUDGET_SEC} 秒，请稍后重试")
    entry = result.get(cc, {}) or {}
    if entry.get("data_source") == "UNComtrade_API":
        return _bilateral_payload(
            hs, cc, entry.get("import_value_usd", 0),
            entry.get("year", ""), "comtrade", False,
            "镜像口径：目标国报告自华年度进口总额")
    err = entry.get("error", "")
    note = "UN Comtrade 年度候选链（近 4 年）内无该产品数据"
    return _bilateral_payload(
        hs, cc, 0, entry.get("year", ""), "unavailable", True,
        f"{note}：{err}" if err else note)


# ═══════════════════════════════════════════
#  5. 产业集群匹配
# ═══════════════════════════════════════════

def bt_industry_map(keyword: str) -> dict:
    """产业集群匹配：产品关键词 → 行业分类 + 国内产业集群城市与集聚统计。

    参数:
        keyword: 产品关键词（如 "锂电池"、"光伏"），也可传 HS 编码。

    返回示例:
        {"关键词": "锂电池", "HS匹配数量": 5,
         "主要行业": "电气机械和器材制造业", "行业章节": "XVI",
         "产业集群": [{"cluster_city": "深圳", "cluster_province": "广东",
                      "park_count": 41, "industry": "...", "confidence": "medium"}],
         "集聚统计": {"total_parks": 123, "total_clusters": 5,
                      "top_province": "广东", "top_city": "深圳"},
         "建议": []}

    说明:
        - 数据源为本地 industry_keywords.json（HS2022 章节 + 产业园分布）。
        - 未识别出行业时返回"未知"行业 + 全国兜底集群（park_count=0）与建议。
    """
    kw = (keyword or "").strip()
    hs_matches = match_hs_code(kw) if kw else []
    industry = classify_industry(hs_matches)
    parks = match_industrial_parks(kw, industry)
    stats = compute_cluster_stats(parks)

    建议 = []
    if not hs_matches or industry.get("primary_industry") == "未知":
        建议 = ["未识别出行业，建议换用更通用的中文行业词或直接输入 HS 编码"]

    return {
        "关键词": kw,
        "HS匹配数量": len(hs_matches),
        "主要行业": industry.get("primary_industry", "未知"),
        "行业章节": industry.get("section", ""),
        "产业集群": parks,
        "集聚统计": stats,
        "建议": 建议,
    }


# ═══════════════════════════════════════════
#  6. 交叉验证 + 综合置信度
# ═══════════════════════════════════════════

def bt_validate(hs_code: str, country: str, metrics: dict) -> dict:
    """结果交叉验证：对 Agent 生成的分析指标做本地交叉验证并输出综合置信度评分。

    参数:
        hs_code: HS 编码（如 "850760"），用于定位本地产业集群做比对。
        country: 目标国 ISO alpha-2 代码（如 "JP"），用于检查本地贸易缓存覆盖。
        metrics: 待验证指标字典，支持字段（均可选）：
                 - industry_clusters: [{"city": "..."}] Agent 给出的产业集群城市
                 - merchants: [{"name": "..."}] Agent 给出的商家列表

    返回示例:
        {"hs_code": "850760", "国家代码": "JP", "匹配行业": "电气机械和器材制造业",
         "交叉验证": {"match_count": 1, "total_ai": 2, "total_local": 5,
                      "validation": "ok"},
         "商家验证": {"valid_count": 2, "total": 2, "flags": []},
         "综合置信度": {"score": 0.85, "level": "high"},
         "本地集群统计": {"total_parks": 123, ...},
         "目标国贸易缓存命中": true, "说明": "..."}

    说明:
        - 交叉验证 = Agent 集群城市 vs 本地产业集群城市（命中数与判定）。
        - 综合置信度 0-1：>=0.8 high / >=0.5 medium / 其余 low，
          由本地数据覆盖、交叉验证命中率、商家有效率加权得出（确定性）。
    """
    hs = (hs_code or "").strip()
    cc = (country or "").strip().upper()
    m = metrics if isinstance(metrics, dict) else {}

    hs_dict = _load_dict("hs_code_dict")
    entry = hs_dict.get(hs, {})
    hs_matches = [{
        "hscode": hs,
        "product_en": entry.get("product_en", ""),
        "section": entry.get("section", ""),
        "section_name_cn": entry.get("section_name_cn", ""),
        "score": 1,
    }]
    industry = classify_industry(hs_matches)
    parks = match_industrial_parks(hs, industry)
    stats = compute_cluster_stats(parks)

    cross = cross_validate(m, parks)
    merchant_check = validate_merchants(m.get("merchants") or [])
    confidence = compute_confidence(stats, cross, merchant_check)

    trend = analyze_lifecycle_trend(cc, hs) if cc else {}

    return {
        "hs_code": hs,
        "国家代码": cc,
        "匹配行业": industry.get("primary_industry", "未知"),
        "交叉验证": cross,
        "商家验证": merchant_check,
        "综合置信度": confidence,
        "本地集群统计": stats,
        "目标国贸易缓存命中": bool(trend.get("quarterly_data")),
        "说明": "交叉验证=Agent 集群城市 vs 本地产业集群城市；"
                "综合置信度 0-1（>=0.8 high / >=0.5 medium / 其余 low）",
    }


# ═══════════════════════════════════════════
#  注册入口
# ═══════════════════════════════════════════

_BT_TOOLS = (
    bt_hs_match,
    bt_hs_browse,
    bt_market_screen,
    bt_trade_curves,
    bt_bilateral,
    bt_industry_map,
    bt_validate,
)


def register_all_tools(mcp_instance) -> list:
    """把 7 个 bt_ 工具注册到 FastMCP 实例，返回注册后的工具列表。

    包装链（外→内）: limit_tool → instrument_tool → 原函数
      - limit_tool: 每 API Key 每日免费额度拦截（metering/limits.py），
        超限返回降级 dict 并补记 ok=0 调用；BIZDIG_DAILY_LIMIT_PER_KEY<=0
        时只透传不拦截；
      - instrument_tool: 计量（observe-only），每次调用往 metering.call_log
        记一行（ts/api_key/工具名/耗时/cache_hit/comtrade_calls/ok/err），
        计量异常被吞掉，绝不影响工具本身。
    注册前向 docstring 注入免费额度说明（Agent 使用前提示）。
    """
    from metering import limits

    registered = []
    for fn in _BT_TOOLS:
        limits.apply_quota_doc(fn)
        registered.append(
            mcp_instance.tool()(
                limits.limit_tool(instrument_tool(fn), fn.__name__)))
    return registered
