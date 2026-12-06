"""EU CBAM 适用性评估测试（tools/cbam.py 与 tools/build_cbam_data.py）。

不访问网络：模块级守卫把 requests.get 替换为记录并报错的函数；需要碳价的用例再各自替换为假响应。
不依赖真实的 data/export/cbam_codes.json：数据文件写入临时目录后通过 monkeypatch 指向。
"""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
import requests

from tools import build_cbam_data, cbam

PRICE_URL = "https://cbamguide.com/api/cbam-price"
EU27 = ["AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE", "IT",
        "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE"]
PRICE = 82.32
API_PAYLOAD = {
    "certificate": {"latest": {"quarter": "Q3 2026", "period": "2026-07-01 to 2026-09-30",
                               "price": PRICE, "currency": "EUR", "publishedDate": "2026-10-05"}},
    "ets": {"price": 999.99, "date": "2026-12-04"},
}
REQUIRED_KEYS = ["hs_code", "国家代码", "适用", "原因", "品类", "匹配编码", "默认排放值", "排放值来源", "碳价",
                 "每吨成本区间_eur", "风险等级", "政策版本", "下次复核时间", "来源", "degraded", "说明"]
_HTTP_CALLS: list = []


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """模块级网络守卫：任何经 requests.get 发出的请求都会让该用例失败。

    assess_cbam 按约定不向外抛异常（会吞掉请求里的异常），所以守卫除了直接报错，
    还记录被调用的情况，并在用例结束时核对，避免请求被吞掉后测试照样通过。
    """
    def _fail(*args, **kwargs):
        _HTTP_CALLS.append(args[0] if args else kwargs.get("url"))
        raise AssertionError("tests/test_cbam.py 不允许访问网络：检测到 requests.get 调用")

    monkeypatch.setattr(requests, "get", _fail)
    _HTTP_CALLS.clear()
    yield
    assert not _HTTP_CALLS, f"tests/test_cbam.py 不允许访问网络：检测到 requests.get 调用 {_HTTP_CALLS}"


def _good(code, category, direct, indirect, total, *, markup=0.1, range_=None, sector="iron_and_steel"):
    return {
        "cn_code": code, "sector": sector, "category": category, "goods_category": "", "cn_name": f"goods {code}",
        "coverage": "full", "partial_note": None,
        "emission_scope": "direct+indirect" if indirect else "direct",
        "default_intensity": None if total is None else {
            "direct": direct, "indirect": indirect, "total": total, "unit": "tCO2/t",
            "range": range_ or [total, total], "origin": "China", "markup": markup,
        },
    }


def _data(**overrides) -> dict:
    data = {
        "policy_version": "2026Q4", "reviewed_at": "2026-12-05", "next_review": "2027-01-01",
        "price_source": {"url": PRICE_URL, "type": "third_party", "name": "CBAM Guide API（第三方）"},
        "rules": {"default_values_allowed": True, "de_minimis_tonnes_per_year": 50,
                  "risk_thresholds_tco2_per_t": {"high": 4.0, "medium": 2.0},
                  "eea_extension": {"countries": ["NO", "IS"], "applies_from": "2027-01-01"}},
        "eu_countries": list(EU27), "cbam_countries": list(EU27),
        "excluded_cn_code_prefixes": ["310560", "7204"],
        "sources": [{"title": "Regulation (EU) 2023/956", "url": "https://eur-lex.europa.eu/eli/reg/2023/956/oj"}],
        "goods": [
            _good("7208", "钢铁 / Iron and steel", 3.187, 0.0, 3.187),
            _good("2523", "水泥 / Cement", 1.25, 0.14, 1.39, range_=[1.3, 1.39], sector="cement"),
            _good("252310", "水泥 / Cement", 1.35, 0.04, 1.39, range_=[1.3, 1.39], sector="cement"),
            _good("25232100", "水泥 / Cement", 1.25, 0.14, 1.39, sector="cement"),
            _good("27160000", "电力 / Electricity", None, None, None, sector="electricity"),
        ],
    }
    data.update(overrides)
    return data


def _install_data(tmp_path, monkeypatch, data) -> None:
    path = tmp_path / "cbam_codes.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(cbam, "DATA_PATH", path)


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def _price_ok(monkeypatch, calls: list | None = None):
    def fake_get(url, timeout=None, **kwargs):
        if calls is not None:
            calls.append(url)
        return _FakeResponse(API_PAYLOAD)
    monkeypatch.setattr(requests, "get", fake_get)


def _price_down(monkeypatch):
    def fake_get(url, timeout=None, **kwargs):
        raise requests.ConnectionError("network down")
    monkeypatch.setattr(requests, "get", fake_get)


# ── assess_cbam ──

