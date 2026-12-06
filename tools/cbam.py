"""欧盟 CBAM（碳边境调节机制）适用性与成本估算（纯计算模块，仅依赖标准库和 requests）。

对外只有一个函数：

    assess_cbam(hs_code, country, weight_tons=None, actual_intensity=None, fetch_price=True) -> dict

数据来自 data/export/cbam_codes.json（由 tools.build_cbam_data.py 离线生成）；碳价来自
price_source.url（第三方接口，转发欧盟委员会公布的 CBAM 证书季度价格），每日最多请求一次，
结果缓存到 <CACHE_DIR>/cbam_price.json（CACHE_DIR 取自 tools.comtrade_client）。本模块不调用
LLM、不联网搜索；除碳价接口外不发任何网络请求，任何异常都不会向外抛出。
fetch_price=False 时不发任何网络请求，只用缓存价格；没有缓存则 碳价=None（不抛异常）。

编码匹配规则
  1. 编码只保留数字、去掉空格和点（全角数字按半角处理）；不足 4 位视为无法匹配；超过 8 位只取前 8 位。
  2. 在 goods 中找“是输入编码前缀的最长 CN 编码”：先试 8 位，再试 6 位、4 位。
  3. 输入编码以 excluded_cn_code_prefixes 中任一前缀开头 → 属于附件一排除项，不覆盖。

成本公式（确定性，单位：欧元 / 吨产品）
  P      CBAM 证书价格（欧元 / 吨 CO2e）
  实际值：排放强度 E = actual_intensity（tCO2e / 吨产品），每吨成本 = E × P
  默认值：取匹配编码的 default_intensity.range = [L, H]（tCO2e / 吨产品，直接 + 适用时的间接排放），
          加成比例 m = default_intensity.markup，排放强度区间 = [L × (1 + m), H × (1 + m)]，
          每吨成本区间 = [L × (1 + m) × P, H × (1 + m) × P]
          区间来自同一编码下不同细分商品的默认值高低不同；只有一个取值时上下限相同。
  免费配额调整（Regulation (EU) 2023/956 第 31 条，数据文件含 free_allocation 与 benchmarks 时计入）：
          每吨扣减量 SEFA = CBAM 调整系数（按年份）× 跨行业修正系数 × 该商品的基准值，
          计费排放强度 = max(0, 排放强度 − SEFA)，每吨成本 = 计费排放强度 × P；
          按默认值申报时基准值取 B 列，按实际排放值申报时取 A 列；同一编码有多条工艺路线时
          下限按最大基准值、上限按最小基准值；输入编码不是基准值表的键时，取上级前缀下全部编码的
          基准值（不足 8 位用自身，8 位及以上用前 6 位），前 6 位下也没有时不扣减。
          调整前的成本保留在“免费配额调整”块的“调整前每吨成本区间_eur”。
  总成本 = 每吨成本 × 重量_吨。以上仍未扣除已在第三国支付的碳价（第 9 条），实际应清缴数量以进口商申报为准。

风险等级（按排放强度上界分档，tCO2e / 吨产品；阈值取 rules.risk_thresholds_tco2_per_t）
  高：≥ 4.0    中：2.0 – 4.0    低：< 2.0    不适用：不覆盖、目的国不适用或无法估算
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
from datetime import datetime, timezone

import requests

from tools import comtrade_client

DATA_PATH = comtrade_client.DATA_DIR / "cbam_codes.json"
PRICE_CACHE_NAME = "cbam_price.json"
PRICE_TIMEOUT = 15
DEFAULT_PRICE_URL = "https://cbamguide.com/api/cbam-price"

_price_lock = threading.Lock()
_Q_FIRST = re.compile(r"Q\s*([1-4])\D*(\d{4})")
_Y_FIRST = re.compile(r"(\d{4})\D*Q\s*([1-4])")
# 拿不到碳价时的说明：键为是否尝试过联网获取
NO_PRICE_NOTE = {
    True: "碳价暂时不可用（接口无响应且无缓存），未能计算成本；请稍后重试",
    False: "未获取碳价（本次调用不联网获取价格，且没有可用的缓存价格），未能计算成本；请先调用一次联网获取价格的查询",
}


# ── 输入规范化 ──

# 全角数字（０–９）按半角数字处理
_FULLWIDTH_DIGITS = {ord("０") + i: str(i) for i in range(10)}


def _normalize_code(raw) -> str:
    if raw is None:
        return ""
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)
    return "".join(ch for ch in str(raw).strip().translate(_FULLWIDTH_DIGITS) if ch.isdigit())


def _number(value, *, allow_zero: bool = False) -> float | None:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(x) or (x < 0 if allow_zero else x <= 0):
        return None
    return x


def _fmt(value: float, digits: int = 3) -> str:
    text = f"{value:.{digits}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


# ── 数据文件 ──

def _load_data() -> dict | None:
    try:
        with open(DATA_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _match_good(data: dict, code: str) -> tuple[dict | None, str]:
    """最长前缀匹配，返回 (匹配到的商品或 None, 原因)。"""
    if len(code) < 4:
        return None, f"HS 编码“{code}”无法识别（至少需要 4 位数字），未匹配到任何 CBAM 商品编码"
    if any(code.startswith(p) for p in data.get("excluded_cn_code_prefixes", [])):
        return None, (f"HS 编码 {code} 属于 CBAM 附件一明确排除的商品（如部分铁合金、钢铁废碎料、3105 60 00 化肥），"
                      "不在 CBAM 覆盖范围内")
    index = {g.get("cn_code"): g for g in data.get("goods", []) if isinstance(g, dict) and g.get("cn_code")}
    for n in (8, 6, 4):
        if len(code) >= n and code[:n] in index:
            return index[code[:n]], ""
    return None, f"HS 编码 {code} 不在 CBAM 商品覆盖清单内（未匹配到任何 CBAM 商品编码）"


def _default_range(dv: dict) -> list[float] | None:
    """默认值区间 [最低合计, 最高合计]；数据不完整时退回单一合计值，仍无法使用返回 None。"""
    rng = dv.get("range")
    if isinstance(rng, (list, tuple)) and len(rng) == 2:
        lo, hi = _number(rng[0], allow_zero=True), _number(rng[1], allow_zero=True)
        if lo is not None and hi is not None:
            return [lo, hi]
    total = _number(dv.get("total"), allow_zero=True)
    return None if total is None else [total, total]


# ── 碳价 ──

def _utc_today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _read_cache(path, url: str) -> dict | None:
    """读取缓存价格；文件不存在、损坏或对应其他价格源时返回 None。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    price = _number(data.get("price_eur_per_t")) if isinstance(data, dict) else None
    if price is None or data.get("url") != url:
        return None
    data["price_eur_per_t"] = round(price, 2)
    return data


