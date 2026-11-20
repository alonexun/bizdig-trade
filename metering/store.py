"""SQLite 计量存储
================
bizdig-trade 计量与观测层的存储（v1 免费版：只记录、不拦截）。

两张表:
    api_keys(key TEXT PRIMARY KEY, label TEXT, created_at TEXT)
    call_log(id INTEGER PK AUTOINCREMENT, ts TEXT, api_key TEXT, tool TEXT,
             duration_ms REAL, cache_hit INTEGER NULL,
             comtrade_calls INTEGER DEFAULT 0, ok INTEGER, err TEXT NULL)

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
"""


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
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


# ── api_keys 表 ──

def insert_api_key(key: str, label: str) -> None:
    """写入一个 key（key 冲突时 REPLACE，标签/时间刷新）。"""
    with connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO api_keys(key, label, created_at) "
            "VALUES (?, ?, ?)",
            (key, label, _utc_now_iso()),
        )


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
             err: str | None) -> None:
    """记录一次 bt_ 工具调用（一行）。ts 由本函数生成（UTC ISO-8601）。"""
    with connect() as conn:
        conn.execute(
            "INSERT INTO call_log(ts, api_key, tool, duration_ms, cache_hit, "
            "comtrade_calls, ok, err) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (_utc_now_iso(), api_key, tool, duration_ms, cache_hit,
             comtrade_calls, 1 if ok else 0, err),
        )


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
