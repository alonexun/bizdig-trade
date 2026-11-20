"""
export_compute 本地计算单元测试
================
自 bizdig-webapp/tests/export/test_export_engine.py 迁移适配：
  - 删除 export_engine（recommend_source/market/scenario mock）相关用例（该模块未迁移）
  - 删除过时的 _analyze_lifecycle 用例（源模块已不存在该函数）
  - 追加 trade_baseline 提取用例（自 test_trade_baseline_injection.py 移植，
    剥离其中依赖 export_prompts 的 3 个用例）与 export_store 回归用例
"""

import json

import pytest

from tools import export_compute as compute


# ── Pre-AI 计算函数测试 ──

def test_normalize_keyword():
    assert compute.normalize_keyword("  锂电池  ") == "锂电池"
    assert compute.normalize_keyword("Li-Ion Battery") == "li-ion battery"
    assert compute.normalize_keyword("光伏组件，新能源") == "光伏组件 新能源"


def test_match_hs_code():
    results = compute.match_hs_code("lithium ion battery")
    assert len(results) > 0, "Should match HS codes for lithium"
    assert any("8507" in r["hscode"] for r in results), "8507xx should be in lithium results"


def test_match_hs_code_no_match():
    results = compute.match_hs_code("xyz不存在的商品")
    assert isinstance(results, list)


def test_classify_industry():
    hs = compute.match_hs_code("lithium ion battery")
    industry = compute.classify_industry(hs)
    assert "primary_industry" in industry
    if hs:
        assert "section" in industry


def test_match_industrial_parks():
    hs = compute.match_hs_code("锂电池")
    ind = compute.classify_industry(hs)
    parks = compute.match_industrial_parks("锂电池", ind)
    assert isinstance(parks, list)


def test_compute_cluster_stats():
    parks = compute.match_industrial_parks("锂电池", compute.classify_industry(compute.match_hs_code("锂电池")))
    stats = compute.compute_cluster_stats(parks)
    assert "total_parks" in stats
    assert "top_city" in stats


def test_pre_filter_markets():
    hs = compute.match_hs_code("锂电池")
    markets = compute.pre_filter_markets(hs)
    assert len(markets) >= 5


def test_analyze_lifecycle_trend():
    trend = compute.analyze_lifecycle_trend("US")
    assert "lifecycle_stage" in trend


def test_pre_screen_geopolitical_risk():
    risk = compute.pre_screen_geopolitical_risk("US", "美国")
    assert risk["risk_assessment_skipped"] is True  # stub returns True


# ── Post-AI 计算函数测试 ──

def test_cross_validate():
    ai = {"industry_clusters": [{"city": "深圳"}, {"city": "宁德"}]}
    local = [{"cluster_city": "深圳"}, {"cluster_city": "东莞"}]
    result = compute.cross_validate(ai, local)
    assert result["match_count"] == 1
    assert result["validation"] == "ok"


def test_cross_validate_empty():
    ai = {"industry_clusters": []}
    result = compute.cross_validate(ai, [])
    assert result["validation"] == "no_ai_output"


def test_validate_merchants():
    valid = [{"name": "宁德时代"}, {"name": "比亚迪"}]
    result = compute.validate_merchants(valid)
    assert result["valid_count"] == 2


def test_validate_merchants_empty():
    result = compute.validate_merchants([])
    assert result["valid_count"] == 0
    assert "empty_merchant_list" in result["flags"]


def test_compute_confidence_high():
    local = {"total_parks": 500, "total_clusters": 5}
    cross = {"validation": "ok", "match_count": 3, "total_ai": 5}
    merchant = {"valid_count": 5, "total": 5}
    conf = compute.compute_confidence(local, cross, merchant)
    assert conf["score"] >= 0.7
    assert conf["level"] in ("high", "medium")


def test_compute_confidence_low():
    local = {"total_parks": 0, "total_clusters": 0}
    cross = {"validation": "low_match", "match_count": 0, "total_ai": 5}
    merchant = {"valid_count": 0, "total": 0, "flags": ["empty_merchant_list"]}
    conf = compute.compute_confidence(local, cross, merchant)
    assert conf["score"] >= 0.49  # base 0.5, no bonuses
    assert conf["score"] <= 0.55