def _write_cache(path, payload: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        pass  # 缓存写不进去只影响下次，不影响本次结果


def _fetch_price(url: str) -> dict | None:
    """请求碳价接口一次；失败返回 None，不抛异常。"""
    try:
        resp = requests.get(url, timeout=PRICE_TIMEOUT)
        resp.raise_for_status()
        latest = resp.json()["certificate"]["latest"]
        price = _number(latest.get("price"))
        if price is None:
            return None
        return {
            "price_eur_per_t": round(price, 2),
            "date": str(latest.get("publishedDate") or ""),
            "quarter": str(latest.get("quarter") or ""),
            "period": str(latest.get("period") or ""),
            "fetched_on": _utc_today(),
        }
    except Exception:
        return None


def _get_price(source: dict | None, fetch: bool = True) -> dict | None:
    """当日缓存 → （fetch 时）请求接口，每日一次 → 旧缓存（stale=True）→ 无缓存返回 None。"""
    url = (source or {}).get("url") or DEFAULT_PRICE_URL
    cache_path = comtrade_client.CACHE_DIR / PRICE_CACHE_NAME
    cached = _read_cache(cache_path, url)
    if cached and cached.get("fetched_on") == _utc_today():
        return {**cached, "stale": False}
    if fetch:
        with _price_lock:
            cached = _read_cache(cache_path, url)  # 等锁期间可能已被其他线程刷新
            if cached and cached.get("fetched_on") == _utc_today():
                return {**cached, "stale": False}
            fresh = _fetch_price(url)
            if fresh:
                fresh["url"] = url
                _write_cache(cache_path, fresh)
                return {**fresh, "stale": False}
    if cached:
        return {**cached, "stale": True, "not_fetched": not fetch}
    return None


def _parse_quarter(text) -> tuple[int, int] | None:
    """'Q3 2026' / '2026Q4' -> (2026, 3)；无法解析返回 None。"""
    m = _Q_FIRST.search(str(text or ""))
    if m:
        return int(m.group(2)), int(m.group(1))
    m = _Y_FIRST.search(str(text or ""))
    return (int(m.group(1)), int(m.group(2))) if m else None


def _price_block(price: dict | None, source: dict | None, policy_version) -> dict | None:
    if not price:
        return None
    src = source or {}
    notes = []
    price_q = _parse_quarter(price.get("quarter"))
    policy_q = _parse_quarter(policy_version)
    if price.get("quarter") and price.get("date"):
        period = f"（适用进口期 {price['period']}）" if price.get("period") else ""
        quarterly = "，2026 年内按进口季度适用" if price_q and price_q[0] == 2026 else ""
        notes.append(f"欧盟委员会于 {price['date']} 公布的 {price['quarter']} CBAM 证书价格{period}{quarterly}")
    if policy_q and price_q and policy_q[0] == price_q[0] and price_q < policy_q:
        notes.append(f"{policy_q[0]} 年第 {policy_q[1]} 季度的证书价格尚未公布（每季度结束后一周内公布），"
                     f"暂用最近一季（{price['quarter']}）的价格")
    if price.get("stale"):
        day = price.get("fetched_on") or "上次"
        if price.get("not_fetched"):
            notes.append(f"本次未联网获取碳价，使用 {day} 缓存的价格（已超过每日刷新期限，可能已过期）")
        else:
            notes.append(f"碳价接口暂时不可用，使用 {day} 缓存的价格（可能已过期）")
    if src.get("type") == "third_party":
        notes.append("价格经第三方接口转发，以欧盟委员会官网公布值为准")
    return {
        "price_eur_per_t": price["price_eur_per_t"],
        "date": price.get("date") or "",
        "quarter": price.get("quarter") or "",
        "source": src.get("name") or src.get("url") or DEFAULT_PRICE_URL,
        "url": src.get("url") or DEFAULT_PRICE_URL,
        "type": src.get("type") or "third_party",
        "attribution": src.get("attribution") or "",
        "stale": bool(price.get("stale")),
        "fetched_on": price.get("fetched_on") or "",
        "note": "；".join(notes),
    }


# ── 估算 ──

def _risk_level(intensity_hi: float | None, thresholds: dict) -> str:
    if intensity_hi is None:
        return "不适用"
    high = _number(thresholds.get("high", 4.0), allow_zero=True)
    medium = _number(thresholds.get("medium", 2.0), allow_zero=True)
    high = 4.0 if high is None else high
    medium = 2.0 if medium is None else medium
    return "高" if intensity_hi >= high else "中" if intensity_hi >= medium else "低"


def _cost(lo: float, hi: float, price: float | None) -> list[float] | None:
    return None if price is None else [round(lo * price, 2), round(hi * price, 2)]


def _benchmark_values(benchmarks: dict, code: str, column: str) -> list[float] | None:
    """取匹配编码的基准值列表：先按 8/6/4 位精确匹配，否则取上级前缀下全部编码的基准值。"""
    entries = None
    for n in (8, 6, 4):
        if len(code) >= n and code[:n] in benchmarks:
            entries = [benchmarks[code[:n]]]
            break
    if entries is None:
        # 基准值表按 8 位编码给出，输入编码不是表中的键时取上级前缀下全部编码的基准值：
        # 不足 8 位的编码以其自身为前缀；8 位及更长的编码（10 位先取前 8 位）不在表中，退到前 6 位
        prefix = code if len(code) < 8 else code[:6]
        entries = [e for key, e in benchmarks.items() if key.startswith(prefix)]
    out = [v.get("value") for e in entries for v in (e.get(column) or [])
           if isinstance(v.get("value"), (int, float)) and v.get("value") > 0]
    return out or None


def _free_allocation(data: dict, code: str, policy_year: str, use_actual: bool) -> dict | None:
    """免费配额调整的参数与每吨扣减量区间；缺少配置或该商品没有基准值时返回 None。"""
    fa = data.get("free_allocation") or {}
    benchmarks = data.get("benchmarks") or {}
    if not fa or not benchmarks:
        return None
    values = _benchmark_values(benchmarks, code, "a" if use_actual else "b")
    if not values:
        return None
    try:
        year = max(int(policy_year[:4]) if policy_year[:4].isdigit() else datetime.now(timezone.utc).year,
                   int(fa.get("first_year") or 2026))
    except ValueError:
        year = datetime.now(timezone.utc).year
    factor = (fa.get("cbam_factor") or {}).get(str(year), fa.get("cbam_factor_default_after_last_year", 0.0))
    factor = _number(factor, allow_zero=True) or 0.0
    cscf = _number((fa.get("cscf") or {}).get(str(year), (fa.get("cscf") or {}).get("default")), allow_zero=True) or 0.0
    scale = factor * cscf
    return {
        "年份": year,
        "cbam调整系数": round(factor, 4),
        "跨行业修正系数": round(cscf, 4),
        "基准值来源": "A 列（实际排放值对应的工艺路线基准）" if use_actual else "B 列（默认值对应的基准）",
        "基准值区间_tCO2每吨": [round(min(values), 6), round(max(values), 6)],
        "每吨扣减量区间_tCO2": [round(scale * min(values), 6), round(scale * max(values), 6)],
    }


def _source_list(data: dict) -> list[dict]:
    out = [{"title": s.get("title", ""), "url": s.get("url", "")}
           for s in data.get("sources", []) if isinstance(s, dict)]
    price_source = data.get("price_source") or {}
    if price_source.get("official_reference_url"):
        out.append({"title": "CBAM 证书价格（欧盟委员会公布页）", "url": price_source["official_reference_url"]})
    if price_source.get("url"):
        out.append({"title": price_source.get("name") or "CBAM 证书价格接口", "url": price_source["url"]})
    return out


def assess_cbam(hs_code: str, country: str, weight_tons: float | None = None,
                actual_intensity: float | None = None, fetch_price: bool = True) -> dict:
    """评估一个 HS 编码出口到一个国家是否适用欧盟 CBAM，并估算碳成本。

    参数：
      hs_code            HS / CN 编码（2–10 位，可含空格或点）
      country            目的国 ISO 3166-1 alpha-2 代码（如 "DE"）
      weight_tons        出口重量（吨）；给出时才返回“总成本”
      actual_intensity   实际隐含排放强度（tCO2e / 吨产品，直接排放，适用时含间接排放）；
                         给出时每吨成本和总成本按实际值计算
      fetch_price        True（默认）：当日无缓存时请求一次碳价接口；
                         False：不发任何网络请求，只用缓存价格，没有缓存则 碳价=None
    返回：中文键的 dict，字段见模块文档；任何情况下不抛异常。
    """
    data = _load_data()
    code = _normalize_code(hs_code)
    cc = str(country or "").strip().upper()
    weight = _number(weight_tons)
    actual = _number(actual_intensity, allow_zero=True)

    result = {
        "hs_code": code or str(hs_code or ""),
        "国家代码": cc,
        "适用": False,
        "原因": "",
        "品类": None,
        "匹配编码": None,
        "商品名称": None,
        "默认排放值": None,
        "排放值来源": "不适用",
        "碳价": None,
        "每吨成本区间_eur": None,
        "排放强度区间_tCO2每吨": None,
        "风险等级": "不适用",
        "政策版本": None,
        "下次复核时间": None,
        "来源": [],
        "degraded": False,
        "说明": "",
    }

    if data is None:
        result["原因"] = "CBAM 政策数据文件 cbam_codes.json 缺失或无法读取，无法判断该商品是否适用欧盟 CBAM"
        result["degraded"] = True
        result["说明"] = "请先同步数据文件：在项目根目录运行 python -m tools.build_cbam_data 生成 data/export/cbam_codes.json。"
        return result

    rules = data.get("rules") or {}
    thresholds = rules.get("risk_thresholds_tco2_per_t") or {}
    result["政策版本"] = data.get("policy_version")
    result["下次复核时间"] = data.get("next_review")
    result["来源"] = _source_list(data)
    notes: list[str] = []

    if len(cc) != 2 or not cc.isalpha():
        result["原因"] = f"国家代码“{cc}”无法识别（需为 ISO 3166-1 两位字母代码，如 DE、FR），未评估 CBAM 适用性"
        return result

    eu_members = set(data.get("eu_countries") or [])
    applies_to = set(data.get("cbam_countries") or eu_members)
    if cc not in applies_to:
        reason = f"{cc} 不是欧盟成员国，欧盟 CBAM 不适用于出口至该国的商品"
        ext = rules.get("eea_extension") or {}
        if cc in (ext.get("countries") or []):
            reason += f"（{cc} 自 {ext.get('applies_from')} 起作为欧洲经济区国家适用 CBAM）"
        result["原因"] = reason
        result["说明"] = "CBAM 只对进入欧盟关税领土的进口商品征收，出口到该国不产生 CBAM 证书成本。"
        return result

    good, reason = _match_good(data, code)
    if good is None:
        result["原因"] = reason
        result["说明"] = "欧盟 CBAM 目前覆盖水泥、钢铁、铝、化肥、电力和氢六类商品，其他商品暂不产生 CBAM 证书成本。"
        return result

    # 只有“目的国适用且商品被覆盖”时才需要碳价，其余情形不发网络请求
    price = _price_block(_get_price(data.get("price_source"), fetch_price), data.get("price_source"),
                         data.get("policy_version"))
    result["碳价"] = price

    category = good.get("category") or ""
    matched = good.get("cn_code") or ""
    name = good.get("cn_name") or good.get("goods_category") or ""
    result.update({
        "适用": True,
        "品类": category,
        "匹配编码": matched,
        "商品名称": name or None,
        "原因": (f"HS 编码 {code} 属于 CBAM 覆盖商品（匹配 CN 编码 {matched}，{category}），"
                 f"且 {cc} 属于欧盟 CBAM 适用地区，进口该商品需履行 CBAM 义务"),
    })
    if good.get("coverage") == "partial":
        result["原因"] += "（仅部分细分编码属于 CBAM 商品）"
        notes.append(good.get("partial_note") or "该编码下仅部分细分编码属于 CBAM 商品，请核对到 8 位编码")

    dv = good.get("default_intensity") if isinstance(good.get("default_intensity"), dict) else None
    rng = _default_range(dv) if dv else None
    if rng is None:
        dv = None
    per_ton = None
    intensity_hi = None
    fa_deducted = False  # 每吨成本是否实际扣除了免费配额调整（扣减量为 0 时不算）
    policy_year = str(data.get("policy_version") or "")[:4]
    if actual is not None:
        result["排放值来源"] = "实际值"
        lo = hi = actual
        notes.append(f"成本按您提供的实际排放强度 {_fmt(actual)} tCO2e/吨产品计算，不加默认值加成；"
                     "实际值须经欧盟认可的核查机构核查后才能用于申报")
    elif dv is not None:
        result["排放值来源"] = "默认值"
        result["默认排放值"] = dict(dv)
        markup = _number(dv.get("markup"), allow_zero=True) or 0.0
        factor = 1 + markup
        lo, hi = rng[0] * factor, rng[1] * factor
        if dv.get("origin") == rules.get("default_values_origin_country"):
            origin_note = "出口国中国"
        else:
            origin_note = f"“{dv.get('origin')}”表"
        direct = _number(dv.get("direct"), allow_zero=True) or 0
        indirect = _number(dv.get("indirect"), allow_zero=True) or 0
        total = _number(dv.get("total"), allow_zero=True) or 0
        text = (f"排放强度取欧盟委员会正式期默认值（{origin_note}）：直接排放 {_fmt(direct)}、"
                f"间接排放 {_fmt(indirect)}、合计 {_fmt(total)} tCO2e/吨产品")
        if markup:
            text += f"，按 {policy_year or '当前'} 年规则加成 {markup:.0%}"
        if hi != lo:
            text += (f"，对应的排放强度为 {_fmt(lo)}–{_fmt(hi)} tCO2e/吨产品"
                     "（区间来自该编码下不同细分商品的默认值不同，下限取最低、上限取最高）")
        else:
            text += f"，对应的排放强度为 {_fmt(lo)} tCO2e/吨产品"
        notes.append(text)
        if rules.get("default_values_allowed", True):
            notes.append("正式期申报人可选用默认值或经核查的实际排放值申报；默认值含加成，提供经核查的实际排放值通常能降低成本")
        else:
            notes.append("按当前规则，正式期原则上应使用经核查的实际排放值，默认值只在特定情形下允许；此处按默认值计算的金额仅为估算")
    else:
        if good.get("sector") == "electricity":
            notes.append("进口电力的隐含排放按电量（兆瓦时）和来源国排放因子确定，没有按吨计的默认排放值，未估算每吨成本")
        else:
            notes.append(good.get("default_note")
                         or "该商品没有可用的默认排放值，未估算每吨成本；提供实际排放强度后可计算")

    if actual is not None or dv is not None:
        intensity_hi = hi
        result["排放强度区间_tCO2每吨"] = [round(lo, 4), round(hi, 4)]
        per_ton = _cost(lo, hi, price["price_eur_per_t"] if price else None)
        result["每吨成本区间_eur"] = per_ton
        if per_ton:
            p = price["price_eur_per_t"]
            if per_ton[0] != per_ton[1]:
                notes.append(f"调整前每吨成本 = 排放强度 × CBAM 证书价格 {p} 欧元/吨CO2e，即 {per_ton[0]}–{per_ton[1]} 欧元/吨产品"
                             "（下限按最低排放强度、上限按最高排放强度）")
            else:
                notes.append(f"调整前每吨成本 = 排放强度 × CBAM 证书价格 {p} 欧元/吨CO2e = {per_ton[0]} 欧元/吨产品")
            fa_block = None
            if good.get("sector") not in ((data.get("free_allocation") or {}).get("sectors_without_benchmark") or []):
                fa_block = _free_allocation(data, code, policy_year, actual is not None)
            if fa_block:
                deduction_lo, deduction_hi = fa_block["每吨扣减量区间_tCO2"]
                net_lo, net_hi = max(0.0, lo - deduction_hi), max(0.0, hi - deduction_lo)
                net = _cost(net_lo, net_hi, p)
                fa_block["调整前每吨成本区间_eur"] = per_ton
                fa_block["计费排放强度区间_tCO2每吨"] = [round(net_lo, 4), round(net_hi, 4)]
                terms = (f"按 {fa_block['年份']} 年 CBAM 调整系数 {fa_block['cbam调整系数']:.1%} × "
                         f"跨行业修正系数 {fa_block['跨行业修正系数']:g} × "
                         f"基准值 {fa_block['基准值区间_tCO2每吨'][0]}–{fa_block['基准值区间_tCO2每吨'][1]} tCO2e/吨")
                if deduction_hi > 0:
                    fa_deducted = True
                    fa_block["note"] = (f"每吨成本已扣除欧盟免费配额调整：{terms}，"
                                        f"每吨扣减 {deduction_lo}–{deduction_hi} tCO2e"
                                        + ("（下限按最大基准值、上限按最小基准值）" if deduction_lo != deduction_hi else ""))
                else:
                    # 扣减量为 0（该年度 CBAM 调整系数为 0）：如实说明不再扣减，不能写“已扣除”
                    fa_block["note"] = (f"按 {fa_block['年份']} 年规则，欧盟免费配额调整已不再扣减（{terms}，"
                                        "每吨扣减量为 0），每吨成本未扣除免费配额调整")
                result["免费配额调整"] = fa_block
                if net:
                    per_ton = net
                    result["每吨成本区间_eur"] = net
                notes.append(fa_block["note"])
                notes.append("未扣除已在出口国支付的碳价（条例第 9 条，需由进口商举证），"
                             "实际应清缴的证书数量以欧盟进口商的申报为准")
            else:
                notes.append("该商品没有可用的免费配额基准值，每吨成本未扣除 EU ETS 免费配额调整（条例第 31 条）；"
                             "也未扣除已在出口国支付的碳价（第 9 条），实际应清缴的证书数量以欧盟进口商的申报为准")
        else:
            result["degraded"] = True
            notes.append(NO_PRICE_NOTE[bool(fetch_price)])
    if price and price.get("stale"):
        notes.append(price["note"])
    result["风险等级"] = _risk_level(intensity_hi, thresholds)

    if weight is not None:
        total = None if per_ton is None else [round(per_ton[0] * weight, 2), round(per_ton[1] * weight, 2)]
        if total:
            basis = "按实际排放强度计算" if actual is not None else "按默认排放值估算"
            if fa_deducted:
                basis += "，已扣除欧盟免费配额调整"
            span = f"{total[0]}–{total[1]} 欧元" if total[0] != total[1] else f"{total[0]} 欧元"
            total_note = f"{basis}：重量 {weight:g} 吨 × 每吨成本，总成本约 {span}"
        elif actual is None and dv is None:
            total_note = "该商品没有可用的默认排放值，未能估算总成本"
        else:
            total_note = "未获取到碳价，未能计算总成本"
        de_minimis = _number(rules.get("de_minimis_tonnes_per_year"))
        if de_minimis and weight < de_minimis and good.get("sector") not in (rules.get("de_minimis_excluded_sectors") or []):
            total_note += (f"。提示：同一进口商一个日历年度进口的 CBAM 商品净重合计不超过 {de_minimis:g} 吨时可豁免 CBAM 义务"
                           "（钢铁、铝、化肥、水泥合并计算），本批货量低于该阈值，进口商是否豁免取决于其全年合计进口量")
        result["总成本"] = {"成本区间_eur": total, "重量_吨": weight, "说明": total_note}
    elif weight_tons is not None:
        result["总成本"] = {"成本区间_eur": None, "重量_吨": None, "说明": "传入的重量无效（需为大于 0 的数值），未计算总成本"}

    result["说明"] = "".join(n + "。" for n in notes)
    return result


__all__ = ["assess_cbam", "DATA_PATH", "PRICE_CACHE_NAME"]
