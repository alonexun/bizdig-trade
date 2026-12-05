"""产业集群城市全量排名：构建聚合（tools/build_cluster_counts.py 的纯函数）与读取层（tools/cluster_counts.py）。

不依赖网络、真实 parquet 或 data/export/cluster_counts.json：聚合测试用合成的园区行，
读取层测试把合成的字典写到 tmp_path，并把 export_compute.DATA_DIR 指向该目录。
"""

import json
import math
import re

import pytest

from tools import build_cluster_counts as builder
from tools import cluster_counts as cc
from tools import export_compute

INDUSTRIES = ["装备制造", "电子信息", "大消费"]
TAG_TO_INDUSTRIES = {
    "装备制造": ["装备制造"],
    "电子信息": ["电子信息"],
    "家电数码": ["电子信息", "大消费"],
    "电子商务": ["电子信息", "科技服务"],    # 科技服务 不在 INDUSTRIES 里，应被忽略
}
CITY_KEYS = {"city", "province", "lon", "lat", "park_count", "parks"}
PARK_KEYS = {"name", "level", "intro"}


def park(city="深圳", province="广东", industry="电子信息", name="园区", level="国家级",
         intro="园区简介", lon=114.0, lat=22.5, **extra):
    row = {"级别": level, "产业": industry, "产业园名称": name, "简介": intro,
           "省份": province, "城市": city, "经度": lon, "纬度": lat}
    row.update(extra)
    return row


def build(rows):
    return builder.build_cluster_counts(rows, INDUSTRIES, TAG_TO_INDUSTRIES, built_at="2026-12-05")


@pytest.fixture
def dict_dir(tmp_path, monkeypatch):
    """把字典目录指到空的临时目录；测试前后都清空读取层缓存。"""
    monkeypatch.setattr(export_compute, "DATA_DIR", tmp_path)
    cc.reset_cache()
    yield tmp_path
    cc.reset_cache()


CITIES = [   # 故意打乱顺序：园区数降序，园区数相同时按城市名（东莞 < 深圳）
    {"city": "东莞", "province": "广东", "lon": 113.75, "lat": 23.02, "park_count": 41,
     "parks": [{"name": "松山湖产业园", "level": "国家级", "intro": "园区简介"}]},
    {"city": "深圳", "province": "广东", "lon": 114.06, "lat": 22.54, "park_count": 41, "parks": []},
    {"city": "上海", "province": "上海", "lon": 121.47, "lat": 31.23, "park_count": 178,
     "parks": [{"name": "张江高科技园区", "level": "国家级", "intro": "园区简介"}]},
    {"city": "宁波", "province": "浙江", "lon": None, "lat": None, "park_count": 12, "parks": []},
]
OTHER_INDUSTRY = [{"city": "苏州", "province": "江苏", "lon": 120.62, "lat": 31.3,
                   "park_count": 3, "parks": []}]


