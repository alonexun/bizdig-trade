"""产业集群城市全量排名的读取层（纯本地模块，仅依赖标准库）。

对外三个函数：

    load_cluster_counts() -> dict | None
        读取 data/export/cluster_counts.json 并缓存；文件缺失或无法解析时返回 None
        （读取失败不缓存，补上文件后无需重启）。
    rank_cities(industry_name, top_n=None) -> list[dict] | None
        某行业各城市的园区数完整排名。每项是字典中的城市条目（city / province / lon / lat /
        park_count / parks）加 rank（从 1 开始），按 park_count 降序、园区数相同时按城市名排序。
        top_n 为正整数时只返回前 top_n 名；None、0、负数或无法转成整数时返回全部。
        字典缺失或没有该行业时返回 None；任何非法输入都不抛异常。
    reset_cache() -> None
        清空缓存（测试切换 DATA_DIR、或重新生成字典后使用）。

数据来自 data/export/cluster_counts.json（由 tools/build_cluster_counts.py 离线生成，
仅含园区名称、级别、简介和城市坐标，不含联系方式），路径取自 tools.export_compute.DATA_DIR。
本模块不调用 LLM，不访问网络。
"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

from tools import export_compute

DICT_NAME = "cluster_counts"
# 城市条目、园区条目允许输出的字段；字典里即使混入其他字段（如联系方式）也不会返回
CITY_KEYS = ("city", "province", "lon", "lat", "park_count", "parks")
PARK_KEYS = ("name", "level", "intro")

_cache: dict[str, dict] = {}


def _dict_path() -> Path:
    return Path(export_compute.DATA_DIR) / f"{DICT_NAME}.json"


def reset_cache() -> None:
    """清空字典缓存。"""
    _cache.clear()


def load_cluster_counts() -> dict | None:
    """读取 cluster_counts.json 并缓存；文件缺失、无法解析或内容不是 JSON 对象时返回 None。"""
    path = _dict_path()
    key = str(path)
    if key not in _cache:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        _cache[key] = data
    return _cache[key]


def _count(value) -> float:
    try:
        count = float(value)
    except (TypeError, ValueError):
        return 0.0
    return count if math.isfinite(count) else 0.0


def _city_entry(row: dict, rank: int) -> dict:
    parks = row.get("parks")
    entry = {key: copy.deepcopy(row.get(key)) for key in CITY_KEYS}
    entry["parks"] = [{key: park.get(key) for key in PARK_KEYS}
                      for park in (parks if isinstance(parks, list) else []) if isinstance(park, dict)]
    entry["rank"] = rank
    return entry


def rank_cities(industry_name, top_n: int | None = None) -> list[dict] | None:
    """返回某行业各城市的园区数排名（每项为城市条目 + rank），字典缺失或没有该行业时返回 None。

    返回的是副本，调用方可以随意修改；字段见模块文档，任何非法输入都不抛异常。
    """
    try:
        data = load_cluster_counts()
        if data is None or not isinstance(industry_name, str):
            return None
        rows = data.get("industries", {}).get(industry_name.strip())
        if not isinstance(rows, list):
            return None
        ranked = sorted((row for row in rows if isinstance(row, dict)),
                        key=lambda row: (-_count(row.get("park_count")), str(row.get("city", ""))))
        if top_n is not None:
            try:
                limit = int(top_n)
            except (TypeError, ValueError):
                limit = 0
            if limit > 0:
                ranked = ranked[:limit]
        return [_city_entry(row, rank) for rank, row in enumerate(ranked, 1)]
    except Exception:  # noqa: BLE001 —— 字典内容异常时按"没有该行业"处理
        return None


__all__ = ["CITY_KEYS", "PARK_KEYS", "load_cluster_counts", "rank_cities", "reset_cache"]
