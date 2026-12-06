"""HTML 报告生成（tools/report_builder.py）与 bt_report 工具测试
================================================================
- HTML 报告为单文件：不引用外部脚本或样式，离线可打开
- 报告中的数值与工具返回的图数据完全一致，结构化信息以字段表展示
- bt_report 只读已入库数据：不调用 UN Comtrade、不消耗拉取额度
- 园区排名字典缺失时，bt_report 回退的产业集群条目带有城市名，报告的产业集群表每行都显示城市
"""
import json
import re

import anyio
import pytest

from metering import store
from server.main import mcp
from tools import cluster_counts, comtrade_client, report_builder, trade_store
from tools.comtrade_client import ComtradeFetcher

HS, CC = "850760", "DE"
from tools.export_compute import classify_industry, match_hs_code

YEARS = ComtradeFetcher._monthly_year_candidates()
# HS 850760 所属行业名以字典为准（与 bt_industry_map / bt_report 的判定一致）
INDUSTRY = classify_industry(match_hs_code("850760"))["primary_industry"]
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


def _sample_report() -> dict:
    line = {"标签": ["2024Q1", "2024Q2", "2024Q3", "2024Q4"],
            "目标国自华进口": [10.5, 20.25, None, 40.0],
            "中国全球出口": [100.0, 110.0, 120.0, 130.5]}
    return {
        "标题": "出口市场报告：HS 850760 → DE",
        "报告信息": ["HS 编码 850760", "目标市场 DE"],
        "主要行业": INDUSTRY,
        "图表数据": {"双曲线图": line},
        "双边贸易额": {"目标国自华进口额_usd": 1234567.891, "年度": "2025"},
        "碳关税": {"适用": True, "每吨成本区间_eur": [78.0, 97.5], "风险等级": "中",
                 "政策版本": "2026Q4"},
        "关键指标": [{"指标": "进口增长率", "数值": 0.1234, "说明": "同比"}],
        "产业集群排名": [{"rank": 1, "city": "深圳", "province": "广东", "park_count": 41},
                       {"rank": 2, "city": "宁德", "province": "福建", "park_count": 12}],
        "缺失数据": [{"项目": "目标国全球进口额", "应先调用": "bt_trade_curves"}],
        "说明": "说明文字",
    }


# ── HTML 报告 ──

def test_html_is_self_contained():
    html = report_builder.build_html(_sample_report())
    assert html.startswith("<!DOCTYPE html>")
    assert "<svg" in html and "<table>" in html          # 内联 SVG 图表 + 字段表
    assert "<script" not in html.lower()
    assert "<link" not in html.lower()
    assert not re.search(r"(src|href)\s*=\s*[\"']https?://", html)   # 无外部脚本/样式引用
    assert "http://" not in html.replace("http://www.w3.org/2000/svg", "")
    for text in ("出口市场报告", "关键指标", "产业集群排名", "缺失数据", "78.00 ~ 97.50"):
        assert text in html


def test_html_numbers_equal_chart_data():
    """折线图数据表里的每个数值都与传入的图数据一致（None 显示为 —）。"""
    report = _sample_report()
    line = report["图表数据"]["双曲线图"]
    line["中国全球出口"][3] = 130            # 整数类型的金额同样保留 2 位小数
    html = report_builder.build_html(report)
    fmt = report_builder.fmt_num
    for i, label in enumerate(line["标签"]):
        row = (f"<tr><td>{label}</td><td>{fmt(line['目标国自华进口'][i], 'amount')}</td>"
               f"<td>{fmt(line['中国全球出口'][i], 'amount')}</td></tr>")
        assert row in html
    assert "<td>130.00</td>" in html
    # 字段表里的数值同样来自返回数据（关键指标"进口增长率"按百分比展示）
    assert f"<td>{fmt(1234567.891, 'amount')}</td>" in html
    assert "<td>12.34%</td>" in html


def test_html_bar_chart_and_empty_sections():
    report = _sample_report()
    report["图表数据"] = {"市场评分排名图": [
        {"国家": "越南", "国家代码": "VN", "评分": 0.412, "进口规模_usd": 25000.0}]}
    html = report_builder.build_html(report)
    assert "<td>越南</td><td>VN</td><td>0.41</td><td>25,000.00</td>" in html

    empty = report_builder.build_html({"图表数据": {}, "关键指标": []})
    assert "（暂无图表数据）" in empty and "（无数据）" in empty


