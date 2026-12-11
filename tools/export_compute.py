"""
出口推荐本地计算层
==================
13 个纯本地计算函数（自 bizdig-webapp/api/export_compute.py 迁移，已剥离全部 LLM 依赖）。

关键词 / HS / 行业 / 市场:
  1. normalize_keyword       - 关键词标准化
  2. match_hs_code           - HS 编码匹配
  3. classify_industry       - 行业分类
  4. match_industrial_parks  - 产业园区匹配
  5. compute_cluster_stats   - 产业园集聚统计
  6. pre_filter_markets      - 贸易基线预筛选
  7. analyze_lifecycle_trend - 产品生命周期趋势
  8. pre_screen_geopolitical_risk - 地缘政治风险预筛选（本地桩）

结果校验与输出:
  9.  cross_validate         - 交叉验证
  10. validate_merchants     - 商家信息验证
  11. compute_confidence     - 综合置信度评分
  12. enrich_geo             - 地理坐标补全（本地城市坐标表）
  13. build_geojson         - GeoJSON 标记生成
"""

import contextvars
import json
import os
import re
import threading
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Optional

# ── 字典加载器 ──
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data" / "export"

_overlay_lock = threading.Lock()   # market_profiles 叠加层的失效与重建互斥
# 当前线程是否刚使叠加层失效（拉取完成后清缓存、随后重新读库）
_invalidated_ctx: contextvars.ContextVar = contextvars.ContextVar(
    "market_profiles_invalidated", default=False)
# 最近一次构建完成的市场画像：重建期间继续供其他线程读取，避免读到未叠加的字典
_last_profiles: dict | None = None
_MISSING = object()


class _DictCache(dict):
    """已加载数据字典的缓存。

    取出 market_profiles（server/tools_register.py 在拉取完成后这样做，使叠加层失效）
    时与重建互斥：有重建在进行就等它完成再移除，保证随后的重建读到的一定是本次
    失效之前已入库的数据，不会把这次失效丢给一次已经开始的重建。
    """

    def pop(self, key, *default):
        if key != "market_profiles":
            return super().pop(key, *default)
        with _overlay_lock:
            removed = super().pop(key, *default)
        _invalidated_ctx.set(True)
        return removed


_loaded = _DictCache()


def _overlay_trade_cache(profiles: dict) -> dict:
    """把贸易数据库（data/trade_cache.sqlite）里已入库的贸易曲线叠加到市场画像上，
    使拉取过的 (HS, 国家) 直接命中本地数据、不再调用接口。

    所需时期用固定次数的查询一次读出，再在内存中逐条组装；查询次数不随库内
    "编码×国家"组合的数量增长。
    """
    try:
        from tools import comtrade_client, trade_store
        years = comtrade_client.ComtradeFetcher._monthly_year_candidates()
        rows = trade_store.read_overlay_rows()

        def get_row(kind, hs, country, period):
            return rows.get((kind, hs, country, period))

        china = profiles.setdefault("_china_export", {})
        for hs_code in trade_store.stored_china_exports():
            entry = trade_store.build_china_export(hs_code, years, get_row=get_row)
            if entry:
                china[hs_code] = entry
        for hs_code, cc in trade_store.stored_pairs():
            entry = trade_store.build_entry(hs_code, cc, years, get_row=get_row)
            if entry:
                profile = profiles.setdefault(cc, {})
                trend = profile.get("import_trend")
                profile["import_trend"] = {**(trend if isinstance(trend, dict) else {}),
                                           hs_code: entry}
    except Exception:  # noqa: BLE001 —— 数据库不可用时退回静态基线
        return profiles
    return profiles


def _read_dict(name: str) -> dict:
    """读取 data/export/{name}.json；文件不存在时返回空字典。"""
    path = DATA_DIR / f"{name}.json"
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _load_market_profiles() -> dict:
    """读取市场画像（静态基线 + 已入库贸易数据的叠加层）。

    叠加层缺失时整体重建，构建完成后一次性写入 _loaded，其他线程不会读到叠加到
    一半的字典：重建期间其他线程读到的仍是重建前的完整版本；刚使缓存失效的线程
    （拉取完成后重新读库）则等到重建完成，确保读到失效之前已入库的数据。
    """
    global _last_profiles
    while True:
        data = _loaded.get("market_profiles", _MISSING)
        if data is not _MISSING:
            _invalidated_ctx.set(False)
            return data
        if _overlay_lock.acquire(blocking=False):
            try:
                if _loaded.get("market_profiles", _MISSING) is _MISSING:   # 等锁期间可能已被其他线程重建
                    _loaded["market_profiles"] = _overlay_trade_cache(_read_dict("market_profiles"))
                _last_profiles = _loaded["market_profiles"]
            finally:
                _overlay_lock.release()
            _invalidated_ctx.set(False)
            return _last_profiles
        # 另一线程正在重建：普通读取直接用重建前的完整版本，不必等待
        if not _invalidated_ctx.get() and _last_profiles is not None:
            return _last_profiles
        # 本线程刚使缓存失效，或进程内还没有任何完整版本（首次加载）：等重建完成
        with _overlay_lock:
            pass


def _load_dict(name: str) -> dict:
    if name == "market_profiles":
        return _load_market_profiles()
    if name in _loaded:
        return _loaded[name]
    _loaded[name] = _read_dict(name)
    return _loaded[name]


# ═══════════════════════════════════════════
#  Pre-AI 函数
# ═══════════════════════════════════════════

def normalize_keyword(keyword: str) -> str:
    """1. 关键词标准化：去空白、统一小写、去标点。"""
    kw = keyword.strip().lower()
    kw = re.sub(r'[，。！？、；：""''（）《》【】\s]+', ' ', kw)
    return ' '.join(kw.split())


