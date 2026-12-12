"""MCP Server 工具层测试
====================
用官方 SDK 的 in-memory 客户端（mcp.shared.memory）逐工具调用 bt_* 工具，
断言返回结构；网络相关全部 monkeypatch 模拟，不真实外呼、不消耗 Comtrade 配额。
真实 API 冒烟测试仅在配置 COMTRADE_API_KEY 时运行（skipif）。

覆盖:
  1. 服务器配置（name / host / port / streamable_http_path）
  2. 工具注册完整性（6 个 bt_* + docstring 描述非空）
  3. bt_hs_match：中文/显式编码/税则通道（燃料电池）/无税则字典回退/无匹配（空列表+建议）/
     无效关键词（规范化后为空，返回值附"说明"提示）/长关键词截断与耗时/常见关键词结果不回归
     bt_hs_browse：章节列表 → 品目列表 → HS6 子目逐层收窄
  4. bt_market_screen：默认/区域筛选/GDP 门槛空市场/未知区域
  5. bt_trade_curves：缓存命中 0 配额、实时拉取、软限降级、配额异常、无 key
  6. bt_bilateral：mock 成功、未知国家、软限降级、无 key
  7. bt_industry_map / bt_validate：结构与兜底
  8. API Key 中间件：未配置放行 / 配置后 401 / 有效 key 放行
"""
import json
import os
import time
from datetime import datetime, timezone

import anyio
import pytest

from mcp.shared.memory import create_connected_server_and_client_session

from server.main import mcp
from tools import comtrade_client, export_compute
from tools.comtrade_client import ALPHA2_TO_NUMERIC, ComtradeFetcher, QuotaExhausted


# ── 辅助：经 in-memory MCP 客户端调用工具 ──

def call_tool(name: str, args: dict) -> dict:
    """走完整 MCP 协议（in-memory transport）调用工具并解析 JSON 返回。"""

    async def _run():
        async with create_connected_server_and_client_session(mcp) as session:
            await session.initialize()
            result = await session.call_tool(name, args)
            assert result.isError is False, \
                f"工具 {name} 返回错误: {result.content[0].text if result.content else result}"
            return json.loads(result.content[0].text)

    return anyio.run(_run)


# ── 1. 服务器配置 ──

def test_server_config():
    """FastMCP 实例配置：名称、监听地址、端口（BIZDIG_PORT 默认 8800）、挂载路径 /mcp。"""
    assert mcp.name == "bizdig-trade"
    assert mcp.settings.host == "0.0.0.0"
    assert mcp.settings.port == 8800
    assert mcp.settings.streamable_http_path == "/mcp"


# ── 2. 工具注册 ──

def test_list_tools_registers_all_six():
    """6 个 bt_ 工具全部注册，且描述（docstring）非空——宿主 Agent 依赖描述传参。"""

    async def _run():
        async with create_connected_server_and_client_session(mcp) as session:
            await session.initialize()
            resp = await session.list_tools()
            return {t.name: t.description for t in resp.tools}

    tools = anyio.run(_run)
    expected = {"bt_hs_match", "bt_hs_browse", "bt_market_screen", "bt_trade_curves",
                "bt_bilateral", "bt_industry_map", "bt_validate"}
    assert expected.issubset(tools)
    for name, desc in tools.items():
        if name in expected:
            assert desc and len(desc.strip()) > 20, f"{name} 缺少中文 docstring"


def test_list_tools_declare_read_only():
    """全部 bt_ 工具声明 readOnlyHint=true 且不声明 destructive——宿主与验收器据此识别只读工具。"""

    async def _run():
        async with create_connected_server_and_client_session(mcp) as session:
            await session.initialize()
            resp = await session.list_tools()
            return {t.name: t.annotations for t in resp.tools}

    tools = anyio.run(_run)
    bt_tools = {n: a for n, a in tools.items() if n.startswith("bt_")}
    assert len(bt_tools) == 9
    for name, ann in bt_tools.items():
        assert ann is not None and ann.readOnlyHint is True, f"{name} 未声明 readOnlyHint"
        assert ann.destructiveHint is not True, f"{name} 不得声明 destructiveHint"


# ── 3. bt_hs_match ──

