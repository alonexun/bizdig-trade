"""SQLite 计量存储
================
bizdig-trade 计量与观测层的存储（v1 免费版：只记录、不拦截）。

三张表:
    api_keys(key TEXT PRIMARY KEY, label TEXT, created_at TEXT,
             daily_limit INTEGER NULL, source TEXT, contact TEXT NULL,
             fetch_limit INTEGER NULL)
    call_log(id INTEGER PK AUTOINCREMENT, ts TEXT, api_key TEXT, tool TEXT,
             duration_ms REAL, cache_hit INTEGER NULL,
             comtrade_calls INTEGER DEFAULT 0, ok INTEGER, err TEXT NULL)
    signup_log(id INTEGER PK AUTOINCREMENT, ts TEXT, ip TEXT, api_key TEXT)
    fetch_credit_log(id INTEGER PK AUTOINCREMENT, ts TEXT, api_key TEXT, tool TEXT)
        —— 每次"触发外部拉取、消耗 1 次拉取额度"记一行（未命中收费的依据）

api_keys 的 daily_limit / source / contact / fetch_limit 为后加列：旧库缺列时由
``_migrate()`` 幂等补齐（PRAGMA table_info 检查后 ALTER TABLE）。

线程安全策略: 每次操作新建 sqlite3 连接、用完即关——避免跨线程复用连接
（check_same_thread）问题，天然线程安全；timeout=10s 兜底并发写时的
"database is locked"。

DB 路径: 默认 <包根>/data/metering.sqlite。每次操作都重新读取模块级
``_db_path``（不缓存连接与路径），测试可 monkeypatch 它指向临时文件实现隔离。
``_connect()`` 每次幂等建表（CREATE TABLE IF NOT EXISTS），表被删/DB 换新
后无需手工迁移即可自愈。
"""

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

# 默认 DB 路径：<包根>/data/metering.sqlite
BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "metering.sqlite"

_db_path: Path = DEFAULT_DB_PATH

_SCHEMA = """
CREATE TABLE IF NOT EXISTS api_keys(
    key        TEXT PRIMARY KEY,
    label      TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS call_log(
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT,
    api_key         TEXT,
    tool            TEXT,
    duration_ms     REAL,
    cache_hit       INTEGER NULL,
    comtrade_calls   INTEGER DEFAULT 0,
    ok              INTEGER,
    err             TEXT NULL
);
CREATE INDEX IF NOT EXISTS idx_call_log_ts ON call_log(ts);
CREATE TABLE IF NOT EXISTS signup_log(
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        TEXT,
    ip        TEXT,
    api_key   TEXT
);
CREATE INDEX IF NOT EXISTS idx_signup_log_ts ON signup_log(ts);
CREATE TABLE IF NOT EXISTS fetch_credit_log(
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        TEXT,
    api_key   TEXT,
    tool      TEXT
);
CREATE INDEX IF NOT EXISTS idx_fetch_credit_log_ts ON fetch_credit_log(ts);
"""

# api_keys 的演进列（列名 → 声明）。daily_limit / fetch_limit 为 NULL 表示跟随全局默认。
_API_KEY_COLUMNS = {
    "daily_limit": "INTEGER NULL",
    "source": "TEXT",
    "contact": "TEXT NULL",
    "fetch_limit": "INTEGER NULL",
}


def set_db_path(path) -> None:
    """切换 DB 路径（供测试隔离使用；不改运行中服务的默认值）。"""
    global _db_path
    _db_path = Path(path)


def get_db_path() -> Path:
    return _db_path


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@contextmanager
def connect():
    """每次新连接（幂等建表），事务提交/回滚后即关。"""
    path = get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10)
    try:
        conn.executescript(_SCHEMA)
        _migrate_api_keys(conn)
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def _migrate_api_keys(conn: sqlite3.Connection) -> None:
    """给旧库的 api_keys 表补齐后加的列；已是新结构时无操作。"""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(api_keys)")}
    for column, decl in _API_KEY_COLUMNS.items():
        if column not in existing:
            try:
                conn.execute(f"ALTER TABLE api_keys ADD COLUMN {column} {decl}")
            except sqlite3.OperationalError as exc:
                # 服务与 CLI 同时首启时另一进程可能已补过该列
                if "duplicate column" not in str(exc).lower():
                    raise


