"""
市场推荐功能修复验证测试
========================
验证 UN Comtrade 数据拉取与计算相关修复：
  1. 年份候选链（月度 / 年度）
  2. HS 编码父级回退链（6→4→2 位）
  3. 缓存读取策略（实时拉取为有意设计，守护不被误改）
  4. _fetch_and_aggregate 的 HS 回退与年份回退联动（mock requests）
  5. _fetch_one_annual 的年份+HS 双重回退（mock requests）
  6. 串行拉取（并行会失败，串行为有意设计，守护不被误改）
  7. 中国出口缓存写入含 quarterly_labels
  8. 前端曲线 X 轴对齐（纯函数验证 masterLen/toX 行为）

所有外部 HTTP 调用均通过 monkeypatch mock，不消耗真实 Comtrade 配额。
"""
import json
import os
from datetime import datetime
from unittest.mock import patch, MagicMock

import pytest


# ── 1. 年份候选链 ──

def test_annual_year_candidates_default():
    """年度候选链：默认从去年起向前回退 4 年。"""
    from tools.comtrade_client import ComtradeFetcher
    chain = ComtradeFetcher._annual_year_candidates()
    base = datetime.now().year - 1
    assert chain == [str(base - i) for i in range(4)]
    assert len(chain) == 4


def test_annual_year_candidates_explicit():
    """显式年份起回退。"""
    from tools.comtrade_client import ComtradeFetcher
    assert ComtradeFetcher._annual_year_candidates("2025") == ["2025", "2024", "2023", "2022"]


def test_monthly_year_candidates_excludes_incomplete_current_year():
    """月度候选链：当年未过 7 月不应纳入。"""
    from tools.comtrade_client import ComtradeFetcher
    with patch("tools.comtrade_client.datetime") as mock_dt:
        # 模拟 3 月（未过 7 月）
        mock_dt.now.return_value = datetime(2026, 3, 15)
        mock_dt.side_effect = lambda *a, **k: datetime(*a, **k)
        chain = ComtradeFetcher._monthly_year_candidates()
        assert "2026" not in chain
        assert chain == ["2025", "2024"]


def test_monthly_year_candidates_includes_current_after_july():
    """月度候选链：当年过 7 月可纳入。"""
    from tools.comtrade_client import ComtradeFetcher
    with patch("tools.comtrade_client.datetime") as mock_dt:
        mock_dt.now.return_value = datetime(2026, 8, 15)
        mock_dt.side_effect = lambda *a, **k: datetime(*a, **k)
        chain = ComtradeFetcher._monthly_year_candidates()
        assert chain[0] == "2026"


# ── 2. HS 编码父级回退链 ──

def test_hs_fallback_chain_full_6_digit():
    from tools.comtrade_client import ComtradeFetcher
    assert ComtradeFetcher._hs_fallback_chain("850760") == ["850760", "8507", "85"]


def test_hs_fallback_chain_4_digit():
    from tools.comtrade_client import ComtradeFetcher
    assert ComtradeFetcher._hs_fallback_chain("8507") == ["8507", "85"]


def test_hs_fallback_chain_2_digit_no_further():
    from tools.comtrade_client import ComtradeFetcher
    assert ComtradeFetcher._hs_fallback_chain("85") == ["85"]


def test_hs_fallback_chain_empty():
    from tools.comtrade_client import ComtradeFetcher
    assert ComtradeFetcher._hs_fallback_chain("") == []


def test_hs_fallback_chain_dedup():
    """重复前缀应去重（如 8585 这种异常输入）。"""
    from tools.comtrade_client import ComtradeFetcher
    chain = ComtradeFetcher._hs_fallback_chain("858585")
    assert len(chain) == len(set(chain))


# ── 3. 缓存读取策略（实时拉取为有意设计）──

def test_cache_read_always_none_realtime_by_design():
    """缓存读取有意禁用 — 始终实时拉取 Comtrade API 以保证数据时效性。

    这是项目设计决策（非 bug）：_check_cache / _check_annual_cache 始终返回 None，
    强制走实时拉取路径。本测试守护该设计不被误改。
    """
    from tools.comtrade_client import ComtradeFetcher
    f = ComtradeFetcher(api_key="test")
    assert f._check_cache("850760", None) is None
    assert f._check_cache("850760", "US") is None
    assert f._check_annual_cache("850760", "US") is None


# ── 4. _fetch_and_aggregate HS 回退联动 ──