def test_covered_code_and_eu_country_has_all_fields(tmp_path, monkeypatch):
    _install_data(tmp_path, monkeypatch, _data())
    calls: list = []
    _price_ok(monkeypatch, calls)

    res = cbam.assess_cbam("7208", "DE")
    for key in REQUIRED_KEYS:
        assert key in res, f"缺少字段 {key}"
    assert res["hs_code"] == "7208" and res["国家代码"] == "DE"
    assert res["适用"] is True
    assert res["品类"] == "钢铁 / Iron and steel" and res["匹配编码"] == "7208"
    assert res["排放值来源"] == "默认值"
    assert res["默认排放值"]["direct"] == 3.187 and res["默认排放值"]["indirect"] == 0.0
    assert res["默认排放值"]["unit"] == "tCO2/t"
    assert res["政策版本"] == "2026Q4" and res["下次复核时间"] == "2027-01-01"
    assert res["碳价"]["price_eur_per_t"] == PRICE and res["碳价"]["stale"] is False
    assert res["碳价"]["date"] == "2026-10-05" and res["碳价"]["source"]
    # 政策版本为 2026Q4，而最近公布的是第三季度价格：说明中要交代
    assert "2026 年第 4 季度的证书价格尚未公布" in res["碳价"]["note"]
    assert "按进口季度适用" in res["碳价"]["note"]
    expected = round(3.187 * 1.1 * PRICE, 2)
    assert res["每吨成本区间_eur"] == [expected, expected]
    assert res["风险等级"] == "中" and res["degraded"] is False
    assert "总成本" not in res  # 未给重量时不返回总成本
    assert all({"title", "url"} <= set(s) for s in res["来源"])
    assert "默认值" in res["说明"]

    # 碳价每日只请求一次：第二次调用走缓存，缓存文件位于 comtrade_client.CACHE_DIR
    cbam.assess_cbam("7208", "FR")
    assert calls == [PRICE_URL]
    assert (cbam.comtrade_client.CACHE_DIR / "cbam_price.json").exists()


def test_weight_and_actual_intensity_uses_actual_value(tmp_path, monkeypatch):
    _install_data(tmp_path, monkeypatch, _data())
    _price_ok(monkeypatch)

    res = cbam.assess_cbam("7208", "DE", weight_tons=100, actual_intensity=1.5)
    assert res["排放值来源"] == "实际值"
    assert res["每吨成本区间_eur"] == [round(1.5 * PRICE, 2)] * 2
    assert res["总成本"]["重量_吨"] == 100
    assert res["总成本"]["成本区间_eur"] == [round(1.5 * PRICE * 100, 2)] * 2
    assert "实际排放强度" in res["总成本"]["说明"]
    assert "默认值" not in res["总成本"]["说明"]
    assert res["风险等级"] == "低"


def test_weight_only_uses_default_and_mentions_estimate(tmp_path, monkeypatch):
    _install_data(tmp_path, monkeypatch, _data())
    _price_ok(monkeypatch)

    res = cbam.assess_cbam("25231000", "DE", weight_tons=10)
    assert res["排放值来源"] == "默认值" and res["匹配编码"] == "252310"
    lo, hi = (round(x * 10, 2) for x in res["每吨成本区间_eur"])  # 总成本 = 每吨成本 × 重量
    assert res["总成本"]["成本区间_eur"] == [lo, hi]
    assert res["每吨成本区间_eur"] == [round(1.3 * 1.1 * PRICE, 2), round(1.39 * 1.1 * PRICE, 2)]
    assert "默认排放值" in res["总成本"]["说明"]
    assert "10%" in res["说明"]

    # 数据文件声明“正式期默认值并非普遍允许”时，说明中必须提示仅为估算
    _install_data(tmp_path, monkeypatch, _data(rules={**_data()["rules"], "default_values_allowed": False}))
    res = cbam.assess_cbam("25232100", "DE", weight_tons=10)
    assert res["排放值来源"] == "默认值" and "仅为估算" in res["说明"]


# ── 免费配额调整 ──

FA = {"first_year": 2026, "cbam_factor": {"2026": 0.975}, "cbam_factor_default_after_last_year": 0.0,
      "cscf": {"default": 1.0}, "sectors_without_benchmark": ["electricity"]}
BENCH = {
    "72085100": {"a": [{"value": 1.0, "route": ""}],
                 "b": [{"value": 1.4, "route": "(A)"}, {"value": 0.4, "route": "(B)"}]},
    "72085200": {"a": [], "b": [{"value": 0.6, "route": ""}]},
    "25231000": {"a": [{"value": 0.7, "route": ""}], "b": [{"value": 0.666, "route": ""}]},
}


def _fa_data(**overrides) -> dict:
    return _data(free_allocation=FA, benchmarks=BENCH, **overrides)


