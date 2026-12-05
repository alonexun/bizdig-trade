#!/usr/bin/env python
"""构建产业集群城市全量排名 data/export/cluster_counts.json。

用法（项目根目录；纯离线，不访问网络；仅构建时需要 pandas + pyarrow）：

    python -m tools.build_cluster_counts [--parquet <产业园明细 parquet 路径>]

输入：产业园明细 parquet（默认取 ../bizdig-webapp/data/industrial_park.parquet）。
只读取 级别、产业、产业园名称、简介、省份、城市、经度、纬度 八列；联系人、电话、地址等
联系方式列不读取，也不会写入输出。

输出 data/export/cluster_counts.json：
  meta        数据来源、构建日期、园区总数、行业映射（industry_mapping）与覆盖统计
  industries  {行业名: [城市条目, ...]}，城市按 park_count 降序、园区数相同按城市名排序；
              行业名与 data/export/industry_keywords.json 的 industry 完全一致，
              另有 "_未分类"（产业 标签无法归属任何行业的园区）
  城市条目    {"city", "province", "lon", "lat", "park_count", "parks"}，
              parks 最多 5 个园区，每个园区只有 {"name", "level", "intro"}

行业映射：产业 列按逗号 / 分号拆成标签（一个园区可带多个标签），标签按
industry_keywords.json 各行业的 park_tags 归属行业。一个标签可以属于多个行业
（如 家电数码 → 大消费、电子信息），所以带多个标签的园区会同时计入各个所属行业，
各行业园区数之和大于园区总数。"其他" 和空值不归属任何行业，计入 "_未分类"。

城市归并：原始数据里直辖市的"城市"列多为区名（如 浦东新区），构建时归并到所属直辖市
（省份或城市为 北京 / 上海 / 天津 / 重庆 时，城市与省份都记为该直辖市）。

隐私：简介 只取前 80 字；前 90 字内出现电话号码或联系方式字样（联系、电话、热线、邮箱、
微信、QQ、@ 等）的简介整段留空。园区名称含联系方式的行整行丢弃。
"""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from datetime import date
from pathlib import Path

from tools import export_compute

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_PARQUET = BASE_DIR.parent / "bizdig-webapp" / "data" / "industrial_park.parquet"
KEYWORDS_PATH = export_compute.DATA_DIR / "industry_keywords.json"
OUT_PATH = export_compute.DATA_DIR / "cluster_counts.json"
SOURCE_NAME = "industrial_park.parquet"

# 读取列白名单：只读这八列，联系方式类列（零碳园区联系人 / 电话 / 地址等）根本不加载
PARK_COLUMNS = ("级别", "产业", "产业园名称", "简介", "省份", "城市", "经度", "纬度")
# 园区级别从高到低；不在表中的级别排在最后
LEVEL_ORDER = ("国家级", "省级", "市级", "区县级", "乡镇级", "其他")
_LEVEL_RANK = {level: rank for rank, level in enumerate(LEVEL_ORDER)}
MUNICIPALITIES = frozenset({"北京", "上海", "天津", "重庆"})
UNCLASSIFIED = "_未分类"
PARKS_PER_CITY = 5
INTRO_CHARS = 80
INTRO_CHECK_CHARS = 90            # 简介开头这么多个字符内出现联系方式就整段留空
UNMAPPED_LISTED = 10              # meta 里列出的最大未归属 产业 值个数

NOTE = ("park_count 为该城市内 产业 标签归属该行业的园区数，带多个标签的园区计入每个所属行业；"
        "lon / lat 为这些园区经纬度的均值；parks 最多 5 个，级别高者优先、简介长者优先；"
        "简介取前 80 字，含联系方式的简介已留空；直辖市内的区已归并到所属直辖市。")

_TAG_SPLIT = re.compile(r"[,;，；、]")
_WHITESPACE = re.compile(r"\s+")
# 手机号（可用空格或连字符分隔）、固话 / 400 / 800 热线
_PHONE = re.compile(r"(?<!\d)(?:1[3-9]\d(?:[- ]?\d){8}"
                    r"|0\d{2,3}[- ]?\d{3,4}[- ]?\d{4}"
                    r"|[48]00(?:[- ]?\d){7})(?!\d)")
_CONTACT_WORD = re.compile(r"联系|电话|致电|热线|手机号|邮箱|微信|QQ|@|传真", re.IGNORECASE)


# ── 输入规范化 ──

def _text(value) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    return str(value).strip()


def _coord(value, limit: float) -> float | None:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) and -limit <= x <= limit else None