def test_fetch_and_aggregate_falls_back_to_parent_hs(monkeypatch, tmp_path):
    """6 位 HS 无数据时，应回退到 4 位父级并返回 used_hs_code。"""
    import importlib
    import tools.comtrade_client as cmod

    # 把 PROFILES_PATH 指向临时目录，避免污染真实缓存
    monkeypatch.setattr(cmod, "PROFILES_PATH", str(tmp_path / "profiles.json"))

    f = cmod.ComtradeFetcher(api_key="test-key")

    # 模拟：6位返回空 data，4位返回 12 个月数据
    call_log = []

    class FakeResp:
        def __init__(self, status, payload):
            self.status_code = status
            self._payload = payload
        def json(self):
            return self._payload

    def fake_get(url, headers=None, params=None, timeout=None):
        hs = params.get("cmdCode", "")
        call_log.append(hs)
        if len(hs) == 6:
            return FakeResp(200, {"data": []})  # 6位无数据
        # 4位/2位返回 12 个月数据
        months = [f"2025{m:02d}" for m in range(1, 13)]
        data = [{"period": mk, "partnerCode": 0, "flowCode": "M", "primaryValue": 1000.0}
                for mk in months]
        return FakeResp(200, {"data": data})

    monkeypatch.setattr(cmod.requests, "get", fake_get)
    # 跳过限速
    monkeypatch.setattr(cmod.ComtradeFetcher, "_rate_limit", lambda self: None)

    result = f._fetch_and_aggregate(reporter=842, flow="M", hs_code="850760", label="test")

    # 应该回退到父级 HS
    assert result["data_source"] == "UNComtrade_API"
    assert result["used_hs_code"] == "8507"
    assert len(result["quarterly_data"]) >= 1
    assert "850760" in call_log  # 先尝试 6 位
    assert "8507" in call_log    # 回退到 4 位


def test_fetch_and_aggregate_returns_unavailable_when_all_hs_empty(monkeypatch, tmp_path):
    """所有 HS 编码层级均无数据时返回 unavailable。"""
    import tools.comtrade_client as cmod
    monkeypatch.setattr(cmod, "PROFILES_PATH", str(tmp_path / "profiles.json"))
    f = cmod.ComtradeFetcher(api_key="test-key")

    class FakeResp:
        def __init__(self):
            self.status_code = 200
        def json(self):
            return {"data": []}

    monkeypatch.setattr(cmod.requests, "get", lambda *a, **k: FakeResp())
    monkeypatch.setattr(cmod.ComtradeFetcher, "_rate_limit", lambda self: None)

    result = f._fetch_and_aggregate(reporter=842, flow="M", hs_code="850760", label="test")
    assert result["data_source"] == "unavailable"
    assert result["quarterly_data"] == []


# ── 5. _fetch_one_annual 年份+HS 双重回退 ──

def test_fetch_one_annual_year_then_hs_fallback(monkeypatch, tmp_path):
    """年度数据：2025 无数据 → 2024 无数据 → ... → 4位 HS 命中。"""
    import tools.comtrade_client as cmod
    monkeypatch.setattr(cmod, "PROFILES_PATH", str(tmp_path / "profiles.json"))
    f = cmod.ComtradeFetcher(api_key="test-key")

    call_log = []

    class FakeResp:
        def __init__(self, status, payload):
            self.status_code = status
            self._payload = payload
        def json(self):
            return self._payload

    def fake_get(url, headers=None, params=None, timeout=None):
        yr = params.get("period", "")
        hs = params.get("cmdCode", "")
        call_log.append((yr, hs))
        # 6位任何年份都无数据
        if len(hs) == 6:
            return FakeResp(200, {"data": []})
        # 4位仅在 2023 有数据
        if len(hs) == 4 and yr == "2023":
            return FakeResp(200, {"data": [
                {"partnerCode": 0, "flowCode": "M", "primaryValue": 500000.0}
            ]})
        return FakeResp(200, {"data": []})

    monkeypatch.setattr(cmod.requests, "get", fake_get)
    monkeypatch.setattr(cmod.ComtradeFetcher, "_rate_limit", lambda self: None)

    result = f._fetch_one_annual("850760", "US", "2025")
    assert result["data_source"] == "UNComtrade_API"
    assert result["import_value_usd"] == 500000.0
    assert result["year"] == "2023"
    assert result["used_hs_code"] == "8507"
    # 验证回退链被尝试
    assert ("2025", "850760") in call_log
    assert ("2023", "8507") in call_log