_MAX_KEYWORD_LEN = 30   # 参与匹配的关键词长度上限：更长的关键词只取前 30 个字符


def match_hs_code(keyword: str) -> list[dict]:
    """2. HS 编码匹配：关键词 → HS6 子目列表。

    规范化后为空的关键词（如只有标点）视为无效，返回空列表；超过 30 个字符的关键词只取前
    30 个字符参与匹配（显式输入的 HS 编码仍按完整输入识别）。
    """
    kw_norm = normalize_keyword(keyword)
    if not kw_norm:
        return []  # 规范化后为空：关键词无效（空串是所有税则品名的子串，不能据此匹配）
    explicit_codes = re.findall(r'\d{4,}', keyword)
    if len(kw_norm) > _MAX_KEYWORD_LEN:
        keyword = kw_norm[:_MAX_KEYWORD_LEN]
    hs_dict = _load_dict("hs_code_dict")
    results = []
    kw_lower = keyword.lower()
    kw_words = set(re.findall(r'[a-z]+', kw_lower)) | set(re.findall(r'[\u4e00-\u9fff]+', keyword))

    # ── 字面 HS 编码识别：用户显式输入的编码直接匹配 ──
    hs_numeric_hits: set[str] = set()
    # 4 位显式输入（heading 级）：直接用 4 位编码作为首选匹配拉数据
    # Comtrade 接受 4 位 cmdCode，返回该 heading 下所有 6 位子目聚合
    hs4_explicit: list[tuple[str, dict]] = []
    for num_str in explicit_codes:
        if len(num_str) == 6 and num_str in hs_dict:
            hs_numeric_hits.add(num_str)
        elif len(num_str) > 6:
            prefix6 = num_str[:6]
            if prefix6 in hs_dict:
                hs_numeric_hits.add(prefix6)
        elif len(num_str) == 4:
            children = sorted(c for c in hs_dict if c.startswith(num_str))
            if children:
                first = hs_dict[children[0]]
                # 取首子目描述分号前的部分作为 heading 级描述
                prod = first.get("product_en", "").split(";")[0].strip()
                if not prod:
                    prod = first.get("product_en", "")
                hs4_explicit.append((num_str, {
                    "product_en": prod,
                    "section": first.get("section", ""),
                    "section_name_cn": first.get("section_name_cn", ""),
                }))
            # 同时展开 6 位子目（供行业分类/贸易基线，但优先级低于 4 位显式）
            for code in children:
                hs_numeric_hits.add(code)

    # 先加入 4 位显式匹配（最高优先级，作为 hs_matches[0] 用于拉数据）
    for code, info in hs4_explicit:
        results.append({
            "hscode": code,
            "product_en": info["product_en"],
            "section": info["section"],
            "section_name_cn": info["section_name_cn"],
            "score": 20,
            "source": "explicit_code_4digit",
        })
    # 再加入 6 位命中（优先级低于 4 位显式）
    for code in sorted(hs_numeric_hits):
        entry = hs_dict[code]
        results.append({
            "hscode": code,
            "product_en": entry.get("product_en", ""),
            "section": entry.get("section", ""),
            "section_name_cn": entry.get("section_name_cn", ""),
            "score": 15,
            "source": "explicit_code",
        })

    # ── 中文关键词 → 英文搜索词映射（HS 字典仅有英文，中文输入需翻译）──
    CN_TO_EN: dict[str, list[str]] = {
        "光伏": ["solar", "photovoltaic", "cell", "module", "panel", "silicon"],
        "太阳能": ["solar", "photovoltaic", "cell", "module", "panel"],
        "锂电池": ["lithium", "battery", "accumulator", "ion"],
        "锂离子": ["lithium", "battery", "accumulator", "ion"],
        "电池": ["battery", "accumulator", "cell", "electric"],
        "新能源汽车": ["electric", "vehicle", "motor", "battery"],
        "电动车": ["electric", "vehicle", "motor", "bicycle"],
        "半导体": ["semiconductor", "wafer", "chip", "integrated circuit"],
        "芯片": ["chip", "integrated circuit", "semiconductor"],
        "家具": ["furniture", "wood", "seat", "chair", "table"],
        "钢铁": ["steel", "iron", "ferrous"],
        "服装": ["garment", "clothing", "textile", "apparel", "woven"],
        "纺织": ["textile", "fabric", "yarn", "woven", "fibre"],
        "塑料": ["plastic", "polymer", "polyethylene", "polypropylene"],
        "家电": ["household", "appliance", "refrigerator", "washing", "television"],
        "陶瓷": ["ceramic", "porcelain", "tile", "tableware"],
        "玩具": ["toy", "game", "puzzle", "doll"],
        "医疗器械": ["medical", "surgical", "dental", "instrument", "apparatus"],
        "化工": ["chemical", "organic", "inorganic", "compound"],
        "机械": ["machinery", "machine", "mechanical", "appliance", "engine"],
        "水下": ["underwater", "subsea", "submersible", "vessel", "unmanned"],
        "机器人": ["robot", "robotic", "industrial robots"],
        "船舶": ["vessel", "ship", "boat", "marine", "watercraft"],
        "电子": ["electronic", "electrical", "circuit", "semiconductor", "apparatus"],
        "汽车": ["vehicle", "automobile", "motor", "car", "truck"],
        "食品": ["food", "meat", "fish", "vegetable", "fruit", "preparation"],
        "农产品": ["agricultural", "vegetable", "fruit", "cereal", "grain"],
        "鞋": ["footwear", "shoe", "boot", "slipper"],
        "橡胶": ["rubber", "tyre", "tire"],
        "纸": ["paper", "paperboard", "carton"],
        "玻璃": ["glass", "glassware", "float glass"],
        "铝": ["aluminium", "aluminum"],
        "铜": ["copper"],
    }
    # 收集中文词对应的英文搜索词（最长匹配优先，避免子串截胡：如"电池"截胡"燃料电池"）
    cn_en_words = set()
    for cn_word in kw_words:
        best_key = None
        best_len = 0
        for cn_key in CN_TO_EN:
            if cn_key in cn_word and len(cn_key) > best_len:
                best_key = cn_key
                best_len = len(cn_key)
        if best_key:
            cn_en_words.update(CN_TO_EN[best_key])

    for code, entry in hs_dict.items():
        if code in hs_numeric_hits:
            continue  # 已通过显式编码匹配，跳过语义搜索避免重复
        desc = entry.get("product_en", "").lower()
        kws = [k.lower() for k in entry.get("keywords", [])]
        score = 0
        # 英文/中文关键词命中英文描述
        for w in kw_words:
            if w in desc:
                score += 3
        # 中文→英文映射命中
        for en_w in cn_en_words:
            if en_w in desc:
                score += 3
        # 已有英文关键字命中
        for k in kws:
            if k in kw_lower or kw_lower in k:
                score += 2
        # 中文→英文映射命中关键字列表
        for k in kws:
            for en_w in cn_en_words:
                if en_w in k or k in en_w:
                    score += 2
                    break
        if score > 0:
            results.append({
                "hscode": code,
                "product_en": entry.get("product_en", ""),
                "section": entry.get("section", ""),
                "section_name_cn": entry.get("section_name_cn", ""),
                "score": score,
            })

    # ── 中国税则中文品名匹配（俗称不在 HS 英文条文里时，靠税则品名命中）──
    if not explicit_codes:
        tariff_results = match_tariff(keyword)
        best_tariff = max((r["score"] for r in tariff_results), default=0)
        # 税则品名是官方名称，语义通道（词表映射的英文子串）只在得分更高时才保留
        results = [r for r in results if r["score"] > best_tariff]
        merged = {r["hscode"]: r for r in results}
        for r in tariff_results:
            old = merged.get(r["hscode"])
            if old is None or r["score"] > old.get("score", 0):
                merged[r["hscode"]] = r
        results = list(merged.values())

    results.sort(key=lambda x: -x["score"])
    return results[:20]