def test_free_allocation_deducts_benchmark_on_default_values(tmp_path, monkeypatch):
    """按默认值：扣减量 = 调整系数 × 修正系数 × 基准值（B 列），成本按扣减后的排放强度计算。"""
    _install_data(tmp_path, monkeypatch, _fa_data())
    _price_ok(monkeypatch)
    res = cbam.assess_cbam("7208", "DE", weight_tons=100)
    gross = round(3.187 * 1.1, 4)                         # 3.5057
    fa = res["免费配额调整"]
    assert fa["年份"] == 2026 and fa["cbam调整系数"] == 0.975 and fa["跨行业修正系数"] == 1.0
    # 7208 下两个 8 位编码的 B 列基准值 1.4 / 0.4 / 0.6 → 下限按最大、上限按最小
    assert fa["基准值区间_tCO2每吨"] == [0.4, 1.4]
    assert fa["每吨扣减量区间_tCO2"] == [round(0.975 * 0.4, 6), round(0.975 * 1.4, 6)]
    assert fa["调整前每吨成本区间_eur"] == [round(gross * PRICE, 2)] * 2
    assert res["每吨成本区间_eur"] == [round((gross - 0.975 * 1.4) * PRICE, 2),
                                        round((gross - 0.975 * 0.4) * PRICE, 2)]
    assert res["总成本"]["成本区间_eur"] == [round(x * 100, 2) for x in res["每吨成本区间_eur"]]
    assert "已扣除欧盟免费配额调整" in res["总成本"]["说明"]
    assert "未扣除已在出口国支付的碳价" in res["说明"]
    assert res["风险等级"] == "中"                        # 风险等级仍按调整前的排放强度（3.5）


def test_free_allocation_uses_column_a_for_actual_values(tmp_path, monkeypatch):
    _install_data(tmp_path, monkeypatch, _fa_data())
    _price_ok(monkeypatch)
    res = cbam.assess_cbam("72085100", "DE", weight_tons=10, actual_intensity=1.5)
    assert res["排放值来源"] == "实际值"
    assert res["免费配额调整"]["每吨扣减量区间_tCO2"] == [0.975, 0.975]   # A 列基准值 1.0
    assert res["每吨成本区间_eur"] == [round(0.525 * PRICE, 2)] * 2

    # 扣减量大于排放强度时计费排放强度为 0，不出现负数
    res = cbam.assess_cbam("72085100", "DE", weight_tons=10, actual_intensity=0.5)
    assert res["每吨成本区间_eur"] == [0.0, 0.0]
    assert res["免费配额调整"]["计费排放强度区间_tCO2每吨"] == [0.0, 0.0]


def test_free_allocation_not_applied_without_benchmark_or_for_electricity(tmp_path, monkeypatch):
    _install_data(tmp_path, monkeypatch, _fa_data())
    _price_ok(monkeypatch)
    res = cbam.assess_cbam("25232100", "DE")               # 该编码在基准值表中没有条目
    assert "免费配额调整" not in res and "未扣除 EU ETS 免费配额调整" in res["说明"]
    assert res["每吨成本区间_eur"] == [round(1.39 * 1.1 * PRICE, 2)] * 2

    res = cbam.assess_cbam("27160000", "DE")               # 电力没有按吨计的基准值
    assert "免费配额调整" not in res


def test_free_allocation_factor_follows_policy_year(tmp_path, monkeypatch):
    """2034 年起调整系数为 0：不再扣减，成本回到调整前。"""
    _install_data(tmp_path, monkeypatch, _fa_data(policy_version="2034Q1"))
    _price_ok(monkeypatch)
    res = cbam.assess_cbam("25231000", "DE")
    assert res["免费配额调整"]["年份"] == 2034
    assert res["免费配额调整"]["cbam调整系数"] == 0.0
    assert res["免费配额调整"]["每吨扣减量区间_tCO2"] == [0.0, 0.0]
    assert res["每吨成本区间_eur"] == [round(1.3 * 1.1 * PRICE, 2), round(1.39 * 1.1 * PRICE, 2)]


# 仿照真实基准值表（键都是 8 位编码）：720851 下有 72085120、72085191，没有 72085100 这个键
BENCH_NO_EXACT_KEY = {
    "72085120": {"a": [{"value": 1.0, "route": ""}], "b": [{"value": 1.4, "route": ""}]},
    "72085191": {"a": [{"value": 0.8, "route": ""}], "b": [{"value": 0.4, "route": ""}]},
}


