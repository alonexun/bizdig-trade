"""贸易数据永久存储（tools/trade_store.py）与拉取额度（未命中收费）测试
====================================================================
全部使用临时数据库与假的拉取函数，不发起任何真实外部请求、不消耗每日额度。

覆盖:
  1. 按时期入库：只补拉缺失时期、最近两个时期超过 7 天未核对时重新拉取
  2. 旧版 JSON 缓存迁移：数据不丢失、文件改名停用、重复执行不重复导入
  3. 无数据记录 24 小时内不重复查询，24 小时后恢复
  4. 拉取额度：读库不消耗、触发拉取消耗、用完后的两种返回、单独调高
  5. 扣额度前的判断与请求失败的表述：入参校验、各时期已核对的无数据组合不再扣额度、
     上游额度耗尽、部分 / 全部请求失败、6 位编码回退到 4 位编码
  6. 等待上限 BIZDIG_FETCH_BUDGET_SEC：默认值、自定义值、非法值
  7. 统计：工具耗时（最大 / 95 分位 / 超过 5 秒）与拉取额度用完的用户
  8. 多线程：并发读写时期数据不报 database is locked；当日调用计数并发自增仍准确
"""
import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import anyio
import pytest

from metering import gen_key, instrument, limits, stats, store
from server.main import mcp
from tools import comtrade_client, trade_store
from tools.comtrade_client import ComtradeFetcher, QuotaExhausted

HS, CC = "850760", "US"          # US/850760 不在静态基线数据里
YEARS = ComtradeFetcher._monthly_year_candidates()
ANNUAL_YEARS = ComtradeFetcher._annual_year_candidates()


def call_tool(name: str, args: dict) -> dict:
    async def _run():
        from mcp.shared.memory import create_connected_server_and_client_session
        async with create_connected_server_and_client_session(mcp) as session:
            await session.initialize()
            result = await session.call_tool(name, args)
            assert result.isError is False, result.content[0].text if result.content else result
            return json.loads(result.content[0].text)

    return anyio.run(_run)