def _tariff_name_score(keyword: str, name: str) -> int:
    """关键词与税则品名的贴近程度（0-18）：

    完全一致 18 > 品名包含关键词 15（"燃料电池"对"输出功率≤750瓦的燃料电池"）
    > 关键词与品名大部分重合 10+8*占比（"氢燃料电池"对"…的燃料电池"得 16，
    "氢能"对品名"氢"得 14）> 关键词各字按顺序出现在品名中 10（"锂电池"对
    "锂离子蓄电池"）> 不匹配 0。
    """
    if not keyword:
        return 0  # 空关键词是任何品名的子串，不能据此计分
    if keyword == name:
        return 18
    if keyword in name:
        return 15
    if name in keyword and (len(name) >= 2 or (len(name) == 1 and len(keyword) <= 2 and name != "其他")):
        return 10 + round(8 * len(name) / len(keyword))
    # 关键词与品名的最长公共子串需覆盖关键词的 75% 以上：短于该下限（向上取整，至少 2 个字）的
    # 子串不影响计分，只检查达到下限的子串（逐个枚举全部子串的耗时随关键词长度平方增长）
    common = 0
    min_len = max(2, -(-3 * len(keyword) // 4))
    for i in range(len(keyword) - min_len + 1):
        for j in range(len(keyword), i + max(common, min_len - 1), -1):
            if keyword[i:j] in name:
                common = j - i
                break
    if common >= 2 and common / len(keyword) >= 0.75:
        return 10 + round(8 * common / len(keyword))
    pos = -1
    for ch in keyword:
        pos = name.find(ch, pos + 1)
        if pos < 0:
            return 0
    return 10 if len(keyword) >= 2 else 0


def match_tariff(keyword: str) -> list[dict]:
    """中国税则中文品名匹配：关键词比对税则号列品名、10 位商品编号品名及品目条文。

    依赖 data/export/cn_tariff.json（python -m tools.build_cn_tariff 生成）；
    字典缺失或关键词为空时返回空列表。
    """
    kw = normalize_keyword(keyword).replace(" ", "")
    hs_dict = _load_dict("hs_code_dict")
    results = []
    for code, entry in _load_dict("cn_tariff").get("hs6", {}).items():
        best = None
        names = [(n, n, "10位商品编号品名") for n in entry.get("codes10", {}).values()]
        names += [(ln["path"] + ln["name"], ln["name"], "税则号列品名") for ln in entry.get("lines", [])]
        names += [(n, n, "暂定税率商品名称") for n in entry.get("ex_names", [])]
        names.append((entry.get("heading_name", ""),) * 2 + ("品目条文",))
        for raw, leaf, kind in names:
            name = normalize_keyword(raw).replace(" ", "")
            score = _tariff_name_score(kw, name) if name else 0
            # 同分时优先以关键词（或其末 4 字）结尾的品名（如"…的燃料电池"是商品本身，
            # "燃料电池用碳电极片"只是其零件），其次取末级品名更短的
            head = kw[-min(4, len(kw)):]
            key = (score, name.endswith(head), -len(normalize_keyword(leaf).replace(" ", "")))
            if score and (best is None or key > best[0]):
                best = (key, name, raw, kind)
        if best:
            hs = hs_dict.get(code, {})
            results.append({
                "hscode": code,
                "product_en": hs.get("product_en", ""),
                "section": hs.get("section", ""),
                "section_name_cn": hs.get("section_name_cn", ""),
                "score": best[0][0],
                "source": "tariff",
                "cn_name": best[2],
                "cn_kind": best[3],
                "_rank": (-best[0][0], not best[0][1], -best[0][2]),
            })
    results.sort(key=lambda r: (r["_rank"], r["hscode"]))
    for r in results:
        r.pop("_rank")
    return results[:20]


def keyword_match_note(keyword: str) -> str:
    """关键词的边界提示，无需提示时为空串：规范化后为空（如只有标点）→ 关键词无效；
    超过 30 个字符 → 关键词过长，已按前 30 个字符匹配。"""
    kw = normalize_keyword(keyword)
    if not kw:
        return "关键词无效：规范化后为空（只含标点或空白），未进行匹配"
    if len(kw) > _MAX_KEYWORD_LEN:
        return f"关键词过长，已按前 {_MAX_KEYWORD_LEN} 个字符匹配"
    return ""


def tariff_hs6_name(hs_code: str) -> str:
    """HS6 在中国税则中的中文品名摘要（号列品名去重后拼接），无税则数据时返回空串。"""
    entry = _load_dict("cn_tariff").get("hs6", {}).get((hs_code or "")[:6])
    if not entry:
        return ""
    names = []
    for ln in entry.get("lines", []):
        if ln["path"] + ln["name"] not in names:
            names.append(ln["path"] + ln["name"])
    return "；".join(names[:3]) if names else entry.get("heading_name", "")


def browse_tariff(chapter: str = "", heading: str | None = None) -> dict:
    """按层级浏览中国税则品名：章节列表 → 某章的品目列表 → 某品目下的 HS6 子目。

    chapter 为空时返回章节列表；给出章节（2 位码或中文数字，如 "85"、"第八十五章"）时
    返回该章品目列表；再给出 4 位 heading 时返回该品目下各 HS6 的税则号列与 10 位商品编号品名。
    """
    tariff = _load_dict("cn_tariff")
    chapters = tariff.get("chapters", {})
    hs6_map = tariff.get("hs6", {})
    listing = [{"章节": c, "章名": v["title"], "品目数": len(v["headings"])} for c, v in sorted(chapters.items())]
    if not chapters:
        return {"章节列表": [], "说明": "未找到税则字典 cn_tariff.json，请先运行 python -m tools.build_cn_tariff"}
    ch = normalize_keyword(chapter or "")
    match = None
    if ch:
        for c, v in chapters.items():
            if ch in (c, c.lstrip("0")) or ch in v["title"]:
                match = c
                break
    if not ch:
        return {"章节列表": listing, "说明": "请先选择章节（传 chapter，如 \"85\"），再逐层缩小到品目和子目"}
    if match is None:
        return {"章节列表": listing, "说明": f"未找到章节“{chapter}”，请从章节列表中重新选择"}
    headings = chapters[match]["headings"]
    if not heading:
        items = []
        for h in headings:
            name = next((e.get("heading_name", "") for c, e in hs6_map.items() if c.startswith(h)), "")
            items.append({"品目": h, "品名": name, "子目数": sum(c.startswith(h) for c in hs6_map)})
        return {"章节": match, "章名": chapters[match]["title"], "品目列表": items,
                "说明": "选定品目后传入 heading（如 \"8507\"）查看其下各 HS6 子目"}
    h4 = re.sub(r"\D", "", heading)[:4]
    if h4 not in headings:
        return {"章节": match, "章名": chapters[match]["title"], "说明": f"品目“{heading}”不在第 {match} 章，请从该章品目中选择"}
    subs = []
    for code in sorted(c for c in hs6_map if c.startswith(h4)):
        e = hs6_map[code]
        subs.append({"hs_code": code, "品目条文": e.get("heading_name", ""),
                     "税则号列品名": [ln["path"] + ln["name"] for ln in e.get("lines", [])],
                     "10位商品编号品名": e.get("codes10", {})})
    return {"章节": match, "章名": chapters[match]["title"], "品目": h4, "品名": subs[0]["品目条文"] if subs else "",
            "子目列表": subs, "说明": "选定后把 hs_code 传给其他工具；拿不准时把品名展示给用户确认"}


def classify_industry(hs_matches: list[dict]) -> dict:
    """3. 行业分类：根据 HS 匹配结果判定主要行业。"""
    if not hs_matches:
        return {"primary_industry": "未知", "sections": []}

    sections = [m["section"] for m in hs_matches[:5]]
    section_counter = Counter(sections)
    top_section = section_counter.most_common(1)[0][0]

    # 查行业字典获取中文名
    industry_dict = _load_dict("industry_keywords")
    industry_name = ""
    for entry in industry_dict:
        if entry.get("section") == top_section:
            industry_name = entry["industry"]
            break

    return {
        "primary_industry": industry_name or hs_matches[0].get("section_name_cn", "未知"),
        "section": top_section,
        "top_hs_codes": [m["hscode"] for m in hs_matches[:5]],
        "score": hs_matches[0]["score"] if hs_matches else 0,
    }


def match_industrial_parks(keyword: str, industry: dict, top_n: int = 30) -> list[dict]:
    """4. 产业园区匹配：关键词/行业 ↔ 产业园名称/标签。"""
    industry_dict = _load_dict("industry_keywords")
    parks = []

    # 找到匹配的行业条目
    for entry in industry_dict:
        ind_name = entry.get("industry", "")
        if ind_name == industry.get("primary_industry", ""):
            for cluster in entry.get("typical_clusters", [])[:5]:
                parks.append({
                    "cluster_city": cluster["city"],
                    "cluster_province": cluster.get("province", ""),
                    "park_count": cluster["park_count"],
                    "industry": ind_name,
                    "confidence": "medium",
                })
            break

    if not parks:
        parks.append({
            "cluster_city": "全国",
            "cluster_province": "",
            "park_count": 0,
            "industry": industry.get("primary_industry", "未知"),
            "confidence": "low",
        })

    return parks[:top_n]


def compute_cluster_stats(parks: list[dict]) -> dict:
    """5. 产业园集聚统计。"""
    if not parks:
        return {"total_parks": 0, "total_clusters": 0, "top_province": "", "top_city": ""}

    city_counter = Counter(p["cluster_city"] for p in parks)
    province_counter = Counter(p.get("cluster_province", "") for p in parks if p.get("cluster_province"))

    total = sum(p.get("park_count", 0) for p in parks)
    return {
        "total_parks": total,
        "total_clusters": len(parks),
        "top_province": province_counter.most_common(1)[0][0] if province_counter else "",
        "top_city": city_counter.most_common(1)[0][0] if city_counter else "",
    }


def extract_trade_baseline(hs_matches: list[dict]) -> dict:
    """5.5. 提取贸易基线数据：根据 HS 匹配结果，从 trade_baseline.json 提取出口额数据。

    返回格式：
    {
      "china_macro": {...},           # 中国宏观经济指标
      "matched_export_data": {        # 按 HS 编码分组的出口数据
        "850760": {
          "product_en": "...",
          "annual": {"2021": {...}, "2022": {...}, "2023": {...}}
        }
      },
      "total_export_value_2023": 28000000000,  # 所有匹配 HS 编码 2023 年出口总额
      "note": "数据仅供 AI 推断内外贸比例时参考，不直接等同于行业整体出口额"
    }
    """
    baseline = _load_dict("trade_baseline")
    china_macro = baseline.get("china_macro", {})
    hs_export_data = baseline.get("hs_export_data", {})

    matched = {}
    total_2023 = 0.0
    for m in hs_matches[:10]:  # Top 10 HS codes
        hscode = m.get("hscode", "")
        if hscode in hs_export_data:
            data = hs_export_data[hscode]
            matched[hscode] = data
            annual = data.get("annual", {})
            total_2023 += annual.get("2023", {}).get("export_value_usd", 0)

    if not matched and hs_matches:
        # 宽松匹配：即使精确 HS 码不匹配，也尝试前4位匹配
        for m in hs_matches[:10]:
            hscode = m.get("hscode", "")
            if hscode in matched:
                continue
            prefix = hscode[:4]
            for full_code, data in hs_export_data.items():
                if full_code.startswith(prefix) and full_code not in matched:
                    matched[full_code] = data
                    annual = data.get("annual", {})
                    total_2023 += annual.get("2023", {}).get("export_value_usd", 0)
                    break

    return {
        "china_macro": {
            "gdp_usd": china_macro.get("gdp_usd", 0),
            "exports_pct_gdp": china_macro.get("exports_pct_gdp", 0),
            "population": china_macro.get("population", 0),
            "gdp_growth_pct": china_macro.get("gdp_growth_pct", 0),
        },
        "matched_export_data": matched,
        "total_export_value_2023": total_2023,
        "has_data": len(matched) > 0,
    }


def pre_filter_markets(hs_matches: list[dict], top_n: int = 10,
                       countries: list[str] | None = None) -> list[dict]:
    """6. 贸易基线预筛选：根据 HS 码匹配目标市场。
    
    Args:
        hs_matches: HS 编码匹配结果
        top_n: 返回数量上限
        countries: 用户指定的国家代码白名单列表，如 ["US","VN","AE"]；
                   为 None 或空列表时回退原逻辑（按 GDP 排序取 top_n）
    """
    market_dict = _load_dict("market_profiles")
    baseline = _load_dict("trade_baseline")

    markets = []
    for code, profile in market_dict.items():
        if code.startswith("_"):
            continue
        # 如果用户指定了国家白名单，仅保留白名单内的国家
        if countries and code not in countries:
            continue
        trend = profile.get("import_trend", {})
        m = {
            "country_code": code,
            "name_cn": profile.get("name_cn", code),
            "gdp_usd": profile.get("gdp_usd", 0),
            "gdp_per_capita_usd": profile.get("gdp_per_capita_usd", 0),
            "gdp_growth_pct": profile.get("gdp_growth_pct", 0),
        }
        # 包含 import_trend 生命周期数据（季度进口趋势）
        if trend and trend.get("quarterly_data"):
            m.update({
                "lifecycle_stage": trend.get("lifecycle_stage"),
                "quarterly_data": trend.get("quarterly_data", []),
                "avg_growth_rate": trend.get("avg_growth_rate"),
                "data_source": trend.get("data_source", ""),
            })
        markets.append(m)

    # ── 白名单缺失补全：用户选中的国家若不在 market_profiles 中，用回退数据 ──
    # GDP 回退表（market_profiles 缺失时的估算值，单位美元）
    _GDP_FALLBACK: dict[str, float] = {
        "SA": 1.068e12, "QA": 2.36e11, "KW": 1.83e11, "OM": 1.15e11,
        "BH": 4.4e10,  "IQ": 2.64e11, "IR": 4.63e11, "IL": 5.4e11,
        "JO": 4.8e10,  "TR": 1.108e12,"EG": 4.76e11,"LB": 2.2e10,
        "DZ": 1.93e11, "MA": 1.34e11, "NG": 4.4e11,  "ZA": 3.78e11,
        "KE": 1.1e11,  "ET": 1.26e11, "TZ": 7.5e10,  "GH": 7.3e10,
    }
    _NAME_FALLBACK: dict[str, str] = {
        "SA": "沙特阿拉伯", "QA": "卡塔尔", "KW": "科威特", "OM": "阿曼",
        "BH": "巴林", "IQ": "伊拉克", "IR": "伊朗", "IL": "以色列",
        "JO": "约旦", "TR": "土耳其", "EG": "埃及", "LB": "黎巴嫩",
    }
    if countries:
        existing_codes = {m["country_code"] for m in markets}
        for code in countries:
            if code not in existing_codes:
                # 字典外国家的 GDP 为内置估算值，必须带 gdp_is_estimate 标记，
                # 不得冒充 WDI 实际统计值
                markets.append({
                    "country_code": code,
                    "name_cn": _NAME_FALLBACK.get(code, code),
                    "gdp_usd": _GDP_FALLBACK.get(code, 0),
                    "gdp_per_capita_usd": 0,
                    "gdp_growth_pct": 0,
                    "gdp_is_estimate": True,
                })

    # 按 GDP 排序
    markets.sort(key=lambda x: -x["gdp_usd"])
    return markets[:top_n]


def analyze_lifecycle_trend(country_code: str, hs_code: str = "850760") -> dict:
    """7. 产品生命周期趋势：双曲线对比模式。
    
    路径A（Comtrade 真实数据 / 缓存命中）：
      从 market_profiles.json 读取 import_trend["{hs_code}"] 
      和 _china_export["{hs_code}"]，返回两组季度数据 + 增长率 + 
      生命周期判定。import_trend 已改为嵌套结构 {hs_code: {...}}，
      旧格式（扁平 import_trend）仍兼容。
    
    路径B（无 Comtrade 数据）：返回 lifecycle_stage="unknown" +
    data_source="unavailable"，由上层调用方决定兜底策略。
    """
    market_dict = _load_dict("market_profiles")
    profile = market_dict.get(country_code, {})
    trend_raw = profile.get("import_trend", {})

    # ── 从嵌套结构 (新格式) 或扁平结构 (旧格式) 提取该 HS 码的趋势 ──
    if isinstance(trend_raw, dict) and hs_code in trend_raw:
        # 新格式：{ "890690": {quarterly_data, data_source, ...}, ... }
        hs_trend = trend_raw[hs_code]
    elif isinstance(trend_raw, dict) and "quarterly_data" in trend_raw and "hs_code" in trend_raw:
        # 旧格式：{ hs_code, quarterly_data, data_source, ... }
        hs_trend = trend_raw if trend_raw.get("hs_code") == hs_code else {}
    else:
        hs_trend = {}

    # ── 路径A：缓存命中 ──
    if hs_trend and hs_trend.get("quarterly_data") and hs_trend.get("data_source") == "UNComtrade_API":
        quarterly_data = hs_trend.get("quarterly_data", [])
        quarterly_labels = hs_trend.get("quarterly_labels", [])
        china_export_quarterly = hs_trend.get("china_export_quarterly", [])

        # 中国出口 labels：优先从 import_trend 嵌套结构读取，否则从全局 _china_export 读取
        china_export_labels = hs_trend.get("china_export_labels", [])

        # 如果 import_trend 中未存 china_export_quarterly，从全局 _china_export 读取
        if not china_export_quarterly:
            china_dict = market_dict.get("_china_export", {})
            china_hs = china_dict.get(hs_code, {})
            china_export_quarterly = china_hs.get("quarterly_data", [])
            if not china_export_labels:
                china_export_labels = china_hs.get("quarterly_labels", [])

        # 全球总进口季度序列（partner=0, 用于生命周期"全球进口增长率"判定）
        global_quarterly = hs_trend.get("global_quarterly_data", [])

        # 如果有两组数据，做双曲线判定
        if quarterly_data and china_export_quarterly:
            dual = _analyze_lifecycle_dual(
                quarterly_data, china_export_quarterly, global_quarterly
            )
            return {
                "hs_code": hs_code,
                "quarterly_data": quarterly_data,
                "quarterly_labels": quarterly_labels,
                "china_export_quarterly": china_export_quarterly,
                "china_export_labels": china_export_labels,
                "global_quarterly_data": global_quarterly,
                "global_quarterly_labels": hs_trend.get("global_quarterly_labels", []),
                "lifecycle_stage": dual["lifecycle_stage"],
                "import_growth_rate": dual.get("import_growth_rate", 0),
                "bilateral_import_growth_rate": dual.get("bilateral_import_growth_rate", 0),
                "china_export_growth_rate": dual.get("china_export_growth_rate", 0),
                "import_growth_sufficient": dual.get("import_growth_sufficient", False),
                "bilateral_import_sufficient": dual.get("bilateral_import_sufficient", False),
                "china_export_growth_sufficient": dual.get("china_export_growth_sufficient", False),
                "data_source": "UNComtrade_API",
                "fetched_at": hs_trend.get("fetched_at", ""),
            }
        # 仅有进口但无出口时降级为 unknown
        if quarterly_data:
            return {
                "hs_code": hs_code,
                "quarterly_data": quarterly_data,
                "quarterly_labels": quarterly_labels,
                "china_export_quarterly": [],
                "china_export_labels": [],
                "global_quarterly_data": global_quarterly,
                "global_quarterly_labels": hs_trend.get("global_quarterly_labels", []),
                "lifecycle_stage": "unknown",
                "import_growth_rate": None,
                "bilateral_import_growth_rate": None,
                "china_export_growth_rate": None,
                "import_growth_sufficient": False,
                "bilateral_import_sufficient": False,
                "china_export_growth_sufficient": False,
                "data_source": "UNComtrade_API",
                "fetched_at": hs_trend.get("fetched_at", ""),
            }

    # ── 路径B：缓存未命中 → 返回 unknown，由上层调用方兜底 ──
    return {
        "hs_code": hs_code,
        "quarterly_data": [],
        "quarterly_labels": [],
        "china_export_quarterly": [],
        "lifecycle_stage": "unknown",
        "import_growth_rate": None,
        "bilateral_import_growth_rate": None,
        "china_export_growth_rate": None,
        "import_growth_sufficient": False,
        "bilateral_import_sufficient": False,
        "china_export_growth_sufficient": False,
        "data_source": "unavailable",
    }


def pre_screen_geopolitical_risk(country_code: str, country_name: str = "") -> dict:
    """8. 地缘政治风险预筛选：本地桩，返回 unknown 占位。"""
    # 此处为本地预筛选入口，完整风险评估由上层调用方协调
    return {
        "country_code": country_code,
        "risk_scores": {
            "trade_policy_risk": 0,
            "sanction_compliance_risk": 0,
            "political_stability_risk": 0,
            "logistics_payment_risk": 0,
        },
        "risk_level": "unknown",
        "risk_assessment_skipped": True,
        "note": "Pre-screen stub — full assessment by export_engine",
    }


# ═══════════════════════════════════════════
#  Post-AI 函数
# ═══════════════════════════════════════════

def cross_validate(ai_result: dict, local_clusters: list[dict]) -> dict:
    """9. 交叉验证：AI 输出的集群 ↔ 本地匹配集群。"""
    ai_clusters = ai_result.get("industry_clusters", [])
    if not ai_clusters:
        return {"match_count": 0, "validation": "no_ai_output"}

    local_cities = {p.get("cluster_city", "") for p in local_clusters}
    matched = 0
    for ac in ai_clusters:
        ai_city = ac.get("city", "") if isinstance(ac, dict) else str(ac)
        if ai_city in local_cities:
            matched += 1

    return {
        "match_count": matched,
        "total_ai": len(ai_clusters),
        "total_local": len(local_clusters),
        "validation": "ok" if matched > 0 else "low_match",
    }


def validate_merchants(merchants: list[dict]) -> dict:
    """10. 商家验证：检查 AI 输出的商家列表完整性。"""
    if not merchants:
        return {"valid_count": 0, "flags": ["empty_merchant_list"]}

    flags = []
    for m in merchants:
        name = m.get("name", "") if isinstance(m, dict) else str(m)
        if not name or len(name) < 2:
            flags.append("invalid_name")

    return {
        "valid_count": len(merchants) - len(flags),
        "total": len(merchants),
        "flags": flags,
    }


def compute_confidence(local_stats: dict, cross_check: dict, merchant_check: dict) -> dict:
    """11. 综合置信度评分（0-1）。"""
    score = 0.5  # 基础分

    # 本地数据覆盖
    if local_stats.get("total_parks", 0) > 100:
        score += 0.15
    if local_stats.get("total_clusters", 0) >= 3:
        score += 0.1

    # 交叉验证
    if cross_check.get("validation") == "ok":
        score += 0.15
    match_rate = cross_check.get("match_count", 0) / max(cross_check.get("total_ai", 1), 1)
    score += min(match_rate * 0.1, 0.1)

    # 商家验证
    valid_rate = merchant_check.get("valid_count", 0) / max(merchant_check.get("total", 1), 1)
    score += min(valid_rate * 0.1, 0.1)

    score = min(score, 1.0)

    level = "high" if score >= 0.8 else ("medium" if score >= 0.5 else "low")
    return {"score": round(score, 3), "level": level}


def enrich_geo(clusters: list[dict]) -> list[dict]:
    """12. 地理坐标补全：为集群添加经纬度。
    本地 COORD_MAP 命中 → (0,0) 兜底（迁移时已剥离外部 geocode 调用）。
    """
    # 城市→坐标映射（一级缓存：常用城市优先命中，零延迟）
    COORD_MAP: dict[str, tuple[float, float]] = {
        "深圳": (22.54, 114.06), "东莞": (23.02, 113.75), "广州": (23.13, 113.26),
        "苏州": (31.30, 120.62), "上海": (31.23, 121.47), "北京": (39.91, 116.40),
        "天津": (39.13, 117.20), "重庆": (29.56, 106.55), "成都": (30.57, 104.07),
        "武汉": (30.59, 114.31), "杭州": (30.29, 120.15), "南京": (32.06, 118.80),
        "西安": (34.26, 108.94), "青岛": (36.07, 120.38), "宁波": (29.87, 121.54),
        "厦门": (24.48, 118.09), "佛山": (23.02, 113.12), "长沙": (28.23, 112.94),
        "合肥": (31.82, 117.23), "郑州": (34.75, 113.63),
        # 光伏/新能源产业集群城市
        "无锡": (31.57, 120.29), "常州": (31.81, 119.97),
        "邢台": (37.07, 114.50), "嘉兴": (30.77, 120.76), "上饶": (28.45, 117.97),
        "盐城": (33.35, 120.16), "徐州": (34.20, 117.28), "扬州": (32.40, 119.42),
        "金华": (29.08, 119.65), "湖州": (30.86, 120.10), "镇江": (32.19, 119.44),
        "保定": (38.87, 115.47), "邯郸": (36.61, 114.48), "廊坊": (39.52, 116.68),
        "临沂": (35.05, 118.35), "济宁": (35.41, 116.59), "济南": (36.65, 117.12),
        "大连": (38.91, 121.61), "温州": (28.00, 120.70), "绍兴": (30.02, 120.59),
        "福州": (26.07, 119.30), "泉州": (24.87, 118.68), "漳州": (24.52, 117.65),
        "北海": (21.48, 109.12), "柳州": (24.32, 109.41),
        "贵阳": (26.65, 106.63), "昆明": (25.04, 102.71),
        "乌鲁木齐": (43.79, 87.62), "呼和浩特": (40.82, 111.75),
        "银川": (38.47, 106.27), "包头": (40.66, 109.84),
    }
    enriched = []
    for c in clusters:
        city = c.get("cluster_city", "")
        # L1: 本地缓存命中
        if city in COORD_MAP:
            lat, lng = COORD_MAP[city]
        else:
            lat, lng = (0.0, 0.0)  # 未知城市兜底，build_geojson 会跳过 (0,0)
        enriched.append({**c, "lat": lat, "lng": lng})
    return enriched


def _calc_growth_rate(quarterly_values: list[float]) -> float | None:
    """计算年化增长率（YoY同比优先，抗单季异常）。不可比时返回 None，不编造数值。

    - ≥8 季度：YoY = (近4季和 - 上4季和) / 上4季和  ← 4季求和稀释单季异常，最直观
    - 4-7 季度：半程比较 = (后半均值 - 前半均值) / 前半均值  ← 数据不足整年同比时的回退
    - <4 季度：返回 None（样本过少，增长率不可得）
    - 负值按 0 处理；上期合计为 0 时增长率在数学上不可比，返回 None（不记为 100%）。
    """
    n = len(quarterly_values)
    if n < 4:
        return None
    vals = [v if v > 0 else 0.0 for v in quarterly_values]
    if n >= 8:
        recent = sum(vals[-4:])
        prev = sum(vals[-8:-4])
        if prev > 0:
            return (recent - prev) / prev
        return None
    half = max(1, n // 2)
    recent_avg = sum(vals[-half:]) / half
    prev_avg = sum(vals[:half]) / half
    if prev_avg > 0:
        return (recent_avg - prev_avg) / prev_avg
    return None


def _analyze_lifecycle_dual(import_quarterly: list[float],
                            china_export_quarterly: list[float],
                            global_quarterly: list[float] | None = None) -> dict:
    """双曲线生命周期判定：以目标国全球总进口增长率为核心指标。

    概念定义（不可修改）：
      - import_quarterly = 目标国从中国进口（双边 partner=156）→ 用于"从中国进口增长率"
      - global_quarterly = 目标国从全球总进口（partner=0）→ 用于"全球进口增长率"及生命周期判定
      - china_export_quarterly = 中国对全球出口 → 仅图表辅助参考

    判定规则（基于目标国全球总进口增长率，±5% 阈值）：
      - global_import_growth > +5%  → growing（整体市场需求扩张）
      - global_import_growth < -5%  → declining（整体市场需求萎缩）
      - |global_import_growth| ≤ 5% → stable（市场稳定）
    无全球总进口数据时回退到双边从中国进口增长率。
    """
    n = min(len(import_quarterly), len(china_export_quarterly))
    if n < 4:
        return {
            "lifecycle_stage": "unknown",
            "import_growth_rate": None,
            "bilateral_import_growth_rate": None,
            "china_export_growth_rate": None,
            "data_points": n,
        }

    # 指标1: 目标国全球总进口增长率（生命周期判定核心）；不可得（None）时生命周期未知
    if global_quarterly and len(global_quarterly) >= 4:
        global_import_growth = _calc_growth_rate(global_quarterly)
        global_sufficient = len(global_quarterly) >= 8
    else:
        # 无全球数据时回退到双边从中国进口增长率
        global_import_growth = _calc_growth_rate(import_quarterly)
        global_sufficient = len(import_quarterly) >= 8

    # 指标2: 目标国从中国进口增长率（双边 partner=156）
    bilateral_growth = _calc_growth_rate(import_quarterly)

    # 中国全球出口增长率（仅图表辅助参考）
    china_growth = _calc_growth_rate(china_export_quarterly)
    growth_diff = (china_growth - global_import_growth
                   if china_growth is not None and global_import_growth is not None else None)

    # 用全球总进口增长率判定生命周期（±5% 阈值）；增长率不可得时生命周期未知
    if global_import_growth is None:
        stage = "unknown"
    elif global_import_growth > 0.05:
        stage = "growing"
    elif global_import_growth < -0.05:
        stage = "declining"
    else:
        stage = "stable"

    return {
        "lifecycle_stage": stage,
        "import_growth_rate": round(global_import_growth, 4) if global_import_growth is not None else None,
        "bilateral_import_growth_rate": round(bilateral_growth, 4) if bilateral_growth is not None else None,
        "china_export_growth_rate": round(china_growth, 4) if china_growth is not None else None,
        "import_growth_sufficient": global_sufficient,
        "bilateral_import_sufficient": len(import_quarterly) >= 8,
        "china_export_growth_sufficient": len(china_export_quarterly) >= 8,
        "growth_diff": round(growth_diff, 4) if growth_diff is not None else None,
        "data_points": n,
    }


def build_geojson(clusters: list[dict], confidence: dict, keyword: str = "") -> dict:
    """13. 构建 GeoJSON FeatureCollection。"""
    features = []
    level = confidence.get("level", "low")
    color_map = {"high": "#66BB6A", "medium": "#42A5F5", "low": "#BDBDBD"}

    for c in clusters:
        lat = c.get("lat", 0)
        lng = c.get("lng", 0)
        if lat == 0 and lng == 0:
            continue
        city = c.get("cluster_city", "")
        province = c.get("cluster_province", "")
        park_count = c.get("park_count", 0)
        industry = c.get("industry", "")
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [lng, lat]},
            "properties": {
                "name": city,
                "park_count": park_count,
                "industry": industry,
                "confidence": confidence.get("level", "low"),
                "marker_color": color_map.get(level, "#BDBDBD"),
                "cluster_province": province,
                "raw_data": {
                    "cluster_city": city,
                    "cluster_province": province,
                    "park_count": park_count,
                    "industry": industry,
                    "confidence": confidence.get("level", "low"),
                    "latitude": lat,
                    "longitude": lng,
                    "_source_keyword": keyword,
                },
            },
        })

    return {"type": "FeatureCollection", "features": features}