# ── api_keys 表 ──

def insert_api_key(key: str, label: str, source: str = "gen_key",
                   contact: str | None = None,
                   daily_limit: int | None = None,
                   fetch_limit: int | None = None) -> None:
    """写入一个 key（key 冲突时 REPLACE，标签/时间/限额刷新）。"""
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO api_keys(key, label, created_at, "
            "daily_limit, source, contact, fetch_limit) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (key, label, _utc_now_iso(), daily_limit, source, contact, fetch_limit),
        )


def set_daily_limit(key: str, limit: int | None) -> bool:
    """设置某个 key 的每日限额（None = 清除覆盖，回到全局默认）。

    只改 daily_limit，不动标签/创建时间/联系方式。key 不存在时返回 False。
    """
    with connect() as conn:
        cursor = conn.execute(
            "UPDATE api_keys SET daily_limit = ? WHERE key = ?",
            (limit, key))
    return cursor.rowcount > 0


def set_fetch_limit(key: str, limit: int | None) -> bool:
    """设置某个 key 的每日拉取次数（None = 回到默认；<=0 表示不限）。

    只改 fetch_limit，不动其他字段。key 不存在时返回 False。
    """
    with connect() as conn:
        cursor = conn.execute(
            "UPDATE api_keys SET fetch_limit = ? WHERE key = ?",
            (limit, key))
    return cursor.rowcount > 0


def _key_row(row) -> dict:
    return {"key": row[0], "label": row[1] or "", "created_at": row[2] or "",
            "daily_limit": row[3], "source": row[4] or "gen_key",
            "contact": row[5], "fetch_limit": row[6]}


def get_key_meta(key: str) -> dict | None:
    """返回某个 key 的完整记录；不存在返回 None。"""
    with connect() as conn:
        row = conn.execute(
            "SELECT key, label, created_at, daily_limit, source, contact, fetch_limit "
            "FROM api_keys WHERE key = ?", (key,)).fetchone()
    if row is None:
        return None
    return _key_row(row)


def get_all_key_meta() -> list[dict]:
    """返回全部 key 的完整记录（含 daily_limit / fetch_limit / contact），按创建时间升序。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT key, label, created_at, daily_limit, source, contact, fetch_limit "
            "FROM api_keys ORDER BY created_at").fetchall()
    return [_key_row(r) for r in rows]


def get_all_keys() -> list[tuple[str, str, str]]:
    """返回 [(key, label, created_at)]，按创建时间升序。表空返回空列表。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT key, label, created_at FROM api_keys "
            "ORDER BY created_at").fetchall()
    return [(str(r[0]), r[1] or "", r[2] or "") for r in rows]


def key_exists(key: str) -> bool:
    with connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM api_keys WHERE key = ?", (key,)).fetchone()
    return row is not None


# ── call_log 表 ──

def log_call(api_key: str, tool: str, duration_ms: float,
             cache_hit: int | None, comtrade_calls: int, ok: bool,
             err: str | None) -> int:
    """记录一次 bt_ 工具调用（一行），返回行号。ts 由本函数生成（UTC ISO-8601）。"""
    with connect() as conn:
        cursor = conn.execute(
            "INSERT INTO call_log(ts, api_key, tool, duration_ms, cache_hit, "
            "comtrade_calls, ok, err) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (_utc_now_iso(), api_key, tool, duration_ms, cache_hit,
             comtrade_calls, 1 if ok else 0, err),
        )
        return int(cursor.lastrowid)


