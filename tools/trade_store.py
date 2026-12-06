"""贸易数据永久存储（SQLite）
============================
UN Comtrade 拉取到的贸易数据按"时期"（年度）存入 ``data/trade_cache.sqlite``，
再次查询时只拉取缺失或需要核对的时期，已入库的数据免费读、不再调用接口。

存储口径（与 comtrade_client 的请求一一对应）:
    cn_export_monthly      中国对全球出口 月度   reporter=156, partner=0,   flow=X
    cc_import_monthly      目标国自华进口 月度   reporter=目标国, partner=156, flow=M
    global_import_monthly  目标国全球进口 月度   reporter=目标国, partner=0,   flow=M
    bilateral_annual       目标国自华进口 年度   reporter=目标国, partner=156, flow=M
    global_import_annual   目标国全球进口 年度   reporter=目标国, partner=0,   flow=M
    legacy_cn_export / legacy_import   旧版 JSON 缓存迁移进来的整条序列

每行记录最近一次核对时间 checked_at。规则:
    - 已入库的时期不再拉取；
    - 最近两个时期超过 RECHECK_DAYS 天未核对时，下次查询重新拉取（数据可能被修订）；
    - 更早的时期视为历史事实，永久保存；
    - 候选年份内查不到数据的"编码+国家"组合记录 NO_DATA_HOURS 小时，期间不重复查询。

批量读取（read_overlay_rows）供 market_profiles 叠加层重建使用：一次查询读出
所需的全部时期，组装函数通过 get_row 参数改从内存取数，结果与逐个查库完全相同。

线程安全策略与 metering.store 相同：每次操作新建连接、用完即关。
"""

import json
import os
import sqlite3
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
# 默认 <包根>/data/trade_cache.sqlite；环境变量 BIZDIG_TRADE_DB 可重定向（测试隔离/多实例分盘）
DEFAULT_DB_PATH = Path(os.environ.get(
    "BIZDIG_TRADE_DB", str(BASE_DIR / "data" / "trade_cache.sqlite")))

RECHECK_DAYS = 7
NO_DATA_HOURS = 24
_RECENT_PERIODS = 2

KIND_CN_EXPORT = "cn_export_monthly"
KIND_CC_IMPORT = "cc_import_monthly"
KIND_GLOBAL_IMPORT = "global_import_monthly"
KIND_BILATERAL = "bilateral_annual"
KIND_GLOBAL_ANNUAL = "global_import_annual"
KIND_LEGACY_IMPORT = "legacy_import"
KIND_LEGACY_CN_EXPORT = "legacy_cn_export"