def test_bt_hs_match_chinese_keyword():
    r = call_tool("bt_hs_match", {"keyword": "锂电池"})
    assert r["匹配数量"] > 0
    first = r["匹配结果"][0]
    assert first["hs_code"]
    assert 0 <= first["置信度"] <= 0.99
    assert first["匹配通道"] in ("字面", "税则", "语义")
    assert r["建议"] == []


def test_bt_hs_match_tariff_channel_fuel_cell():
    """税则通道：俗称不在 HS 英文条文里（"燃料电池"），靠税则中文品名命中，且首选是商品本身而非其零件。"""
    r = call_tool("bt_hs_match", {"keyword": "燃料电池"})
    assert r["匹配数量"] > 0
    top = r["匹配结果"][0]
    assert top["匹配通道"] == "税则"
    assert top["匹配依据"].split("：", 1)[1].endswith("燃料电池")
    assert top["hs_code"] in {"850131", "850132", "850133", "850134", "850680"}
    assert "税则品名" in top
    assert top["置信等级"] in ("高", "中")
    assert all("燃料电池" in m.get("匹配依据", "") for m in r["匹配结果"] if m["匹配通道"] == "税则")


def test_bt_hs_match_tariff_channel_beats_weak_semantic():
    """"氢燃料电池"：税则品名命中的结果排在仅凭"电池"泛词命中的蓄电池废碎料之前。"""
    r = call_tool("bt_hs_match", {"keyword": "氢燃料电池"})
    assert r["匹配结果"][0]["匹配通道"] == "税则"


def test_bt_hs_match_without_tariff_dict(monkeypatch):
    """边界：税则字典缺失时不报错，退回原有字面/语义通道。"""
    from tools import export_compute
    monkeypatch.setitem(export_compute._loaded, "cn_tariff", {})
    r = call_tool("bt_hs_match", {"keyword": "锂电池"})
    assert r["匹配结果"][0]["hs_code"] == "850760"
    assert all(m["匹配通道"] != "税则" for m in r["匹配结果"])


def test_bt_hs_browse_narrows_by_level():
    """bt_hs_browse 逐层收窄：章节列表 → 某章品目 → 某品目下的 HS6 子目。"""
    chapters = call_tool("bt_hs_browse", {})
    assert {"章节": "85", "章名": "第八十五章 电机、电气设备及其零件；录音机及放声机、电视图像、声音的录制和重放设备及其零件、附件",
            "品目数": 48} in chapters["章节列表"]

    headings = call_tool("bt_hs_browse", {"chapter": "85"})
    assert {"品目": "8507", "品名": "蓄电池，包括隔板，不论是否矩形（包括正方形）：", "子目数": 7} in headings["品目列表"]

    subs = call_tool("bt_hs_browse", {"chapter": "第八十五章", "heading": "8507"})
    codes = [s["hs_code"] for s in subs["子目列表"]]
    assert "850760" in codes and all(c.startswith("8507") for c in codes)
    lithium = next(s for s in subs["子目列表"] if s["hs_code"] == "850760")
    assert "锂离子蓄电池" in lithium["税则号列品名"]

    bad = call_tool("bt_hs_browse", {"chapter": "84", "heading": "8507"})
    assert "不在第 84 章" in bad["说明"]
    unknown = call_tool("bt_hs_browse", {"chapter": "第九十九章"})
    assert "未找到章节" in unknown["说明"] and unknown["章节列表"]


def test_bt_hs_match_explicit_code_literal_channel():
    r = call_tool("bt_hs_match", {"keyword": "850760"})
    assert r["匹配结果"][0]["hs_code"] == "850760"
    assert r["匹配结果"][0]["匹配通道"] == "字面"


def test_bt_hs_match_no_match_returns_suggestions():
    """边界：无匹配 HS 时不报错，返回空列表 + 建议。"""
    r = call_tool("bt_hs_match", {"keyword": "xyzzyq不存在的词"})
    assert r["匹配数量"] == 0
    assert r["匹配结果"] == []
    assert len(r["建议"]) >= 3


def test_bt_hs_match_ignores_tariff_note_text():
    """税则的章节/子目注释不是品名："编码器"只出现在注释文字里，不能据此命中 831190。"""
    r = call_tool("bt_hs_match", {"keyword": "编码器"})
    assert all(m["hs_code"] != "831190" for m in r["匹配结果"])
    subs = call_tool("bt_hs_browse", {"chapter": "83", "heading": "8311"})["子目列表"]
    assert subs[-1]["hs_code"] == "831190" and subs[-1]["税则号列品名"] == ["其他"]