def _iso(days_ago: float = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat(timespec="seconds")


def _store_months(kind: str, hs: str, country: str, years=YEARS, days_ago: float = 0) -> None:
    for year in years:
        trade_store.put_period(kind, hs, country, year,
                               {"months": {f"{year}{m:02d}": 100.0 + m for m in range(1, 13)}},
                               checked_at=_iso(days_ago))


def _store_full(hs: str = HS, cc: str = CC) -> None:
    """把一次完整拉取会写入的全部时期放进库（月度三组 + 全球年度）。"""
    _store_months(trade_store.KIND_CN_EXPORT, hs, "")
    _store_months(trade_store.KIND_CC_IMPORT, hs, cc)
    _store_months(trade_store.KIND_GLOBAL_IMPORT, hs, cc)
    for year in ANNUAL_YEARS:
        trade_store.put_period(trade_store.KIND_GLOBAL_ANNUAL, hs, cc, year, {"value": 1000.0})
    trade_store.put_period(trade_store.KIND_BILATERAL, hs, cc, ANNUAL_YEARS[0], {"value": 500.0})


def _no_fetch(monkeypatch) -> dict:
    """把拉取函数换成计数假函数：不会发起任何外部请求。"""
    calls = {"curves": 0, "bilateral": 0}

    def fake_batch(self, hs, ccs):
        calls["curves"] += 1
        return {}

    def fake_bilateral(self, hs, ccs, year=""):
        calls["bilateral"] += 1
        return {c: {"import_value_usd": 0, "year": year, "data_source": "unavailable"}
                for c in ccs}

    monkeypatch.setattr(ComtradeFetcher, "fetch_lifecycle_batch", fake_batch)
    monkeypatch.setattr(ComtradeFetcher, "fetch_bilateral_from_china", fake_bilateral)
    monkeypatch.setattr(comtrade_client.requests, "get",
                        lambda *a, **k: pytest.fail("不应发起真实外部请求"))
    monkeypatch.setattr(comtrade_client.get_fetcher(), "api_key", "test-key")
    return calls


# ── 1. 按时期入库 ──

def test_only_missing_period_is_fetched():
    """已有 2024、2025 年数据时查询 2026 年：只拉取 2026 年。"""
    _store_months(trade_store.KIND_CC_IMPORT, HS, CC, years=["2024", "2025"])
    _, needed = trade_store.monthly_plan(trade_store.KIND_CC_IMPORT, HS, CC,
                                         ["2026", "2025", "2024"])
    assert needed == [(HS, "2026")]


def test_recent_two_periods_rechecked_after_7_days():
    """最近两个时期超过 7 天未核对 → 重新拉取；更早的时期即使很旧也不再拉取。"""
    _store_months(trade_store.KIND_CC_IMPORT, HS, CC, days_ago=8)
    _, needed = trade_store.monthly_plan(trade_store.KIND_CC_IMPORT, HS, CC, YEARS)
    recent = sorted(YEARS, reverse=True)[:2]
    assert sorted(y for _, y in needed) == sorted(recent)


def test_complete_data_needs_no_fetch():
    _store_full()
    assert trade_store.curves_needs_fetch(HS, CC, YEARS) is False
    assert trade_store.bilateral_needs_fetch(HS, CC, ANNUAL_YEARS) is False
    entry = trade_store.build_entry(HS, CC, YEARS)
    assert entry["annual_import_value"] == 1000.0 and entry["quarterly_data"]


def test_quarters_aggregate_by_calendar_quarter():
    q, labels = trade_store.aggregate_monthly({f"2025{m:02d}": 1.0 for m in range(1, 13)})
    assert q == [3.0, 3.0, 3.0, 3.0]
    assert labels == ["2025Q1", "2025Q2", "2025Q3", "2025Q4"]


# ── 1b. 接口记录汇总：不重复计算按关区/运输方式/第二伙伴拆分的行 ──

def _row(value, customs="C00", mot=0, partner2=0, cmd="850760", period="2025"):
    return {"primaryValue": value, "customsCode": customs, "motCode": mot,
            "partner2Code": partner2, "cmdCode": cmd, "period": period}


def test_sum_records_uses_only_unsplit_total_rows():
    """德国案例的缩影：合计行 187，按关区/运输方式/第二伙伴拆分的行相加会成倍放大。"""
    from tools.comtrade_client import _sum_records
    rows = [
        _row(187.0),                                   # 合计行
        _row(62.0, customs="C01"), _row(62.0, customs="C01", mot=1000),   # 按关区拆分
        _row(62.0, mot=1000), _row(93.5, partner2=528),                    # 按运输方式 / 第二伙伴拆分
    ]
    assert _sum_records(rows) == 187.0


def test_sum_records_adds_up_child_codes_for_4digit_query():
    """4 位编码查询返回多个子目：各子目的合计行相加；没有合计行时才对全部行去重求和。"""
    from tools.comtrade_client import _sum_records
    rows = [_row(100.0, cmd="850760"), _row(50.0, cmd="850780"),
            _row(100.0, cmd="850760"), _row(50.0, cmd="850780", customs="C01")]
    assert _sum_records(rows) == 150.0
    split_only = [_row(10.0, mot=1000), _row(20.0, mot=3200), _row(10.0, mot=1000)]
    assert _sum_records(split_only) == 30.0


def test_request_annual_and_monthly_apply_total_row_rule(monkeypatch):
    """接口返回带拆分行时，年度额与月度额都只取合计行。"""
    class FakeResp:
        status_code = 200

        def json(self):
            return {"data": [
                _row(100.0, period="2025"), _row(100.0, period="2025", customs="C01"),
                _row(100.0, period="2025", customs="C01", partner2=528),
            ]}

    monkeypatch.setattr(comtrade_client.requests, "get", lambda *a, **k: FakeResp())
    monkeypatch.setattr(ComtradeFetcher, "_rate_limit", lambda self: None)
    f = ComtradeFetcher(api_key="test-key")
    assert f._request_annual(276, 156, "2025", "850760") == 100.0

    class FakeMonthly(FakeResp):
        def json(self):
            return {"data": [_row(10.0, period="202501"), _row(10.0, period="202501", mot=3200),
                             _row(30.0, period="202502")]}
    monkeypatch.setattr(comtrade_client.requests, "get", lambda *a, **k: FakeMonthly())
    assert f._request_year(276, "M", "850760", 156, "2025") == {"202501": 10.0, "202502": 30.0}


def test_sum_records_without_total_rows_takes_largest_split_group():
    """无合计行，且同一笔贸易分别按关区、运输方式、第二伙伴国各拆一次：
    各组合计都等于总额，取最大值（全部行相加会放大到 400）。"""
    from tools.comtrade_client import _sum_records
    rows = [
        _row(60.0, customs="C01"), _row(40.0, customs="C02"),             # 按关区：100
        _row(70.0, mot=1000), _row(30.0, mot=3200),                       # 按运输方式：100
        _row(80.0, partner2=528), _row(20.0, partner2=826),               # 按第二伙伴国：100
        _row(100.0, customs="C01", mot=1000),                             # 关区×运输方式：100
    ]
    assert _sum_records(rows) == 100.0


def test_sum_records_single_split_dimension_sums_distinct_rows():
    """无合计行，只按关区拆分：汇总等于去重后各行之和（重复行只算一次）。"""
    from tools.comtrade_client import _sum_records
    rows = [_row(60.0, customs="C01"), _row(40.0, customs="C02"),
            _row(40.0, customs="C02"), _row(25.0, cmd="850780", customs="C01")]
    assert _sum_records(rows) == 125.0


def test_sum_records_with_total_rows_ignores_split_rows():
    """有合计行：结果与拆分行的存在无关，各编码的合计行相加。"""
    from tools.comtrade_client import _sum_records
    totals_only = [_row(187.0), _row(50.0, cmd="850780")]
    with_splits = totals_only + [_row(62.0, customs="C01"), _row(62.0, mot=1000),
                                 _row(62.0, partner2=528)]
    assert _sum_records(totals_only) == _sum_records(with_splits) == 237.0
    assert _sum_records([]) == 0


# ── 2. 旧缓存迁移 ──

def _legacy_cache(path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "_china_export": {HS: {"quarterly_data": [100, 200, 300, 400],
                               "quarterly_labels": ["2024Q1", "2024Q2", "2024Q3", "2024Q4"],
                               "data_source": "UNComtrade_API", "fetched_at": _iso()}},
        "FR": {"import_trend": {"903180": {
            "quarterly_data": [10, 11, 12, 13], "quarterly_labels": ["2024Q1", "2024Q2", "2024Q3", "2024Q4"],
            "global_quarterly_data": [1, 2, 3, 4], "global_quarterly_labels": ["2024Q1", "2024Q2", "2024Q3", "2024Q4"],
            "annual_import_value": 987.0, "annual_import_year": "2024",
            "data_source": "UNComtrade_API", "fetched_at": _iso()}}},
    }), encoding="utf-8")