def write_dictionary(tmp_path, industries=None, text=None):
    payload = {"meta": {"total_parks": 4}, "industries": {
        "电子信息": CITIES, "装备制造": OTHER_INDUSTRY} if industries is None else industries}
    (tmp_path / "cluster_counts.json").write_text(
        text if text is not None else json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


# ── 读取层 ──

def test_rank_cities_full_ranking_sorted_with_rank_from_one(dict_dir):
    write_dictionary(dict_dir)
    ranked = cc.rank_cities("电子信息")
    assert [c["city"] for c in ranked] == ["上海", "东莞", "深圳", "宁波"]   # 完整排名，不只前 5
    assert [c["rank"] for c in ranked] == [1, 2, 3, 4]
    assert [c["park_count"] for c in ranked] == [178, 41, 41, 12]
    for item in ranked:
        assert set(item) == CITY_KEYS | {"rank"}
        assert all(set(p) == PARK_KEYS for p in item["parks"])
    assert ranked[2]["lon"] == 114.06 and ranked[2]["lat"] == 22.54
    assert ranked[3]["lon"] is None and ranked[3]["lat"] is None
    assert cc.load_cluster_counts()["industries"]["电子信息"][0]["city"] == "东莞"   # 原文件顺序未被改动
    assert cc.rank_cities(" 电子信息 ")[0]["city"] == "上海"                        # 首尾空白不影响匹配


def test_rank_cities_top_n_limits_the_ranking(dict_dir):
    write_dictionary(dict_dir)
    top = cc.rank_cities("电子信息", 2)
    assert [c["city"] for c in top] == ["上海", "东莞"] and [c["rank"] for c in top] == [1, 2]
    assert cc.rank_cities("电子信息", 1)[0]["city"] == "上海"
    for top_n in (None, 0, -5, 50):                       # None / 非正数 / 超过总数 → 全部
        assert len(cc.rank_cities("电子信息", top_n)) == 4
    assert len(cc.rank_cities("电子信息", "2")) == 2        # 能转成整数的照样生效
    assert len(cc.rank_cities("电子信息", "abc")) == 4      # 无法转成整数 → 不限制


def test_missing_dictionary_returns_none(dict_dir):
    assert cc.load_cluster_counts() is None
    assert cc.rank_cities("电子信息") is None


def test_industry_not_present_returns_none(dict_dir):
    write_dictionary(dict_dir)
    assert cc.rank_cities("不存在的行业") is None
    assert cc.rank_cities("") is None


def test_bad_input_never_raises(dict_dir):
    write_dictionary(dict_dir)
    for bad in (None, 123, [], {}, object()):
        assert cc.rank_cities(bad) is None
    for bad in (object(), [1], float("nan")):
        assert len(cc.rank_cities("电子信息", bad)) == 4

    # 文件损坏 / 不是 JSON 对象：load_cluster_counts 返回 None
    for text in ("{不是 json", "[1, 2, 3]"):
        write_dictionary(dict_dir, text=text)
        cc.reset_cache()
        assert cc.load_cluster_counts() is None
        assert cc.rank_cities("电子信息") is None

    # 是 JSON 对象但结构不对：按"没有该行业"处理
    for text in ('{"industries": ["电子信息"]}', '{"industries": null}', '{"meta": 1}'):
        write_dictionary(dict_dir, text=text)
        cc.reset_cache()
        assert cc.rank_cities("电子信息") is None

    # 条目里有脏数据：跳过非字典条目，园区数不是数字的按 0 排在最后
    write_dictionary(dict_dir, industries={"电子信息": [
        "脏数据", None, {"city": "甲", "park_count": "abc"},
        {"city": "丙", "park_count": 2}, {"city": "乙", "park_count": 2}]})
    cc.reset_cache()
    assert [(c["city"], c["rank"]) for c in cc.rank_cities("电子信息")] == [("丙", 1), ("乙", 2), ("甲", 3)]


def test_load_is_cached_until_reset(dict_dir):
    write_dictionary(dict_dir)
    first = cc.load_cluster_counts()
    assert cc.load_cluster_counts() is first
    write_dictionary(dict_dir, industries={})
    assert cc.load_cluster_counts() is first            # 重新生成字典后仍用缓存
    cc.reset_cache()
    assert cc.load_cluster_counts()["industries"] == {}


def test_rank_cities_returns_independent_copies(dict_dir):
    write_dictionary(dict_dir)
    first = cc.rank_cities("电子信息")
    first[0]["city"] = "改名"
    first[0]["parks"][0]["intro"] = "改写"
    again = cc.rank_cities("电子信息")
    assert again[0]["city"] == "上海" and again[0]["parks"][0]["intro"] == "园区简介"
    assert cc.load_cluster_counts()["industries"]["电子信息"][2]["city"] == "上海"


def test_rank_cities_only_returns_allowed_fields(dict_dir):
    """字典条目即使混入联系人 / 电话 / 地址等字段，返回值里也没有。"""
    write_dictionary(dict_dir, industries={"电子信息": [{**CITIES[2], "联系人": "张三", "联系电话": "13800138000",
                                                        "联系地址": "某路 1 号"}]})
    text = json.dumps(cc.rank_cities("电子信息"), ensure_ascii=False)
    for leaked in ("张三", "13800138000", "某路 1 号", "联系人", "联系电话", "联系地址"):
        assert leaked not in text


# ── 构建聚合 ──

def test_aggregation_counts_per_city_and_industry():
    rows = [
        park(city="深圳", name="甲", industry="电子信息"),
        park(city="深圳", name="乙", industry="家电数码; 电子信息"),   # 两个标签 → 电子信息 + 大消费
        park(city="东莞", name="丙", industry="家电数码"),             # 家电数码 → 电子信息 + 大消费
        park(city="东莞", name="丁", industry="电子商务"),             # 电子商务 → 只有电子信息（科技服务不在行业表）
        park(city="苏州", name="戊", industry="装备制造", province="江苏"),
        park(city="苏州", name="己", industry="其他", province="江苏"),  # 无法归属 → _未分类
        park(city="苏州", name="庚", industry=None, province="江苏"),
    ]
    out = build(rows)

    assert list(out["industries"]) == INDUSTRIES + ["_未分类"]
    info = out["industries"]["电子信息"]
    assert [(c["city"], c["park_count"]) for c in info] == [("东莞", 2), ("深圳", 2)]   # 园区数相同按城市名
    assert [p["name"] for c in info for p in c["parks"]] == ["丁", "丙", "乙", "甲"]    # 同级同长简介按名称
    assert [(c["city"], c["park_count"]) for c in out["industries"]["大消费"]] == [("东莞", 1), ("深圳", 1)]
    assert [(c["city"], c["province"], c["park_count"]) for c in out["industries"]["装备制造"]] == [("苏州", "江苏", 1)]
    assert [(c["city"], c["park_count"]) for c in out["industries"]["_未分类"]] == [("苏州", 2)]
    for cities in out["industries"].values():
        for item in cities:
            assert set(item) == CITY_KEYS and all(set(p) == PARK_KEYS for p in item["parks"])

    meta = out["meta"]
    assert meta["source"] == "industrial_park.parquet" and meta["built_at"] == "2026-12-05"
    assert meta["total_parks"] == 7 and meta["parks_mapped"] == 5 and meta["parks_unmapped"] == 2
    assert meta["industry_mapping"] == {
        "电子商务": ["电子信息"], "其他": [], "家电数码": ["电子信息", "大消费"],
        "电子信息": ["电子信息"], "装备制造": ["装备制造"]}
    assert meta["unmapped_industry_values"] == [{"value": "", "park_count": 1}, {"value": "其他", "park_count": 1}]


def test_aggregation_coordinates_are_city_means():
    rows = [
        park(city="深圳", name="甲", lon=114.0, lat=22.4),
        park(city="深圳", name="乙", lon=114.2, lat=22.6),
        park(city="深圳", name="丙", lon=math.nan, lat=None),      # 没有坐标的园区不参与均值
        park(city="佛山", name="丁", lon=None, lat=None),
        park(city="惠州", name="戊", lon="114.4", lat="22.8"),      # 数值字符串也能用
    ]
    by_city = {c["city"]: c for c in build(rows)["industries"]["电子信息"]}
    assert (by_city["深圳"]["lon"], by_city["深圳"]["lat"]) == (114.1, 22.5)
    assert by_city["深圳"]["park_count"] == 3
    assert (by_city["佛山"]["lon"], by_city["佛山"]["lat"]) == (None, None)   # 没有坐标 → null
    assert (by_city["惠州"]["lon"], by_city["惠州"]["lat"]) == (114.4, 22.8)


def test_parks_prefer_higher_level_then_longer_intro():
    rows = [park(name="其他级", level="其他", intro="长" * 300), park(name="省级", level="省级"),
            park(name="国家级", level="国家级"), park(name="市级", level="市级"),
            park(name="区县级", level="区县级"), park(name="乡镇级", level="乡镇级"),
            park(name="无级别", level=None)]
    parks = build(rows)["industries"]["电子信息"][0]["parks"]
    assert len(parks) == 5                                   # 每个城市最多 5 个
    assert [p["name"] for p in parks] == ["国家级", "省级", "市级", "区县级", "乡镇级"]
    assert [p["level"] for p in parks] == list(builder.LEVEL_ORDER[:5])

    rows = [park(name="短", intro="短" * 20), park(name="长", intro="长" * 60), park(name="乙", intro="长" * 60)]
    assert [p["name"] for p in build(rows)["industries"]["电子信息"][0]["parks"]] == ["乙", "长", "短"]


def test_intro_truncated_to_80_chars():
    text = "园" * 100
    intro = build([park(intro=text)])["industries"]["电子信息"][0]["parks"][0]["intro"]
    assert intro == "园" * 80 + "…" and len(intro) == 81

    intro = build([park(intro="园" * 80)])["industries"]["电子信息"][0]["parks"][0]["intro"]
    assert intro == "园" * 80                                   # 正好 80 字不加省略号

    intro = build([park(intro="  第一行\n\t第二行   结束  ")])["industries"]["电子信息"][0]["parks"][0]["intro"]
    assert intro == "第一行 第二行 结束"                        # 换行、制表符、连续空白压成单个空格


def test_contact_info_never_serialized():
    secret = {"联系人": "张三", "联系电话": "13800138000", "联系地址": "上海市浦东新区某路 100 号"}
    rows = [
        park(city="城甲", name="甲", **secret),                   # 行里带联系方式的列
        park(city="城乙", name="乙", intro="园区位于××路。联系电话：13900139000，联系人：李四"),
        park(city="城丙", name="丙", intro="招商热线：0755-00000000，欢迎致电"),
        park(city="城丁", name="丁", intro="园区简介" * 12 + "。联系人：王五 021-0000 0000"),  # 联系方式在第 80 字之后不远处
        park(city="城戊", name="戊", intro="园区简介" * 23 + "。邮箱 somebody@example.com"),   # 联系方式在 90 字之外
        park(city="城己", name="己房屋抵押贷款13612345678小王"),   # 园区名称带电话 → 整行丢弃
        park(city="城庚", name="庚", intro="建筑面积 1100-2500㎡，租金面议。"),   # 面积区间不是电话
    ]
    out = build(rows)
    text = json.dumps(out, ensure_ascii=False)
    for leaked in ("张三", "李四", "王五", "小王", "13800138000", "13900139000", "0755-00000000",
                   "021-0000 0000", "13612345678", "某路 100 号", "somebody@example.com",
                   "联系人", "联系电话", "联系地址"):
        assert leaked not in text
    assert not re.search(r"1[3-9]\d{9}", text)

    intros = {p["name"]: p["intro"] for c in out["industries"]["电子信息"] for p in c["parks"]}
    assert intros["甲"] == "园区简介"                           # 联系方式列不影响正常园区
    assert intros["乙"] == intros["丙"] == intros["丁"] == ""    # 开头带联系方式的简介整段留空
    assert intros["戊"] == "园区简介" * 20 + "…"                # 联系方式在窗口之外：只输出前 80 字
    assert intros["庚"] == "建筑面积 1100-2500㎡，租金面议。"
    assert "己房屋抵押贷款" not in text and "城己" not in text
    assert out["meta"]["rows_with_contact_in_name_dropped"] == 1


@pytest.mark.parametrize("text, expected", [
    ("联系：赵先生13800138000", True), ("详情 138-0013-8000", True), ("138 0013 8000", True),
    ("招商热线：400-000-0000", True), ("Tel：010-0000 0000", True), ("欢迎来电咨询", False),
    ("建筑面积1100-2500㎡，高9米", False), ("1000-2000-3000-4000", False), ("", False), (None, False),
])
def test_has_contact_info(text, expected):
    assert builder.has_contact_info(text) is expected


def test_municipality_districts_roll_up_to_the_city():
    rows = [park(city="浦东新区", province="上海"), park(city="徐汇区", province="上海"),
            park(city=None, province="上海"), park(city="重庆", province="四川"),
            park(city="朝阳区", province="北京"), park(city="常州", province="江苏"),
            park(city=None, province=None, name="无省市")]
    out = build(rows)
    cities = [(c["city"], c["province"], c["park_count"]) for c in out["industries"]["电子信息"]]
    assert cities == [("上海", "上海", 3), ("北京", "北京", 1), ("常州", "江苏", 1), ("重庆", "重庆", 1)]
    assert out["meta"]["rows_without_city"] == 1 and out["meta"]["total_parks"] == 7


def test_split_tags():
    assert builder.split_tags(" 家电数码; 电子信息,家电数码、") == ["家电数码", "电子信息"]
    assert builder.split_tags("电子产业,电子产业") == ["电子产业"]
    assert builder.split_tags(None) == []


def test_load_industry_tags_inverts_park_tags(tmp_path):
    path = tmp_path / "industry_keywords.json"
    path.write_text(json.dumps([
        {"industry": "大消费", "park_tags": ["大消费", "家电数码"]},
        {"industry": "电子信息", "park_tags": ["家电数码", "电子信息"]}], ensure_ascii=False), encoding="utf-8")
    industries, tag_to_industries = builder.load_industry_tags(path)
    assert industries == ["大消费", "电子信息"]
    assert tag_to_industries == {"大消费": ["大消费"], "家电数码": ["大消费", "电子信息"], "电子信息": ["电子信息"]}