# ── 3b. bt_hs_match 边界：无效关键词 / 过长关键词 ──

LONG_KEYWORD = "用于新能源汽车动力电池系统的高能量密度锂离子电池单体及其配套电池管理系统与热管理系统及整车控制器和相关结构件总成"


def test_bt_hs_match_invalid_keyword_returns_no_match():
    """边界：规范化后为空的关键词（如只有全角逗号）无效 → 0 条匹配。
    修复前空串是所有税则品名的子串，会返回 20 个任意编码并标为高置信度。"""
    r = call_tool("bt_hs_match", {"keyword": "，，"})
    assert r["匹配数量"] == 0 and r["匹配结果"] == []
    assert export_compute.match_hs_code("，，") == []
    assert export_compute.match_tariff("，，") == []
    # 提示文案由计算层给出，并接入工具返回值的"说明"
    assert "无效" in export_compute.keyword_match_note("，，")
    assert r["说明"] == export_compute.keyword_match_note("，，")


def test_bt_hs_match_long_keyword_truncated_and_fast():
    """边界：超过 30 个字符的关键词只按前 30 个字符匹配；56 个字符的关键词应在 3 秒内返回。"""
    assert len(LONG_KEYWORD) == 56
    started = time.perf_counter()
    r = call_tool("bt_hs_match", {"keyword": LONG_KEYWORD})
    assert time.perf_counter() - started < 3
    assert r["匹配结果"] == call_tool("bt_hs_match", {"keyword": LONG_KEYWORD[:30]})["匹配结果"]
    assert export_compute.keyword_match_note(LONG_KEYWORD) == "关键词过长，已按前 30 个字符匹配"
    assert r["说明"] == "关键词过长，已按前 30 个字符匹配"


def test_bt_hs_match_common_keyword_results_unchanged():
    """常见关键词的匹配结果与关键词截断、打分优化上线前一致（编码与得分为上线前实测值）。"""
    golden = {
        "锂电池": [("850760", 15), ("851762", 13), ("840810", 11), ("840820", 11), ("850780", 11),
                 ("382499", 10), ("850650", 10)],
        "燃料电池": [("850680", 15), ("850131", 15), ("850134", 15)],
        "氢燃料电池": [("850680", 16), ("850131", 16), ("850134", 16)],
        "8507": [("8507", 20), ("850710", 15), ("850720", 15)],
        "编码器": [],
    }
    for keyword, expected in golden.items():
        r = call_tool("bt_hs_match", {"keyword": keyword})
        assert [(m["hs_code"], m["匹配得分"]) for m in r["匹配结果"]][:len(expected)] == expected
        # 没有提示时返回值保持不变：不含"说明"字段
        assert export_compute.keyword_match_note(keyword) == ""
        assert "说明" not in r


@pytest.mark.parametrize("keyword, name, expected", [
    ("", "锂离子蓄电池", 0),                       # 空关键词不计分
    ("锂电池", "锂电池", 18),                      # 完全一致
    ("燃料电池", "输出功率≤750瓦的燃料电池", 15),   # 品名包含关键词
    ("氢燃料电池", "燃料电池", 16),                # 品名大部分落在关键词里
    ("氢能", "氢", 14),
    ("锂电池", "锂离子蓄电池", 10),                # 各字按顺序出现
    ("锂电池组", "车用锂离子电池组", 16),           # 最长公共子串"电池组"覆盖 75%
    ("氢燃料电池", "燃料电池用碳电极片", 16),       # 最长公共子串"燃料电池"覆盖 80%
    ("锂电池组", "锂离子蓄电池", 0),                # 公共子串不足 75%，且不能按顺序取全
])
def test_tariff_name_score(keyword, name, expected):
    """税则品名打分规则（只检查达到计分下限的公共子串，结果与逐个枚举全部子串时相同）。"""
    assert export_compute._tariff_name_score(keyword, name) == expected