def test_legacy_json_cache_migrated_once(tmp_path):
    _legacy_cache(tmp_path / "comtrade_cache.json")
    assert trade_store.migrate_legacy_cache(tmp_path / "comtrade_cache.json") == 2
    assert not (tmp_path / "comtrade_cache.json").exists()          # 旧缓存停用
    assert (tmp_path / "comtrade_cache.json.migrated").exists()

    entry = trade_store.build_entry("903180", "FR", YEARS)
    assert entry["quarterly_labels"] == ["2024Q1", "2024Q2", "2024Q3", "2024Q4"]
    assert entry["global_quarterly_data"] == [1, 2, 3, 4]
    assert entry["annual_import_value"] == 987.0
    assert trade_store.build_china_export(HS, YEARS)["quarterly_data"] == [100, 200, 300, 400]
    # 已迁移的数据 7 天内直接使用，不需要拉取
    assert trade_store.curves_needs_fetch("903180", "FR", YEARS) is False

    # 重复执行（文件已改名）不重复导入、不报错
    assert trade_store.migrate_legacy_cache(tmp_path / "comtrade_cache.json") == 0


def test_migrated_stale_data_is_rechecked():
    """迁移进来的数据超过 7 天后不再直接使用，需要重新拉取核对。"""
    trade_store.put_period(trade_store.KIND_LEGACY_IMPORT, HS, CC, "series",
                           {"quarterly_data": [1, 2, 3, 4]}, checked_at=_iso(8))
    assert trade_store.curves_needs_fetch(HS, CC, YEARS) is True
    assert trade_store.build_entry(HS, CC, YEARS) is None


# ── 3. 无数据记录 24 小时 ──

def test_no_data_record_expires_after_24_hours():
    trade_store.record_no_data(HS, CC, "curves")
    assert trade_store.has_no_data(HS, CC, "curves") is True
    assert trade_store.has_no_data(HS, CC, "bilateral") is False   # 只记录对应工具

    conn = sqlite3.connect(str(trade_store.get_db_path()))
    conn.execute("UPDATE trade_no_data SET recorded_at = ? WHERE hs = ?", (_iso(1.05), HS))
    conn.commit()
    conn.close()
    assert trade_store.has_no_data(HS, CC, "curves") is False


def test_no_data_skips_fetch_and_credit(monkeypatch):
    calls = _no_fetch(monkeypatch)
    trade_store.record_no_data(HS, CC, "curves")
    r = call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})
    assert r["degraded"] is True and "24 小时内不重复查询" in r["说明"]
    assert calls["curves"] == 0
    assert store.count_fetch_credits_today("anonymous") == 0


# ── 4. 拉取额度 ──

def test_default_fetch_limit_is_three(monkeypatch):
    monkeypatch.delenv("BIZDIG_FETCH_LIMIT_PER_KEY", raising=False)
    assert limits.get_fetch_limit() == 3
    key = gen_key.generate_key("免费用户")
    assert limits.resolve_fetch_limit(key) == 3
    assert store.get_key_meta(key)["fetch_limit"] is None


def test_reading_stored_data_consumes_no_credit(monkeypatch):
    calls = _no_fetch(monkeypatch)
    _store_full()
    r = call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})
    assert r["data_source"] == "cache" and r["degraded"] is False
    assert "不消耗拉取额度" in r["说明"]
    assert store.count_fetch_credits_today("anonymous") == 0

    b = call_tool("bt_bilateral", {"hs_code": HS, "country": CC})
    assert b["data_source"] == "cache" and b["目标国自华进口额_usd"] == 500.0
    assert calls == {"curves": 0, "bilateral": 0}
    assert store.count_fetch_credits_today("anonymous") == 0


