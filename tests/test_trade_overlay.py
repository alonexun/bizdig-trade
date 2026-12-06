"""market_profiles 叠加层重建测试（tools/export_compute.py + tools/trade_store.read_overlay_rows）
=====================================================================================
叠加层把贸易数据库里已入库的 (HS, 国家) 曲线叠到静态市场画像上。全部使用临时数据库和
临时数据目录（自带一份合成的 market_profiles.json，不依赖 data/export/ 下的数据字典），
不发起任何外部请求。

覆盖:
  1. 批量组装与逐个查库组装的结果完全一致（含 HS 回退链、used_hs_code、旧版整条序列、年度额）
  2. 150 个"编码×国家"组合一次重建的耗时与数据库查询次数
  3. 重建期间其他线程读到的是重建前的完整版本；刚使缓存失效的线程等到重建完成
  4. 重建过程中发生的失效不会丢失；进程内还没有任何版本时等待首次重建完成
"""
import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from tools import comtrade_client, export_compute, trade_store

YEARS = comtrade_client.ComtradeFetcher._monthly_year_candidates()
ANNUAL_YEARS = trade_store._annual_years()

# 合成的静态市场画像：US 自带一条静态曲线，DE 没有曲线
BASE_PROFILES = {
    "US": {"name_cn": "美国", "gdp_usd": 1.0,
           "import_trend": {"854330": {"quarterly_data": [1, 2, 3, 4],
                                       "data_source": "UNComtrade_API"}}},
    "DE": {"name_cn": "德国", "gdp_usd": 2.0},
}