def test_fmt_num_formats_by_type():
    """数值按类型格式化：金额保留 2 位小数并加千分位（整数类型的金额也一样）；增长率、份额为百分比；
    整数不带小数位；成本区间为"下限 ~ 上限"；评分等其他小数保留 2 位小数。"""
    fmt = report_builder.fmt_num
    assert fmt(1234567.891) == "1,234,567.89"            # 金额：格式不变
    assert fmt(4000, "amount") == "4,000.00"
    assert fmt(0.412) == "0.41"                          # 评分等其他小数
    assert fmt(0.0034, "percent") == "0.34%"             # 增长率
    assert fmt(0.12, "percent") == "12.00%"              # 份额
    assert fmt(41) == "41" and fmt(25000) == "25,000"    # 整数（园区数、候选市场数）
    assert fmt([178.63, 282.81]) == "178.63 ~ 282.81"    # 成本区间
    assert fmt(None) == "—" and fmt(True) == "是" and fmt("growing") == "growing"


def test_html_formats_numbers_by_type():
    """报告按类型展示数字且不改变数值：增长率、份额显示为百分比，园区数不带小数位，成本区间显示为
    "下限 ~ 上限"，金额（含整数类型的金额）仍保留 2 位小数。"""
    report = _sample_report()
    report["关键指标"] += [
        {"指标": "中国份额", "数值": 0.0034, "说明": ""},
        {"指标": "碳关税每吨成本区间（欧元）", "数值": [178.63, 282.81], "说明": ""},
        {"指标": "候选市场数", "数值": 7, "说明": ""},
        {"指标": "目标国自华进口额（美元）", "数值": 1234567.891, "说明": ""},
        {"指标": "目标国全球进口额（美元）", "数值": 4000, "说明": ""},
    ]
    report["图表数据"] = {"市场评分排名图": [
        {"国家": "越南", "国家代码": "VN", "评分": 0.412, "进口规模_usd": 5000}]}
    html = report_builder.build_html(report)
    for cell in ("<td>12.34%</td>",                            # 进口增长率 0.1234
                 "<td>0.34%</td>",                             # 中国份额 0.0034
                 "<td>178.63 ~ 282.81</td>",                   # 成本区间
                 "<td>7</td>",                                 # 候选市场数
                 "<td>1,234,567.89</td>", "<td>4,000.00</td>",  # 金额
                 "<td>0.41</td><td>5,000.00</td>",             # 评分；整数类型的进口规模
                 "<td>41</td>", "<td>12</td>"):                # 园区数
        assert cell in html
    for wrong in ("<td>0.00</td>", "<td>41.00</td>", "<td>12.00</td>", "<td>4,000</td>",
                  "[178.63, 282.81]"):
        assert wrong not in html


def test_html_escapes_markup():
    report = _sample_report()
    report["标题"] = "<script>alert(1)</script>"
    html = report_builder.build_html(report)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


# ── bt_report 工具 ──

@pytest.fixture
def no_network(monkeypatch):
    """禁止任何外部请求；bt_report 不得触发 UN Comtrade 拉取。"""
    monkeypatch.setattr(comtrade_client.requests, "get",
                        lambda *a, **k: pytest.fail("bt_report 不应发起外部请求"))

    def no_batch(self, hs, ccs):
        pytest.fail("bt_report 不应触发 UN Comtrade 拉取")

    monkeypatch.setattr(ComtradeFetcher, "fetch_lifecycle_batch", no_batch)
    monkeypatch.setattr(ComtradeFetcher, "fetch_bilateral_from_china", no_batch)


CLUSTERS = {
    "meta": {"total_parks": 3},
    "industries": {INDUSTRY: [
        {"city": "宁德", "province": "福建", "lon": 119.55, "lat": 26.66,
         "park_count": 7, "parks": [{"name": "宁德产业园", "level": "国家级", "intro": "电池"}]},
        {"city": "深圳", "province": "广东", "lon": 114.06, "lat": 22.54,
         "park_count": 12, "parks": []},
    ]},
}