def test_triggered_fetch_consumes_one_credit(monkeypatch):
    calls = _no_fetch(monkeypatch)

    def fake_batch(self, hs, ccs):
        calls["curves"] += 1
        _store_full(hs, ccs[0])           # 模拟后台拉取完成并入库
        return {}

    monkeypatch.setattr(ComtradeFetcher, "fetch_lifecycle_batch", fake_batch)

    r = call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})
    assert r["data_source"] == "comtrade"
    assert r["fetch_quota"]["used_today"] == 1      # 本次调用占用的 1 次
    assert store.count_fetch_credits_today("anonymous") == 1

    r2 = call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})
    assert r2["data_source"] == "cache" and "fetch_quota" not in r2
    assert calls["curves"] == 1
    assert store.count_fetch_credits_today("anonymous") == 1   # 读库不再消耗

    b = call_tool("bt_bilateral", {"hs_code": HS, "country": "VN"})
    assert b["data_source"] == "unavailable"        # 假拉取没有数据
    assert calls["bilateral"] == 1
    assert store.count_fetch_credits_today("anonymous") == 2


def test_fetch_quota_exhausted_without_data(monkeypatch):
    """拉取额度用完且没有数据：不调用接口，返回降级结果、说明和联系邮箱。"""
    calls = _no_fetch(monkeypatch)
    monkeypatch.setenv("BIZDIG_FETCH_LIMIT_PER_KEY", "1")
    monkeypatch.setenv("BIZDIG_CONTACT_EMAIL", "sales@example.com")

    r1 = call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})
    assert r1["data_source"] == "unavailable" and calls["curves"] == 1
    assert r1["fetch_quota"]["used_today"] == 1

    r2 = call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})
    assert calls["curves"] == 1                        # 没有再次拉取
    assert r2["degraded"] is True and r2["data_source"] == "unavailable"
    assert "拉取额度已用完" in r2["说明"] and "sales@example.com" in r2["说明"]
    assert r2["fetch_quota"]["error"] == "fetch_quota_exceeded"
    row = store.fetch_calls()[-1]
    assert row["ok"] == 0 and row["err"].startswith("fetch_quota_exceeded")

    b = call_tool("bt_bilateral", {"hs_code": HS, "country": CC})
    assert b["degraded"] is True and "sales@example.com" in b["说明"]
    assert calls["bilateral"] == 0


def test_fetch_quota_exhausted_with_partial_data(monkeypatch):
    """拉取额度用完但库内已有（超过 7 天未核对的）数据：返回已有部分并标明不完整。"""
    calls = _no_fetch(monkeypatch)
    monkeypatch.setenv("BIZDIG_FETCH_LIMIT_PER_KEY", "1")
    _store_full()
    _store_months(trade_store.KIND_CC_IMPORT, HS, CC, days_ago=8)   # 近期数据需重新核对

    # 第一次调用还有 1 次额度：会发起拉取（这里用不写库的假拉取模拟未取到新数据）
    r1 = call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})
    assert calls["curves"] == 1 and store.count_fetch_credits_today("anonymous") == 1

    # 额度用完后再查询：返回库内已有数据，并标明不完整
    r = call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})
    assert r["data_source"] == "cache" and r["degraded"] is True
    assert r["incomplete"] is True and len(r["进口季度数据"]) > 0
    assert "未核对" in r["说明"] and "拉取额度已用完" in r["说明"]
    assert calls["curves"] == 1                       # 没有再次拉取


def test_fetch_limit_raised_for_one_key(monkeypatch, capsys):
    monkeypatch.delenv("BIZDIG_FETCH_LIMIT_PER_KEY", raising=False)
    key = gen_key.generate_key("付费客户")
    assert limits.resolve_fetch_limit(key) == 3

    rc = gen_key.main(["--key", key, "--fetch-limit", "50"])
    assert rc == 0 and "每日拉取 50 次" in capsys.readouterr().out
    assert store.get_key_meta(key)["fetch_limit"] == 50
    assert limits.resolve_fetch_limit(key) == 50
    assert limits.get_fetch_limit() == 3              # 全局默认不变

    rc = gen_key.main(["客户B", "--fetch-limit", "0"])
    new_key = capsys.readouterr().out.splitlines()[0].split("key: ")[1]
    assert rc == 0 and limits.resolve_fetch_limit(new_key) == 0
    assert gen_key.main(["--key", "bt_nope", "--fetch-limit", "5"]) == 1


# ── 5. 扣额度前的判断与请求失败的表述 ──
# 本节的测试让真实的拉取函数（fetch_lifecycle_batch / fetch_bilateral_from_china）执行，
# 只把发往 UN Comtrade 的请求换成假响应：验证从接口响应、入库到工具返回值的完整链路。


class _FakeResponse:
    """假的 UN Comtrade 响应：状态码与 data 记录列表。"""

    def __init__(self, status_code: int, data: list):
        self.status_code = status_code
        self.text = ""
        self._data = data

    def json(self) -> dict:
        return {"data": self._data}