def test_enrich_geo():
    parks = [{"cluster_city": "深圳", "park_count": 100}]
    enriched = compute.enrich_geo(parks)
    assert enriched[0]["lat"] != 0
    assert enriched[0]["lng"] != 0


def test_enrich_geo_unknown_city():
    parks = [{"cluster_city": "火星市", "park_count": 1}]
    enriched = compute.enrich_geo(parks)
    assert enriched[0]["lat"] == 0


def test_build_geojson():
    parks = [{"cluster_city": "深圳", "park_count": 100, "lat": 22.54, "lng": 114.06}]
    conf = {"level": "high"}
    geojson = compute.build_geojson(parks, conf)
    assert geojson["type"] == "FeatureCollection"
    assert len(geojson["features"]) == 1
    assert geojson["features"][0]["properties"]["marker_color"] == "#66BB6A"


# ── 生命周期趋势边界测试 ──
# （原 test_analyze_lifecycle_with_sample_data 已删除：源模块不存在
#   _analyze_lifecycle 函数，为过时用例；边界行为已由
#   test_market_recommend_fix.py 中的 _analyze_lifecycle_dual 用例覆盖）

# ── 贸易基线提取（自 bizdig-webapp/tests/test_trade_baseline_injection.py 移植）──

def test_extract_trade_baseline_with_match():
    """有匹配 HS 编码时，extract_trade_baseline 应返回真实出口数据"""
    hs_matches = [{"hscode": "850760", "product_en": "Lithium-ion accumulators", "score": 10}]
    result = compute.extract_trade_baseline(hs_matches)

    assert result["has_data"] is True, f"应该有匹配数据，got has_data={result['has_data']}"
    assert "850760" in result["matched_export_data"], \
        f"应包含 850760，keys={list(result['matched_export_data'].keys())}"
    assert result["total_export_value_2023"] > 0, \
        f"2023年出口额应>0，got {result['total_export_value_2023']}"
    assert result["china_macro"]["gdp_usd"] > 0, "GDP 应>0"
    assert result["china_macro"]["exports_pct_gdp"] > 0, "出口占比应>0"


def test_extract_trade_baseline_no_match():
    """无匹配 HS 编码时，has_data=False 但不报错"""
    hs_matches = [{"hscode": "999999", "product_en": "No such product", "score": 1}]
    result = compute.extract_trade_baseline(hs_matches)
    assert result["has_data"] is False, f"应该无匹配，got has_data={result['has_data']}"
    assert result["matched_export_data"] == {}, \
        f"导出数据应为空，got {result['matched_export_data']}"


def test_trade_baseline_loose_match():
    """宽松匹配：4位HS前缀匹配也能找到数据"""
    hs_matches = [{"hscode": "850790", "product_en": "Lithium battery parts"}]
    result = compute.extract_trade_baseline(hs_matches)
    if result["has_data"]:
        assert any(k.startswith("8507") for k in result["matched_export_data"])


# ── export_store 回归 ──

def test_export_store_roundtrip(monkeypatch, tmp_path):
    """save_report → get_report → list_reports 往返（临时 DB）"""
    import tools.export_store as store

    monkeypatch.setattr(store, "DB_PATH", tmp_path / "export_reports.sqlite")
    store.init_export_db()

    rid = store.save_report("锂电池", "source", {"a": 1}, cache_key="k1")
    got = store.get_report(rid)
    assert got["keyword"] == "锂电池"
    assert json.loads(got["result_json"]) == {"a": 1}

    # 同 cache_key INSERT OR REPLACE → 仍为 1 条
    store.save_report("锂电池", "source", {"a": 2}, cache_key="k1")
    assert len(store.list_reports(keyword="锂")) == 1

    store.save_report("光伏", "source", {"b": 1}, cache_key="k2")
    assert len(store.list_reports()) == 2
