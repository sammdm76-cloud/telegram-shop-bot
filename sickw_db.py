"""Database layer for SICKW IMEI Check Services, Settings, and Check Logs.

Uses existing db.get_conn() (PostgreSQL in production, SQLite locally) without touching existing tables.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

import db


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def init_sickw_db() -> None:
    with db.get_conn() as conn:
        if getattr(conn, "is_postgres", False):
            stmts = [
                """
                CREATE TABLE IF NOT EXISTS sickw_services (
                    service_id TEXT PRIMARY KEY,
                    service_name TEXT NOT NULL,
                    provider_price DOUBLE PRECISION NOT NULL DEFAULT 0,
                    selling_price DOUBLE PRECISION NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS sickw_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS sickw_checks (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    username TEXT NOT NULL DEFAULT '',
                    service_id TEXT NOT NULL,
                    service_name TEXT NOT NULL,
                    imei TEXT NOT NULL,
                    provider_price DOUBLE PRECISION NOT NULL DEFAULT 0,
                    selling_price DOUBLE PRECISION NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    result_text TEXT NOT NULL DEFAULT '',
                    sickw_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """,
            ]
            for s in stmts:
                conn.execute(s)
        else:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sickw_services (
                    service_id TEXT PRIMARY KEY,
                    service_name TEXT NOT NULL,
                    provider_price REAL NOT NULL DEFAULT 0,
                    selling_price REAL NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sickw_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sickw_checks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    username TEXT NOT NULL DEFAULT '',
                    service_id TEXT NOT NULL,
                    service_name TEXT NOT NULL,
                    imei TEXT NOT NULL,
                    provider_price REAL NOT NULL DEFAULT 0,
                    selling_price REAL NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    result_text TEXT NOT NULL DEFAULT '',
                    sickw_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                """
            )


def get_markup() -> tuple[str, float]:
    """Return (mode, value) where mode is 'fixed' ($) or 'percent' (%)."""
    init_sickw_db()
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT key, value FROM sickw_settings WHERE key IN ('markup_mode', 'markup_value')"
        ).fetchall()
        data = {str(r["key"]): str(r["value"]) for r in rows}
    mode = data.get("markup_mode", "fixed")
    if mode not in ("fixed", "percent"):
        mode = "fixed"
    try:
        val = float(data.get("markup_value", "0.05"))
    except Exception:
        val = 0.05
    return mode, max(0.0, val)


def _calc_selling_price(provider_price: float, mode: str, val: float) -> float:
    if provider_price <= 0:
        return 0.0
    if mode == "percent":
        sell = provider_price * (1.0 + val / 100.0)
    else:
        sell = provider_price + val
    return round(max(provider_price, sell), 4)


def set_markup(mode: str, value: float, apply_to_all: bool = True) -> None:
    init_sickw_db()
    mode = "percent" if mode == "percent" else "fixed"
    val = max(0.0, float(value))
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO sickw_settings(key, value) VALUES('markup_mode', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (mode,),
        )
        conn.execute(
            "INSERT INTO sickw_settings(key, value) VALUES('markup_value', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(val),),
        )
        if apply_to_all:
            rows = conn.execute("SELECT service_id, provider_price FROM sickw_services").fetchall()
            now = _now()
            for r in rows:
                sell = _calc_selling_price(float(r["provider_price"] or 0), mode, val)
                conn.execute(
                    "UPDATE sickw_services SET selling_price=?, updated_at=? WHERE service_id=?",
                    (sell, now, str(r["service_id"])),
                )


def sync_services(services: list[dict[str, Any]]) -> int:
    init_sickw_db()
    mode, val = get_markup()
    now = _now()
    count = 0
    with db.get_conn() as conn:
        for s in services:
            sid = str(s.get("service_id") or "").strip()
            name = str(s.get("service_name") or "").strip()
            if not sid or not name:
                continue
            p_price = float(s.get("provider_price") or 0)
            sell = _calc_selling_price(p_price, mode, val)
            existing = conn.execute(
                "SELECT service_id FROM sickw_services WHERE service_id=?",
                (sid,),
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE sickw_services SET service_name=?, provider_price=?, selling_price=?, updated_at=? WHERE service_id=?",
                    (name, p_price, sell, now, sid),
                )
            else:
                conn.execute(
                    "INSERT INTO sickw_services(service_id, service_name, provider_price, selling_price, enabled, updated_at) "
                    "VALUES(?, ?, ?, ?, 1, ?)",
                    (sid, name, p_price, sell, now),
                )
            count += 1
    return count


def list_services(enabled_only: bool = True) -> list[dict[str, Any]]:
    init_sickw_db()
    sql = "SELECT * FROM sickw_services"
    if enabled_only:
        sql += " WHERE enabled = 1"
    sql += " ORDER BY selling_price ASC, service_name ASC"
    with db.get_conn() as conn:
        rows = conn.execute(sql).fetchall()
        return [dict(r) for r in rows]


def get_service(service_id: str) -> dict[str, Any] | None:
    init_sickw_db()
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM sickw_services WHERE service_id=?",
            (str(service_id).strip(),),
        ).fetchone()
        return dict(row) if row else None


def toggle_service(service_id: str) -> int:
    init_sickw_db()
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT enabled FROM sickw_services WHERE service_id=?",
            (str(service_id).strip(),),
        ).fetchone()
        if not row:
            return 0
        new_val = 0 if int(row["enabled"] or 0) == 1 else 1
        conn.execute(
            "UPDATE sickw_services SET enabled=?, updated_at=? WHERE service_id=?",
            (new_val, _now(), str(service_id).strip()),
        )
        return new_val


def log_check(
    user_id: int,
    username: str,
    service_id: str,
    service_name: str,
    imei: str,
    provider_price: float,
    selling_price: float,
    status: str,
    result_text: str,
    sickw_id: str = "",
) -> int:
    init_sickw_db()
    with db.get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO sickw_checks(user_id, username, service_id, service_name, imei, provider_price, selling_price, status, result_text, sickw_id, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(user_id),
                str(username or ""),
                str(service_id),
                str(service_name),
                str(imei),
                float(provider_price),
                float(selling_price),
                str(status),
                str(result_text),
                str(sickw_id or ""),
                _now(),
            ),
        )
        return int(getattr(cur, "lastrowid", 0) or 0)


def list_user_checks(user_id: int, limit: int = 20) -> list[dict[str, Any]]:
    init_sickw_db()
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM sickw_checks WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (int(user_id), int(limit)),
        ).fetchall()
        return [dict(r) for r in rows]


def get_stats() -> dict[str, Any]:
    init_sickw_db()
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS total_ok, COALESCE(SUM(selling_price), 0) AS revenue, "
            "COALESCE(SUM(provider_price), 0) AS cost "
            "FROM sickw_checks WHERE status='SUCCESS'"
        ).fetchone()
        svc_row = conn.execute(
            "SELECT COUNT(*) AS total_svc, COALESCE(SUM(CASE WHEN enabled=1 THEN 1 ELSE 0 END), 0) AS enabled_svc "
            "FROM sickw_services"
        ).fetchone()
    rev = float(row["revenue"] or 0) if row else 0.0
    cost = float(row["cost"] or 0) if row else 0.0
    return {
        "total_checks": int(row["total_ok"] or 0) if row else 0,
        "revenue": rev,
        "cost": cost,
        "profit": round(rev - cost, 4),
        "total_services": int(svc_row["total_svc"] or 0) if svc_row else 0,
        "enabled_services": int(svc_row["enabled_svc"] or 0) if svc_row else 0,
    }