def _iso(days_ago: float = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat(timespec="seconds")


def _store_months(kind: str, hs: str, country: str, year: str, base: float = 100.0,
                  count: int = 12, checked_at: str | None = None) -> None:
    trade_store.put_period(kind, hs, country, year,
                           {"months": {f"{year}{m:02d}": base + m for m in range(1, count + 1)}},
                           checked_at=checked_at)


def _count_queries(monkeypatch) -> list:
    """记录之后的数据库查询（trade_store 的读取全部经过 _query）。"""
    queries = []
    original = trade_store._query
    monkeypatch.setattr(trade_store, "_query",
                        lambda sql, params=(): queries.append(sql) or original(sql, params))
    return queries


def _reference_overlay() -> dict:
    """参照做法：逐个"编码×国家"调用查库版组装函数（即批量读取之前的做法）。"""
    profiles = json.loads(json.dumps(BASE_PROFILES))
    china = profiles.setdefault("_china_export", {})
    for hs in trade_store.stored_china_exports():
        entry = trade_store.build_china_export(hs, YEARS)
        if entry:
            china[hs] = entry
    for hs, cc in trade_store.stored_pairs():
        entry = trade_store.build_entry(hs, cc, YEARS)
        if entry:
            profile = profiles.setdefault(cc, {})
            trend = profile.get("import_trend")
            profile["import_trend"] = {**(trend if isinstance(trend, dict) else {}), hs: entry}
    return profiles


def _join(thread: threading.Thread | None) -> None:
    if thread is not None:
        thread.join(5)
        assert not thread.is_alive(), "测试线程未在 5 秒内结束"


@pytest.fixture
def profiles_dir(tmp_path, monkeypatch):
    """数据目录指向临时目录，并写入一份合成的市场画像作为叠加层的底稿。"""
    data_dir = tmp_path / "export"
    data_dir.mkdir()
    (data_dir / "market_profiles.json").write_text(
        json.dumps(BASE_PROFILES, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(export_compute, "DATA_DIR", data_dir)
    return data_dir


# ── 1. 批量组装 = 逐个组装 ──

def test_batch_overlay_matches_per_pair_lookup(profiles_dir):
    """叠加层重建用固定次数的查询一次读出，结果必须与逐个查库组装完全相同（含键的顺序）。"""
    later = _iso(-1)
    for year in YEARS:
        _store_months(trade_store.KIND_CC_IMPORT, "850760", "US", year)
        _store_months(trade_store.KIND_GLOBAL_IMPORT, "850760", "US", year)
        # 6 位子目不足 4 个月 → 回退到 4 位；4 位也不足 → 回退到 2 位
        _store_months(trade_store.KIND_CC_IMPORT, "8507", "DE", year)
        _store_months(trade_store.KIND_GLOBAL_IMPORT, "8507", "DE", year, count=3)
        _store_months(trade_store.KIND_CC_IMPORT, "84", "FR", year)
        _store_months(trade_store.KIND_CN_EXPORT, "8507", "", year, base=300.0)
    _store_months(trade_store.KIND_CC_IMPORT, "850780", "DE", YEARS[0], count=3)
    _store_months(trade_store.KIND_CN_EXPORT, "850780", "", YEARS[0], count=3)
    trade_store.put_period(trade_store.KIND_CC_IMPORT, "847130", "FR", YEARS[0], {"months": {}})
    # 2 位行的核对时间更晚：不参与月度组装，但决定"最近核对时间"
    _store_months(trade_store.KIND_CC_IMPORT, "85", "DE", YEARS[0], checked_at=later)
    _store_months(trade_store.KIND_CC_IMPORT, "850760", "JP", YEARS[0], count=3)    # 各级都不足 4 个月
    _store_months(trade_store.KIND_CC_IMPORT, "901890", "IT", YEARS[0], base=50.0)   # 旧版序列已过期
    _store_months(trade_store.KIND_CC_IMPORT, "870899", "KR", YEARS[0], base=70.0)
    _store_months(trade_store.KIND_GLOBAL_IMPORT, "870899", "KR", YEARS[0], count=3)
    for year in ANNUAL_YEARS:
        trade_store.put_period(trade_store.KIND_GLOBAL_ANNUAL, "850760", "US", year, {"value": 1000.0})
    trade_store.put_period(trade_store.KIND_GLOBAL_ANNUAL, "870899", "KR", ANNUAL_YEARS[0], {"value": 0})
    trade_store.put_period(trade_store.KIND_GLOBAL_ANNUAL, "870899", "KR", ANNUAL_YEARS[1], {"value": 500.0})
    trade_store.put_period(trade_store.KIND_BILATERAL, "850760", "US", ANNUAL_YEARS[0], {"value": 9.0})
    legacy = {"quarterly_data": [10, 11, 12, 13], "data_source": "UNComtrade_API"}
    trade_store.put_period(trade_store.KIND_LEGACY_IMPORT, "903180", "FR", "series", legacy, _iso(1))
    trade_store.put_period(trade_store.KIND_LEGACY_IMPORT, "901890", "IT", "series", legacy, _iso(8))
    # 中国出口：6 位齐全 / 回退到 4 位 / 旧版序列
    for year in YEARS:
        _store_months(trade_store.KIND_CN_EXPORT, "850760", "", year, base=200.0)
        _store_months(trade_store.KIND_CN_EXPORT, "890712", "", year, base=400.0)
    trade_store.put_period(trade_store.KIND_LEGACY_CN_EXPORT, "890711", "", "series", legacy, _iso(1))
    trade_store.put_period(trade_store.KIND_LEGACY_CN_EXPORT, "890712", "", "series", legacy, _iso(8))

    # 单条组装：内存取数与逐个查库的结果相同
    rows = trade_store.read_overlay_rows()
    assert trade_store.KIND_BILATERAL not in {kind for kind, *_ in rows}    # 叠加层不需要的数据不读
    get_row = lambda kind, hs, country, period: rows.get((kind, hs, country, period))
    for hs, cc in trade_store.stored_pairs():
        assert trade_store.build_entry(hs, cc, YEARS, get_row=get_row) == \
            trade_store.build_entry(hs, cc, YEARS)
    for hs in trade_store.stored_china_exports():
        assert trade_store.build_china_export(hs, YEARS, get_row=get_row) == \
            trade_store.build_china_export(hs, YEARS)

    # 整个叠加层：重建结果与参照做法完全一致
    export_compute._loaded.pop("market_profiles", None)
    profiles = export_compute._load_dict("market_profiles")
    assert json.dumps(profiles, ensure_ascii=False) == \
        json.dumps(_reference_overlay(), ensure_ascii=False)

    # 关键取值逐一确认
    us = profiles["US"]["import_trend"]
    assert set(us) == {"854330", "850760"}                       # 静态曲线保留，叠加曲线加入
    assert us["850760"]["annual_import_value"] == 1000.0 and us["850760"]["global_quarterly_data"]
    de = profiles["DE"]["import_trend"]["850780"]
    assert de["used_hs_code"] == "8507" and de["fetched_at"] == later
    assert profiles["FR"]["import_trend"]["847130"]["used_hs_code"] == "84"
    assert profiles["FR"]["import_trend"]["903180"] == legacy   # 7 天内的旧版序列直接使用
    assert profiles["IT"]["import_trend"]["901890"]["quarterly_data"]   # 过期的旧版序列改用月度数据
    kr = profiles["KR"]["import_trend"]["870899"]
    assert (kr["annual_import_value"], kr["annual_import_year"]) == (500.0, ANNUAL_YEARS[1])
    assert "global_quarterly_data" not in kr
    assert "850760" not in profiles.get("JP", {}).get("import_trend", {})   # 不足 4 个月不叠加
    china = profiles["_china_export"]
    assert china["850780"]["used_hs_code"] == "8507" and china["890711"] == legacy
    assert china["890712"]["quarterly_data"] != legacy["quarterly_data"]    # 过期 → 改用月度数据


def test_rebuild_of_150_pairs_is_fast_and_uses_fixed_queries(profiles_dir, monkeypatch):
    """150 个"编码×国家"组合：一次重建不超过 2 秒，数据库查询不超过 10 次。"""
    trade_store.put_period(trade_store.KIND_CC_IMPORT, "850000", "C0", YEARS[0], {"months": {}})
    now = _iso()
    conn = sqlite3.connect(str(trade_store.get_db_path()))
    try:
        conn.executemany(
            "INSERT OR REPLACE INTO trade_period(kind, hs, country, period, payload, checked_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [(trade_store.KIND_CC_IMPORT, f"{850000 + 7 * i}", f"C{i}", YEARS[0],
              json.dumps({"months": {f"{YEARS[0]}{m:02d}": float(i) for m in range(1, 13)}}), now)
             for i in range(150)])
        conn.commit()
    finally:
        conn.close()

    queries = _count_queries(monkeypatch)
    export_compute._loaded.pop("market_profiles", None)
    started = time.perf_counter()
    profiles = export_compute._load_dict("market_profiles")
    elapsed = time.perf_counter() - started

    # 150 个组合对应的国家代码为 C0…C149；静态画像里的 US 不在其中
    overlaid = [code for code, profile in profiles.items()
                if code.startswith("C") and "import_trend" in profile]
    assert len(overlaid) == 150 and len(queries) <= 10
    assert elapsed < 2.0


# ── 3. / 4. 重建期间的读取 ──

def _pause_rebuild(monkeypatch, *, snapshot_first: bool):
    """让重建停在读取贸易数据库这一步，返回 (已停住, 继续重建) 两个事件。

    snapshot_first=True 时先读完数据库再停住，用来模拟"重建读库之后又有新数据入库"。
    """
    started, resume = threading.Event(), threading.Event()
    original = trade_store.read_overlay_rows

    def paused_read():
        rows = original() if snapshot_first else None
        started.set()
        assert resume.wait(5), "测试未及时放行重建"
        return rows if snapshot_first else original()

    monkeypatch.setattr(trade_store, "read_overlay_rows", paused_read)
    return started, resume


def _load_in_thread(result: dict, key: str, *, invalidate: bool = False) -> threading.Thread:
    """在新线程里读取市场画像（invalidate=True 时先使缓存失效）；线程内的异常记入 result。"""
    def run():
        try:
            if invalidate:
                export_compute._loaded.pop("market_profiles", None)
            result[key] = export_compute._load_dict("market_profiles")
        except BaseException as exc:  # noqa: BLE001 —— 转交主线程断言
            result[key + "_error"] = exc

    thread = threading.Thread(target=run)
    thread.start()
    return thread


def _no_thread_error(result: dict, key: str) -> None:
    assert key + "_error" not in result, result.get(key + "_error")


def test_readers_get_previous_complete_profiles_during_rebuild(profiles_dir, monkeypatch):
    """重建期间：其他线程立即读到重建前的完整版本（未叠加的字典不可见）；
    刚使缓存失效的线程等到重建完成，读到新入库的数据。"""
    _store_months(trade_store.KIND_CC_IMPORT, "850760", "US", YEARS[0])
    before = export_compute._load_dict("market_profiles")
    assert "850760" in before["US"]["import_trend"]
    _store_months(trade_store.KIND_CC_IMPORT, "850780", "DE", YEARS[0])

    started, resume = _pause_rebuild(monkeypatch, snapshot_first=False)
    export_compute._loaded.pop("market_profiles", None)
    result, reader, invalidator = {}, None, None
    rebuild = _load_in_thread(result, "rebuilt")
    try:
        assert started.wait(5)
        # 重建尚未完成：缓存里没有叠加到一半的字典
        assert "market_profiles" not in export_compute._loaded

        reader = _load_in_thread(result, "reader")
        reader.join(5)
        assert not reader.is_alive()                       # 普通读取不等待重建
        _no_thread_error(result, "reader")
        assert result["reader"] is before                  # 读到的是重建前的完整版本
        assert "850760" in result["reader"]["US"]["import_trend"]
        assert "850780" not in result["reader"].get("DE", {}).get("import_trend", {})

        invalidator = _load_in_thread(result, "invalidator", invalidate=True)
        invalidator.join(0.3)
        assert invalidator.is_alive()                      # 刚失效缓存的线程在等重建完成
        assert "invalidator" not in result
    finally:
        resume.set()
        _join(rebuild)
        _join(reader)
        _join(invalidator)

    _no_thread_error(result, "rebuilt")
    _no_thread_error(result, "invalidator")
    fresh = result["rebuilt"]
    assert "850780" in fresh["DE"]["import_trend"] and "850760" in fresh["US"]["import_trend"]
    assert result["invalidator"]["DE"]["import_trend"]["850780"] == fresh["DE"]["import_trend"]["850780"]
    assert export_compute._load_dict("market_profiles")["DE"]["import_trend"]["850780"]


def test_invalidation_during_rebuild_is_not_lost(profiles_dir, monkeypatch):
    """重建已读过数据库后才入库的数据：此时发生的失效不会被这次重建吞掉。"""
    _store_months(trade_store.KIND_CC_IMPORT, "850760", "US", YEARS[0])
    export_compute._load_dict("market_profiles")

    started, resume = _pause_rebuild(monkeypatch, snapshot_first=True)
    export_compute._loaded.pop("market_profiles", None)
    result, invalidator = {}, None
    rebuild = _load_in_thread(result, "rebuilt")
    try:
        assert started.wait(5)
        _store_months(trade_store.KIND_CC_IMPORT, "850780", "DE", YEARS[0])   # 重建读库之后才入库
        invalidator = _load_in_thread(result, "invalidator", invalidate=True)
        invalidator.join(0.3)
        assert invalidator.is_alive()                      # 失效等待重建完成，不会丢给进行中的重建
    finally:
        resume.set()
        _join(rebuild)
        _join(invalidator)

    _no_thread_error(result, "rebuilt")
    _no_thread_error(result, "invalidator")
    assert "850780" not in result["rebuilt"].get("DE", {}).get("import_trend", {})   # 这次重建没读到新数据
    profiles = export_compute._load_dict("market_profiles")
    assert "850780" in profiles["DE"]["import_trend"]     # 失效生效：随后的读取拿到了新数据


def test_first_load_waits_for_rebuild(profiles_dir, monkeypatch):
    """进程内还没有任何完整版本时，并发读取等待首次重建完成，不会拿到空数据。"""
    monkeypatch.setattr(export_compute, "_last_profiles", None)
    _store_months(trade_store.KIND_CC_IMPORT, "850760", "US", YEARS[0])

    started, resume = _pause_rebuild(monkeypatch, snapshot_first=False)
    export_compute._loaded.pop("market_profiles", None)
    result, reader = {}, None
    rebuild = _load_in_thread(result, "rebuilt")
    try:
        assert started.wait(5)
        reader = _load_in_thread(result, "reader")
        reader.join(0.3)
        assert reader.is_alive() and "reader" not in result   # 没有旧版本可用，只能等待
    finally:
        resume.set()
        _join(rebuild)
        _join(reader)

    _no_thread_error(result, "reader")
    assert "850760" in result["reader"]["US"]["import_trend"]
    assert result["reader"] is export_compute._load_dict("market_profiles")