@pytest.mark.parametrize("hs_code", ["72085100", "7208510010"])
def test_free_allocation_falls_back_to_6_digit_prefix(tmp_path, monkeypatch, hs_code):
    """8 位（及 10 位）编码不是基准值表的键：取前 6 位下全部编码的基准值，默认值和实际值两条路径都扣减。"""
    _install_data(tmp_path, monkeypatch, _data(free_allocation=FA, benchmarks=BENCH_NO_EXACT_KEY))
    _price_ok(monkeypatch)

    res = cbam.assess_cbam(hs_code, "DE")  # 按默认值：取 B 列
    fa = res["免费配额调整"]
    assert fa["基准值区间_tCO2每吨"] == [0.4, 1.4]
    assert fa["每吨扣减量区间_tCO2"] == [0.39, 1.365]
    gross = 3.187 * 1.1
    assert res["每吨成本区间_eur"] == [round((gross - 1.365) * PRICE, 2), round((gross - 0.39) * PRICE, 2)]

    res = cbam.assess_cbam(hs_code, "DE", actual_intensity=1.5)  # 按实际排放值：取 A 列
    fa = res["免费配额调整"]
    assert fa["基准值来源"].startswith("A 列") and fa["每吨扣减量区间_tCO2"] == [0.78, 0.975]
    assert res["每吨成本区间_eur"] == [round(0.525 * PRICE, 2), round(0.72 * PRICE, 2)]


@pytest.mark.parametrize("hs_code", ["25232100", "2523210010"])
def test_free_allocation_absent_without_benchmark_under_6_digit_prefix(tmp_path, monkeypatch, hs_code):
    """前 6 位下也没有基准值条目（表中只有 25231000，查询 25232100）：不扣减，并说明没有可用的基准值。"""
    _install_data(tmp_path, monkeypatch, _fa_data())
    _price_ok(monkeypatch)
    res = cbam.assess_cbam(hs_code, "DE")
    assert "免费配额调整" not in res
    assert "该商品没有可用的免费配额基准值" in res["说明"]
    assert res["每吨成本区间_eur"] == [round(1.39 * 1.1 * PRICE, 2)] * 2


def test_free_allocation_zero_deduction_wording(tmp_path, monkeypatch):
    """调整系数为 0、扣减量为 0：说明如实写“已不再扣减”，说明和总成本说明都不出现“已扣除”。"""
    _install_data(tmp_path, monkeypatch, _fa_data(policy_version="2034Q1"))
    _price_ok(monkeypatch)
    res = cbam.assess_cbam("25231000", "DE", weight_tons=10)
    assert res["免费配额调整"]["每吨扣减量区间_tCO2"] == [0.0, 0.0]
    assert "已不再扣减" in res["说明"]
    assert "已扣除" not in res["免费配额调整"]["note"]
    assert "已扣除" not in res["说明"] and "已扣除" not in res["总成本"]["说明"]
    expected = [round(1.3 * 1.1 * PRICE, 2), round(1.39 * 1.1 * PRICE, 2)]
    assert res["每吨成本区间_eur"] == expected
    assert res["总成本"]["成本区间_eur"] == [round(x * 10, 2) for x in expected]


def test_data_without_free_allocation_keeps_upper_bound(tmp_path, monkeypatch):
    """旧数据文件没有 free_allocation / benchmarks：行为与之前一致（上限估算）。"""
    _install_data(tmp_path, monkeypatch, _data())
    _price_ok(monkeypatch)
    res = cbam.assess_cbam("7208", "DE")
    assert "免费配额调整" not in res
    assert res["每吨成本区间_eur"] == [round(3.187 * 1.1 * PRICE, 2)] * 2


def test_not_covered_code(tmp_path, monkeypatch):
    _install_data(tmp_path, monkeypatch, _data())
    res = cbam.assess_cbam("8708", "DE")  # 未替换 requests.get：守卫生效，说明没有发网络请求
    assert res["适用"] is False and res["风险等级"] == "不适用"
    assert "不在 CBAM 商品覆盖清单" in res["原因"]
    assert res["排放值来源"] == "不适用" and res["每吨成本区间_eur"] is None and res["碳价"] is None
    assert res["degraded"] is False


def test_non_eu_country(tmp_path, monkeypatch):
    _install_data(tmp_path, monkeypatch, _data())
    res = cbam.assess_cbam("7208", "US")
    assert res["适用"] is False and res["风险等级"] == "不适用"
    assert "不是欧盟成员国" in res["原因"]
    assert res["国家代码"] == "US" and res["每吨成本区间_eur"] is None

    res = cbam.assess_cbam("7208", "no")  # 2027 年起才适用的欧洲经济区国家
    assert res["适用"] is False and "2027-01-01" in res["原因"]


def test_price_failure_with_old_cache_is_flagged_stale(tmp_path, monkeypatch):
    _install_data(tmp_path, monkeypatch, _data())
    _price_down(monkeypatch)
    cache_dir = cbam.comtrade_client.CACHE_DIR
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "cbam_price.json").write_text(json.dumps({
        "price_eur_per_t": 70.0, "date": "2020-01-01", "quarter": "Q1 2020", "period": "",
        "fetched_on": "2020-01-02", "url": PRICE_URL}), encoding="utf-8")

    res = cbam.assess_cbam("7208", "DE")
    assert res["适用"] is True and res["碳价"]["stale"] is True
    assert res["碳价"]["price_eur_per_t"] == 70.0
    assert res["每吨成本区间_eur"] == [round(3.187 * 1.1 * 70.0, 2)] * 2
    assert res["degraded"] is False