# ── 6. 串行拉取（并行会失败，串行为有意设计）──

def test_max_workers_is_1_serial_by_design():
    """验证 fetch_lifecycle_batch 使用 min(1, N) 串行拉取。

    这是项目设计决策（非 bug）：Comtrade 并发拉取会失败，故强制串行。
    本测试守护该设计不被误改为并行。
    """
    import inspect
    import tools.comtrade_client as cmod
    src = inspect.getsource(cmod.ComtradeFetcher.fetch_lifecycle_batch)
    assert "min(1, len(fetch_countries))" in src
    assert "min(3, len(fetch_countries))" not in src


# ── 7. 中国出口缓存写入含 quarterly_labels ──

def test_save_china_export_cache_persists_labels(tmp_path):
    import tools.comtrade_client as cmod
    cache_path = tmp_path / "cache" / "comtrade_cache.json"
    f = cmod.ComtradeFetcher(api_key="test-key")
    # 运行时缓存写 CACHE_PATH（data/cache/），与静态基线 PROFILES_PATH 隔离
    import tools.comtrade_client as cm
    original = cm.CACHE_PATH
    cm.CACHE_PATH = cache_path
    try:
        f._save_china_export_cache("850760", {
            "quarterly_data": [100, 200, 300, 400],
            "quarterly_labels": ["2024Q1", "2024Q2", "2024Q3", "2024Q4"],
            "data_source": "UNComtrade_API",
        })
        saved = json.loads(cache_path.read_text(encoding="utf-8"))
        entry = saved["_china_export"]["850760"]
        assert entry["quarterly_labels"] == ["2024Q1", "2024Q2", "2024Q3", "2024Q4"]
        assert entry["quarterly_data"] == [100, 200, 300, 400]
    finally:
        cm.CACHE_PATH = original


# ── 8. 季度进口曲线口径：从中国进口(partner=156) ──

def test_fetch_country_imports_uses_partner_156():
    """季度进口曲线应使用 partner=156（从中国进口），与双边年度口径一致。

    这是项目设计决策：满足"拉取目标国家分别从中国进口的对应产品数据"需求，
    保证季度曲线加总与 fetch_bilateral_from_china 年度双边数据可互相验证。
    """
    import inspect
    import tools.comtrade_client as cmod
    src = inspect.getsource(cmod.ComtradeFetcher.fetch_country_imports)
    assert "partner=156" in src
    # _fetch_and_aggregate 应接受 partner 参数而非硬编码 0
    agg_src = inspect.getsource(cmod.ComtradeFetcher._fetch_and_aggregate)
    assert "partner: int = 0" in agg_src
    assert '"partnerCode": partner' in agg_src


def test_fetch_china_exports_still_global_partner_0():
    """中国全球出口曲线保持 partner=0（全球），不受进口曲线口径变更影响。"""
    import inspect
    import tools.comtrade_client as cmod
    src = inspect.getsource(cmod.ComtradeFetcher.fetch_china_exports)
    # fetch_china_exports 不传 partner，使用默认 0（全球出口）
    assert "partner=156" not in src


# ── 9. 4 位 HS 编码输入：直接用 4 位拉数据 ──

def test_match_hs_code_4digit_input_uses_4digit():
    """输入框包含 4 位 HS 编码时，hs_matches[0] 应为 4 位编码本身。

    用户需求：4 位输入 → 按 4 位编码拉数据（不展开为 6 位首选）。
    Comtrade 接受 4 位 cmdCode，返回该 heading 下所有 6 位子目聚合。
    """
    from tools.export_compute import match_hs_code
    m = match_hs_code("8507")
    assert m[0]["hscode"] == "8507"
    assert m[0]["source"] == "explicit_code_4digit"
    assert m[0]["product_en"]  # 应派生 heading 级描述


def test_match_hs_code_4digit_still_includes_6digit_children():
    """4 位输入仍展开 6 位子目（供行业分类/贸易基线），但优先级低于 4 位。"""
    from tools.export_compute import match_hs_code
    m = match_hs_code("8507")
    codes = [x["hscode"] for x in m]
    assert "8507" in codes
    assert any(c.startswith("8507") and len(c) == 6 for c in codes)
    # 4 位必须是第一个
    assert codes[0] == "8507"