def _fake_comtrade(monkeypatch, respond) -> list:
    """把 UN Comtrade 请求换成假响应并跳过限速等待。

    respond(请求参数) 返回 (状态码, 记录列表)。返回各次请求的参数列表，用于数请求次数。
    """
    calls: list[dict] = []

    def fake_get(url, headers=None, params=None, timeout=None):
        status, data = respond(params)
        calls.append(params)
        return _FakeResponse(status, data)

    monkeypatch.setattr(ComtradeFetcher, "_rate_limit", lambda self: None)
    monkeypatch.setattr(comtrade_client.requests, "get", fake_get)
    monkeypatch.setattr(comtrade_client.get_fetcher(), "api_key", "test-key")
    return calls


def _annual_record(params, value) -> list:
    return [{"period": params["period"], "cmdCode": params["cmdCode"], "primaryValue": value}]


def _monthly_records(params, value) -> list:
    """请求参数所指年份的 12 个月记录（每月贸易额相同）。"""
    return [{"period": f"{params['period'][:4]}{m:02d}", "cmdCode": params["cmdCode"],
             "primaryValue": value} for m in range(1, 13)]


def _age_no_data_mark(hours: float = 25) -> None:
    """把"无数据"记录的时间改到 hours 小时前（超过 24 小时即过期）。"""
    conn = sqlite3.connect(str(trade_store.get_db_path()))
    conn.execute("UPDATE trade_no_data SET recorded_at = ?", (_iso(hours / 24),))
    conn.commit()
    conn.close()


def test_trade_curves_checked_empty_periods_are_free_after_no_data_mark_expires(monkeypatch):
    """接口返回为空：各时期作为"已核对"入库。24 小时的"无数据"标记过期后再查同一组合，
    拉取计划里没有任何时期需要拉取——不扣额度、不发请求，直接返回无数据。"""
    calls = _fake_comtrade(monkeypatch, lambda params: (200, []))
    first = call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})
    assert first["degraded"] is True and "无该产品数据" in first["说明"]
    assert "request_failures" not in first                        # 请求全部成功，不是请求失败
    assert trade_store.has_no_data(HS, CC, "curves") is True
    assert store.count_fetch_credits_today("anonymous") == 1      # 第一次确实向接口发起了请求
    assert trade_store.curves_needs_fetch(HS, CC, YEARS) is False
    n_requests = len(calls)
    assert n_requests > 0

    _age_no_data_mark()
    assert trade_store.has_no_data(HS, CC, "curves") is False
    second = call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})
    assert second["degraded"] is True and "无该产品数据" in second["说明"]
    assert "已核对" in second["说明"] and "7 天内有效" in second["说明"]
    assert "不消耗拉取额度" in second["说明"]
    assert len(calls) == n_requests                               # 没有再发请求
    assert store.count_fetch_credits_today("anonymous") == 1      # 没有再扣额度


def test_bilateral_checked_empty_years_are_free_after_no_data_mark_expires(monkeypatch):
    """年度候选链各年都查过且为空：无数据标记过期后再查，不扣额度、不发请求。"""
    calls = _fake_comtrade(monkeypatch, lambda params: (200, []))
    first = call_tool("bt_bilateral", {"hs_code": HS, "country": CC})
    assert first["degraded"] is True and "无该产品数据" in first["说明"]
    assert store.count_fetch_credits_today("anonymous") == 1
    assert trade_store.has_no_data(HS, CC, "bilateral") is True
    n_requests = len(calls)
    assert n_requests == len(ANNUAL_YEARS)

    _age_no_data_mark()
    second = call_tool("bt_bilateral", {"hs_code": HS, "country": CC})
    assert second["degraded"] is True and "无该产品数据" in second["说明"]
    assert "已核对" in second["说明"] and "7 天内有效" in second["说明"]
    assert "不消耗拉取额度" in second["说明"]
    assert store.count_fetch_credits_today("anonymous") == 1      # 没有再扣额度
    assert len(calls) == n_requests                               # 没有再发请求


@pytest.mark.parametrize("tool", ["bt_trade_curves", "bt_bilateral"])
@pytest.mark.parametrize("hs_code, country, reason", [
    ("abc", CC, "编码无效"),
    ("", CC, "编码无效"),
    ("850", CC, "编码无效"),              # 3 位
    ("85076000101", CC, "编码无效"),       # 11 位
    ("8507-60", CC, "编码无效"),           # 只去掉空格和点，横线保留后不是纯数字
    (HS, "XX", "未知国家代码"),
    (HS, "", "未知国家代码"),
    (HS, "USA", "未知国家代码"),
])
def test_invalid_input_is_rejected_before_charging_credit(monkeypatch, tool, hs_code, country, reason):
    """编码或国家代码不合法：返回降级结果和原因，不扣额度、不发请求。"""
    calls = _fake_comtrade(monkeypatch, lambda params: (200, []))
    r = call_tool(tool, {"hs_code": hs_code, "country": country})
    assert r["degraded"] is True and r["data_source"] == "unavailable"
    assert reason in r["说明"]
    assert calls == []
    assert store.count_fetch_credits_today("anonymous") == 0