def test_price_failure_without_cache_degrades(tmp_path, monkeypatch):
    _install_data(tmp_path, monkeypatch, _data())
    _price_down(monkeypatch)

    res = cbam.assess_cbam("7208", "DE", weight_tons=5)  # 不得抛异常
    assert res["适用"] is True and res["degraded"] is True
    assert res["碳价"] is None and res["每吨成本区间_eur"] is None
    assert res["总成本"]["成本区间_eur"] is None and "碳价" in res["总成本"]["说明"]
    assert "碳价" in res["说明"]


def _write_price_cache(fetched_on: str) -> None:
    """在（已隔离的）缓存目录写入一份缓存价格。"""
    cache_dir = cbam.comtrade_client.CACHE_DIR
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "cbam_price.json").write_text(json.dumps({
        "price_eur_per_t": 75.28, "date": "2026-07-06", "quarter": "Q2 2026", "period": "",
        "fetched_on": fetched_on, "url": PRICE_URL}), encoding="utf-8")


def test_fetch_price_false_uses_stale_cache_without_http(tmp_path, monkeypatch):
    _install_data(tmp_path, monkeypatch, _data())
    _write_price_cache("2020-01-02")  # 未替换 requests.get：一旦发请求，守卫会让用例失败

    res = cbam.assess_cbam("7208", "DE", fetch_price=False)
    assert res["适用"] is True and res["degraded"] is False
    assert res["碳价"]["price_eur_per_t"] == 75.28 and res["碳价"]["stale"] is True
    assert "未联网" in res["碳价"]["note"] and "可能已过期" in res["说明"]
    assert res["每吨成本区间_eur"] == [round(3.187 * 1.1 * 75.28, 2)] * 2


def test_fetch_price_false_keeps_todays_cache_fresh(tmp_path, monkeypatch):
    _install_data(tmp_path, monkeypatch, _data())
    today = datetime.now(timezone.utc).date().isoformat()
    _write_price_cache(today)

    res = cbam.assess_cbam("7208", "DE", fetch_price=False)
    assert res["碳价"]["stale"] is False and res["碳价"]["fetched_on"] == today
    assert res["每吨成本区间_eur"] == [round(3.187 * 1.1 * 75.28, 2)] * 2


def test_fetch_price_false_without_cache_returns_no_price(tmp_path, monkeypatch):
    _install_data(tmp_path, monkeypatch, _data())

    res = cbam.assess_cbam("7208", "DE", weight_tons=3, fetch_price=False)  # 不得抛异常
    assert res["适用"] is True and res["碳价"] is None and res["每吨成本区间_eur"] is None
    assert res["degraded"] is True and "不联网" in res["说明"]
    assert res["总成本"]["成本区间_eur"] is None
    assert res["风险等级"] == "中"  # 风险等级只取决于排放强度，不需要碳价


def test_invalid_weight_is_reported_not_raised(tmp_path, monkeypatch):
    _install_data(tmp_path, monkeypatch, _data())
    res = cbam.assess_cbam("7208", "DE", weight_tons=-5, fetch_price=False)
    assert res["适用"] is True and res["总成本"]["成本区间_eur"] is None
    assert res["总成本"]["重量_吨"] is None and "无效" in res["总成本"]["说明"]


def test_unrecognizable_country_code(tmp_path, monkeypatch):
    _install_data(tmp_path, monkeypatch, _data())
    res = cbam.assess_cbam("7208", "DEU")
    assert res["适用"] is False and "无法识别" in res["原因"]


@pytest.mark.parametrize("hs_code, expected", [
    ("72085100", "7208"),      # 8 位编码解析到 4 位 CN 编码
    ("7208.51.00", "7208"),    # 带点写法
    ("7208510010", "7208"),    # 10 位编码只取前 8 位再匹配
    ("2523100010", "252310"),  # 10 位编码解析到 6 位 CN 编码
    ("2523", "2523"),          # 4 位编码直接匹配
])
def test_longest_prefix_matching(tmp_path, monkeypatch, hs_code, expected):
    _install_data(tmp_path, monkeypatch, _data())
    res = cbam.assess_cbam(hs_code, "DE", fetch_price=False)  # 不需要碳价：不联网
    assert res["适用"] is True and res["匹配编码"] == expected


@pytest.mark.parametrize("fullwidth, halfwidth", [("７２０８", "7208"), ("７２０８５１００", "72085100")])
def test_fullwidth_digit_codes_match_halfwidth(tmp_path, monkeypatch, fullwidth, halfwidth):
    """全角数字编码按半角处理：结果与半角编码完全一致。"""
    _install_data(tmp_path, monkeypatch, _fa_data())
    _write_price_cache(datetime.now(timezone.utc).date().isoformat())  # 用当日缓存价格，不联网

    res = cbam.assess_cbam(fullwidth, "DE", weight_tons=10, fetch_price=False)
    assert res == cbam.assess_cbam(halfwidth, "DE", weight_tons=10, fetch_price=False)
    assert res["hs_code"] == halfwidth and res["适用"] is True and res["匹配编码"] == "7208"
    assert res["每吨成本区间_eur"] == [round((3.187 * 1.1 - 0.975 * 1.4) * 75.28, 2),
                                        round((3.187 * 1.1 - 0.975 * 0.4) * 75.28, 2)]