_db_path: Path = DEFAULT_DB_PATH
_lock = threading.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trade_period(
    kind        TEXT    NOT NULL,
    hs          TEXT    NOT NULL,
    country     TEXT    NOT NULL,
    period      TEXT    NOT NULL,
    payload     TEXT    NOT NULL,
    checked_at  TEXT    NOT NULL,
    PRIMARY KEY(kind, hs, country, period)
);
CREATE TABLE IF NOT EXISTS trade_no_data(
    hs          TEXT    NOT NULL,
    country     TEXT    NOT NULL,
    tool        TEXT    NOT NULL,
    recorded_at TEXT    NOT NULL,
    PRIMARY KEY(hs, country, tool)
);
"""


# ── 路径与连接 ──

def set_db_path(path) -> None:
    """切换 DB 路径（测试隔离用；服务运行中不改默认值）。"""
    global _db_path
    _db_path = Path(path)


def get_db_path() -> Path:
    return _db_path


def _connect() -> sqlite3.Connection:
    _db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(_db_path), timeout=10)
    conn.executescript(_SCHEMA)
    return conn


def _query(sql: str, params: tuple = ()) -> list:
    """串行执行查询并返回全部行（连接用完即关）。"""
    with _lock:
        conn = _connect()
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()


def _execute(sql: str, params: tuple = ()) -> int:
    """串行执行写操作，提交后返回受影响行数（连接用完即关）。"""
    with _lock:
        conn = _connect()
        try:
            cur = conn.execute(sql, params)
            conn.commit()
            return max(0, cur.rowcount)
        finally:
            conn.close()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now().isoformat(timespec="seconds")


def _parse(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def is_stale(checked_at: str, days: int = RECHECK_DAYS, now: datetime | None = None) -> bool:
    """核对时间是否已超过 days 天（无法解析视为过期）。"""
    dt = _parse(checked_at)
    if dt is None:
        return True
    return (now or _now()) - dt > timedelta(days=days)


def hs_chain(hs_code: str) -> list[str]:
    """HS 编码父级回退链：6 位 → 4 位 → 2 位（去重保序）。"""
    chain: list[str] = []
    for code in (hs_code, hs_code[:4], hs_code[:2]):
        if len(code) in (2, 4, 6) and code.isdigit() and code not in chain:
            chain.append(code)
    return chain


# ── 时期读写 ──

# 时期读取函数的签名：(kind, hs, country, period) → {"payload", "checked_at"} 或 None
_RowGetter = Callable[[str, str, str, str], dict | None]


def _row(payload: str, checked_at: str) -> dict:
    """数据库里的一行 → {"payload": dict, "checked_at": str}；payload 无法解析时为空字典。"""
    try:
        parsed = json.loads(payload)
    except ValueError:
        parsed = {}
    return {"payload": parsed, "checked_at": checked_at}


def get_period(kind: str, hs: str, country: str, period: str) -> dict | None:
    """读取一个时期：{"payload": dict, "checked_at": str}；未入库返回 None。"""
    rows = _query(
        "SELECT payload, checked_at FROM trade_period "
        "WHERE kind=? AND hs=? AND country=? AND period=?",
        (kind, hs, country, period))
    row = rows[0] if rows else None
    return _row(row[0], row[1]) if row is not None else None


def put_period(kind: str, hs: str, country: str, period: str, payload: dict,
               checked_at: str | None = None) -> None:
    """写入（覆盖）一个时期；checked_at 缺省为当前 UTC 时间。"""
    _execute(
        "INSERT OR REPLACE INTO trade_period(kind, hs, country, period, payload, "
        "checked_at) VALUES (?, ?, ?, ?, ?, ?)",
        (kind, hs, country, period, json.dumps(payload, ensure_ascii=False),
         checked_at or _now_iso()))


def aggregate_monthly(monthly: dict[str, float]) -> tuple[list[float], list[str]]:
    """月度数据 → 季度数据（连续三个月求和）+ 季度标签（如 2024Q1）。"""
    months = sorted(monthly.keys())
    quarterly: list[float] = []
    labels: list[str] = []
    i = 0
    while i + 2 < len(months):
        window = months[i:i + 3]
        # 窗口必须是同一自然年的连续三个月，否则丢弃该窗口
        if (window[0][:4] == window[2][:4]
                and int(window[0][4:6]) == int(window[1][4:6]) - 1 == int(window[2][4:6]) - 2
                and (int(window[0][4:6]) - 1) % 3 == 0):
            quarterly.append(round(sum(float(monthly[m] or 0) for m in window), 2))
            labels.append(f"{window[0][:4]}Q{(int(window[0][4:6]) - 1) // 3 + 1}")
        i += 1
    return quarterly, labels


def _walk_monthly(kind: str, hs: str, country: str, years: list[str],
                  strict: bool,
                  get_row: _RowGetter | None = None) -> tuple[dict | None, list[tuple[str, str]], str]:
    """按 HS 回退链逐级检查库内月度数据。

    strict=True（拉取前规划）:
        返回 (None, 需要拉取的 [(hs, year)], 停留的编码)；
        若各级都已入库则返回 (月度数据, [], 实际使用的编码)。
    strict=False（读取）: 忽略核对时间，按回退链组装已有的月度数据。
    get_row: 时期读取函数，缺省查库；批量读取后可传入内存取数函数。
    """
    get_row = get_row or get_period
    recent = sorted(set(years), reverse=True)[:_RECENT_PERIODS]
    months: dict[str, float] = {}
    used = hs
    for code in hs_chain(hs):
        used = code
        months = {}
        needed: list[tuple[str, str]] = []
        for year in years:
            row = get_row(kind, code, country, year)
            if row is None:
                needed.append((code, year))
                continue
            if strict and year in recent and is_stale(row["checked_at"]):
                needed.append((code, year))
            months.update(row["payload"].get("months", {}) or {})
        if strict:
            if needed:
                return None, needed, code
            if len(months) >= 4:
                return months, [], code
        elif len(months) >= 4:
            return months, [], code
    return months, [], used


def monthly_plan(kind: str, hs: str, country: str, years: list[str]) -> tuple[dict | None, list[tuple[str, str]]]:
    """拉取前规划：返回 (可直接使用的月度数据或 None, 需拉取的 [(hs, year)])。"""
    months, needed, _ = _walk_monthly(kind, hs, country, years, strict=True)
    return months, needed


def monthly_read(kind: str, hs: str, country: str, years: list[str],
                 get_row: _RowGetter | None = None) -> tuple[dict, str]:
    """只读：按回退链组装库内月度数据，返回 (月度数据, 实际使用的编码)。"""
    months, _, used = _walk_monthly(kind, hs, country, years, strict=False, get_row=get_row)
    return months or {}, used


# ── 年度数据 ──

def annual_value(kind: str, hs: str, country: str, year: str,
                 get_row: _RowGetter | None = None) -> tuple[bool, float]:
    """读取某年的年度值：返回 (是否已入库, 数值)。"""
    get_row = get_row or get_period
    row = get_row(kind, hs, country, year)
    if row is None:
        return False, 0.0
    return True, float(row["payload"].get("value") or 0)


def annual_needed(kind: str, hs: str, country: str, years: list[str]) -> list[str]:
    """需要拉取的年份：未入库，或属于最近两个时期且超过 7 天未核对（保持传入顺序）。"""
    recent = sorted(set(years), reverse=True)[:_RECENT_PERIODS]
    out = []
    for year in years:
        row = get_period(kind, hs, country, year)
        if row is None or (year in recent and is_stale(row["checked_at"])):
            out.append(year)
    return out


def annual_best(kind: str, hs: str, country: str, years: list[str],
                get_row: _RowGetter | None = None) -> tuple[float | None, str]:
    """库内最新的有值年份：返回 (数值, 年份)；都没有则 (None, "")。"""
    for year in sorted(set(years), reverse=True):
        hit, value = annual_value(kind, hs, country, year, get_row)
        if hit and value > 0:
            return value, year
    return None, ""


def annual_checked_at(kind: str, hs: str, country: str, year: str) -> str:
    row = get_period(kind, hs, country, year)
    return row["checked_at"] if row else ""


# ── 无数据记录 ──

def record_no_data(hs: str, country: str, tool: str) -> None:
    _execute(
        "INSERT OR REPLACE INTO trade_no_data(hs, country, tool, recorded_at) "
        "VALUES (?, ?, ?, ?)", (hs, country, tool, _now_iso()))


def has_no_data(hs: str, country: str, tool: str) -> bool:
    """该组合是否在 24 小时内被记录为"候选年份内无数据"。"""
    rows = _query(
        "SELECT recorded_at FROM trade_no_data WHERE hs=? AND country=? AND tool=?",
        (hs, country, tool))
    row = rows[0] if rows else None
    if row is None:
        return False
    dt = _parse(row[0])
    return dt is not None and _now() - dt <= timedelta(hours=NO_DATA_HOURS)


# ── 序列组装（只读，供工具层与 market_profiles 叠加）──

def latest_checked_at(kind: str, hs: str, country: str, years: list[str],
                      get_row: _RowGetter | None = None) -> str:
    """回退链各级、各年份里最近的核对时间；都没有入库返回空串。"""
    get_row = get_row or get_period
    stamps = []
    for code in hs_chain(hs):
        for year in years:
            row = get_row(kind, code, country, year)
            if row:
                stamps.append(row["checked_at"])
    return max(stamps) if stamps else ""


def _legacy_fresh(hs: str, cc: str, get_row: _RowGetter | None = None) -> dict | None:
    """旧版 JSON 缓存迁移进来的整条序列；7 天内可直接使用。"""
    get_row = get_row or get_period
    kind = KIND_LEGACY_CN_EXPORT if not cc else KIND_LEGACY_IMPORT
    row = get_row(kind, hs, cc, "series")
    if row is None or is_stale(row["checked_at"]):
        return None
    return row["payload"]


def build_entry(hs: str, cc: str, years: list[str],
                get_row: _RowGetter | None = None) -> dict | None:
    """组装目标国的 import_trend 单条数据（结构与旧缓存条目一致）；无数据返回 None。

    get_row 缺省逐个时期查库；传入 read_overlay_rows 的内存取数函数时结果完全相同。
    """
    get_row = get_row or get_period
    legacy = _legacy_fresh(hs, cc, get_row)
    if legacy and legacy.get("quarterly_data"):
        return legacy
    months, used = monthly_read(KIND_CC_IMPORT, hs, cc, years, get_row)
    if len(months) < 4:
        return None
    quarterly, labels = aggregate_monthly(months)
    entry: dict = {
        "quarterly_data": quarterly,
        "quarterly_labels": labels,
        "used_hs_code": used,
        "data_source": "UNComtrade_API",
        "fetched_at": latest_checked_at(KIND_CC_IMPORT, hs, cc, years, get_row),
    }
    g_months, g_used = monthly_read(KIND_GLOBAL_IMPORT, hs, cc, years, get_row)
    if len(g_months) >= 4:
        g_q, g_l = aggregate_monthly(g_months)
        if g_q:
            entry["global_quarterly_data"] = g_q
            entry["global_quarterly_labels"] = g_l
    value, year = annual_best(KIND_GLOBAL_ANNUAL, hs, cc, _annual_years(), get_row)
    if value:
        entry["annual_import_value"] = value
        entry["annual_import_year"] = year
    return entry


def build_china_export(hs: str, years: list[str],
                       get_row: _RowGetter | None = None) -> dict | None:
    """组装中国对全球出口的季度序列；无数据返回 None。get_row 含义见 build_entry。"""
    get_row = get_row or get_period
    legacy = _legacy_fresh(hs, "", get_row)
    if legacy and legacy.get("quarterly_data"):
        return legacy
    months, used = monthly_read(KIND_CN_EXPORT, hs, "", years, get_row)
    if len(months) < 4:
        return None
    quarterly, labels = aggregate_monthly(months)
    return {"quarterly_data": quarterly, "quarterly_labels": labels,
            "used_hs_code": used, "data_source": "UNComtrade_API",
            "fetched_at": latest_checked_at(KIND_CN_EXPORT, hs, "", years, get_row)}


# market_profiles 叠加层需要的全部数据类型（月度三组、全球年度、旧版整条序列）
_OVERLAY_KINDS = (KIND_CN_EXPORT, KIND_CC_IMPORT, KIND_GLOBAL_IMPORT, KIND_GLOBAL_ANNUAL,
                  KIND_LEGACY_IMPORT, KIND_LEGACY_CN_EXPORT)


def read_overlay_rows() -> dict:
    """一次查询读出叠加层需要的全部时期，返回
    {(kind, hs, country, period): {"payload", "checked_at"}}（条目结构与 get_period 的返回一致）。

    重建叠加层时先调用本函数，再把 ``rows.get((kind, hs, country, period))`` 形式的取数
    函数作为 get_row 传给 build_entry / build_china_export：查询次数固定为 1 次，
    不随库内组合数量增长。
    """
    rows: dict = {}
    marks = ",".join("?" * len(_OVERLAY_KINDS))
    for kind, hs, country, period, payload, checked_at in _query(
            "SELECT kind, hs, country, period, payload, checked_at FROM trade_period "
            f"WHERE kind IN ({marks})", _OVERLAY_KINDS):
        rows[(str(kind), str(hs), str(country), str(period))] = _row(payload, checked_at)
    return rows


def _annual_years() -> list[str]:
    base = datetime.now().year - 1
    return [str(base - i) for i in range(4)]


def curves_needs_fetch(hs: str, cc: str, years: list[str]) -> bool:
    """贸易曲线所需的全部数据是否已入库（不需要外部拉取则返回 False）。"""
    if _legacy_fresh(hs, cc):
        return False
    for kind, country in ((KIND_CN_EXPORT, ""), (KIND_CC_IMPORT, cc), (KIND_GLOBAL_IMPORT, cc)):
        _, needed = monthly_plan(kind, hs, country, years)
        if needed:
            return True
    annual_years = _annual_years()
    if annual_best(KIND_GLOBAL_ANNUAL, hs, cc, annual_years)[0] is None:
        return bool(annual_needed(KIND_GLOBAL_ANNUAL, hs, cc, annual_years))
    return False


def bilateral_needs_fetch(hs: str, cc: str, years: list[str]) -> bool:
    """双边年度额是否已入库。"""
    if annual_best(KIND_BILATERAL, hs, cc, years)[0] is not None:
        return False
    return bool(annual_needed(KIND_BILATERAL, hs, cc, years))


def stored_pairs() -> list[tuple[str, str]]:
    """库内有目标国进口数据的 (hs, 国家) 组合。"""
    rows = _query(
        "SELECT DISTINCT hs, country FROM trade_period "
        "WHERE kind IN (?, ?)", (KIND_CC_IMPORT, KIND_LEGACY_IMPORT))
    return [(str(r[0]), str(r[1])) for r in rows]


def stored_china_exports() -> list[str]:
    rows = _query(
        "SELECT DISTINCT hs FROM trade_period WHERE kind IN (?, ?)",
        (KIND_CN_EXPORT, KIND_LEGACY_CN_EXPORT))
    return [str(r[0]) for r in rows]


# ── 旧版 JSON 缓存迁移 ──

def migrate_legacy_cache(cache_path, rename_after: bool = True) -> int:
    """把旧版 ``comtrade_cache.json`` 导入数据库，返回导入的条目数。

    幂等：同一 (hs, 国家) 只导入一次（INSERT OR IGNORE），之后把文件改名为
    ``.migrated``，表示旧缓存停用。文件不存在或无法解析时返回 0、不抛异常。
    """
    path = Path(cache_path)
    if not path.exists():
        return 0
    try:
        with open(path, "r", encoding="utf-8") as f:
            cache = json.load(f)
        if not isinstance(cache, dict):
            return 0
    except (OSError, ValueError):
        return 0
    rows: list[tuple[str, str, str, str, dict, str]] = []
    china = cache.get("_china_export")
    for hs, entry in (china.items() if isinstance(china, dict) else []):
        if isinstance(entry, dict) and entry.get("quarterly_data"):
            rows.append((KIND_LEGACY_CN_EXPORT, str(hs), "", "series", entry,
                         str(entry.get("fetched_at") or "")))
    for cc, profile in cache.items():
        trends = profile.get("import_trend") if isinstance(profile, dict) else None
        if not isinstance(trends, dict):
            continue
        for hs, entry in trends.items():
            if isinstance(entry, dict) and entry.get("quarterly_data"):
                rows.append((KIND_LEGACY_IMPORT, str(hs), str(cc), "series", entry,
                             str(entry.get("fetched_at") or "")))
    imported = 0
    for kind, hs, country, period, payload, checked_at in rows:
        imported += _execute(
            "INSERT OR IGNORE INTO trade_period(kind, hs, country, period, payload, "
            "checked_at) VALUES (?, ?, ?, ?, ?, ?)",
            (kind, hs, country, period, json.dumps(payload, ensure_ascii=False),
             checked_at or _now_iso()))
    if rename_after:
        try:
            target = path.with_name(path.name + ".migrated")
            if target.exists():
                target.unlink()
            path.rename(target)
        except OSError:
            pass
    return imported