def _write_trade_cache(monkeypatch, hs: str, cc: str, fetched_at: str) -> None:
    """把一条旧版 JSON 缓存格式的序列写入贸易数据库（等价于旧缓存迁移后的状态）。"""
    from tools import export_compute, trade_store
    entry = {
        "quarterly_data": [10, 11, 12, 13, 20, 21, 22, 23],
        "quarterly_labels": ["2024Q1", "2024Q2", "2024Q3", "2024Q4",
                             "2025Q1", "2025Q2", "2025Q3", "2025Q4"],
        "data_source": "UNComtrade_API",
        "fetched_at": fetched_at,
    }
    trade_store.put_period(trade_store.KIND_LEGACY_IMPORT, hs, cc, "series",
                           entry, fetched_at)
    trade_store.put_period(
        trade_store.KIND_LEGACY_CN_EXPORT, hs, "", "series",
        {"quarterly_data": [100, 110, 120, 130, 200, 210, 220, 230],
         "quarterly_labels": entry["quarterly_labels"],
         "data_source": "UNComtrade_API", "fetched_at": fetched_at}, fetched_at)
    export_compute._loaded.pop("market_profiles", None)


def test_trade_curves_read_stored_data_without_fetch(monkeypatch):
    """已入库的贸易数据直接读库：0 次 API 调用，不再返回"无数据"，也不消耗拉取额度。"""
    from datetime import datetime, timezone
    from tools import export_compute
    _write_trade_cache(monkeypatch, "903180", "FR",
                       datetime.now(timezone.utc).isoformat())
    try:
        monkeypatch.setattr(comtrade_client.requests, "get", _boom_get)
        before = comtrade_client._daily_call_count
        r = call_tool("bt_trade_curves", {"hs_code": "903180", "country": "FR"})
        assert r["data_source"] == "cache" and r["degraded"] is False
        assert r["进口季度数据"] == [10, 11, 12, 13, 20, 21, 22, 23]
        assert r["中国出口季度数据"] == [100, 110, 120, 130, 200, 210, 220, 230]
        assert "fetch_quota" not in r          # 只读已入库数据，不占用拉取额度
        assert comtrade_client._daily_call_count == before
    finally:
        export_compute._loaded.pop("market_profiles", None)


def test_trade_curves_stale_data_needs_recheck(monkeypatch):
    """库内数据超过 7 天未核对：下次查询需要重新拉取（会占用 1 次拉取额度）。"""
    from datetime import datetime, timedelta, timezone
    from tools import trade_store
    _write_trade_cache(monkeypatch, "903180", "FR",
                       (datetime.now(timezone.utc) - timedelta(days=8)).isoformat())
    years = ComtradeFetcher._monthly_year_candidates()
    assert trade_store.curves_needs_fetch("903180", "FR", years) is True

def test_bt_trade_curves_slow_comtrade_returns_within_budget(monkeypatch):
    """Comtrade 响应缓慢时，工具在时间预算内返回降级结果，不把会话拖到超时。"""
    import time
    import server.tools_register as reg

    def slow_batch(self, hs, ccs):
        time.sleep(1.5)
        return {}

    monkeypatch.setattr(ComtradeFetcher, "fetch_lifecycle_batch", slow_batch)
    monkeypatch.setattr(reg, "get_fetch_budget", lambda: 0.3)
    _set_fetcher_key(monkeypatch)
    started = time.time()
    r = call_tool("bt_trade_curves", {"hs_code": "850760", "country": "US"})
    assert time.time() - started < 1.2
    assert r["degraded"] is True and "响应缓慢" in r["说明"]
    reg._fetch_jobs[("curves", "850760", "US")].result(timeout=5)  # 等后台拉取线程结束


# ── 4. bt_market_screen ──

def test_bt_market_screen_default():
    r = call_tool("bt_market_screen", {"hs_code": "850760"})
    assert r["市场数量"] >= 5
    first = r["市场列表"][0]
    for key in ("国家代码", "国家", "GDP_usd", "进口规模_usd", "评分"):
        assert key in first
    assert all(0 <= m["评分"] <= 1 for m in r["市场列表"])
    # 按评分降序
    scores = [m["评分"] for m in r["市场列表"]]
    assert scores == sorted(scores, reverse=True)


def test_bt_market_screen_region_filter():
    """区域筛选：中文名与区域代码等价，仅返回该区域国家。"""
    for region in ("东南亚", "southeast_asia"):
        r = call_tool("bt_market_screen", {"hs_code": "850760", "region": region})
        whitelist = {"VN", "SG", "MY", "TH", "ID", "PH", "MM", "KH", "LA", "BN"}
        assert r["市场数量"] >= 5
        assert all(m["国家代码"] in whitelist for m in r["市场列表"])


