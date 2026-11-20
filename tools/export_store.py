"""
出口报告 SQLite 持久化模块
===========================
自 bizdig-webapp/api/export_store.py 迁移；DB 路径改为模块相对定位，独立于原 webapp。
"""

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "export_reports.sqlite"


def _get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_export_db():
    """幂等创建 export_reports 表。"""
    conn = _get_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS export_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            keyword TEXT NOT NULL,
            report_type TEXT NOT NULL,
            result_json TEXT,
            confidence_level TEXT DEFAULT 'medium',
            created_at TEXT DEFAULT (datetime('now','localtime')),
            cache_key TEXT UNIQUE
        )
    """)
    conn.commit()
    conn.close()
    print("[EXPORT DB] export_reports table initialized")


def save_report(keyword: str, report_type: str, result: dict,
                confidence: str = "medium", cache_key: str = "") -> int:
    """保存报告，返回插入 ID。"""
    conn = _get_db()
    ck = cache_key or f"{keyword}:{report_type}:{datetime.now().strftime('%Y%m%d%H%M%S')}"
    cursor = conn.execute(
        """INSERT OR REPLACE INTO export_reports
           (keyword, report_type, result_json, confidence_level, cache_key, created_at)
           VALUES (?, ?, ?, ?, ?, datetime('now','localtime'))""",
        (keyword, report_type, json.dumps(result, ensure_ascii=False), confidence, ck),
    )
    conn.commit()
    rid = cursor.lastrowid
    conn.close()
    return rid


def list_reports(keyword: str = "", report_type: str = "", limit: int = 20) -> list[dict]:
    """列出报告。"""
    conn = _get_db()
    where = []
    params = []
    if keyword:
        where.append("keyword LIKE ?")
        params.append(f"%{keyword}%")
    if report_type:
        where.append("report_type = ?")
        params.append(report_type)

    sql = "SELECT * FROM export_reports"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)

    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_report(report_id: int) -> Optional[dict]:
    """获取单条报告。"""
    conn = _get_db()
    row = conn.execute("SELECT * FROM export_reports WHERE id = ?", (report_id,)).fetchone()
    conn.close()
    return dict(row) if row else None