def has_contact_info(text) -> bool:
    """文本中是否出现电话号码或联系方式字样。"""
    text = _text(text)
    return bool(text) and bool(_PHONE.search(text) or _CONTACT_WORD.search(text))


def clean_intro(text) -> str:
    """园区简介：空白压成单个空格后取前 80 字，超长加 "…"；开头含联系方式的返回空串。"""
    text = _WHITESPACE.sub(" ", _text(text))
    if has_contact_info(text[:INTRO_CHECK_CHARS]):
        return ""
    if len(text) <= INTRO_CHARS:
        return text
    return text[:INTRO_CHARS].rstrip() + "…"


def split_tags(value) -> list[str]:
    """产业 列的值 → 去重后的标签列表（"家电数码; 电子信息" → ["家电数码", "电子信息"]）。"""
    tags = []
    for tag in _TAG_SPLIT.split(_text(value)):
        tag = tag.strip()
        if tag and tag not in tags:
            tags.append(tag)
    return tags


def normalize_region(province: str, city: str) -> tuple[str, str]:
    """直辖市归并：城市为直辖市时省份以城市为准；省份为直辖市时城市记为该直辖市。"""
    if city in MUNICIPALITIES:
        return city, city
    if province in MUNICIPALITIES:
        return province, province
    return province, city


# ── 行业映射 ──

def load_industry_tags(path=KEYWORDS_PATH) -> tuple[list[str], dict[str, list[str]]]:
    """读取 industry_keywords.json：返回行业名列表，以及把各行业 park_tags 反转得到的
    {产业标签: [行业名, ...]}（行业顺序同文件）。"""
    entries = json.loads(Path(path).read_text(encoding="utf-8"))
    industries: list[str] = []
    tag_to_industries: dict[str, list[str]] = {}
    for entry in entries:
        industry = entry["industry"]
        if industry not in industries:
            industries.append(industry)
        for tag in entry.get("park_tags", []):
            tag_to_industries.setdefault(tag, [])
            if industry not in tag_to_industries[tag]:
                tag_to_industries[tag].append(industry)
    return industries, tag_to_industries


# ── 聚合 ──

def _new_bucket() -> dict:
    return {"provinces": Counter(), "count": 0, "lons": [], "lats": [], "parks": []}


def _park_sort_key(park: dict) -> tuple:
    return (_LEVEL_RANK.get(park["level"], len(LEVEL_ORDER)), -len(park["intro"]), park["name"])


def _ranked_cities(buckets: dict[str, dict]) -> list[dict]:
    cities = []
    for city, bucket in buckets.items():
        # 城市条目只带这六个字段；园区条目只带名称、级别、简介
        counts = bucket["provinces"]
        parks = sorted(bucket["parks"], key=_park_sort_key)
        cities.append({
            "city": city,
            "province": min(counts, key=lambda p: (-counts[p], p)),
            "lon": round(math.fsum(bucket["lons"]) / len(bucket["lons"]), 2) if bucket["lons"] else None,
            "lat": round(math.fsum(bucket["lats"]) / len(bucket["lats"]), 2) if bucket["lats"] else None,
            "park_count": bucket["count"],
            "parks": [{"name": park["name"], "level": park["level"], "intro": park["intro"]}
                      for park in parks[:PARKS_PER_CITY]],
        })
    cities.sort(key=lambda c: (-c["park_count"], c["city"]))
    return cities