def test_bt_market_screen_min_gdp_empty():
    """边界：GDP 门槛过高 → 空市场列表 + 放宽建议，不报错。"""
    r = call_tool("bt_market_screen", {"hs_code": "850760", "min_gdp": 1e15})
    assert r["市场数量"] == 0
    assert r["市场列表"] == []
    assert "放宽" in r["说明"]


def test_bt_market_screen_unknown_region():
    r = call_tool("bt_market_screen", {"hs_code": "850760", "region": "火星"})
    assert r["市场数量"] == 0
    assert "可用区域" in r["说明"]


# ── 5. bt_trade_curves ──

def _today_str():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _set_fetcher_key(monkeypatch):
    fetcher = comtrade_client.get_fetcher()
    monkeypatch.setattr(fetcher, "api_key", "test-key")
    return fetcher


def _boom_get(*args, **kwargs):
    raise AssertionError("不应发生真实 HTTP 外呼（requests.get 被调用）")


def test_bt_trade_curves_cache_hit_no_quota(monkeypatch):
    """缓存命中路径：JP/854330 走本地缓存，0 次 API 调用、不消耗配额。"""
    monkeypatch.setattr(comtrade_client.requests, "get", _boom_get)
    before = comtrade_client._daily_call_count

    r = call_tool("bt_trade_curves", {"hs_code": "854330", "country": "JP"})

    assert r["data_source"] == "cache"
    assert r["degraded"] is False
    assert len(r["进口季度数据"]) > 0
    assert r["lifecycle_stage"] in ("growing", "stable", "declining", "unknown")
    assert "不消耗" in r["说明"]
    # 配额计数不变：缓存路径 0 次 API 调用
    assert comtrade_client._daily_call_count == before


def test_bt_trade_curves_comtrade_fetch(monkeypatch):
    """缓存未命中 → 实时拉取路径：fetch_lifecycle_batch 被调用一次，data_source=comtrade。"""
    import server.tools_register as reg

    calls = {"analyze": 0, "batch": 0}

    def fake_analyze(cc, hs):
        calls["analyze"] += 1
        if calls["analyze"] == 1:
            return {"quarterly_data": [], "data_source": "unavailable"}
        return {
            "quarterly_data": [100, 110, 120, 130, 200, 210, 220, 230],
            "quarterly_labels": ["2024Q1", "2024Q2", "2024Q3", "2024Q4",
                                 "2025Q1", "2025Q2", "2025Q3", "2025Q4"],
            "china_export_quarterly": [1000, 1100, 1200, 1300,
                                        1400, 1500, 1600, 1700],
            "lifecycle_stage": "growing",
            "import_growth_rate": 0.87,
        }

    def fake_batch(self, hs, ccs):
        calls["batch"] += 1
        return {}

    monkeypatch.setattr(reg, "analyze_lifecycle_trend", fake_analyze)
    monkeypatch.setattr(ComtradeFetcher, "fetch_lifecycle_batch", fake_batch)
    _set_fetcher_key(monkeypatch)

    r = call_tool("bt_trade_curves", {"hs_code": "850760", "country": "US"})

    assert calls["batch"] == 1
    assert r["data_source"] == "comtrade"
    assert r["degraded"] is False
    assert len(r["进口季度数据"]) == 8
    # yoy_growth_rate = (近4季和-上4季和)/上4季和 = (860-460)/460（滚动 4 季同比，非 CAGR）
    assert abs(r["yoy_growth_rate"] - round((860 - 460) / 460, 4)) < 1e-9
    assert "CAGR" not in r
    assert r["lifecycle_stage"] == "growing"
    # 机器可读的数据日期/单位/来源（评审要求：不能让示例或估计值冒充实际统计结果）
    assert r["unit"] == "USD"
    assert r["source"].startswith("UN Comtrade")
    assert "data_as_of" in r


