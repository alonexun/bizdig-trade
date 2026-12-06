#!/usr/bin/env python
"""构建欧盟 CBAM（碳边境调节机制）政策数据 data/export/cbam_codes.json。

用法（项目根目录，纯离线，不访问网络；仅构建时需要 openpyxl）：

    python -m tools.build_cbam_data                       # 从 data/cbam_sources/ 重新构建
    python -m tools.build_cbam_data --confirm-reviewed    # 季度复核：数据无变化，仅刷新复核日期
    python -m tools.build_cbam_data --policy-version 2027Q1   # 政策发生变化后设置新的政策版本号
    python -m tools.build_cbam_data --as-of 2027-01-05 ...    # 指定“截至日期”（补录或测试时用）

三种模式的含义：
  默认        按数据源重新生成；已有文件时沿用其政策版本和复核日期（重复运行不会倒退），
              首次生成时复核日期取 sources.json 的 as_of。内容有变化时只提示，不改版本号。
  --confirm-reviewed   季度复核未发现变化：刷新 reviewed_at，next_review 推进一个季度，保留 policy_version；
              若内容与已有文件不一致则报错退出，改用 --policy-version。
  --policy-version     政策发生变化：写入新的政策版本号，复核日期取当天，下次复核为下一季度首日。

输入目录 data/cbam_sources/（内部数据，不进仓库）：
  - sources.json：数据源清单、官方核对记录（claim / url / checked / status）和规则参数
  - 覆盖清单（role=coverage）：CBAM 覆盖的 CN 编码（4/6/8 位）
  - 默认值表（role=default_values）：欧盟委员会正式期默认值，按出口国分工作表

输出 data/export/cbam_codes.json 的主要字段：
  policy_version / reviewed_at / next_review / content_hash   政策版本与季度复核信息
  price_source      运行时碳价接口（url、type=third_party、官方参考页）
  rules             default_values_allowed、de_minimis_tonnes_per_year、风险分档阈值等
  eu_countries      欧盟 27 国（ISO 3166-1 alpha-2）
  cbam_countries    当前适用 CBAM 的进口国（目前等于 eu_countries；挪威、冰岛自 2027-01-01 起加入）
  excluded_cn_code_prefixes   附件一明确排除的 CN 编码前缀（命中即不覆盖）
  goods             每个 CN 编码一条：cn_code、category、goods_category、cn_name、emission_scope、
                    coverage（full / partial：该编码下是否全部属于 CBAM 商品）、
                    default_intensity{direct, indirect, total, unit, range, origin, markup}；
                    没有默认值的非电力商品给出 default_note（列出现行表中同一税目下有数值的编码）

编码匹配规则见常量 MATCHING_RULE（运行时 tools/cbam.py 按同一规则执行，并写入输出的 matching_rule 字段）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import warnings
from datetime import date
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SOURCES_DIR = BASE_DIR / "data" / "cbam_sources"
OUT_PATH = BASE_DIR / "data" / "export" / "cbam_codes.json"

# 编码匹配规则（运行时 tools/cbam.py 按同一规则执行）
MATCHING_RULE = (
    "1. HS/CN 编码只保留数字、去掉空格和点；不足 4 位视为无法匹配；超过 8 位只取前 8 位"
    "（CN 编码最长 8 位，第 9、10 位为欧盟 TARIC 专用细分）。"
    "2. 在 goods 中找“是输入编码前缀的最长 CN 编码”：先试 8 位，再试 6 位、4 位，"
    "例：7208100010 → 72081000 → 未收录 → 720810 → 未收录 → 7208（钢铁）。"
    "3. 输入编码若以 excluded_cn_code_prefixes 中任一前缀开头，则视为附件一排除项，不覆盖。"
    "4. 默认排放值取出口国为中国（rules.default_values_origin_country）的正式期默认值；"
    "中国表未给出（“-”）时回落到 “Other countries and territories” 表；某编码下有多个细分行时，"
    "direct/indirect/total 取合计最高的一档，range 给出 [最低合计, 最高合计]（tCO2e/吨产品）。"
)

# 附件一明确排除的 CN 编码前缀（条例 (EU) 2023/956 附件一 “Except” 各项）
EXCLUDED_CN_CODE_PREFIXES = [
    "310560",             # 3105 60 00 仅含磷、钾两种肥效元素的化肥
    "720221", "720229",   # 7202 2 硅铁
    "720230", "720250", "720270", "720280",
    "720291", "720292", "720293", "720299",
    "7204",               # 铁废碎料
]
# 仅部分涵盖的 CN 编码：“ex 2507 00 80” 仅煅烧黏土属于 CBAM 商品
PARTIAL_CN_CODES = {"25070080": "ex 2507 00 80：仅煅烧黏土（TARIC 2507 00 80 80）属于 CBAM 商品，未煅烧的黏土不属于"}

_VALID_CODE_LENGTHS = (4, 6, 8)
_STEEL_HEADINGS_CH73 = {"7301", "7302", "7303", "7304", "7305", "7306", "7307", "7308", "7309",
                        "7310", "7311", "7318", "7326"}
# 附件一中“整个品目均在范围内”的 4 位编码；其余 4/6 位上级编码只是其下部分细分编码被覆盖
_FULL_HEADINGS = ({"2523", "2716", "2814", "3102", "7201", "7601", "7318", "7326"}
                  | {f"72{n:02d}" for n in range(3, 30)} | {f"73{n:02d}" for n in range(1, 12)}
                  | {f"76{n:02d}" for n in range(3, 17)})
# 附件一逐项列明、且整条子目均在范围内的 6 位编码（3105 不含 3105 60 00；7202 只含下列铁合金）
_FULL_SUBHEADINGS = {"260112", "271600", "280410", "280800", "283421",
                     "310510", "310520", "310530", "310540", "310551", "310559", "310590",
                     "720211", "720219", "720241", "720249", "720260"}


def _parent_fully_covered(code: str) -> bool:
    """补齐出来的 4/6 位上级编码，其下是否全部属于 CBAM 商品。"""
    if len(code) == 4:
        return code in _FULL_HEADINGS
    return code[:4] in _FULL_HEADINGS or code in _FULL_SUBHEADINGS


# ── 日期与版本工具 ──

def _quarter_start(d: date) -> date:
    return date(d.year, 3 * ((d.month - 1) // 3) + 1, 1)


def _add_quarters(d: date, n: int) -> date:
    q = (d.month - 1) // 3 + n
    return date(d.year + q // 4, 3 * (q % 4) + 1, 1)


def _parse_date(s) -> date:
    return date.fromisoformat(str(s).strip())


def _check_policy_version(v) -> str:
    v = str(v or "").strip().upper()
    if len(v) != 6 or not v[:4].isdigit() or v[4:] not in ("Q1", "Q2", "Q3", "Q4"):
        raise SystemExit(f"政策版本格式应为 YYYYQn（如 2027Q1），收到：{v!r}")
    return v


# ── 编码与数值解析 ──

def norm_code(raw) -> str:
    """'7208 51 00' / '720851.00' / 72085100 -> '72085100'；无法解析返回空串。"""
    if raw is None:
        return ""
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)
    return "".join(ch for ch in str(raw).strip() if ch.isdigit())


def _num(raw):
    """'0,870' / '0.87' -> 0.87；'-', 空, 'see below' -> None；'N/A' -> 字符串 'NA'。"""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw) if math.isfinite(raw) else None
    s = str(raw).strip()
    if not s or s in ("-", "\u2013"):
        return None
    if s.upper() in ("N/A", "NA"):
        return "NA"
    try:
        return float(s.replace(",", "."))
    except ValueError:
        return None


def sector_of(code: str) -> str | None:
    """按条例 (EU) 2023/956 附件一判断 CN 编码所属品类；不在范围内返回 None。"""
    if code.startswith("2523") or code.startswith("25070080"):
        return "cement"
    if code.startswith("27160000"):
        return "electricity"
    if code.startswith("28041000"):
        return "hydrogen"
    if code.startswith(("28080000", "2814", "28342100", "3102", "3105")) and not code.startswith("310560"):
        return "fertilisers"
    if code.startswith("72") and not any(code.startswith(p) for p in EXCLUDED_CN_CODE_PREFIXES):
        return "iron_and_steel"
    if code.startswith("26011200") or code[:4] in _STEEL_HEADINGS_CH73:
        return "iron_and_steel"
    if code[:4] == "7601" or "7603" <= code[:4] <= "7616":
        return "aluminium"
    return None


# ── Excel 读取 ──

def _open_workbook(path: Path):
    try:
        import openpyxl  # 仅构建时需要
    except ImportError as exc:  # pragma: no cover - 环境问题
        raise SystemExit(f"构建 CBAM 数据需要 openpyxl：{exc}") from exc
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return openpyxl.load_workbook(path, read_only=True, data_only=True)


def load_coverage(path: Path) -> dict[str, dict]:
    """读取覆盖清单（委员会季度报告结构 “CN codes” 表）→ {cn_code: {goods_category, cn_name}}。"""
    wb = _open_workbook(path)
    try:
        ws = wb["CN codes"] if "CN codes" in wb.sheetnames else wb[wb.sheetnames[0]]
        out: dict[str, dict] = {}
        for row in ws.iter_rows(min_row=3, max_col=5, values_only=True):
            if not row or row[0] is None or len(row) < 2 or row[1] is None:
                continue  # 表头 / 分区标题行（B 列为空）
            code = norm_code(row[0])
            if len(code) not in _VALID_CODE_LENGTHS:
                continue  # 文件中个别 5 位编码属于排版残留
            out[code] = {
                "goods_category": str(row[3]).strip() if len(row) > 3 and row[3] is not None else "",
                "cn_name": str(row[4]).strip() if len(row) > 4 and row[4] is not None else "",
            }
        return out
    finally:
        wb.close()


def load_default_sheet(wb, title: str) -> dict[str, dict]:
    """读取一张默认值表 → {code: {description, direct, indirect, indirect_na, total}}（code 可含 TARIC 10 位）。"""
    out: dict[str, dict] = {}
    for row in wb[title].iter_rows(min_row=3, values_only=True):
        row = list(row) + [None] * 6
        code = norm_code(row[0])
        if not code:
            continue
        desc = str(row[1]).strip() if row[1] is not None else ""
        direct, indirect, total = _num(row[2]), _num(row[3]), _num(row[4])
        if not desc and direct is None and indirect is None:
            continue  # 品类标题行
        if not isinstance(total, float) and isinstance(direct, float):
            total = direct + (indirect if isinstance(indirect, float) else 0.0)
        out[code] = {
            "description": desc,
            "direct": direct if isinstance(direct, float) else None,
            "indirect": indirect if isinstance(indirect, float) else None,
            "indirect_na": indirect == "NA",
            "total": total if isinstance(total, float) else None,
        }
    return out


def load_benchmarks(path: Path) -> dict[str, dict]:
    """读取委员会正式期 CBAM 基准值表（Implementing Regulation (EU) 2025/2620 附件）。

    → {cn_code: {"a": [{"value", "route"}, ...], "b": [...]}}
    a = A 列（按实际排放值申报时，按生产工艺路线取值）；b = B 列（按默认值申报时取值）。
    同一编码的多条工艺路线各占一行（CN 编码列为空的续行）；数值为 0 的行不计入。
    """
    wb = _open_workbook(path)
    try:
        ws = wb["Benchmarks"] if "Benchmarks" in wb.sheetnames else wb[wb.sheetnames[0]]
        out: dict[str, dict] = {}
        current = ""
        for row in ws.iter_rows(min_row=2, max_col=6, values_only=True):
            if not row:
                continue
            # 行末的空单元格在只读模式下可能缺失：列数不足 6 的行按空值补齐
            row = list(row) + [None] * 6
            if all(v is None for v in (row[2], row[4])):
                continue
            code = norm_code(row[0])
            if code:
                current = code
            if len(current) not in _VALID_CODE_LENGTHS:
                continue
            entry = out.setdefault(current, {"a": [], "b": []})
            for value, route, column in ((row[2], row[3], "a"), (row[4], row[5], "b")):
                number = _num(value)
                if isinstance(number, float) and number > 0:
                    entry[column].append({"value": round(number, 6),
                                          "route": str(route).strip() if route else ""})
        return out
    finally:
        wb.close()


def _resolve(table: dict[str, dict], code: str, origin: str) -> dict | None:
    """在一张默认值表中求某编码的默认值，没有返回 None。

    查找顺序：自身行（并汇总其更细的 TARIC 行）→ 其下全部细分行 → 逐级向上的 4/6 位上级行
    （默认值表只给到必要的细分层级，更细的编码沿用上级的值）。
    """
    own = table.get(code)
    rows = []
    if own and own["total"] is not None:
        rows.append(own)
    rows += [r for c, r in table.items() if len(c) > len(code) and c.startswith(code) and r["total"] is not None]
    if not rows:
        for n in range(len(code) - 2, 3, -2):
            anc = table.get(code[:n])
            if anc and anc["total"] is not None:
                rows.append(anc)
                break
    if not rows:
        return None
    best = max(rows, key=lambda r: (r["total"], r["description"]))
    return {
        "direct": best["direct"] if best["direct"] is not None else round(best["total"] - (best["indirect"] or 0.0), 4),
        "indirect": best["indirect"] if best["indirect"] is not None else 0.0,
        "indirect_applicable": best["indirect"] is not None and not best["indirect_na"],
        "total": best["total"],
        "range": [min(r["total"] for r in rows), max(r["total"] for r in rows)],
        "origin": origin,
    }


def markup_for(markup_by_sector: dict, sector: str, policy_year: int) -> float:
    """取不晚于政策年度的最近一档加成比例（如 2029 年取 “2028” 档）；未定义返回 0。"""
    years = [int(y) for y in markup_by_sector.get(sector, {}) if str(y).isdigit() and int(y) <= policy_year]
    return float(markup_by_sector[sector][str(max(years))]) if years else 0.0


# ── 构建 ──

def build_goods(sources_dir: Path, cfg: dict, policy_year: int) -> tuple[list[dict], dict]:
    """合并覆盖清单与默认值表，返回 (goods 列表, 统计信息)。"""
    by_role = {s.get("role"): s for s in cfg.get("sources", []) if s.get("file")}
    for role in ("coverage", "default_values"):
        if role not in by_role:
            raise SystemExit(f"sources.json 缺少 role={role} 的数据源")
    rules = cfg.get("rules", {})
    sectors = cfg.get("sectors", {})
    origin_name = rules.get("default_values_origin_country", "China")
    coverage = load_coverage(sources_dir / by_role["coverage"]["file"])

    wb = _open_workbook(sources_dir / by_role["default_values"]["file"])
    try:
        titles = wb.sheetnames
        fallback_title = next((t for t in titles if t.startswith("_Other")), None)
        if origin_name not in titles:
            print(f"[cbam] 提示：默认值表中没有 “{origin_name}” 工作表，全部回落到 “{fallback_title}” 表")
        origin_rows = load_default_sheet(wb, origin_name) if origin_name in titles else {}
        fallback_rows = load_default_sheet(wb, fallback_title) if fallback_title else {}
    finally:
        wb.close()

    stats = {"skipped_out_of_scope": [], "no_default_value": []}

    # 1) 直接列明的编码（覆盖清单 + 默认值表），按附件一判断品类
    listed: dict[str, dict] = {}
    for source in (coverage, origin_rows, fallback_rows):
        for raw in source:
            code = raw[:8]
            if len(code) not in _VALID_CODE_LENGTHS or code in listed:
                continue
            sector = sector_of(code)
            if sector is None:
                stats["skipped_out_of_scope"].append(code)
                continue
            dv_meta = origin_rows.get(code) or fallback_rows.get(code) or {}
            listed[code] = {
                "sector": sector,
                "goods_category": coverage.get(code, {}).get("goods_category") or dv_meta.get("description", ""),
                "cn_name": coverage.get(code, {}).get("cn_name") or dv_meta.get("description", ""),
            }

    # 2) 补齐 4/6 位上级编码（只给到品目级的编码也能匹配），并记录其下被覆盖的编码
    entries = {code: dict(meta, children=[]) for code, meta in listed.items()}
    for code in listed:
        for n in (4, 6):
            if len(code) > n:
                parent = entries.setdefault(code[:n], {"sector": listed[code]["sector"],
                                                       "goods_category": "", "cn_name": "", "children": []})
                parent["children"].append(code)

    goods = []
    for code in sorted(entries):
        meta = entries[code]
        sector = meta["sector"]
        dv = ((_resolve(origin_rows, code, origin_name) if origin_rows else None)
              or _resolve(fallback_rows, code, "Other countries and territories"))
        default_note = None
        if dv is None:
            stats["no_default_value"].append(code)
            if sector != "electricity":
                # 多为已不是现行版本的编码：列出现行表中同一税目下有数值的编码，便于用户核对
                parent = code[:6]
                siblings = sorted({c[:8] for table in (origin_rows, fallback_rows) for c, r in table.items()
                                   if c.startswith(parent) and r["total"] is not None})
                default_note = ("现行默认值表中没有 CN 编码 {} 的数值".format(code)
                                + ("（同一税目下有数值的编码：" + "、".join(siblings) + "），该编码可能已不是现行版本，请核对编码"
                                   if siblings else "")
                                + "；提供实际排放强度后可计算成本")
        if dv is not None:
            scope = "direct+indirect" if dv["indirect_applicable"] else "direct"
        else:
            scope = "direct+indirect" if sector in ("cement", "fertilisers") else "direct"
        if code in PARTIAL_CN_CODES:
            coverage_flag, partial_note = "partial", PARTIAL_CN_CODES[code]
        elif code in listed or _parent_fully_covered(code):
            coverage_flag, partial_note = "full", None
        else:
            coverage_flag = "partial"
            width = min(len(code) + 2, 8)
            partial_note = (f"该 {len(code)} 位编码下仅部分细分编码属于 CBAM 商品（附件一列明："
                            + "、".join(sorted({c[:width] for c in meta["children"]}))
                            + "），其余细分不在范围内，请核对到 8 位编码")
        goods.append({
            "cn_code": code,
            "sector": sector,
            "category": sectors.get(sector, sector),
            "goods_category": meta["goods_category"],
            "cn_name": meta["cn_name"],
            "coverage": coverage_flag,
            "partial_note": partial_note,
            "default_note": default_note,
            "emission_scope": scope,
            "default_intensity": None if dv is None else {
                "direct": dv["direct"],
                "indirect": dv["indirect"],
                "total": dv["total"],
                "unit": "tCO2/t",
                "range": dv["range"],
                "origin": dv["origin"],
                "markup": markup_for(rules.get("markup_by_sector", {}), sector, policy_year),
            },
        })
    return goods, stats


def build_payload(sources_dir: Path, as_of: date, policy_version: str) -> dict:
    """按数据源生成完整内容（复核日期取 as_of，下次复核为 as_of 之后的下一个季度首日）。"""
    cfg = json.loads((sources_dir / "sources.json").read_text(encoding="utf-8"))
    rules_in = cfg.get("rules", {})
    goods, stats = build_goods(sources_dir, cfg, int(policy_version[:4]))

    eu_countries = list(cfg.get("eu_countries", []))
    cbam_countries = list(eu_countries)
    ext = rules_in.get("eea_extension") or {}
    if ext.get("applies_from") and _parse_date(ext["applies_from"]) <= as_of:
        cbam_countries += [c for c in ext.get("countries", []) if c not in cbam_countries]

    payload = {
        "policy_version": policy_version,
        "reviewed_at": as_of.isoformat(),
        "next_review": _add_quarters(_quarter_start(as_of), 1).isoformat(),
        "price_source": {k: v for k, v in cfg.get("price_source", {}).items()
                         if k in ("url", "type", "name", "attribution", "docs", "official_reference_url")},
        "rules": {
            "default_values_allowed": bool(rules_in.get("default_values_allowed", True)),
            "de_minimis_tonnes_per_year": rules_in.get("de_minimis_tonnes_per_year", 50),
            "de_minimis_excluded_sectors": rules_in.get("de_minimis_excluded_sectors", []),
            "default_values_origin_country": rules_in.get("default_values_origin_country", "China"),
            "risk_thresholds_tco2_per_t": rules_in.get("risk_thresholds_tco2_per_t", {"high": 4.0, "medium": 2.0}),
            "eea_extension": ext,
            "note": rules_in.get("note", ""),
        },
        "eu_countries": eu_countries,
        "cbam_countries": cbam_countries,
        "excluded_cn_code_prefixes": EXCLUDED_CN_CODE_PREFIXES,
        "partial_cn_codes": PARTIAL_CN_CODES,
        "matching_rule": MATCHING_RULE,
        "sources": [{"title": s.get("title", ""), "number": s.get("number", ""), "url": s.get("url", ""),
                     "checked": s.get("checked", "")}
                    for s in cfg.get("sources", []) if s.get("role") != "reference_only"],
        "verification": cfg.get("verification", []),
        "goods": goods,
    }
    # 免费配额调整：按年份的 CBAM 调整系数、跨行业修正系数与基准值表
    free_allocation = dict(cfg.get("free_allocation") or {})
    bench_src = next((s for s in cfg.get("sources", []) if s.get("role") == "benchmarks"), None)
    if free_allocation and bench_src and (sources_dir / bench_src["file"]).exists():
        free_allocation["benchmark_source"] = {
            "title": bench_src.get("title", ""), "number": bench_src.get("number", ""),
            "url": bench_src.get("url", ""), "legal_text_url": bench_src.get("legal_text_url", ""),
            "checked": bench_src.get("checked", ""),
        }
        payload["free_allocation"] = free_allocation
        payload["benchmarks"] = load_benchmarks(sources_dir / bench_src["file"])
        print(f"[cbam] benchmarks={len(payload['benchmarks'])} 个 CN 编码")
    elif free_allocation:
        print("[cbam] 注意：免费配额调整未写入数据文件（基准值文件不存在）"
              + (f"：{bench_src['file']}" if bench_src else ""))
    # content_hash 只覆盖数据内容，不含版本号和复核日期，供 --confirm-reviewed 判断“是否有变化”
    body = {k: v for k, v in payload.items() if k not in ("policy_version", "reviewed_at", "next_review")}
    payload["content_hash"] = hashlib.sha256(
        json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()

    for code in stats["skipped_out_of_scope"]:
        print(f"[cbam] 跳过不在附件一范围内的编码：{code}")
    print(f"[cbam] goods={len(goods)}（其中无默认值 {len(stats['no_default_value'])} 个），"
          f"eu_countries={len(eu_countries)}，cbam_countries={len(cbam_countries)}")
    return payload


def _changed_sections(new: dict, old: dict) -> list[str]:
    return [k for k in new if k != "policy_version" and new.get(k) != old.get(k)]


def build(sources_dir: Path = SOURCES_DIR, out_path: Path = OUT_PATH, *, as_of=None,
          confirm_reviewed: bool = False, policy_version: str | None = None) -> dict:
    """构建并写出 cbam_codes.json，返回写出的内容。三种模式见模块文档。"""
    sources_dir, out_path = Path(sources_dir), Path(out_path)
    existing = {}
    if out_path.exists():
        try:
            existing = json.loads(out_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = {}
    if not isinstance(existing, dict):
        existing = {}

    if confirm_reviewed:
        if not existing:
            raise SystemExit(f"--confirm-reviewed 需要已有的 {out_path}，请先直接构建")
        as_of = _parse_date(as_of) if as_of else date.today()
        payload = build_payload(sources_dir, as_of, _check_policy_version(existing.get("policy_version")))
        if payload["content_hash"] != existing.get("content_hash"):
            raise SystemExit("数据内容较上次复核有变化（" + "、".join(_changed_sections(payload, existing))
                             + "），不能用 --confirm-reviewed；确认属于政策变化后请用 --policy-version <YYYYQn> 重新构建")
        payload["next_review"] = _add_quarters(_parse_date(existing["next_review"]), 1).isoformat()
    elif policy_version:
        as_of = _parse_date(as_of) if as_of else date.today()
        payload = build_payload(sources_dir, as_of, _check_policy_version(policy_version))
    else:
        cfg = json.loads((sources_dir / "sources.json").read_text(encoding="utf-8"))
        as_of = _parse_date(as_of) if as_of else _parse_date(existing.get("reviewed_at") or cfg.get("as_of") or date.today())
        payload = build_payload(sources_dir, as_of,
                                _check_policy_version(existing.get("policy_version") or cfg.get("policy_version")))
        for key in ("reviewed_at", "next_review"):
            if existing.get(key):
                payload[key] = existing[key]
        if existing and payload["content_hash"] != existing.get("content_hash"):
            print("[cbam] 注意：数据内容较已有文件有变化（" + "、".join(_changed_sections(payload, existing))
                  + "）；如属政策变化，请用 --policy-version <YYYYQn> 重新构建")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[cbam] policy_version={payload['policy_version']} reviewed_at={payload['reviewed_at']} "
          f"next_review={payload['next_review']} -> {out_path}")
    return payload


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="构建欧盟 CBAM 政策数据 data/export/cbam_codes.json")
    parser.add_argument("--sources-dir", default=str(SOURCES_DIR))
    parser.add_argument("--out", default=str(OUT_PATH))
    parser.add_argument("--as-of", help="截至日期 YYYY-MM-DD（默认取已有文件的复核日期或 sources.json 的 as_of）")
    parser.add_argument("--confirm-reviewed", action="store_true", help="季度复核：数据无变化，仅刷新复核日期")
    parser.add_argument("--policy-version", help="政策变化后设置新的政策版本号，如 2027Q1")
    args = parser.parse_args(argv)
    build(args.sources_dir, args.out, as_of=args.as_of,
          confirm_reviewed=args.confirm_reviewed, policy_version=args.policy_version)


if __name__ == "__main__":
    main()