@pytest.mark.parametrize("hs_code", ["8507", "8507600010"])
def test_hs_code_length_limits_are_inclusive(monkeypatch, hs_code):
    """4 位与 10 位编码都在允许范围内（4 到 10 位数字），会正常进入拉取流程。"""
    calls = _fake_comtrade(monkeypatch, lambda params: (200, []))
    r = call_tool("bt_bilateral", {"hs_code": hs_code, "country": CC})
    assert r["hs_code"] == hs_code and "编码无效" not in r["说明"]
    assert calls and store.count_fetch_credits_today("anonymous") == 1


def test_hs_code_spaces_and_dots_are_removed(monkeypatch):
    """"8507.60" 与 "850760" 等价：去掉空格和点后按 850760 请求和入库（不再当成 4 位编码）。"""
    calls = _fake_comtrade(monkeypatch, lambda params: (200, []))
    r = call_tool("bt_bilateral", {"hs_code": "8507.60", "country": " us "})
    assert r["hs_code"] == HS and r["国家代码"] == CC and r["used_hs_code"] == HS
    assert calls and all(p["cmdCode"] == HS for p in calls)
    assert trade_store.annual_needed(trade_store.KIND_BILATERAL, HS, CC, ANNUAL_YEARS) == []


def test_bt_bilateral_returns_degraded_when_upstream_quota_exhausted(monkeypatch):
    """上游配额在拉取途中耗尽（QuotaExhausted）：bt_bilateral 返回降级结果，不抛异常。"""

    def fake_fetch(self, hs_code, country_codes, year=""):
        raise QuotaExhausted("Daily quota soft limit: 450")

    monkeypatch.setattr(ComtradeFetcher, "fetch_bilateral_from_china", fake_fetch)
    monkeypatch.setattr(comtrade_client.get_fetcher(), "api_key", "test-key")
    r = call_tool("bt_bilateral", {"hs_code": HS, "country": CC})
    assert r["degraded"] is True and r["data_source"] == "unavailable"
    assert "配额" in r["说明"]


def test_bilateral_partial_request_failure_keeps_data_and_reports_count(monkeypatch):
    """最新候选年份的请求失败、次新年份有数据：返回已有数据，标明不完整与失败请求的个数。"""
    def respond(params):
        if params["period"] == ANNUAL_YEARS[0]:
            return 500, []
        return 200, _annual_record(params, 1000.0)

    calls = _fake_comtrade(monkeypatch, respond)
    r = call_tool("bt_bilateral", {"hs_code": HS, "country": CC})
    assert r["data_source"] == "comtrade" and r["degraded"] is False
    assert r["目标国自华进口额_usd"] == 1000.0 and r["年度"] == ANNUAL_YEARS[1]
    assert r["incomplete"] is True and r["request_failures"] == 1
    assert ("有 1 个请求失败，缺失的时期尚未入库；稍后重试只会补拉缺失的时期，并再消耗 1 次拉取额度"
            in r["说明"])
    # 命中有数据的年份后不再请求更早的年份
    assert [p["period"] for p in calls] == ANNUAL_YEARS[:2]
    assert trade_store.has_no_data(HS, CC, "bilateral") is False


def test_trade_curves_partial_request_failure_keeps_data_and_reports_count(monkeypatch):
    """月度数据都取到了、全球年度总额的请求失败：返回已有曲线，标明不完整与失败请求的个数。"""
    def respond(params):
        return (500, []) if params["freq"] == "A" else (200, _monthly_records(params, 100.0))

    _fake_comtrade(monkeypatch, respond)
    r = call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})
    assert r["data_source"] == "comtrade" and r["degraded"] is False
    assert len(r["进口季度数据"]) > 0
    assert r["incomplete"] is True and r["request_failures"] == len(ANNUAL_YEARS)
    assert (f"有 {len(ANNUAL_YEARS)} 个请求失败，缺失的时期尚未入库；稍后重试只会补拉缺失的时期，"
            "并再消耗 1 次拉取额度" in r["说明"])


def test_bilateral_all_requests_failed_is_not_reported_as_no_data(monkeypatch):
    """全部请求失败：说明是请求失败而不是无数据，库内不写"无数据"标记，已扣的额度不退还。"""
    calls = _fake_comtrade(monkeypatch, lambda params: (500, []))
    r = call_tool("bt_bilateral", {"hs_code": HS, "country": CC})
    assert r["degraded"] is True and r["data_source"] == "unavailable"
    assert r["目标国自华进口额_usd"] is None
    assert r["request_failures"] == len(calls) == len(ANNUAL_YEARS)
    assert "请求失败" in r["说明"] and "再消耗 1 次拉取额度" in r["说明"]
    assert "无该产品数据" not in r["说明"]
    assert trade_store.has_no_data(HS, CC, "bilateral") is False
    assert store.count_fetch_credits_today("anonymous") == 1      # 额度不退还