def test_bt_trade_curves_soft_limit_degraded(monkeypatch):
    """软限降级（450 次/日）：返回 degraded=true + 中文说明，不外呼、不抛异常。"""
    def fake_batch(self, hs, ccs):
        raise AssertionError("软限触发时不应调用 fetch_lifecycle_batch")

    monkeypatch.setattr(ComtradeFetcher, "fetch_lifecycle_batch", fake_batch)
    monkeypatch.setattr(comtrade_client, "_daily_call_count",
                       ComtradeFetcher.DAILY_QUOTA_SOFT_LIMIT)
    monkeypatch.setattr(comtrade_client, "_daily_date", _today_str())
    _set_fetcher_key(monkeypatch)

    # US/850760 本地缓存未命中（US 的 import_trend 为空）→ 走 API 前置检查
    r = call_tool("bt_trade_curves", {"hs_code": "850760", "country": "US"})

    assert r["data_source"] == "unavailable"
    assert r["degraded"] is True
    assert "配额" in r["说明"]
    assert r["yoy_growth_rate"] is None


def test_bt_trade_curves_quota_exhausted_exception(monkeypatch):
    """配额中途耗尽（QuotaExhausted）被工具层捕获为降级 dict，不向上抛异常。"""

    def fake_batch(self, hs, ccs):
        raise QuotaExhausted("Daily quota soft limit: 450")

    monkeypatch.setattr(ComtradeFetcher, "fetch_lifecycle_batch", fake_batch)
    monkeypatch.setattr(comtrade_client, "_daily_call_count", 0)
    monkeypatch.setattr(comtrade_client, "_daily_date", _today_str())
    _set_fetcher_key(monkeypatch)

    r = call_tool("bt_trade_curves", {"hs_code": "850760", "country": "US"})

    assert r["degraded"] is True
    assert r["data_source"] == "unavailable"
    assert "配额" in r["说明"]


def test_bt_trade_curves_no_api_key():
    """无 COMTRADE_API_KEY：降级返回中文说明，不外呼。"""
    fetcher = comtrade_client.get_fetcher()
    # 不 monkeypatch api_key —— 复位为创建时的空 key（环境未配置时）
    assert fetcher.api_key == ""

    r = call_tool("bt_trade_curves", {"hs_code": "850760", "country": "US"})

    assert r["degraded"] is True
    assert "COMTRADE_API_KEY" in r["说明"]


# ── 6. bt_bilateral ──

def test_bt_bilateral_mock_success(monkeypatch):
    """mock Comtrade 返回：结构化双边数据 + degraded=false。"""

    def fake_fetch(self, hs_code, country_codes, year=""):
        return {cc: {"import_value_usd": 23980184.0, "year": "2023",
                     "data_source": "UNComtrade_API", "cached": False}
                for cc in country_codes}

    monkeypatch.setattr(
        ComtradeFetcher, "fetch_bilateral_from_china", fake_fetch)
    monkeypatch.setattr(comtrade_client.requests, "get", _boom_get)
    _set_fetcher_key(monkeypatch)

    r = call_tool("bt_bilateral", {"hs_code": "850760", "country": "VN"})

    assert r["目标国自华进口额_usd"] == 23980184.0
    assert r["年度"] == "2023"
    assert r["data_source"] == "comtrade"
    assert r["degraded"] is False
    assert "mirror" in r["数据口径"]
    assert r["unit"] == "USD" and r["source"].startswith("UN Comtrade")
    assert "data_as_of" in r


def test_bt_bilateral_unknown_country():
    """边界：未知国家代码 → 降级 dict + 说明，不报错。"""
    r = call_tool("bt_bilateral", {"hs_code": "850760", "country": "XX"})
    assert "XX" not in ALPHA2_TO_NUMERIC
    assert r["degraded"] is True
    assert r["目标国自华进口额_usd"] is None
    assert "未知国家代码" in r["说明"]


def test_bt_bilateral_soft_limit_degraded(monkeypatch):
    def fake_fetch(self, hs_code, country_codes, year=""):
        raise AssertionError("软限触发时不应调用 fetch_bilateral_from_china")

    monkeypatch.setattr(
        ComtradeFetcher, "fetch_bilateral_from_china", fake_fetch)
    monkeypatch.setattr(comtrade_client, "_daily_call_count",
                       ComtradeFetcher.DAILY_QUOTA_SOFT_LIMIT)
    monkeypatch.setattr(comtrade_client, "_daily_date", _today_str())
    _set_fetcher_key(monkeypatch)

    r = call_tool("bt_bilateral", {"hs_code": "850760", "country": "VN"})

    assert r["degraded"] is True
    assert "配额" in r["说明"]


