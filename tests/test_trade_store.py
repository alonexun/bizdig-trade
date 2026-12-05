"""贸易数据永久存储（tools/trade_store.py）与拉取额度（未命中收费）测试
====================================================================
全部使用临时数据库与假的拉取函数，不发起任何真实外部请求、不消耗每日额度。

覆盖:
  1. 按时期入库：只补拉缺失时期、最近两个时期超过 7 天未核对时重新拉取
  2. 旧版 JSON 缓存迁移：数据不丢失、文件改名停用、重复执行不重复导入
  3. 无数据记录 24 小时内不重复查询，24 小时后恢复
  4. 拉取额度：读库不消耗、触发拉取消耗、用完后的两种返回、单独调高
  5. 等待上限 BIZDIG_FETCH_BUDGET_SEC：默认值、自定义值、非法值
  6. 统计：工具耗时（最大 / 95 分位 / 超过 5 秒）与拉取额度用完的用户
"""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import anyio
import pytest

from metering import gen_key, instrument, limits, stats, store
from server.main import mcp
from tools import comtrade_client, trade_store
from tools.comtrade_client import ComtradeFetcher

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


# ── 5. 等待上限 ──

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


# ── 6. 统计 ──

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