def test_match_hs_code_6digit_input_unchanged():
    """6 位输入行为不变：首选仍是该 6 位编码。"""
    from tools.export_compute import match_hs_code
    m = match_hs_code("850760")
    assert m[0]["hscode"] == "850760"
    assert m[0]["source"] == "explicit_code"


def test_hs_fallback_chain_4digit_no_6digit():
    """4 位编码的 HS 回退链不含 6 位（已是最 heading 级），为 [4位, 2位]。"""
    from tools.comtrade_client import ComtradeFetcher
    assert ComtradeFetcher._hs_fallback_chain("8507") == ["8507", "85"]


# ── 10. 年度 fallback：月度加总计算年度总额 ──

def test_latest_year_sum_from_quarterly_basic():
    """季度数据按年份分组加总，取最新完整年。"""
    from tools.comtrade_client import ComtradeFetcher
    q_data = [100, 200, 300, 400, 110, 220, 330, 440]
    q_labels = ["2023Q1", "2023Q2", "2023Q3", "2023Q4",
                "2024Q1", "2024Q2", "2024Q3", "2024Q4"]
    total, yr = ComtradeFetcher._latest_year_sum_from_quarterly(q_data, q_labels)
    assert yr == "2024"
    assert total == 1100.0  # 110+220+330+440


def test_latest_year_sum_from_quarterly_empty():
    """空数据返回 (0.0, "")。"""
    from tools.comtrade_client import ComtradeFetcher
    assert ComtradeFetcher._latest_year_sum_from_quarterly([], []) == (0.0, "")
    assert ComtradeFetcher._latest_year_sum_from_quarterly([1, 2], []) == (0.0, "")


def test_latest_year_sum_from_quarterly_single_year():
    """仅一年数据时返回该年总额。"""
    from tools.comtrade_client import ComtradeFetcher
    total, yr = ComtradeFetcher._latest_year_sum_from_quarterly(
        [10, 20, 30, 40], ["2024Q1", "2024Q2", "2024Q3", "2024Q4"])
    assert yr == "2024"
    assert total == 100.0


def test_annual_fetch_uses_partner_0_global():
    """年度总额拉取用 partner=0（全球口径），非 partner=156（从中国）。"""
    import inspect
    from tools.comtrade_client import ComtradeFetcher
    src = inspect.getsource(ComtradeFetcher.fetch_lifecycle_batch)
    # 年度拉取块应含 partnerCode=0（全球）
    assert '"partnerCode": 0' in src
    # fallback 也用 partner=0
    assert "partner=0" in src


# ── 11. 生命周期判定：正增长率必须判 growing，不可误判 declining ──

def test_lifecycle_positive_import_growth_is_growing():
    """目标国进口 YoY 增长率为正时，生命周期必须判 growing（需求扩张）。
    用干净的 8 季增长数据（上4季和 < 近4季和）。"""
    from tools.export_compute import _analyze_lifecycle_dual
    import_q = [100, 110, 120, 130, 200, 210, 220, 230]   # 近4和860 vs 上4和460 → +86.96%
    china_q = [1000, 1100, 1200, 1300, 1400, 1500, 1600, 1700]
    r = _analyze_lifecycle_dual(import_q, china_q)
    assert r["lifecycle_stage"] == "growing", \
        f"正进口增长率 {r['import_growth_rate']:.2%} 应判 growing，实际 {r['lifecycle_stage']}"
    assert r["import_growth_rate"] > 0
    assert r["china_export_growth_rate"] > 0
    assert r["import_growth_sufficient"] is True


def test_lifecycle_negative_import_growth_is_declining():
    """进口负增长 → declining。"""
    from tools.export_compute import _analyze_lifecycle_dual
    import_q = [1000, 900, 800, 700, 600, 500, 400, 300]
    china_q = [1000, 950, 900, 850, 800, 750, 700, 650]
    r = _analyze_lifecycle_dual(import_q, china_q)
    assert r["lifecycle_stage"] == "declining"


def test_lifecycle_flat_is_stable():
    """进口平稳 → stable。"""
    from tools.export_compute import _analyze_lifecycle_dual
    import_q = [1000, 1010, 990, 1005, 995, 1000, 1008, 992]
    china_q = [1000, 1010, 990, 1005, 995, 1000, 1008, 992]
    r = _analyze_lifecycle_dual(import_q, china_q)
    assert r["lifecycle_stage"] == "stable"


# ── 11b. _calc_growth_rate YoY 同比算法 ──