@pytest.mark.parametrize("hs_code", ["31056000", "7204", "7204000010"])
def test_annex_I_exclusions_are_not_covered(tmp_path, monkeypatch, hs_code):
    _install_data(tmp_path, monkeypatch, _data())
    res = cbam.assess_cbam(hs_code, "DE")
    assert res["适用"] is False and "排除" in res["原因"]


def test_missing_data_file_degrades(tmp_path, monkeypatch):
    monkeypatch.setattr(cbam, "DATA_PATH", tmp_path / "missing" / "cbam_codes.json")
    res = cbam.assess_cbam("7208", "DE", 10, 2.0)
    assert res["适用"] is False and res["degraded"] is True
    assert "cbam_codes.json" in res["说明"] and res["风险等级"] == "不适用"


@pytest.mark.parametrize("args", [(None, None), ("", ""), ("abc", "de"), ("72", "DE"),
                                  ("7208", "DE", "x", "y"), ("7208", "DE", -5, None), ("7208", "ZZ")])
def test_bad_inputs_never_raise(tmp_path, monkeypatch, args):
    _install_data(tmp_path, monkeypatch, _data())
    res = cbam.assess_cbam(*args, fetch_price=False)
    assert all(key in res for key in REQUIRED_KEYS)
    assert isinstance(res["适用"], bool)


def test_goods_without_default_value(tmp_path, monkeypatch):
    _install_data(tmp_path, monkeypatch, _data())
    _price_ok(monkeypatch)
    res = cbam.assess_cbam("27160000", "DE")
    assert res["适用"] is True and res["排放值来源"] == "不适用" and res["默认排放值"] is None
    assert res["每吨成本区间_eur"] is None and res["风险等级"] == "不适用"
    assert res["品类"] == "电力 / Electricity"


# ── build_cbam_data ──

def _synthetic_sources(tmp_path: Path) -> Path:
    openpyxl = pytest.importorskip("openpyxl", reason="构建 CBAM 数据需要 openpyxl")
    src = tmp_path / "cbam_sources"
    src.mkdir()
    (src / "sources.json").write_text(json.dumps({
        "policy_version": "2026Q4", "as_of": "2026-12-05",
        "price_source": {"url": PRICE_URL, "type": "third_party", "name": "CBAM Guide API"},
        "rules": {"default_values_allowed": True, "de_minimis_tonnes_per_year": 50,
                  "default_values_origin_country": "China",
                  "markup_by_sector": {"cement": {"2026": 0.1, "2027": 0.2}, "iron_and_steel": {"2026": 0.1}},
                  "risk_thresholds_tco2_per_t": {"high": 4.0, "medium": 2.0},
                  "eea_extension": {"countries": ["NO", "IS"], "applies_from": "2027-01-01"}, "note": "n"},
        "eu_countries": list(EU27),
        "sectors": {"cement": "水泥 / Cement", "iron_and_steel": "钢铁 / Iron and steel"},
        "sources": [
            {"file": "coverage.xlsx", "role": "coverage", "title": "coverage", "url": "https://example.org/1"},
            {"file": "defaults.xlsx", "role": "default_values", "title": "defaults", "url": "https://example.org/2"},
            {"file": "old.xlsx", "role": "reference_only", "title": "old", "url": "https://example.org/3"},
        ],
    }), encoding="utf-8")

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "CN codes"
    ws.append(["CN Code", None, "Family", "Aggregated goods category", "CN Name"])
    ws.append([None] * 5)
    for row in [("7208", "72080000", "Iron and Steel", "Iron or steel products", "Hot-rolled flat products"),
                ("2523 21 00", "25232100", "Cement", "Cement", "White portland cement"),
                ("7203", "72030000", "Iron and Steel", "Direct reduced iron", "DRI"),
                ("3102 10 10", "31021010", "Fertilizers", "Urea", "Urea containing > 45% nitrogen")]:
        ws.append(row)
    wb.save(src / "coverage.xlsx")

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "China"
    ws.append(["China"])
    ws.append(["Product CN Code / TARIC Code", "Description", "direct", "indirect", "total", "route"])
    ws.append(["Cement"])
    for row in [("2523 10 00 10", "White clinker", "1,240", "0,060", "1,300", ""),
                ("2523 10 00 90", "Other clinker", "1,350", "0,040", "1,390", ""),
                ("2523 21 00", "White Portland cement", "1,250", "0,140", "1,390", ""),
                ("2523 30 00", "Aluminous cement", "-", "-", "-", "")]:
        ws.append(row)
    ws.append(["Iron and steel"])
    for row in [("7208", "Flat-rolled", "3,187", "N/A", "3,187", "(C)"), ("7203", "DRI", "-", "N/A", "-", "")]:
        ws.append(row)
    ws.append(["Fertilisers"])
    ws.append(("3102 10 19", "Urea", "2,700", "0,140", "2,850", ""))
    ws = wb.create_sheet("_Other Countries and Territorie")  # Excel 工作表名最长 31 个字符
    ws.append(["Other"])
    ws.append(["Product CN Code / TARIC Code", "Description", "direct", "indirect", "total", "route"])
    ws.append(["Cement"])
    ws.append(("2523 30 00", "Aluminous cement", "1,890", "0,140", "2,030", ""))
    ws.append(["Iron and steel"])
    ws.append(("7203", "DRI", "1,325", "N/A", "1,325", ""))
    wb.save(src / "defaults.xlsx")
    return src


