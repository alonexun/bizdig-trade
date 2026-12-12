"""bizdig-trade MCP 工具注册层
============================
9 个确定性工具（bt_*），逻辑全部委托 tools/ 包已有函数，本层只做薄封装：
参数校验、中文可读返回结构、Comtrade 配额软限降级（degraded: true，不抛异常）。
平台不调用大模型，也不做联网检索：分析结论与实时信息由宿主 agent 负责。

底层委托关系：
  bt_hs_match      -> export_compute.match_hs_code / match_tariff / tariff_hs6_name
  bt_hs_browse     -> export_compute.browse_tariff
  bt_market_screen -> export_compute.pre_filter_markets / analyze_lifecycle_trend
  bt_trade_curves  -> export_compute.analyze_lifecycle_trend + comtrade_client.fetch_lifecycle_batch
                      （贸易数据按时期入库，见 tools/trade_store.py）
  bt_bilateral     -> comtrade_client.fetch_bilateral_from_china（结果入库）
  bt_industry_map  -> export_compute.match_hs_code / classify_industry /
                      cluster_counts.rank_cities / compute_cluster_stats
  bt_validate      -> export_compute.cross_validate / validate_merchants /
                      compute_confidence / classify_industry / match_industrial_parks
  bt_cbam          -> cbam.assess_cbam
  bt_report        -> report_builder（只读已入库数据，不触发拉取）
"""

from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as _TimeoutError
import functools
import os
import threading

import anyio
from mcp.types import ToolAnnotations

from metering import instrument, limits
from metering.instrument import instrument_tool
from tools import cbam, cluster_counts, comtrade_client, export_compute, report_builder, trade_store

# 贸易金额类返回的来源归属（机器可读）：数据无论缓存还是实时拉取，原始来源均为 UN Comtrade
_TRADE_SOURCE = "UN Comtrade Plus API（comtradeplus.un.org，联合国统计司 UNSD）"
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
# UN Comtrade 单个请求超时 45 秒且可能按候选年份多次请求，最坏一次拉取可达数分钟，
# 期间同一会话的后续工具调用都会排队而超时。因此拉取放在工作线程里，工具最多等待
# BIZDIG_FETCH_BUDGET_SEC 秒（默认 20，范围 5-120，非法值回退默认）；超时后拉取不中断，
# 继续在后台写入贸易数据库，下次调用直接读库。
_DEFAULT_FETCH_BUDGET_SEC = 20.0
_fetch_pool = ThreadPoolExecutor(max_workers=2)
_fetch_jobs: dict[tuple, Future] = {}
# 已扣拉取额度、尚未提交到线程池的拉取（_fetch_credit_gate 占位，_fetch_within_budget 提交时清除）
_fetch_reserved: set[tuple] = set()
# 可重入锁：_fetch_credit_gate 持锁期间还要调用 _job_in_flight
_fetch_jobs_lock = threading.RLock()


def get_fetch_budget() -> float:
    """等待上限（秒）：环境变量 BIZDIG_FETCH_BUDGET_SEC，默认 20，允许 5 到 120。"""
    try:
        value = int(os.environ.get("BIZDIG_FETCH_BUDGET_SEC", ""))
    except ValueError:
        return _DEFAULT_FETCH_BUDGET_SEC
    return float(value) if 5 <= value <= 120 else _DEFAULT_FETCH_BUDGET_SEC


def _fetch_within_budget(fetch, job_key: tuple, budget: float | None = None):
    """在工作线程执行 fetch，最多等待 budget 秒，返回 (是否完成, fetch 的返回值)。
    未完成表示仍在后台拉取；同一 job_key 进行中时不重复发起。"""
    with _fetch_jobs_lock:
        fut = _fetch_jobs.get(job_key)
        if job_key in _fetch_reserved or fut is None or fut.done():
            # 没有进行中的拉取，或 _fetch_credit_gate 已为这份数据扣过额度（占位）：由本次调用提交
            fut = _fetch_pool.submit(fetch)
            _fetch_jobs[job_key] = fut
            _fetch_reserved.discard(job_key)
    try:
        return True, fut.result(timeout=get_fetch_budget() if budget is None else budget)
    except _TimeoutError:
        return False, None


def _job_in_flight(job_key: tuple) -> bool:
    """同一数据的拉取是否进行中（含已扣额度、尚未提交到线程池的占位）。"""
    with _fetch_jobs_lock:
        fut = _fetch_jobs.get(job_key)
        return job_key in _fetch_reserved or (fut is not None and not fut.done())


def _slow_note() -> str:
    return (f"UN Comtrade 响应缓慢，本次已等待 {get_fetch_budget():.0f} 秒；拉取仍在后台进行，"
            "请稍后重试，届时将直接读取已入库的数据，不再消耗拉取额度")