def _seed_trade_data() -> None:
    for year in YEARS:
        months = {f"{year}{m:02d}": 100.0 + m for m in range(1, 13)}
        trade_store.put_period(trade_store.KIND_CC_IMPORT, HS, CC, year, {"months": months})
        trade_store.put_period(trade_store.KIND_CN_EXPORT, HS, "", year, {"months": months})
    for year in ANNUAL_YEARS:
        trade_store.put_period(trade_store.KIND_GLOBAL_ANNUAL, HS, CC, year, {"value": 4000.0})
    trade_store.put_period(trade_store.KIND_BILATERAL, HS, CC, ANNUAL_YEARS[0], {"value": 1000.0})


def _install_clusters(monkeypatch, data=CLUSTERS):
    """用给定的字典替换园区排名数据源（rank_cities 按 park_count 降序返回）。"""
    monkeypatch.setattr(cluster_counts, "load_cluster_counts", lambda: data)

    def rank(name, top_n=None):
        rows = sorted(data["industries"].get(name, []), key=lambda c: -c["park_count"])
        rows = rows[:top_n] if top_n else rows
        return [{**c, "rank": i + 1} for i, c in enumerate(rows)] or None

    monkeypatch.setattr(cluster_counts, "rank_cities", rank)


def test_bt_report_single_market(no_network, monkeypatch):
    _install_clusters(monkeypatch)
    _seed_trade_data()
    r = call_tool("bt_report", {"hs_code": HS, "country": CC})

    assert r["报告类型"] == "单市场" and r["data_source"] == "cache"
    line = r["图表数据"]["双曲线图"]
    assert len(line["标签"]) > 0
    assert len(line["目标国自华进口"]) == len(line["中国全球出口"]) == len(line["标签"])
    assert r["双边贸易额"]["目标国自华进口额_usd"] == 1000.0
    assert "适用" in r["碳关税"]                       # 非欧盟国家时为不适用
    indicators = {k["指标"]: k["数值"] for k in r["关键指标"]}
    assert indicators["中国份额"] == 0.25              # 1000 / 4000
    assert indicators["目标国自华进口额（美元）"] == 1000.0
    assert r["主要行业"] and r["产业集群排名"]
    assert r["html_report"].startswith("<!DOCTYPE html>")
    assert "<script" not in r["html_report"].lower()
    # 只读：没有拉取、不消耗拉取额度
    assert store.count_fetch_credits_today("anonymous") == 0
    assert "fetch_quota" not in r


def test_bt_report_lists_missing_data(no_network, monkeypatch):
    _install_clusters(monkeypatch)
    r = call_tool("bt_report", {"hs_code": HS, "country": "FR"})
    missing = {m["项目"] for m in r["缺失数据"]}
    tools = {m["应先调用"] for m in r["缺失数据"]}
    assert any("贸易双曲线" in m for m in missing)
    assert any("自华年度进口额" in m for m in missing)
    assert {"bt_trade_curves", "bt_bilateral"} <= tools
    assert r["双边贸易额"] is None
    assert store.count_fetch_credits_today("anonymous") == 0


def test_bt_report_multi_market(no_network, monkeypatch):
    _install_clusters(monkeypatch)
    r = call_tool("bt_report", {"hs_code": HS, "region": "东南亚"})
    assert r["报告类型"] == "多市场" and r["国家代码"] is None
    bars = r["图表数据"]["市场评分排名图"]
    assert len(bars) >= 5 and all(0 <= b["评分"] <= 1 for b in bars)
    assert [b["评分"] for b in bars] == sorted((b["评分"] for b in bars), reverse=True)
    assert r["产业集群排名"]
    assert isinstance(r["缺失数据"], list)
    assert "<svg" in r["html_report"]
    assert store.count_fetch_credits_today("anonymous") == 0


def test_bt_report_top_n_and_cluster_fallback(no_network, monkeypatch):
    _install_clusters(monkeypatch)
    r = call_tool("bt_report", {"hs_code": HS, "country": CC, "top_n": 1})
    assert len(r["产业集群排名"]) == 1 and r["产业集群排名"][0]["rank"] == 1

    # 字典缺失：回退到前 5 个城市，并在缺失数据中提示
    monkeypatch.setattr(cluster_counts, "load_cluster_counts", lambda: None)
    r2 = call_tool("bt_report", {"hs_code": HS, "country": CC})
    assert len(r2["产业集群排名"]) <= 5
    assert any("cluster_counts.json" in m["应先调用"] for m in r2["缺失数据"])