def test_builder_produces_required_keys_from_synthetic_sources(tmp_path):
    src = _synthetic_sources(tmp_path)
    out = tmp_path / "export" / "cbam_codes.json"

    payload = build_cbam_data.build(src, out, as_of="2026-12-05")
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved == payload
    for key in ("policy_version", "reviewed_at", "next_review", "price_source", "rules", "eu_countries",
                "goods", "sources"):
        assert key in payload, f"缺少顶层字段 {key}"
    assert payload["policy_version"] == "2026Q4" and payload["reviewed_at"] == "2026-12-05"
    assert payload["next_review"] == "2027-01-01"
    assert len(payload["eu_countries"]) == 27 and payload["eu_countries"][0] == "AT"
    assert payload["price_source"]["url"] == PRICE_URL and payload["price_source"]["type"] == "third_party"
    assert payload["rules"]["default_values_allowed"] is True
    assert payload["rules"]["de_minimis_tonnes_per_year"] == 50
    assert payload["cbam_countries"] == EU27  # 挪威、冰岛 2027 年才适用
    assert [s["title"] for s in payload["sources"]] == ["coverage", "defaults"]  # 留档文件不进入运行时数据

    goods = {g["cn_code"]: g for g in payload["goods"]}
    assert goods["7208"]["category"] == "钢铁 / Iron and steel"
    assert goods["7208"]["default_intensity"]["total"] == 3.187
    assert goods["7208"]["default_intensity"]["markup"] == 0.1
    assert goods["7208"]["cn_name"] == "Hot-rolled flat products"
    # 同一 8 位编码下有两个 TARIC 细分：取值给区间
    assert goods["25231000"]["default_intensity"]["range"] == [1.3, 1.39]
    assert goods["25231000"]["default_intensity"]["total"] == 1.39
    # 中国表为 “-” 时回落到 “Other countries and territories” 表
    assert goods["25233000"]["default_intensity"]["origin"] == "Other countries and territories"
    assert goods["25233000"]["default_intensity"]["total"] == 2.03
    # 中国表没有值的 4 位编码同样回落（“7203” 及其下更细的编码）
    dri = goods["7203"]["default_intensity"]
    assert dri["origin"] == "Other countries and territories" and dri["total"] == 1.325
    # 补齐出来的上级编码可以匹配，且 4 位水泥品目视为整体覆盖
    assert goods["2523"]["coverage"] == "full" and goods["2523"]["default_intensity"]["range"] == [1.3, 1.39]
    assert goods["7203"]["coverage"] == "full"
    # 默认值表中没有的编码：不编造数值，只提示现行表中同一税目下有数值的编码
    assert goods["31021010"]["default_intensity"] is None
    assert "31021019" in goods["31021010"]["default_note"]


def test_builder_review_flags(tmp_path):
    src = _synthetic_sources(tmp_path)
    out = tmp_path / "cbam_codes.json"
    first = build_cbam_data.build(src, out, as_of="2026-12-05")

    # 季度复核未发现变化：刷新复核日期、下次复核推进一个季度、版本号不变
    same = build_cbam_data.build(src, out, as_of="2026-12-20", confirm_reviewed=True)
    assert same["content_hash"] == first["content_hash"]
    assert same["policy_version"] == "2026Q4"
    assert same["reviewed_at"] == "2026-12-20" and same["next_review"] == "2027-04-01"

    # 数据源变化后不能再用 --confirm-reviewed
    cfg_path = src / "sources.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg["rules"]["de_minimis_tonnes_per_year"] = 80
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    with pytest.raises(SystemExit):
        build_cbam_data.build(src, out, as_of="2026-12-21", confirm_reviewed=True)

    # 政策变化：用 --policy-version 写入新版本号
    changed = build_cbam_data.build(src, out, as_of="2027-01-05", policy_version="2027Q1")
    assert changed["policy_version"] == "2027Q1" and changed["reviewed_at"] == "2027-01-05"
    assert changed["next_review"] == "2027-04-01"
    assert changed["rules"]["de_minimis_tonnes_per_year"] == 80
    assert "NO" in changed["cbam_countries"] and "IS" in changed["cbam_countries"]  # 2027 年起适用
    goods = {g["cn_code"]: g for g in changed["goods"]}
    assert goods["25232100"]["default_intensity"]["markup"] == 0.2  # 加成比例随政策年度取档
    assert goods["7208"]["default_intensity"]["markup"] == 0.1

    with pytest.raises(SystemExit):
        build_cbam_data.build(src, out, as_of="2027-01-05", policy_version="2027")

    # 重复构建不会让复核信息倒退
    again = build_cbam_data.build(src, out)
    assert again["policy_version"] == "2027Q1" and again["reviewed_at"] == "2027-01-05"