def update_call(row_id: int, duration_ms: float, cache_hit: int | None,
                comtrade_calls: int, ok: bool, err: str | None) -> bool:
    """按行号回填一次调用的结果字段（ts/api_key/tool 不变）；行不存在时返回 False。"""
    with connect() as conn:
        cursor = conn.execute(
            "UPDATE call_log SET duration_ms = ?, cache_hit = ?, comtrade_calls = ?, "
            "ok = ?, err = ? WHERE id = ?",
            (duration_ms, cache_hit, comtrade_calls, 1 if ok else 0, err, row_id),
        )
    return cursor.rowcount > 0


def count_calls_today(api_key: str) -> int:
    """当日（UTC 日期，与 Comtrade 配额跨天口径一致）某 key 的调用次数。"""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM call_log WHERE api_key = ? "
            "AND substr(ts, 1, 10) = ?",
            (api_key, today),
        ).fetchone()
    return int(row[0]) if row else 0


def fetch_calls(date_from: str | None = None,
                date_to: str | None = None) -> list[dict]:
    """按日期范围（闭区间，YYYY-MM-DD）查询 call_log，返回 dict 列表。"""
    sql = "SELECT id, ts, api_key, tool, duration_ms, cache_hit, " \
          "comtrade_calls, ok, err FROM call_log"
    cond, params = [], []
    if date_from:
        cond.append("substr(ts, 1, 10) >= ?")
        params.append(date_from)
    if date_to:
        cond.append("substr(ts, 1, 10) <= ?")
        params.append(date_to)
    if cond:
        sql += " WHERE " + " AND ".join(cond)
    sql += " ORDER BY id"
    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    keys = ("id", "ts", "api_key", "tool", "duration_ms", "cache_hit",
            "comtrade_calls", "ok", "err")
    return [dict(zip(keys, r)) for r in rows]


# ── signup_log 表 ──

def insert_signup(ip: str, api_key: str) -> None:
    """记录一次自助申请成功签发（供单 IP 日限与全局日上限计数）。"""
    with connect() as conn:
        conn.execute(
            "INSERT INTO signup_log(ts, ip, api_key) VALUES (?, ?, ?)",
            (_utc_now_iso(), ip, api_key))


def count_signups_today(ip: str | None = None) -> int:
    """当日（UTC）自助申请次数；给 ip 时只数该 IP，否则数全局。"""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    sql = "SELECT COUNT(*) FROM signup_log WHERE substr(ts, 1, 10) = ?"
    params: list = [today]
    if ip is not None:
        sql += " AND ip = ?"
        params.append(ip)
    with connect() as conn:
        row = conn.execute(sql, params).fetchone()
    return int(row[0]) if row else 0


# ── fetch_credit_log 表（拉取额度：未命中收费）──

def consume_fetch_credit(api_key: str, tool: str) -> None:
    """记一次"触发了外部拉取"的消耗（每个密钥每日拉取次数减 1）。"""
    with connect() as conn:
        conn.execute(
            "INSERT INTO fetch_credit_log(ts, api_key, tool) VALUES (?, ?, ?)",
            (_utc_now_iso(), api_key, tool))


def count_fetch_credits_today(api_key: str) -> int:
    """当日（UTC）某身份已消耗的拉取次数。"""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM fetch_credit_log WHERE api_key = ? "
            "AND substr(ts, 1, 10) = ?",
            (api_key, today),
        ).fetchone()
    return int(row[0]) if row else 0


def fetch_credit_usage(date_from: str | None = None,
                       date_to: str | None = None) -> list[dict]:
    """按日期范围（闭区间）返回拉取消耗记录：[{ts, api_key, tool}]。"""
    sql = "SELECT ts, api_key, tool FROM fetch_credit_log"
    cond, params = [], []
    if date_from:
        cond.append("substr(ts, 1, 10) >= ?")
        params.append(date_from)
    if date_to:
        cond.append("substr(ts, 1, 10) <= ?")
        params.append(date_to)
    if cond:
        sql += " WHERE " + " AND ".join(cond)
    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [{"ts": r[0], "api_key": r[1], "tool": r[2]} for r in rows]