def build_cluster_counts(rows, industries, tag_to_industries, *, built_at: str,
                         source: str = SOURCE_NAME) -> dict:
    """把园区明细聚合为 cluster_counts.json 的内容（纯函数，不依赖 pandas）。

    rows               园区明细，每行一个 dict（键同 parquet 列名）；白名单以外的列（如联系方式）一律忽略
    industries         行业名列表（industry_keywords.json 的 industry），决定输出的行业键及顺序
    tag_to_industries  {产业标签: [行业名, ...]}，见 load_industry_tags
    built_at           构建日期 YYYY-MM-DD
    """
    groups = {industry: {} for industry in industries}    # 行业 → {城市: 聚合桶}
    unclassified: dict[str, dict] = {}
    stats = Counter()
    unmapped: Counter = Counter()
    seen_tags: set[str] = set()

    for row in rows:
        stats["total_parks"] += 1
        name = _text(row.get("产业园名称"))
        if has_contact_info(name):
            stats["rows_with_contact_in_name"] += 1
            continue
        province, city = normalize_region(_text(row.get("省份")), _text(row.get("城市")))
        if not city:
            stats["rows_without_city"] += 1
            continue
        park = {
            "name": name,
            "level": _text(row.get("级别")),
            "intro": clean_intro(row.get("简介")),
            "lon": _coord(row.get("经度"), 180.0),
            "lat": _coord(row.get("纬度"), 90.0),
        }
        raw_industry = _text(row.get("产业"))
        targets: list[str] = []
        for tag in split_tags(raw_industry):
            seen_tags.add(tag)
            for industry in tag_to_industries.get(tag, ()):
                if industry in groups and industry not in targets:
                    targets.append(industry)
        if targets:
            stats["parks_mapped"] += 1
        else:
            unmapped[raw_industry] += 1
            targets = [UNCLASSIFIED]
        for industry in targets:
            buckets = groups[industry] if industry != UNCLASSIFIED else unclassified
            bucket = buckets.setdefault(city, _new_bucket())
            bucket["count"] += 1
            bucket["provinces"][province] += 1
            if park["lon"] is not None and park["lat"] is not None:
                bucket["lons"].append(park["lon"])
                bucket["lats"].append(park["lat"])
            bucket["parks"].append(park)

    industry_rows = {industry: _ranked_cities(buckets) for industry, buckets in groups.items()}
    industry_rows[UNCLASSIFIED] = _ranked_cities(unclassified)
    unmapped_total = sum(unmapped.values())
    return {
        "meta": {
            "source": source,
            "built_at": built_at,
            "total_parks": stats["total_parks"],
            "note": NOTE,
            "industry_mapping": {tag: [industry for industry in tag_to_industries.get(tag, []) if industry in groups]
                                 for tag in sorted(seen_tags)},
            "level_order": list(LEVEL_ORDER),
            "parks_mapped": stats["parks_mapped"],
            "parks_unmapped": unmapped_total,
            "unmapped_industry_values": [
                {"value": value, "park_count": count}
                for value, count in sorted(unmapped.items(), key=lambda kv: (-kv[1], kv[0]))[:UNMAPPED_LISTED]],
            "rows_without_city": stats["rows_without_city"],
            "rows_with_contact_in_name_dropped": stats["rows_with_contact_in_name"],
        },
        "industries": industry_rows,
    }


# ── parquet 读取与写出 ──

def load_park_rows(parquet_path=DEFAULT_PARQUET) -> list[dict]:
    """读取产业园明细的白名单列，转成 dict 列表（pandas 仅在此处使用）。"""
    try:
        import pandas as pd  # 仅构建时需要
    except ImportError as exc:  # pragma: no cover - 环境问题
        raise SystemExit(f"构建园区排名字典需要 pandas + pyarrow：{exc}") from exc
    try:
        frame = pd.read_parquet(parquet_path, columns=list(PARK_COLUMNS))
    except Exception as exc:  # 文件不存在、不是 parquet 或缺少列
        raise SystemExit(f"无法读取产业园明细 {parquet_path}"
                         f"（需要列：{'、'.join(PARK_COLUMNS)}）：{exc}") from exc
    return frame.to_dict("records")


def build(parquet_path=DEFAULT_PARQUET, out_path=OUT_PATH, keywords_path=KEYWORDS_PATH) -> dict:
    """构建并写出 cluster_counts.json，返回写出的内容。"""
    try:
        industries, tag_to_industries = load_industry_tags(keywords_path)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SystemExit(f"无法读取行业字典 {keywords_path}（需要 industry / park_tags 字段）：{exc}") from exc
    payload = build_cluster_counts(load_park_rows(parquet_path), industries, tag_to_industries,
                                   built_at=date.today().isoformat())
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    meta = payload["meta"]
    total = max(meta["total_parks"], 1)
    print(f"[cluster] 园区 {meta['total_parks']} 个：归属到行业 {meta['parks_mapped']} 个"
          f"（{meta['parks_mapped'] / total:.1%}），未归属 {meta['parks_unmapped']} 个"
          f"（计入 {UNCLASSIFIED}）")
    biggest = "、".join(f"{v['value'] or '（空）'}={v['park_count']}" for v in meta["unmapped_industry_values"])
    if biggest:
        print(f"[cluster] 未归属的 产业 值（前 {UNMAPPED_LISTED} 个）：{biggest}")
    print(f"[cluster] 行业 {len(payload['industries'])} 个 -> {out_path}")
    return payload


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="构建产业集群城市全量排名 data/export/cluster_counts.json")
    parser.add_argument("--parquet", default=str(DEFAULT_PARQUET), help="产业园明细 parquet 路径")
    args = parser.parse_args(argv)
    build(args.parquet)


if __name__ == "__main__":
    main()