def _benchmark_workbook(path: Path) -> None:
    """生成基准值表（Benchmarks 工作表）：列依次为 CN 编码、描述、A 列、A 列工艺路线、B 列、B 列工艺路线。"""
    openpyxl = pytest.importorskip("openpyxl", reason="构建 CBAM 数据需要 openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Benchmarks"
    ws.append(["CN Code", "Description", "A", "route", "B", "route"])
    ws.append(["7208 10 00", "goods 72081000", 2.23, "(A)", 1.37, "(B)"])
    ws.append(["7208 51 20", "goods 72085120", 1.0, "(A)"])       # 行末 B 列的两格为空
    ws.append([None, None, None, None, 0.4, "(B)"])                # 续行：沿用上一个编码
    ws.append(["72085200", "goods 72085200", None, None, 0.6])     # 行末 B 列工艺路线为空
    wb.save(path)


def test_load_benchmarks_reads_rows_with_trailing_empty_cells(tmp_path):
    """行末单元格为空的表格：load_benchmarks 不报错，且 A 列、B 列的数值读取正确。"""
    path = tmp_path / "benchmarks.xlsx"
    _benchmark_workbook(path)
    out = build_cbam_data.load_benchmarks(path)
    assert out == {
        "72081000": {"a": [{"value": 2.23, "route": "(A)"}], "b": [{"value": 1.37, "route": "(B)"}]},
        "72085120": {"a": [{"value": 1.0, "route": "(A)"}], "b": [{"value": 0.4, "route": "(B)"}]},
        "72085200": {"a": [], "b": [{"value": 0.6, "route": ""}]},
    }


def test_load_benchmarks_pads_rows_with_fewer_than_6_columns(tmp_path, monkeypatch):
    """读取器返回的行不足 6 列（行末空单元格缺失）时按空值补齐，不因下标越界报错。"""
    class _Sheet:
        def iter_rows(self, **kwargs):
            return iter([("72085120", "goods 72085120", 1.0, "(A)"),
                         ("72085200", "goods 72085200", None, None, 0.6)])

    class _Workbook:
        sheetnames = ["Benchmarks"]

        def __getitem__(self, title):
            return _Sheet()

        def close(self):
            pass

    monkeypatch.setattr(build_cbam_data, "_open_workbook", lambda path: _Workbook())
    out = build_cbam_data.load_benchmarks(tmp_path / "benchmarks.xlsx")
    assert out == {
        "72085120": {"a": [{"value": 1.0, "route": "(A)"}], "b": []},
        "72085200": {"a": [], "b": [{"value": 0.6, "route": ""}]},
    }


def test_builder_warns_when_benchmark_file_missing(tmp_path, capsys):
    """配置了免费配额但基准值文件不存在：构建继续，输出中明确提示免费配额调整未写入数据文件。"""
    src = _synthetic_sources(tmp_path)
    cfg_path = src / "sources.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg["free_allocation"] = FA
    cfg["sources"].append({"file": "benchmarks.xlsx", "role": "benchmarks",
                           "title": "benchmarks", "url": "https://example.org/4"})
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    out = tmp_path / "cbam_codes.json"

    payload = build_cbam_data.build(src, out, as_of="2026-12-05")
    assert "免费配额调整未写入数据文件（基准值文件不存在）" in capsys.readouterr().out
    assert "free_allocation" not in payload and "benchmarks" not in payload
    assert payload["policy_version"] == "2026Q4" and payload["goods"]

    # 基准值文件就位后正常写入，不再提示
    _benchmark_workbook(src / "benchmarks.xlsx")
    payload = build_cbam_data.build(src, out, as_of="2026-12-05")
    assert "免费配额调整未写入数据文件" not in capsys.readouterr().out
    assert payload["benchmarks"]["72085120"] == {"a": [{"value": 1.0, "route": "(A)"}],
                                                 "b": [{"value": 0.4, "route": "(B)"}]}
    assert payload["free_allocation"]["cbam_factor"] == {"2026": 0.975}