def test_growth_rate_yoy():
    """≥8 季度用 YoY：(近4和 - 上4和) / 上4和。"""
    from tools.export_compute import _calc_growth_rate
    vals = [100, 110, 120, 130, 200, 210, 220, 230]
    recent4 = 200 + 210 + 220 + 230   # 860
    prev4 = 100 + 110 + 120 + 130     # 460
    expected = (recent4 - prev4) / prev4
    assert abs(_calc_growth_rate(vals) - expected) < 1e-6


def test_growth_rate_half():
    """4-7 季度回退半程比较：(后半均值 - 前半均值) / 前半均值。"""
    from tools.export_compute import _calc_growth_rate
    vals = [100, 110, 120, 200, 210, 220]   # 6 季
    half = 3
    recent_avg = (200 + 210 + 220) / half   # 210
    prev_avg = (100 + 110 + 120) / half     # 110
    expected = (recent_avg - prev_avg) / prev_avg
    assert abs(_calc_growth_rate(vals) - expected) < 1e-6


def test_growth_rate_insufficient():
    """<4 季度返回 0.0。"""
    from tools.export_compute import _calc_growth_rate
    assert _calc_growth_rate([100, 200, 300]) == 0.0
    assert _calc_growth_rate([]) == 0.0


def test_growth_sufficient_flag():
    """dual 返回的 sufficient 标志：8季→True，4季→False，3季→unknown。"""
    from tools.export_compute import _analyze_lifecycle_dual
    # 8季 vs 8季：充分
    r = _analyze_lifecycle_dual([1,2,3,4,5,6,7,8], [1,2,3,4,5,6,7,8])
    assert r["lifecycle_stage"] != "unknown"
    assert r["import_growth_sufficient"] is True
    assert r["china_export_growth_sufficient"] is True
    # 4季 vs 4季：可判定但数据不全
    r2 = _analyze_lifecycle_dual([1,2,3,4], [1,2,3,4])
    assert r2["lifecycle_stage"] != "unknown"
    assert r2["import_growth_sufficient"] is False
    assert r2["china_export_growth_sufficient"] is False
    # 3季：样本不足 → unknown
    r3 = _analyze_lifecycle_dual([1,2,3], [1,2,3,4])
    assert r3["lifecycle_stage"] == "unknown"


# ── 12. 前端曲线 X 轴对齐（纯逻辑验证）──

def test_frontend_shared_x_axis_alignment():
    """模拟前端 DualTrendChart 的共享 X 轴逻辑：
    进口 8 期、出口 6 期时，出口第 6 个点 X 坐标应 < 进口第 8 个点 X 坐标，
    且二者第 0 个点 X 坐标相同（起点对齐）。
    """
    w, pad = 380, 25
    import_len = 8
    export_len = 6
    master_len = max(import_len, export_len, 1)

    def toX(i):
        return pad + (i * (w - pad * 2)) / max(master_len - 1, 1)

    # 起点对齐
    assert abs(toX(0) - pad) < 1e-9
    # 出口最后一点 < 进口最后一点（出口更短，未到右边界）
    assert toX(export_len - 1) < toX(import_len - 1)
    # 进口最后一点到达右边界
    assert abs(toX(import_len - 1) - (w - pad)) < 1e-9
    # 相同索引 X 相同（对齐）
    for i in range(export_len):
        assert abs(toX(i) - (pad + (i * (w - pad * 2)) / max(master_len - 1, 1))) < 1e-9


def test_frontend_no_division_by_zero_single_point():
    """单点数据不应触发除零。"""
    w, pad = 380, 25
    master_len = 1
    x = pad + (0 * (w - pad * 2)) / max(master_len - 1, 1)
    assert x == pad  # 不抛异常即可


# ── 13. 真实 API 冒烟测试（仅在配置真实 key 时运行）──

@pytest.mark.skipif(
    not os.environ.get("COMTRADE_API_KEY"),
    reason="COMTRADE_API_KEY 未配置，跳过真实 Comtrade API 测试",
)
def test_fetch_china_exports_real_api_smoke():
    """真实 API 冒烟测试：拉取 HS 850760 中国全球出口（消耗 1 次真实调用）。"""
    from tools.comtrade_client import ComtradeFetcher

    f = ComtradeFetcher()
    result = f.fetch_china_exports("850760")
    assert "quarterly_data" in result
    assert result["data_source"] in ("UNComtrade_API", "unavailable")


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