def test_bt_bilateral_no_api_key():
    fetcher = comtrade_client.get_fetcher()
    assert fetcher.api_key == ""

    r = call_tool("bt_bilateral", {"hs_code": "850760", "country": "VN"})

    assert r["degraded"] is True
    assert "COMTRADE_API_KEY" in r["说明"]
    assert r["目标国自华进口额_usd"] is None


# ── 7. bt_industry_map / bt_validate ──

def test_bt_industry_map_keyword():
    r = call_tool("bt_industry_map", {"keyword": "锂电池"})
    assert r["HS匹配数量"] > 0
    assert r["主要行业"] and r["主要行业"] != "未知"
    assert isinstance(r["产业集群"], list)
    assert "total_parks" in r["集聚统计"]
    if r["城市排名来源"] == "cluster_counts.json":
        # 园区排名字典已部署：返回完整排名，并提示入驻企业需由宿主 agent 联网检索
        assert any("联网检索" in s for s in r["建议"])
    else:
        assert r["建议"] == []


def test_bt_industry_map_unknown_fallback():
    """边界：无法识别的关键词 → 行业'未知' + 全国兜底集群 + 建议。"""
    r = call_tool("bt_industry_map", {"keyword": "xyzzyq"})
    assert r["主要行业"] == "未知"
    assert r["产业集群"][0]["cluster_city"] == "全国"
    assert len(r["建议"]) >= 1


def test_bt_validate_structure():
    metrics = {
        "industry_clusters": [{"city": "深圳"}, {"city": "不存在的城市ABC"}],
        "merchants": [{"name": "宁德时代"}, {"name": "x"}],
    }
    r = call_tool("bt_validate", {
        "hs_code": "850760", "country": "JP", "metrics": metrics})

    assert r["交叉验证"]["total_ai"] == 2
    assert r["交叉验证"]["validation"] in ("ok", "low_match")
    assert r["商家验证"]["valid_count"] == 1  # "x" 过短被标记 invalid
    assert 0 <= r["综合置信度"]["score"] <= 1
    assert r["综合置信度"]["level"] in ("high", "medium", "low")
    # JP 本地缓存仅有 854330，850760 应为未命中（确定性）
    assert r["目标国贸易缓存命中"] is False


# ── 8. API Key 中间件 ──

def test_api_key_middleware(monkeypatch):
    """X-API-Key 中间件：未配置全放行；配置后无效 key 401、有效 key 放行。"""
    from starlette.testclient import TestClient

    app = mcp.streamable_http_app()
    init_body = {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                   "clientInfo": {"name": "test", "version": "1.0"}},
    }
    accept = {"Accept": "application/json, text/event-stream"}

    with TestClient(app) as client:
        # 1) BIZDIG_API_KEYS 未配置 → 全放行（不应 401）
        monkeypatch.delenv("BIZDIG_API_KEYS", raising=False)
        r1 = client.post("/mcp", json=init_body, headers=accept)
        assert r1.status_code != 401

        # 2) 配置后无 key / 错误 key → 401 + JSON 错误说明
        monkeypatch.setenv("BIZDIG_API_KEYS", "key-1, key-2")
        r2 = client.post("/mcp", json=init_body, headers=accept)
        assert r2.status_code == 401
        assert "X-API-Key" in r2.json()["message"]

        # 3) 有效 key（含空格 trim）→ 放行
        r3 = client.post("/mcp", json=init_body,
                         headers={**accept, "X-API-Key": "key-2"})
        assert r3.status_code != 401


# ── 9. 真实 API 冒烟 ──
# 仅在 BIZDIG_REAL_API=1 且配置了 COMTRADE_API_KEY 时运行；real_api_budget 夹具先读取当日
# 已用额度（剩余不足 50 次则跳过），并把单次运行的真实接口调用限制在 20 次以内。

def test_bt_trade_curves_real_api_smoke(real_api_budget):
    r = call_tool("bt_trade_curves", {"hs_code": "850760", "country": "VN"})
    assert r["data_source"] in ("cache", "comtrade", "unavailable")
    assert "degraded" in r
    assert real_api_budget["n"] <= 20


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