def _fetch_credit_gate(tool_name: str, job_key: tuple) -> tuple[bool, dict]:
    """本次调用需要向 UN Comtrade 拉取未入库的数据：占用该密钥 1 次拉取额度。

    返回 (是否可以拉取, 拉取额度块)。同一数据的拉取已在后台进行时不重复占用额度。
    """
    identity = limits._identity(instrument.get_api_key())
    # 判断是否进行中、检查并扣除额度在同一把锁内完成：并发调用同一份数据时只有第一个
    # 扣额度，其余直接等待同一次拉取，不会重复扣除。拉取任务本身不在这里执行。
    with _fetch_jobs_lock:
        if _job_in_flight(job_key):
            return True, {"note": "同一数据的拉取正在进行，本次直接等待其结果，不重复消耗拉取额度"}
        allowed, used, limit = limits.check_fetch_quota(identity)
        if not allowed:
            return False, {
                "error": "fetch_quota_exceeded",
                "used_today": used, "daily_limit": limit, "reset": "UTC 0 点重置",
                "message": limits.fetch_exhausted_message(used, limit),
            }
        limits.consume_fetch_credit(identity, tool_name)
        # 占位：扣过额度后、拉取任务提交前，这份数据视为"拉取进行中"
        _fetch_reserved.add(job_key)
    return True, limits.fetch_quota_info(identity)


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
        - 关键词无效（规范化后为空）或超过 30 个字符（只按前 30 个字符匹配）时，
          返回中附"说明"给出提示；正常关键词的返回不含该字段。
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

    result = {"关键词": kw, "匹配数量": len(结果), "匹配结果": 结果, "建议": 建议}
    tariff_meta = _load_dict("cn_tariff").get("_meta") or {}
    if tariff_meta.get("built_at"):
        result["税则数据截至"] = tariff_meta["built_at"]   # 税则每年更新一次
    note = export_compute.keyword_match_note(kw)   # 关键词无效 / 过长时的提示，正常时为空
    if note:
        result["说明"] = note
    return result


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
        - "税则数据截至"为税则字典的构建日期（《中华人民共和国进出口税则》每年更新一次）。
    """
    result = browse_tariff(chapter, heading)
    tariff_meta = _load_dict("cn_tariff").get("_meta") or {}
    if tariff_meta.get("built_at"):
        result["税则数据截至"] = tariff_meta["built_at"]
    return result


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
              "进口规模_usd": null, "生命周期阶段": "unknown", "评分": 0.41}],
         "说明": "区域=东南亚（10 国）"}

    说明:
        - 评分（0-1，确定性公式）= 0.6*min(GDP/5万亿美元, 1)
          + 0.4*min(max(GDP增长率%,0)/5, 1)，按评分降序排列。
        - 进口规模取自本地缓存（UN Comtrade 拉取历史），尚未入库时为 null（不是 0）。
        - GDP 等宏观指标来自世界银行 WDI（data_as_of 以字典版本为准）；个别字典外国家
          的 GDP 为平台内置估算值，条目会带 gdp_is_estimate=true 标记。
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
    估算国 = 0
    for m in markets:
        gdp = m.get("gdp_usd", 0)
        if min_gdp is not None and gdp < min_gdp:
            continue
        profile = market_dict.get(m["country_code"], {})
        trend = profile.get("import_trend", {})
        hs_trend = trend.get(hs, {}) if isinstance(trend, dict) else {}
        增长 = m.get("gdp_growth_pct", 0) or 0
        评分 = round(0.6 * min(gdp / 5e12, 1) + 0.4 * min(max(增长, 0) / 5, 1), 3)
        年进口额 = hs_trend.get("annual_import_value")
        item = {
            "国家代码": m["country_code"],
            "国家": m.get("name_cn", m["country_code"]),
            "GDP_usd": gdp,
            "人均GDP_usd": m.get("gdp_per_capita_usd", 0),
            "GDP增长率_pct": 增长,
            # null = 该市场的贸易数据尚未入库（不是进口额为零）
            "进口规模_usd": round(年进口额, 2) if 年进口额 else None,
            "生命周期阶段": analyze_lifecycle_trend(m["country_code"], hs).get(
                "lifecycle_stage", "unknown"),
            "评分": 评分,
        }
        # 字典外国家的 GDP 为内置估算值（pre_filter_markets 的回退表），必须标注
        if m.get("gdp_is_estimate"):
            item["gdp_is_estimate"] = True
            估算国 += 1
        列表.append(item)
    列表.sort(key=lambda x: -x["评分"])

    说明 = "；".join(条件) if 条件 else "全市场 GDP 前 10"
    if 估算国:
        说明 += f"；{估算国} 个国家的 GDP 为平台内置估算值（gdp_is_estimate=true，非 WDI 统计）"
    if not 列表:
        说明 += "。当前筛选条件下无匹配市场，建议放宽区域或降低 GDP 门槛"
    return {"hs_code": hs, "市场数量": len(列表), "市场列表": 列表, "说明": 说明}


# ═══════════════════════════════════════════
#  3. 贸易双曲线
# ═══════════════════════════════════════════

def _clean_hs_code(hs_code: str) -> str:
    """去掉编码里的空白和点（"8507.60"、"8507 60" → "850760"）。"""
    return "".join((hs_code or "").split()).replace(".", "")


def _input_error(hs: str, cc: str) -> str:
    """拉取类工具的入参校验，合法时返回空串。

    编码（已去掉空白和点）必须是 4 到 10 位数字，国家必须是已支持的 ISO alpha-2 代码。
    校验先于任何可能扣除拉取额度的步骤：不合法时不扣额度、不发请求。
    """
    if not (4 <= len(hs) <= 10 and hs.isascii() and hs.isdigit()):
        return ("HS 编码无效：去掉空格和点后必须是 4 到 10 位数字（如 8507、850760），"
                "本次不消耗拉取额度")
    if cc not in ALPHA2_TO_NUMERIC:
        return f"未知国家代码 {cc}，请使用 ISO alpha-2 代码（如 US/VN/JP），本次不消耗拉取额度"
    return ""


def _stored_used_hs_code(hs: str, cc: str, years: list[str]) -> str:
    """库内目标国自华进口月度数据实际使用的编码。

    6 位编码在库内不足 4 个月时，按回退链改用 4 位 / 2 位编码的数据，此时返回值不同于
    请求的编码；库内没有可用的月度数据（如数据来自本地基线或旧版缓存）时返回请求的编码。
    """
    months, used = trade_store.monthly_read(trade_store.KIND_CC_IMPORT, hs, cc, years)
    return used if len(months) >= 4 else hs


def _request_failure_note(failures: int) -> str:
    """部分请求失败（已有数据可用）时追加到说明里的文字。"""
    return (f"有 {failures} 个请求失败，缺失的时期尚未入库；稍后重试只会补拉缺失的时期，"
            "并再消耗 1 次拉取额度（本次已扣除的拉取额度不退还）")


def _curves_payload(hs: str, cc: str, result: dict, source: str,
                   degraded: bool, note: str, used_hs_code: str | None = None) -> dict:
    季度 = result.get("quarterly_data", [])
    raw_cagr = _calc_growth_rate(季度) if len(季度) >= 8 else None
    cagr = round(raw_cagr, 4) if raw_cagr is not None else None
    used = used_hs_code or hs
    if used != hs:
        note += f"；库内没有 {len(hs)} 位编码的数据，实际使用 {len(used)} 位编码 {used} 的数据"
    payload = {
        "hs_code": hs,
        "国家代码": cc,
        "进口季度数据": 季度,
        "进口季度标签": result.get("quarterly_labels", []),
        "中国出口季度数据": result.get("china_export_quarterly", []),
        "中国出口季度标签": result.get("china_export_labels", []),
        "全球进口季度数据": result.get("global_quarterly_data", []),
        # 滚动 4 季同比（YoY）：（近4季和 − 上4季和）/ 上4季和。
        # 不是复利年化的 CAGR，v1.2.3 起由 "CAGR" 改名为 yoy_growth_rate 以免误读
        "yoy_growth_rate": cagr,
        "lifecycle_stage": result.get("lifecycle_stage", "unknown"),
        "data_source": source,
        "used_hs_code": used,
        "degraded": degraded,
        # 机器可读的数据日期/单位/来源：金额单位一律为美元；数据截至为库内最近核对时间
        "unit": "USD",
        "data_as_of": result.get("fetched_at", ""),
        "source": _TRADE_SOURCE,
        "说明": note + ("" if cagr is not None else
                        "；有效季度不足 8 期或上期合计为 0，同比增速不可得（null）"),
    }
    return payload


def _curves_unavailable(hs: str, cc: str, note: str) -> dict:
    return {
        "hs_code": hs,
        "国家代码": cc,
        "进口季度数据": [], "进口季度标签": [],
        "中国出口季度数据": [], "中国出口季度标签": [],
        "全球进口季度数据": [],
        "yoy_growth_rate": None,
        "lifecycle_stage": "unknown",
        "data_source": "unavailable",
        "degraded": True,
        "说明": note,
    }


def bt_trade_curves(hs_code: str, country: str) -> dict:
    """贸易双曲线：目标国自华进口 + 中国全球出口的季度趋势、滚动 4 季同比（YoY）与生命周期阶段。

    参数:
        hs_code: 4/6 位 HS 编码，如 "850760"（也可写 "8507.60"，空格和点会被去掉）。
        country: 目标国 ISO 3166-1 alpha-2 代码，如 "JP"、"US"、"VN"。

    返回示例:
        {"hs_code": "854330", "国家代码": "JP",
         "进口季度数据": [7223006.03, ...], "进口季度标签": ["2024Q1", ...],
         "中国出口季度数据": [...], "yoy_growth_rate": -0.12,
         "lifecycle_stage": "declining", "data_source": "cache",
         "used_hs_code": "854330",
         "unit": "USD", "data_as_of": "2026-12-05T12:47:26+00:00",
         "source": "UN Comtrade Plus API（comtradeplus.un.org，联合国统计司 UNSD）",
         "degraded": false, "说明": "数据来自平台已入库的贸易数据（0 次 API 调用，不消耗拉取额度）"}

    说明:
        - 贸易数据按时期长期入库：所需时期都已入库时直接读库（data_source="cache"，
          0 次 API 调用、不消耗拉取额度）；只拉取尚未入库的时期，以及超过 7 天未核对
          的最近两个时期（data_source="comtrade"，消耗该 API Key 1 次拉取额度）。
        - hs_code 去掉空格和点后必须是 4 到 10 位数字，country 必须是已支持的 ISO alpha-2
          代码；不合法时返回 degraded=true 与原因，不消耗拉取额度。
        - 候选年份内的各时期都已核对过（包括核对后确无数据的时期，核对结果 7 天内有效）
          时不拉取：返回 degraded=true、说明"候选年份内无该产品数据"，不消耗拉取额度。
        - 拉取额度用完时：已有入库数据则返回并标明 incomplete=true（数据未重新核对）；
          没有数据则返回 degraded=true、说明与联系方式。
        - 拉取中有请求失败时（已扣除的拉取额度不退还）：已有数据则返回并标明
          incomplete=true 与 request_failures（失败请求的个数）；没有数据则返回
          degraded=true 并说明是请求失败。稍后重试只补拉缺失的时期，并再消耗 1 次拉取额度。
        - 库内没有 6 位编码的数据、改用 4 位（或 2 位）编码的数据时，used_hs_code 给出
          实际使用的编码，并在"说明"中注明。
        - yoy_growth_rate 为进口季度序列的滚动 4 季同比：
          （近 4 季合计 − 上 4 季合计）/ 上 4 季合计（YoY，非复利年化的 CAGR），
          有效季度不足 8 期或上 4 季合计为 0 时为 null（不编造增长率）。
        - 金额单位一律为美元（unit=USD）；data_as_of 为库内该数据最近一次核对的 UTC 时间；
          source 为原始数据来源归属（UN Comtrade，无论缓存还是实时拉取）。
        - lifecycle_stage: growing（需求扩张）/ stable / declining / unknown。
        - 未配置 COMTRADE_API_KEY、触发每日配额软限（450 次）、响应超过等待上限时
          返回 degraded=true 与中文说明，不抛异常；拉取在后台继续，稍后重试即可读库。
    """
    hs = _clean_hs_code(hs_code)
    cc = (country or "").strip().upper()
    error = _input_error(hs, cc)
    if error:
        return _curves_unavailable(hs, cc, error)

    years = ComtradeFetcher._monthly_year_candidates()

    # 路径 A：数据已入库（或属于随服务分发的本地基线）→ 纯读库，0 次 API 调用
    result = analyze_lifecycle_trend(cc, hs)
    has_data = bool(result.get("quarterly_data")) and result.get("data_source") == "UNComtrade_API"
    in_store = (hs, cc) in set(trade_store.stored_pairs())
    needs_fetch = in_store and trade_store.curves_needs_fetch(hs, cc, years)
    if has_data and not needs_fetch:
        return _curves_payload(
            hs, cc, result, "cache", False,
            ("数据来自平台已入库的贸易数据" if in_store else "数据来自平台本地贸易基线")
            + "（0 次 API 调用，不消耗拉取额度）",
            _stored_used_hs_code(hs, cc, years))

    # 路径 B：有时期尚未入库（或近期数据需要核对）→ 需要向 UN Comtrade 拉取
    if trade_store.has_no_data(hs, cc, "curves"):
        return _curves_unavailable(
            hs, cc, "UN Comtrade 候选年份内无该产品数据（24 小时内不重复查询，之后可再试）")
    if not trade_store.curves_needs_fetch(hs, cc, years):
        # 各时期都已核对过（核对后确无数据的时期在库内保留 7 天）：没有任何时期需要拉取，
        # 不扣额度、不发请求
        return _curves_unavailable(
            hs, cc, "UN Comtrade 候选年份内无该产品数据（库内各时期已核对，核对结果 7 天内有效；"
                    "此次不消耗拉取额度）")
    fetcher = get_fetcher()
    if not fetcher.api_key:
        return _curves_unavailable(
            hs, cc, "未配置 COMTRADE_API_KEY，无法拉取 UN Comtrade 真实数据")
    if comtrade_client._daily_call_count >= ComtradeFetcher.DAILY_QUOTA_SOFT_LIMIT:
        return _curves_unavailable(
            hs, cc,
            f"今日 Comtrade 配额已达软限（{ComtradeFetcher.DAILY_QUOTA_SOFT_LIMIT} 次/日），"
            "本次拉取已降级跳过，请明日重试")
    allowed, fetch_quota = _fetch_credit_gate("bt_trade_curves", ("curves", hs, cc))
    if not allowed:
        if has_data:
            payload = _curves_payload(
                hs, cc, result, "cache", True,
                "库内数据已超过 7 天未核对，本次未能重新拉取：" + fetch_quota["message"],
                _stored_used_hs_code(hs, cc, years))
            payload["incomplete"] = True
            payload["fetch_quota"] = fetch_quota
            return payload
        payload = _curves_unavailable(hs, cc, fetch_quota["message"])
        payload["fetch_quota"] = fetch_quota
        return payload

    try:
        done, batch = _fetch_within_budget(
            lambda: fetcher.fetch_lifecycle_batch(hs, [cc]), ("curves", hs, cc))
    except QuotaExhausted:
        payload = _curves_unavailable(
            hs, cc, "Comtrade 每日配额已耗尽，本次拉取已降级跳过，不抛出异常")
        payload["fetch_quota"] = fetch_quota
        return payload
    # 拉取已在等待上限内完成时，返回值里带有失败请求的个数；仍在后台拉取时未知，按 0 处理
    failures = ((batch or {}).get("_stats") or {}).get("request_failures", 0)

    export_compute._loaded.pop("market_profiles", None)   # 叠加层需重新读库
    result = analyze_lifecycle_trend(cc, hs)
    if result.get("quarterly_data"):
        payload = _curves_payload(
            hs, cc, result, "comtrade", False,
            "本次向 UN Comtrade 拉取了尚未入库的数据（消耗 1 次拉取额度，数据已长期入库）",
            _stored_used_hs_code(hs, cc, years))
        if failures:
            payload["incomplete"] = True
            payload["request_failures"] = failures
            payload["说明"] += "；" + _request_failure_note(failures)
        if not done:
            # 等待上限内已拿到自华进口与中国出口序列，但全球进口、年度总额仍在后台拉取
            payload["incomplete"] = True
            payload["说明"] += "；全球进口与年度总额仍在后台拉取，稍后重试即可读全（不再消耗拉取额度）"
    elif not done:
        payload = _curves_unavailable(hs, cc, _slow_note())
    elif failures:
        # 没有取到可用数据且有请求失败：是请求失败，不是该产品无数据（库内不记"无数据"标记）
        payload = _curves_unavailable(
            hs, cc, f"本次向 UN Comtrade 的拉取有 {failures} 个请求失败，未能取得可用的贸易数据；"
                    "失败的时期尚未入库，稍后重试会再消耗 1 次拉取额度（本次已扣除的拉取额度不退还）")
        payload["request_failures"] = failures
    else:
        payload = _curves_unavailable(
            hs, cc, "UN Comtrade 候选年份内无该产品数据")
    payload["fetch_quota"] = fetch_quota
    return payload

# ═══════════════════════════════════════════
#  4. 双边贸易额
# ═══════════════════════════════════════════

def _bilateral_payload(hs: str, cc: str, value: float | None, year: str,
                       source: str, degraded: bool, note: str,
                       checked_at: str = "") -> dict:
    payload = {
        "hs_code": hs,
        "国家代码": cc,
        # 无数据时为 null 而不是 0：0 会被误读为"进口额为零"
        "目标国自华进口额_usd": value,
        "年度": year,
        "数据口径": "目标国报告自华进口（mirror：reporter=目标国, partner=156, flow=M）",
        "data_source": source,
        "unit": "USD",
        "data_as_of": checked_at,
        # 年度数据只按请求的编码查询和入库，不做编码回退，实际使用的编码即请求的编码
        "used_hs_code": hs,
        "degraded": degraded,
        "说明": note,
    }
    if value:
        payload["source"] = _TRADE_SOURCE
    return payload


def bt_bilateral(hs_code: str, country: str) -> dict:
    """双边贸易额：目标国自华年度进口额（镜像数据，比中国自报出口更完整可靠）。

    参数:
        hs_code: 4/6 位 HS 编码，如 "850760"（也可写 "8507.60"，空格和点会被去掉）。
        country: 目标国 ISO 3166-1 alpha-2 代码，如 "VN"、"US"。

    返回示例:
        {"hs_code": "850760", "国家代码": "VN",
         "目标国自华进口额_usd": 23980184.0, "年度": "2023",
         "数据口径": "目标国报告自华进口（mirror...）",
         "data_source": "cache", "used_hs_code": "850760", "degraded": false,
         "unit": "USD", "data_as_of": "2026-12-01T08:00:00+00:00",
         "source": "UN Comtrade Plus API（comtradeplus.un.org，联合国统计司 UNSD）", "说明": "..."}

    说明:
        - 年度数据自动按年份候选链回退（默认去年起向前 4 年），避开
          UN Comtrade 年度数据 12-18 个月的发布滞后。
        - 金额单位为美元（unit=USD）；data_as_of 为库内该年份最近一次核对的 UTC 时间；
          无数据时"目标国自华进口额_usd"为 null（不是 0，0 会被误读为"进口额为零"）。
        - 结果按年份长期入库：已入库时直接读库（data_source="cache"，不消耗拉取额度）；
          需要拉取缺失年份时消耗该 API Key 1 次拉取额度（data_source="comtrade"）。
        - hs_code 去掉空格和点后必须是 4 到 10 位数字，country 必须是已支持的 ISO alpha-2
          代码；不合法时返回 degraded=true 与原因，不消耗拉取额度。
        - 候选年份都已核对过（包括核对后确无数据的年份，核对结果 7 天内有效）时不拉取：
          返回 degraded=true、说明"候选链内无该产品数据"，不消耗拉取额度。
        - 拉取中有请求失败时（已扣除的拉取额度不退还）：已有数据则返回并标明
          incomplete=true 与 request_failures（失败请求的个数）；没有数据则返回
          degraded=true 并说明是请求失败。稍后重试只补拉缺失的年份，并再消耗 1 次拉取额度。
        - 拉取额度用完、未配置 COMTRADE_API_KEY、触发配额软限（450 次/日）或候选年份链
          内无数据时返回 degraded=true 与中文说明，不抛异常。
    """
    hs = _clean_hs_code(hs_code)
    cc = (country or "").strip().upper()
    error = _input_error(hs, cc)
    if error:
        return _bilateral_payload(hs, cc, None, "", "unavailable", True, error)

    years = ComtradeFetcher._annual_year_candidates()
    value, year = trade_store.annual_best(trade_store.KIND_BILATERAL, hs, cc, years)
    if value and not trade_store.bilateral_needs_fetch(hs, cc, years):
        return _bilateral_payload(
            hs, cc, round(value, 2), year, "cache", False,
            "数据来自平台已入库的贸易数据（0 次 API 调用，不消耗拉取额度）",
            checked_at=trade_store.annual_checked_at(trade_store.KIND_BILATERAL, hs, cc, year))

    if trade_store.has_no_data(hs, cc, "bilateral"):
        return _bilateral_payload(
            hs, cc, None, "", "unavailable", True,
            "UN Comtrade 年度候选链（近 4 年）内无该产品数据（24 小时内不重复查询，之后可再试）")
    if not trade_store.bilateral_needs_fetch(hs, cc, years):
        # 候选年份都已核对过（核对后确无数据的年份在库内保留 7 天）：没有年份需要拉取，
        # 不扣额度、不发请求
        return _bilateral_payload(
            hs, cc, None, "", "unavailable", True,
            "UN Comtrade 年度候选链（近 4 年）内无该产品数据（库内各年份已核对，核对结果 7 天内有效；"
            "此次不消耗拉取额度）")
    fetcher = get_fetcher()
    if not fetcher.api_key:
        return _bilateral_payload(
            hs, cc, None, "", "unavailable", True,
            "未配置 COMTRADE_API_KEY，无法拉取真实双边数据")
    if comtrade_client._daily_call_count >= ComtradeFetcher.DAILY_QUOTA_SOFT_LIMIT:
        return _bilateral_payload(
            hs, cc, None, "", "unavailable", True,
            f"今日 Comtrade 配额已达软限（{ComtradeFetcher.DAILY_QUOTA_SOFT_LIMIT} 次/日），"
            "本次拉取已降级跳过，请明日重试")

    allowed, fetch_quota = _fetch_credit_gate("bt_bilateral", ("bilateral", hs, cc))
    if not allowed:
        payload = _bilateral_payload(hs, cc, None, "", "unavailable", True,
                                     fetch_quota["message"])
        payload["fetch_quota"] = fetch_quota
        return payload

    try:
        done, result = _fetch_within_budget(
            lambda: fetcher.fetch_bilateral_from_china(hs, [cc]), ("bilateral", hs, cc))
    except QuotaExhausted:
        payload = _bilateral_payload(
            hs, cc, None, "", "unavailable", True,
            "Comtrade 每日配额已耗尽，本次拉取已降级跳过，不抛出异常")
        payload["fetch_quota"] = fetch_quota
        return payload
    if not done:
        return _bilateral_payload(
            hs, cc, None, "", "unavailable", True,
            f"UN Comtrade 响应缓慢，本次已等待 {get_fetch_budget():.0f} 秒，请稍后重试")
    entry = result.get(cc, {}) or {}
    failures = entry.get("request_failures", 0)
    if entry.get("data_source") == "UNComtrade_API":
        hit_year = entry.get("year", "")
        payload = _bilateral_payload(
            hs, cc, entry.get("import_value_usd", 0),
            hit_year, "comtrade", False,
            "镜像口径：目标国报告自华年度进口总额（本次向 UN Comtrade 拉取，消耗 1 次拉取额度，数据已长期入库）",
            checked_at=trade_store.annual_checked_at(trade_store.KIND_BILATERAL, hs, cc, hit_year))
        if failures:
            payload["incomplete"] = True
            payload["request_failures"] = failures
            payload["说明"] += "；" + _request_failure_note(failures)
        payload["fetch_quota"] = fetch_quota
        return payload
    if failures:
        # 没有取到数据且有请求失败：是请求失败，不是该产品无数据（库内不记"无数据"标记）
        payload = _bilateral_payload(
            hs, cc, None, "", "unavailable", True,
            f"本次向 UN Comtrade 的拉取有 {failures} 个请求失败，未能取得目标国自华年度进口额；"
            "失败的年份尚未入库，稍后重试会再消耗 1 次拉取额度（本次已扣除的拉取额度不退还）")
        payload["request_failures"] = failures
        return payload
    err = entry.get("error", "")
    note = "UN Comtrade 年度候选链（近 4 年）内无该产品数据"
    return _bilateral_payload(
        hs, cc, None, entry.get("year", ""), "unavailable", True,
        f"{note}：{err}" if err else note)

# ═══════════════════════════════════════════
#  5. 产业集群匹配
# ═══════════════════════════════════════════

_PARK_DETAIL_RANKS = 10      # 完整排名中附园区明细（名称/级别/简介）的城市名次数


def bt_industry_map(keyword: str, top_n: int | None = None) -> dict:
    """产业集群匹配：产品关键词 → 行业分类 + 该行业各城市的完整园区数排名。

    参数:
        keyword: 产品关键词（如 "锂电池"、"光伏"），也可传 HS 编码。
        top_n: 可选，只返回排名前 N 名的城市；不传则返回完整排名。

    返回示例:
        {"关键词": "锂电池", "HS匹配数量": 5,
         "主要行业": "电气机械和器材制造业", "行业章节": "XVI",
         "产业集群": [{"rank": 1, "cluster_city": "深圳", "cluster_province": "广东",
                      "park_count": 41, "city_lon": 114.06, "city_lat": 22.54,
                      "主要园区": [{"name": "...", "level": "国家级", "intro": "..."}],
                      "industry": "...", "confidence": "high"}],
         "集聚统计": {"total_parks": 123, "total_clusters": 5,
                      "top_province": "广东", "top_city": "深圳"},
         "建议": []}

    说明:
        - 排名来自园区明细汇总的"城市 × 行业"园区数字典（cluster_counts.json），
          按园区数降序；数据源为运营方自行整理的产业园明细，共 45,524 行，其中仅
          "产业"标签可归属行业的 9,354 个园区参与排名（另 36,167 行标签为"其他/空"，
          2 行无城市归属、1 行名称含联系方式在归类前被排除）。
        - "主要园区"只附在排名前 10 的城市上（名称、级别、简介摘要），其余城市为空列表；
          需要更少城市时用 top_n 限定。
        - 平台数据只含园区名称、级别、简介与城市坐标，**不含入驻企业和园区产品**：
          这些信息需要宿主 agent 在取得园区名称后自行联网检索，并逐条标注来源链接与日期。
        - 园区联系人姓名、电话等个人信息不通过工具返回。
        - 字典缺失时回退为每行业前 5 个城市，并在"说明"中提示需要同步字典；
          未识别出行业时返回"未知"行业 + 全国兜底集群与建议。
    """
    kw = (keyword or "").strip()
    hs_matches = match_hs_code(kw) if kw else []
    industry = classify_industry(hs_matches)
    industry_name = industry.get("primary_industry", "未知")

    ranking = None
    说明 = ""
    if industry_name != "未知":
        if cluster_counts.load_cluster_counts() is None:
            说明 = ("园区排名字典 cluster_counts.json 未部署，已回退为每行业前 5 个城市；"
                    "请同步该字典后重试")
        else:
            ranking = cluster_counts.rank_cities(industry_name, top_n)
            if ranking is None:
                说明 = f"园区排名字典中暂无「{industry_name}」的统计，已回退为行业主要集聚城市"

    # 园区数据的覆盖范围与构建日期（机器可读）：仅"产业"标签可归属行业的园区参与排名。
    # 账目恒等式：园区总数 = 参与排名 + 未归属行业 + 无城市归属 + 名称含联系方式已丢弃
    # （后两类在行业归类前即被排除）
    meta = (cluster_counts.load_cluster_counts() or {}).get("meta") or {}
    园区数据 = {}
    if meta:
        园区数据 = {
            "构建日期": meta.get("built_at", ""),
            "园区总数": meta.get("total_parks"),
            "参与排名园区数": meta.get("parks_mapped"),
            "未归属行业园区数": meta.get("parks_unmapped"),
            "无城市归属行数": meta.get("rows_without_city"),
            "名称含联系方式已丢弃行数": meta.get("rows_with_contact_in_name_dropped"),
            "口径": "园区总数 = 参与排名园区数 + 未归属行业园区数 + 无城市归属行数 + "
                    "名称含联系方式已丢弃行数；park_count 为城市内产业标签归属该行业的园区数，"
                    "仅参与排名园区计入各行业统计",
        }

    if ranking:
        parks = [{
            "rank": c.get("rank"),
            "cluster_city": c.get("city", ""),
            "cluster_province": c.get("province", ""),
            "park_count": c.get("park_count", 0),
            "city_lon": c.get("lon"),
            "city_lat": c.get("lat"),
            # 只返回园区名称、级别、简介（白名单），联系人等个人信息不透出；
            # 园区明细只给前 _PARK_DETAIL_RANKS 名，避免完整排名过大
            "主要园区": [
                {"name": p.get("name", ""), "level": p.get("level", ""),
                 "intro": p.get("intro", "")}
                for p in c.get("parks", [])
            ] if c.get("rank", 99) <= _PARK_DETAIL_RANKS else [],
            "industry": industry_name,
            "confidence": "high",
        } for c in ranking]
    else:
        parks = match_industrial_parks(kw, industry)
    stats = compute_cluster_stats(parks)

    建议 = []
    if not hs_matches or industry_name == "未知":
        建议 = ["未识别出行业，建议换用更通用的中文行业词或直接输入 HS 编码"]
    elif ranking:
        建议 = ["园区入驻企业、主导产品、龙头企业等信息不在平台数据中："
                "请用返回的园区名称和城市自行联网检索，并为每条信息标注来源链接与日期"]

    return {
        "关键词": kw,
        "HS匹配数量": len(hs_matches),
        "主要行业": industry_name,
        "行业章节": industry.get("section", ""),
        "产业集群": parks,
        "集聚统计": stats,
        "园区数据": 园区数据,
        "城市排名来源": "cluster_counts.json" if ranking else "industry_keywords.json（前 5 个城市）",
        "说明": 说明,
        "建议": 建议,
    }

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

# ═══════════════════════════════════════════
#  7. 欧盟碳关税
# ═══════════════════════════════════════════

def bt_cbam(hs_code: str, country: str, weight_tons: float | None = None,
            actual_intensity: float | None = None) -> dict:
    """欧盟碳关税（CBAM）测算：判断产品是否被覆盖，并计算碳关税成本。

    参数:
        hs_code: HS 编码（2/4/6 位，如 "7211"、"7208"），按 CN 编码最长前缀匹配覆盖清单。
        country: 目标国 ISO alpha-2 代码（如 "DE"、"FR"、"US"）。
        weight_tons: 可选，出口重量（吨）。传入后计算总成本。
        actual_intensity: 可选，产品实际排放强度（吨 CO2/吨产品）。传入后按实际值计算。

    返回示例:
        {"hs_code": "7211", "国家代码": "DE", "适用": true,
         "品类": "钢铁", "匹配编码": "7211",
         "默认排放值": {"direct": 1.2, "indirect": 0.3, "unit": "tCO2/t"},
         "排放值来源": "默认值", "碳价": {"price_eur_per_t": 65.0, "date": "2026-12-01"},
         "每吨成本区间_eur": [78.0, 97.5], "风险等级": "中",
         "政策版本": "2026Q4", "下次复核时间": "2027-01-01",
         "degraded": false, "说明": "..."}

    说明:
        - 目标国不在欧盟，或产品不在覆盖清单内 → 适用=false、风险等级="不适用"，并给出原因。
        - 碳证书价格每天更新一次；价格接口不可用时使用最近一次成功获取的价格并标明已过期。
        - 未传实际排放值时使用默认排放值（排放值来源="默认值"）：默认值按出口国（中国）取自
          欧盟委员会现行默认值表并含加成。传入实际排放强度后按实际值计算（排放值来源="实际值"）。
        - 每吨成本已扣除欧盟免费配额调整（"免费配额调整"块给出所用的年份、调整系数、基准值、
          每吨扣减量与调整前成本）：计费排放强度 = max(0, 排放强度 − 调整系数 × 修正系数 × 基准值）。
          仍**未扣除已在出口国支付的碳价**，该项需由进口商举证；风险等级按调整前的排放强度评定。
        - 政策版本与下次复核时间随季度复核更新。
        - 地缘与政策背景（各国对华贸易政策、其他国家的碳机制）由宿主 agent 联网检索并标注来源；
          涉及欧盟碳关税的成本结论以本工具结果为准。
    """
    return cbam.assess_cbam((hs_code or "").strip(), (country or "").strip().upper(),
                            weight_tons=weight_tons,
                            actual_intensity=actual_intensity)


# ═══════════════════════════════════════════
#  8. 出口市场报告
# ═══════════════════════════════════════════

def _fallback_cluster_ranking(hs: str, industry: dict) -> list:
    """园区排名字典缺失时的回退：行业主要集聚城市（前 5 个）。

    match_industrial_parks 的条目用 cluster_city / cluster_province 命名；这里统一成完整排名的
    字段名（city / province），报告的产业集群表按 city 取城市名。
    """
    return [{
        "rank": rank,
        "city": p.get("cluster_city", ""),
        "province": p.get("cluster_province", ""),
        "park_count": p.get("park_count", 0),
    } for rank, p in enumerate(match_industrial_parks(hs, industry), 1)]


def _cluster_ranking(hs: str, top_n: int | None) -> tuple[list, str]:
    """按 HS 编码取所属行业的城市园区排名；字典缺失时回退为前 5 个城市。"""
    industry = classify_industry(match_hs_code(hs))
    name = industry.get("primary_industry", "未知")
    if name == "未知" or cluster_counts.load_cluster_counts() is None:
        return _fallback_cluster_ranking(hs, industry), name
    ranking = cluster_counts.rank_cities(name, top_n)
    if ranking is None:
        return _fallback_cluster_ranking(hs, industry), name
    return [{
        "rank": c.get("rank"), "city": c.get("city", ""), "province": c.get("province", ""),
        "park_count": c.get("park_count", 0), "lon": c.get("lon"), "lat": c.get("lat"),
        "parks": [{"name": p.get("name", ""), "level": p.get("level", ""),
                   "intro": p.get("intro", "")} for p in c.get("parks", [])]
        if c.get("rank", 99) <= _PARK_DETAIL_RANKS else [],
    } for c in ranking], name


def bt_report(hs_code: str, country: str | None = None, region: str | None = None,
              top_n: int | None = None) -> dict:
    """出口市场报告：把已入库的贸易数据、碳关税结果、关键指标和产业集群排名汇成一份报告。

    参数:
        hs_code: HS 编码（如 "850760"）。
        country: 可选，目标国 ISO alpha-2 代码（如 "DE"）。传入时生成**单市场报告**。
        region: 可选区域（中文名如"东南亚"或区域代码）。不传 country 时生成**多市场对比报告**。
        top_n: 可选，产业集群排名返回前 N 名（不传则返回完整排名）。

    返回示例（单市场）:
        {"报告类型": "单市场", "hs_code": "850760", "国家代码": "DE",
         "图表数据": {"双曲线图": {"标签": ["2024Q1", ...],
                               "目标国自华进口": [...], "中国全球出口": [...]}},
         "双边贸易额": {"目标国自华进口额_usd": ..., "年度": "2025"},
         "碳关税": {"适用": true, "风险等级": "中", ...},
         "关键指标": [{"指标": "进口增长率", "数值": 0.12, "说明": "..."}],
         "产业集群排名": [{"rank": 1, "city": "深圳", "park_count": 41, ...}],
         "缺失数据": [{"项目": "...", "应先调用": "bt_bilateral"}],
         "html_report": "<!DOCTYPE html>...", "data_source": "cache", "degraded": false}

    说明:
        - 本工具**只读取平台已入库的数据**：不触发任何拉取、不消耗拉取额度、不调用 UN Comtrade。
        - 缺少的数据列在"缺失数据"里，并给出应先调用的工具（bt_trade_curves /
          bt_bilateral / bt_industry_map / bt_market_screen），补齐后再重新生成。
        - 关键指标（进口增长率、中国出口增长率、生命周期阶段、中国份额、双边额、
          碳关税成本、集群规模）是"关键成功要素"的依据：平台不调用大模型撰写结论，
          由宿主 agent 依据这些指标撰写，并写明每条结论引用了哪些指标。
        - html_report 为单文件 HTML（内联 SVG 图表与字段表，不依赖外网脚本和样式），
          可直接保存为 .html 文件后打开；其中的数值与"图表数据"完全一致。
    """
    hs = (hs_code or "").strip()
    cc = (country or "").strip().upper()
    years = ComtradeFetcher._monthly_year_candidates()
    annual_years = ComtradeFetcher._annual_year_candidates()
    clusters, industry_name = _cluster_ranking(hs, top_n)
    missing: list[dict] = []

    if cc:
        result = analyze_lifecycle_trend(cc, hs)
        has_curves = bool(result.get("quarterly_data")) and result.get("data_source") == "UNComtrade_API"
        imp_labels = result.get("quarterly_labels", [])
        exp_labels = result.get("china_export_labels", [])
        labels = sorted(set(imp_labels) | set(exp_labels))
        imp = dict(zip(imp_labels, result.get("quarterly_data", [])))
        exp = dict(zip(exp_labels, result.get("china_export_quarterly", [])))
        chart = {"双曲线图": {
            "标签": labels,
            "目标国自华进口": [imp.get(x) for x in labels],
            "中国全球出口": [exp.get(x) for x in labels],
            "数据截至": result.get("fetched_at", "") if has_curves else "",
        }}
        if not has_curves:
            chart["双曲线图"] = {"标签": [], "目标国自华进口": [], "中国全球出口": [], "数据截至": ""}
            missing.append({"项目": "贸易双曲线（目标国自华进口与中国出口的季度趋势）",
                            "应先调用": "bt_trade_curves"})

        bilateral_value, bilateral_year = trade_store.annual_best(
            trade_store.KIND_BILATERAL, hs, cc, annual_years)
        bilateral = None
        if bilateral_value:
            bilateral = {"目标国自华进口额_usd": round(bilateral_value, 2),
                         "年度": bilateral_year, "数据来源": "平台已入库数据"}
        else:
            missing.append({"项目": "目标国自华年度进口额", "应先调用": "bt_bilateral"})

        global_value, _ = trade_store.annual_best(
            trade_store.KIND_GLOBAL_ANNUAL, hs, cc, annual_years)
        if not global_value:
            missing.append({"项目": "目标国全球进口额（用于计算中国份额）",
                            "应先调用": "bt_trade_curves"})

        cbam_result = cbam.assess_cbam(hs, cc, fetch_price=False)

        indicators = [
            {"指标": "目标国自华进口增长率", "数值": result.get("import_growth_rate"),
             "说明": "近 4 季对上 4 季的同比变化" if has_curves else "贸易数据尚未入库"},
            {"指标": "中国全球出口增长率", "数值": result.get("china_export_growth_rate"),
             "说明": "近 4 季对上 4 季的同比变化" if has_curves else "贸易数据尚未入库"},
            {"指标": "生命周期阶段", "数值": result.get("lifecycle_stage") if has_curves else None,
             "说明": "growing=需求扩张 / stable / declining"},
            {"指标": "目标国自华进口额（美元）",
             "数值": bilateral["目标国自华进口额_usd"] if bilateral else None,
             "说明": f"{bilateral_year} 年，目标国报告口径" if bilateral else "尚未入库"},
            {"指标": "目标国全球进口额（美元）", "数值": global_value or None,
             "说明": "目标国自全球进口总额" if global_value else "尚未入库"},
            {"指标": "中国份额", "数值": (round(bilateral_value / global_value, 4)
                                 if bilateral_value and global_value else None),
             "说明": "目标国自华进口额 ÷ 目标国全球进口额"},
            {"指标": "碳关税每吨成本区间（欧元）",
             "数值": cbam_result.get("每吨成本区间_eur"),
             "说明": f"排放值来源：{cbam_result.get('排放值来源', '不适用')}；"
                     f"风险等级：{cbam_result.get('风险等级', '不适用')}"},
            {"指标": "产业集群规模（首位城市园区数）",
             "数值": clusters[0].get("park_count") if clusters else None,
             "说明": f"{industry_name}；排名城市数 {len(clusters)}"},
        ]
        title = f"出口市场报告：HS {hs} → {cc}"
        report_info = [f"HS 编码 {hs}", f"目标市场 {cc}", "数据来源：平台已入库数据"]
    else:
        screen = bt_market_screen(hs, region=region)
        markets = screen.get("市场列表", [])
        if not markets:
            missing.append({"项目": "候选市场（当前区域无匹配市场或数据未入库）",
                            "应先调用": "bt_market_screen"})
        chart = {"市场评分排名图": [{
            "国家": m["国家"], "国家代码": m["国家代码"], "评分": m["评分"],
            "进口规模_usd": m.get("进口规模_usd") or 0,
        } for m in markets]}
        bilateral = None
        cbam_result = None
        pending = [m["国家"] for m in markets if not m.get("进口规模_usd")]
        if pending:
            missing.append({"项目": f"{len(pending)} 个市场的贸易数据尚未入库：{'、'.join(pending)}",
                            "应先调用": "bt_trade_curves / bt_bilateral（逐国调用）"})
        indicators = [{
            "指标": "候选市场数", "数值": len(markets),
            "说明": screen.get("说明", ""),
        }]
        title = f"出口市场对比报告：HS {hs}" + (f"（{region}）" if region else "")

    if cluster_counts.load_cluster_counts() is None:
        missing.append({"项目": "产业集群完整排名（园区排名字典未部署，已回退为前 5 个城市）",
                        "应先调用": "同步 cluster_counts.json 后重试"})

    report = {
        "报告类型": "单市场" if cc else "多市场",
        "标题": title,
        "报告信息": [f"HS 编码 {hs}", f"目标市场 {cc}" if cc else f"区域 {region or '全部'}",
                    "生成方式：平台已入库数据，未调用大模型"],
        "hs_code": hs,
        "国家代码": cc or None,
        "区域": region,
        "主要行业": industry_name,
        "图表数据": chart,
        "双边贸易额": bilateral,
        "碳关税": cbam_result,
        "关键指标": indicators,
        "产业集群排名": clusters,
        "缺失数据": missing,
        "data_source": "cache",
        "degraded": False,
        "说明": "本报告只读取平台已入库的数据，未触发任何拉取、不消耗拉取额度。"
                "关键成功要素请由宿主 agent 依据「关键指标」撰写，并逐条写明引用了哪些指标。",
    }
    report["html_report"] = report_builder.build_html(report)
    return report


_BT_TOOLS = (
    bt_report,
    bt_cbam,
    bt_hs_match,
    bt_hs_browse,
    bt_market_screen,
    bt_trade_curves,
    bt_bilateral,
    bt_industry_map,
    bt_validate,
)


def _run_in_thread(fn):
    """把同步工具函数包装成"在工作线程里执行"的异步函数。

    MCP SDK 对同步工具函数不做线程调度，直接在事件循环里调用：工具等待 UN Comtrade
    或读写数据库期间，服务的其他请求只能排队。包装后等待发生在工作线程，事件循环
    保持响应。functools.wraps 保留函数名、文档、签名与类型注解，FastMCP 据此生成的
    工具定义与包装前完全一致。anyio 的工作线程会复制当前上下文，工具在线程里仍能读到
    中间件设置的 API Key（计量归因）。
    """
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        return await anyio.to_thread.run_sync(lambda: fn(*args, **kwargs))
    return wrapper


def register_all_tools(mcp_instance) -> list:
    """把 9 个 bt_ 工具注册到 FastMCP 实例，返回注册后的工具列表。

    包装链（外→内）: _run_in_thread → limit_tool → instrument_tool → 原函数
      - _run_in_thread: 工作线程调度，同步工具不再占用事件循环（见该函数说明）；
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
        # 全部工具只读：向 MCP 客户端声明 readOnlyHint（不修改任何用户环境/外部数据）
        registered.append(
            mcp_instance.tool(annotations=ToolAnnotations(readOnlyHint=True))(
                _run_in_thread(limits.limit_tool(instrument_tool(fn), fn.__name__))))
    return registered