def test_trade_curves_all_requests_failed_is_not_reported_as_no_data(monkeypatch):
    """全部请求失败：说明是请求失败而不是无数据，库内不写"无数据"标记；重试会再扣 1 次额度。"""
    calls = _fake_comtrade(monkeypatch, lambda params: (500, []))
    r = call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})
    assert r["degraded"] is True and r["data_source"] == "unavailable"
    assert r["进口季度数据"] == []
    n_requests = len(calls)
    assert n_requests > 0 and r["request_failures"] == n_requests
    assert "请求失败" in r["说明"] and "再消耗 1 次拉取额度" in r["说明"]
    assert "无该产品数据" not in r["说明"] and "无数据" not in r["说明"]
    assert trade_store.has_no_data(HS, CC, "curves") is False
    assert store.count_fetch_credits_today("anonymous") == 1      # 额度不退还

    call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})  # 没有无数据标记，可以立即重试
    assert len(calls) == 2 * n_requests
    assert store.count_fetch_credits_today("anonymous") == 2      # 重试再消耗 1 次拉取额度


def test_no_data_mark_is_not_written_while_a_request_failed(monkeypatch):
    """中国出口的请求失败、目标国进口的请求成功但结果为空：不能记为"无数据"（否则 24 小时内
    不会重试失败的请求）；补拉成功且结果仍为空后才记录。"""
    state = {"china_export_fails": True}

    def respond(params):
        if params["reporterCode"] == 156 and state["china_export_fails"]:
            return 500, []
        return 200, []

    calls = _fake_comtrade(monkeypatch, respond)
    r = call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})
    assert "请求失败" in r["说明"] and "无该产品数据" not in r["说明"]
    assert trade_store.has_no_data(HS, CC, "curves") is False
    n_requests = len(calls)

    state["china_export_fails"] = False
    r2 = call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})
    assert "无该产品数据" in r2["说明"]
    # 只补拉失败的中国出口数据：新增的请求全部是 reporter=156
    assert all(p["reporterCode"] == 156 for p in calls[n_requests:]) and len(calls) > n_requests
    assert trade_store.has_no_data(HS, CC, "curves") is True


def test_trade_curves_reports_hs_code_fallback(monkeypatch):
    """6 位编码在 UN Comtrade 查不到数据：回退使用 4 位编码的数据，结果给出实际使用的编码和说明。"""
    def respond(params):
        if params["freq"] == "A":
            return 200, _annual_record(params, 500.0)
        if len(params["cmdCode"]) == 6:
            return 200, []                                  # 6 位编码无数据
        return 200, _monthly_records(params, 100.0)         # 4 位编码有数据

    calls = _fake_comtrade(monkeypatch, respond)
    r = call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})
    assert r["data_source"] == "comtrade" and r["degraded"] is False
    assert len(r["进口季度数据"]) > 0
    assert r["hs_code"] == HS and r["used_hs_code"] == "8507"
    assert "库内没有 6 位编码的数据，实际使用 4 位编码 8507 的数据" in r["说明"]
    assert HS in [p["cmdCode"] for p in calls]               # 先按 6 位编码请求，无数据才回退

    # 之后读库得到同样的结果
    r2 = call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})
    assert r2["data_source"] == "cache" and r2["used_hs_code"] == "8507"
    assert "实际使用 4 位编码 8507 的数据" in r2["说明"]


def test_trade_curves_has_no_fallback_note_when_requested_code_is_used(monkeypatch):
    """使用的就是请求的编码：照常给出 used_hs_code，说明里不带回退提示。"""
    def respond(params):
        if params["freq"] == "A":
            return 200, _annual_record(params, 500.0)
        return 200, _monthly_records(params, 100.0)

    _fake_comtrade(monkeypatch, respond)
    r = call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})
    assert r["degraded"] is False and len(r["进口季度数据"]) > 0
    assert r["used_hs_code"] == HS and "实际使用" not in r["说明"]


# ── 6. 等待上限 ──

@pytest.mark.parametrize("value,expected", [
    (None, 20.0), ("60", 60.0), ("5", 5.0), ("120", 120.0),
    ("abc", 20.0), ("4", 20.0), ("121", 20.0), ("0", 20.0), ("", 20.0),
])
def test_fetch_budget_env(monkeypatch, value, expected):
    import server.tools_register as reg
    if value is None:
        monkeypatch.delenv("BIZDIG_FETCH_BUDGET_SEC", raising=False)
    else:
        monkeypatch.setenv("BIZDIG_FETCH_BUDGET_SEC", value)
    assert reg.get_fetch_budget() == expected
    # 假拉取函数立即返回：验证预算值被采用且不联网
    assert reg._fetch_within_budget(lambda: "ok", ("budget-test",), budget=reg.get_fetch_budget()) == (True, "ok")


# ── 7. 统计 ──