def test_bt_report_fallback_cluster_rows_show_city_names(no_network, monkeypatch):
    """园区排名字典缺失：回退的行业主要集聚城市使用与完整排名相同的字段名（rank / city /
    province），报告的产业集群表每一行都显示城市名（修复前城市列为空白）。"""
    monkeypatch.setattr(cluster_counts, "load_cluster_counts", lambda: None)
    r = call_tool("bt_report", {"hs_code": HS, "country": CC})

    clusters = r["产业集群排名"]
    assert 1 <= len(clusters) <= 5
    assert [c["rank"] for c in clusters] == list(range(1, len(clusters) + 1))
    for c in clusters:
        assert {"rank", "city", "province", "park_count"} <= set(c)
        assert c["city"]                              # 回退条目来自 industry_keywords.json 的城市

    table = r["html_report"].split("<h2>产业集群排名", 1)[1].split("</section>", 1)[0]
    rows = re.findall(r"<tr><td>(\d+)</td><td>([^<]*)</td><td>([^<]*)</td><td>([^<]*)</td></tr>", table)
    assert rows == [(str(c["rank"]), c["city"], c["province"], report_builder.fmt_num(c["park_count"]))
                    for c in clusters]
    assert all(city for _, city, _, _ in rows)


# ── bt_industry_map 完整排名 ──

PARKS = [{"city": f"城市{i:02d}", "province": "省", "lon": 120.0, "lat": 30.0,
          "park_count": i, "parks": [{"name": f"园区{i}", "level": "国家级", "intro": f"简介{i}"}]}
         for i in range(20, 0, -1)]


def test_bt_industry_map_full_ranking(monkeypatch):
    _install_clusters(monkeypatch, {"meta": {}, "industries": {INDUSTRY: PARKS}})
    r = call_tool("bt_industry_map", {"keyword": "锂电池"})
    assert r["主要行业"] == INDUSTRY
    assert r["城市排名来源"] == "cluster_counts.json"
    assert len(r["产业集群"]) == 20                       # 完整排名，不再只有前 5 个
    counts = [c["park_count"] for c in r["产业集群"]]
    assert counts == sorted(counts, reverse=True)
    assert [c["rank"] for c in r["产业集群"]] == list(range(1, 21))
    first = r["产业集群"][0]
    assert first["cluster_city"] == "城市20" and first["city_lon"] == 120.0
    assert first["主要园区"][0]["name"] == "园区20"
    assert r["集聚统计"]["total_parks"] == sum(range(1, 21))


def test_bt_industry_map_top_n(monkeypatch):
    _install_clusters(monkeypatch, {"meta": {}, "industries": {INDUSTRY: PARKS}})
    r = call_tool("bt_industry_map", {"keyword": "锂电池", "top_n": 3})
    assert [c["rank"] for c in r["产业集群"]] == [1, 2, 3]
    assert r["产业集群"][0]["cluster_city"] == "城市20"


def test_bt_industry_map_fallback_without_dictionary(monkeypatch):
    monkeypatch.setattr(cluster_counts, "load_cluster_counts", lambda: None)
    r = call_tool("bt_industry_map", {"keyword": "锂电池"})
    assert len(r["产业集群"]) == 5                       # 回退为现有前 5 个城市
    assert "cluster_counts.json" in r["说明"]
    assert r["城市排名来源"].startswith("industry_keywords.json")


def test_bt_industry_map_returns_no_contact_info(monkeypatch):
    """园区数据即使带联系人姓名/电话，工具结果中也不出现。"""
    dirty = [{**PARKS[0], "联系人": "张三", "联系电话": "13800138000",
              "parks": [{"name": "园区A", "level": "国家级", "intro": "简介",
                         "联系人": "李四", "联系电话": "13900139000"}]}]
    _install_clusters(monkeypatch, {"meta": {}, "industries": {INDUSTRY: dirty}})
    text = json.dumps(call_tool("bt_industry_map", {"keyword": "锂电池"}), ensure_ascii=False)
    for leaked in ("张三", "李四", "13800138000", "13900139000", "联系人", "联系电话"):
        assert leaked not in text
