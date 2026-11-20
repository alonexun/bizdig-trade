"""
数据字典完整性测试
==================
对 4 个 data/export/*.json 字典文件进行完整性校验。
"""

import json
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "export"


def test_hs_code_dict():
    """HS 编码字典：验证字段齐全、section 覆盖、数量合理。"""
    path = DATA_DIR / "hs_code_dict.json"
    assert path.exists(), f"hs_code_dict.json not found at {path}"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert len(data) >= 5000, f"HS entries should be >= 5000, got {len(data)}"

    required_fields = {"product_en", "section", "section_name_cn", "keywords", "parent_hs4", "parent_chapter", "level"}
    sections = set()
    kw_count = 0
    for code, entry in list(data.items())[:100]:  # 抽查前 100
        missing = required_fields - set(entry.keys())
        assert not missing, f"HS {code} missing fields: {missing}"
        assert isinstance(entry["keywords"], list), f"HS {code} keywords should be list"
        assert len(entry["keywords"]) >= 1, f"HS {code} should have >=1 keywords"
        kw_count += len(entry["keywords"])
        sections.add(entry["section"])

    print(f"[PASS] HS dict: {len(data)} entries, avg_kw={kw_count/100:.1f}, sections={len(sections)}")


def test_industry_keywords():
    """行业关键词字典：验证行业数、字段完整性。"""
    path = DATA_DIR / "industry_keywords.json"
    assert path.exists(), f"industry_keywords.json not found at {path}"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert len(data) >= 10, f"Industries should be >= 10, got {len(data)}"

    required = {"industry", "hs_chapters", "park_tags", "total_parks", "typical_clusters"}
    for entry in data:
        missing = required - set(entry.keys())
        assert not missing, f"Industry {entry.get('industry','?')} missing: {missing}"
        assert entry["total_parks"] >= 0, f"total_parks should be >= 0"
        assert isinstance(entry["typical_clusters"], list)

    tagged = sum(e["total_parks"] for e in data)
    print(f"[PASS] Industry dict: {len(data)} industries, {tagged} tagged parks")


def test_trade_baseline():
    """贸易基线字典：验证宏观指标和 HS 数据非空。"""
    path = DATA_DIR / "trade_baseline.json"
    assert path.exists(), f"trade_baseline.json not found at {path}"
    data = json.loads(path.read_text(encoding="utf-8"))

    macro = data.get("china_macro", {})
    assert len(macro) >= 2, f"china_macro should have >= 2 indicators"
    assert "gdp_usd" in macro, "china_macro should contain gdp_usd"

    hs_data = data.get("hs_export_data", {})
    assert len(hs_data) >= 1, f"hs_export_data should have >= 1 HS codes"

    print(f"[PASS] Trade baseline: {len(macro)} macro indicators, {len(hs_data)} HS codes")


def test_market_profiles():
    """市场画像字典：验证国家数、GDP 字段。"""
    path = DATA_DIR / "market_profiles.json"
    assert path.exists(), f"market_profiles.json not found at {path}"
    data = json.loads(path.read_text(encoding="utf-8"))

    # 过滤占位元数据键
    countries = {k: v for k, v in data.items() if not k.startswith("_")}
    assert len(countries) >= 10, f"Countries should be >= 10, got {len(countries)}"

    for code, profile in countries.items():
        assert "gdp_usd" in profile, f"{code} missing gdp_usd"
        assert profile["gdp_usd"] > 0, f"{code} gdp_usd should be > 0"

    trend_count = sum(1 for v in countries.values() if "import_trend" in v)
    print(f"[PASS] Market profiles: {len(countries)} countries, {trend_count} with import trends")


if __name__ == "__main__":
    test_hs_code_dict()
    test_industry_keywords()
    test_trade_baseline()
    test_market_profiles()
    print("\n=== ALL DICT TESTS PASSED ===")