def test_stats_timing_and_fetch_exhausted_users():
    key = "bt_" + "c" * 26 + "c12345"
    store.insert_api_key(key, "额度用完客户", contact="c@example.com")
    store.log_call(key, "bt_trade_curves", 600000.0, 0, 10, True, None)
    store.log_call(key, "bt_trade_curves", 1000.0, 1, 0, True, None)
    store.log_call(key, "bt_trade_curves", 5100.0, 0, 2, True, None)
    store.log_call(key, "bt_trade_curves", 0.0, None, 0, False, "fetch_quota_exceeded (3/3)")
    store.consume_fetch_credit(key, "bt_trade_curves")

    report = stats.build_report()
    timing = report.split("── 工具耗时 ──")[1]
    assert "bt_trade_curves" in timing
    assert "最大 600.00 秒" in timing
    assert "95 分位 600.00 秒" in timing
    assert "超过 5 秒 2 次" in timing

    fetch = report.split("── 拉取额度（未命中收费）──")[1]
    assert "拉取额度用完的 Key 数: 1 个" in fetch
    assert "…c12345  [额度用完客户]" in fetch
    assert "已消耗 1 次 / 被拦 1 次" in fetch
    assert "联系方式: c@example.com" in fetch


def test_identity_from_http_key_is_used_for_fetch_credits(monkeypatch):
    """经 HTTP 中间件归因的 key：拉取额度按该 key 计数。"""
    _no_fetch(monkeypatch)
    monkeypatch.setenv("BIZDIG_FETCH_LIMIT_PER_KEY", "2")
    key = gen_key.generate_key("归因客户")
    token = instrument._api_key_ctx.set(key)
    try:
        call_tool("bt_trade_curves", {"hs_code": HS, "country": CC})
        call_tool("bt_bilateral", {"hs_code": HS, "country": "VN"})
    finally:
        instrument._api_key_ctx.reset(token)
    assert store.count_fetch_credits_today(key) == 2
    assert store.count_fetch_credits_today("anonymous") == 0


# ── 8. 多线程并发 ──

def test_concurrent_reads_and_writes_do_not_lock_database():
    """多个线程同时写入和读取时期数据：不出现 database is locked，最后数据完整。"""
    n_threads, per_thread = 6, 10
    errors: list[str] = []
    barrier = threading.Barrier(n_threads)

    def worker(t: int):
        try:
            barrier.wait(5)                      # 各线程同时开始
            for i in range(per_thread):
                year = YEARS[i % len(YEARS)]
                hs = f"{850000 + t * 100 + i}"
                months = {f"{year}{m:02d}": float(t * 100 + i) for m in range(1, 13)}
                trade_store.put_period(trade_store.KIND_CC_IMPORT, hs, "US", year, {"months": months})
                # 各线程还会反复覆盖同一行：读到的必须是某一次完整写入的结果
                trade_store.put_period(trade_store.KIND_CN_EXPORT, "850760", "", year,
                                       {"months": {f"{year}01": float(t)}})
                row = trade_store.get_period(trade_store.KIND_CC_IMPORT, hs, "US", year)
                assert row["payload"]["months"] == months, "读到了不完整的数据"
                shared = trade_store.get_period(trade_store.KIND_CN_EXPORT, "850760", "", year)
                assert shared["payload"]["months"][f"{year}01"] in {float(x) for x in range(n_threads)}
        except Exception as exc:  # noqa: BLE001 —— 转交主线程断言
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(n_threads)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(30)
    assert not any(th.is_alive() for th in threads)
    assert errors == []

    for t in range(n_threads):
        for i in range(per_thread):
            year = YEARS[i % len(YEARS)]
            row = trade_store.get_period(trade_store.KIND_CC_IMPORT, f"{850000 + t * 100 + i}",
                                         "US", year)
            assert row is not None and row["payload"]["months"][f"{year}12"] == float(t * 100 + i)
    final = trade_store.get_period(trade_store.KIND_CN_EXPORT, "850760", "", YEARS[0])
    assert final["payload"]["months"][f"{YEARS[0]}01"] in {float(t) for t in range(n_threads)}


def test_daily_call_count_is_accurate_with_concurrent_threads():
    """多个线程同时自增当日调用计数：最终计数与写盘的配额状态一致，读取过程中计数不倒退。"""
    n_threads, per_thread = 8, 10
    total = n_threads * per_thread
    observed: list[list[int]] = []
    stop = threading.Event()

    def incrementer():
        for _ in range(per_thread):
            comtrade_client._increment_daily_count()

    def reader():
        seen = []
        while not stop.is_set():
            seen.append(comtrade_client._daily_count())
        observed.append(seen)

    threads = [threading.Thread(target=incrementer) for _ in range(n_threads)]
    readers = [threading.Thread(target=reader) for _ in range(2)]
    for th in threads + readers:
        th.start()
    for th in threads:
        th.join(30)
    stop.set()
    for th in readers:
        th.join(30)
    assert not any(th.is_alive() for th in threads + readers)

    assert comtrade_client._daily_count() == total
    state = json.loads(comtrade_client.QUOTA_STATE_PATH.read_text("utf-8"))
    assert state["count"] == total
    for seen in observed:
        assert seen == sorted(seen) and all(0 <= value <= total for value in seen)
