"""Database layer for YounLocker Services, Orders, Payments, and Audit Logs.

Uses existing db.get_conn() (PostgreSQL in production, SQLite locally) without touching existing tables.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from typing import Any

import db


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _now_plus(minutes: int) -> str:
    return (datetime.now() + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def init_yl_db() -> None:
    with db.get_conn() as conn:
        if getattr(conn, "is_postgres", False):
            stmts = [
                """
                CREATE TABLE IF NOT EXISTS yl_services (
                    service_id TEXT PRIMARY KEY,
                    group_name TEXT NOT NULL DEFAULT 'General',
                    service_name TEXT NOT NULL,
                    provider_price DOUBLE PRECISION NOT NULL DEFAULT 0,
                    selling_price DOUBLE PRECISION NOT NULL DEFAULT 0,
                    profit_margin DOUBLE PRECISION NOT NULL DEFAULT 0,
                    delivery_time TEXT NOT NULL DEFAULT '',
                    requires_custom_json TEXT NOT NULL DEFAULT '[]',
                    is_enabled INTEGER NOT NULL DEFAULT 0,
                    raw_info_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS yl_orders (
                    id SERIAL PRIMARY KEY,
                    order_code TEXT NOT NULL UNIQUE,
                    user_id BIGINT NOT NULL,
                    username TEXT,
                    customer_name TEXT,
                    service_id TEXT NOT NULL,
                    service_name TEXT NOT NULL,
                    amount_paid DOUBLE PRECISION NOT NULL,
                    custom_fields_json TEXT NOT NULL DEFAULT '{}',
                    payment_md5 TEXT UNIQUE,
                    payment_status TEXT NOT NULL DEFAULT 'PENDING',
                    api_reference_id TEXT DEFAULT '',
                    api_status TEXT NOT NULL DEFAULT 'AWAITING_PAYMENT',
                    api_response_code TEXT NOT NULL DEFAULT '',
                    api_result_text TEXT NOT NULL DEFAULT '',
                    delivery_status TEXT NOT NULL DEFAULT 'PENDING',
                    submission_lock_key TEXT UNIQUE,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS yl_payments (
                    id SERIAL PRIMARY KEY,
                    md5 TEXT NOT NULL UNIQUE,
                    order_id INTEGER NOT NULL,
                    user_id BIGINT NOT NULL,
                    amount DOUBLE PRECISION NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    to_account TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    tx_id TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    paid_at TEXT,
                    expires_at TEXT DEFAULT '',
                    matched_by TEXT NOT NULL DEFAULT '',
                    raw_notification TEXT NOT NULL DEFAULT '',
                    reject_reason TEXT NOT NULL DEFAULT ''
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS yl_macrodroid_logs (
                    id SERIAL PRIMARY KEY,
                    notif_hash TEXT NOT NULL UNIQUE,
                    amount DOUBLE PRECISION,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    tx_ref TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'UNMATCHED',
                    matched_md5 TEXT NOT NULL DEFAULT '',
                    raw_title TEXT NOT NULL DEFAULT '',
                    raw_body TEXT NOT NULL DEFAULT '',
                    received_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS yl_imported_services (
                    id SERIAL PRIMARY KEY,
                    provider_id TEXT NOT NULL DEFAULT 'younlocker',
                    service_id TEXT NOT NULL,
                    tool_id INTEGER NOT NULL,
                    destination TEXT NOT NULL DEFAULT 'BUY',
                    original_name TEXT NOT NULL,
                    supplier_price DOUBLE PRECISION NOT NULL DEFAULT 0,
                    selling_price DOUBLE PRECISION NOT NULL DEFAULT 0,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    profit DOUBLE PRECISION NOT NULL DEFAULT 0,
                    category TEXT NOT NULL DEFAULT 'Digital Tool',
                    raw_api_info TEXT NOT NULL DEFAULT '{}',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    is_hidden INTEGER NOT NULL DEFAULT 0,
                    imported_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(provider_id, service_id)
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS yl_service_sync_history (
                    id SERIAL PRIMARY KEY,
                    synced_by TEXT NOT NULL DEFAULT 'admin',
                    added_count INTEGER NOT NULL DEFAULT 0,
                    updated_count INTEGER NOT NULL DEFAULT 0,
                    unavailable_count INTEGER NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS yl_audit_logs (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    action TEXT NOT NULL,
                    ref_id TEXT NOT NULL DEFAULT '',
                    details TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """,
            ]
            for sql in stmts:
                conn.execute(sql)
        else:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS yl_services (
                    service_id TEXT PRIMARY KEY,
                    group_name TEXT NOT NULL DEFAULT 'General',
                    service_name TEXT NOT NULL,
                    provider_price REAL NOT NULL DEFAULT 0,
                    selling_price REAL NOT NULL DEFAULT 0,
                    profit_margin REAL NOT NULL DEFAULT 0,
                    delivery_time TEXT NOT NULL DEFAULT '',
                    requires_custom_json TEXT NOT NULL DEFAULT '[]',
                    is_enabled INTEGER NOT NULL DEFAULT 0,
                    raw_info_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS yl_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_code TEXT NOT NULL UNIQUE,
                    user_id INTEGER NOT NULL,
                    username TEXT,
                    customer_name TEXT,
                    service_id TEXT NOT NULL,
                    service_name TEXT NOT NULL,
                    amount_paid REAL NOT NULL,
                    custom_fields_json TEXT NOT NULL DEFAULT '{}',
                    payment_md5 TEXT UNIQUE,
                    payment_status TEXT NOT NULL DEFAULT 'PENDING',
                    api_reference_id TEXT DEFAULT '',
                    api_status TEXT NOT NULL DEFAULT 'AWAITING_PAYMENT',
                    api_response_code TEXT NOT NULL DEFAULT '',
                    api_result_text TEXT NOT NULL DEFAULT '',
                    delivery_status TEXT NOT NULL DEFAULT 'PENDING',
                    submission_lock_key TEXT UNIQUE,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS yl_payments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    md5 TEXT NOT NULL UNIQUE,
                    order_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    amount REAL NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    to_account TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    tx_id TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    paid_at TEXT
                );
                CREATE TABLE IF NOT EXISTS yl_audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    ref_id TEXT NOT NULL DEFAULT '',
                    details TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS yl_macrodroid_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    notif_hash TEXT NOT NULL UNIQUE,
                    amount REAL,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    tx_ref TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'UNMATCHED',
                    matched_md5 TEXT NOT NULL DEFAULT '',
                    raw_title TEXT NOT NULL DEFAULT '',
                    raw_body TEXT NOT NULL DEFAULT '',
                    received_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS yl_imported_services (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    provider_id TEXT NOT NULL DEFAULT 'younlocker',
                    service_id TEXT NOT NULL,
                    tool_id INTEGER NOT NULL,
                    destination TEXT NOT NULL DEFAULT 'BUY',
                    original_name TEXT NOT NULL,
                    supplier_price REAL NOT NULL DEFAULT 0,
                    selling_price REAL NOT NULL DEFAULT 0,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    profit REAL NOT NULL DEFAULT 0,
                    category TEXT NOT NULL DEFAULT 'Digital Tool',
                    raw_api_info TEXT NOT NULL DEFAULT '{}',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    is_hidden INTEGER NOT NULL DEFAULT 0,
                    imported_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(provider_id, service_id)
                );
                CREATE TABLE IF NOT EXISTS yl_service_sync_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    synced_by TEXT NOT NULL DEFAULT 'admin',
                    added_count INTEGER NOT NULL DEFAULT 0,
                    updated_count INTEGER NOT NULL DEFAULT 0,
                    unavailable_count INTEGER NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                """
            )
        # Safe backward-compatible migrations for existing yl_services, yl_orders & yl_payments tables
        try:
            if getattr(conn, "is_postgres", False):
                conn.execute("ALTER TABLE yl_services ADD COLUMN IF NOT EXISTS is_available INTEGER NOT NULL DEFAULT 1")
            else:
                conn.execute("ALTER TABLE yl_services ADD COLUMN is_available INTEGER NOT NULL DEFAULT 1")
        except Exception:
            pass
        try:
            if getattr(conn, "is_postgres", False):
                conn.execute("ALTER TABLE yl_orders ADD COLUMN IF NOT EXISTS delivery_status TEXT NOT NULL DEFAULT 'PENDING'")
            else:
                conn.execute("ALTER TABLE yl_orders ADD COLUMN delivery_status TEXT NOT NULL DEFAULT 'PENDING'")
        except Exception:
            pass
        for col, col_def in (
            ("expires_at", "TEXT DEFAULT ''"),
            ("matched_by", "TEXT NOT NULL DEFAULT ''"),
            ("raw_notification", "TEXT NOT NULL DEFAULT ''"),
            ("reject_reason", "TEXT NOT NULL DEFAULT ''"),
        ):
            try:
                if getattr(conn, "is_postgres", False):
                    conn.execute(f"ALTER TABLE yl_payments ADD COLUMN IF NOT EXISTS {col} {col_def}")
                else:
                    conn.execute(f"ALTER TABLE yl_payments ADD COLUMN {col} {col_def}")
            except Exception:
                pass


def log_audit(user_id: int, action: str, ref_id: str = "", details: str = "") -> None:
    try:
        with db.get_conn() as conn:
            conn.execute(
                "INSERT INTO yl_audit_logs (user_id, action, ref_id, details, created_at) VALUES (?, ?, ?, ?, ?)",
                (int(user_id), action, str(ref_id), str(details)[:500], _now()),
            )
    except Exception:
        pass


def sync_services(services: list[dict[str, Any]], synced_by: str = "admin") -> tuple[int, int, list[str]]:
    """Upsert services from YounLocker API WITHOUT overwriting Admin selling_price or is_enabled.

    Detects services that disappeared from provider API and marks them unavailable.
    Returns (added, updated, newly_unavailable_names).
    """
    now = _now()
    added = 0
    updated = 0
    seen_ids: set[str] = set()
    newly_unavail: list[str] = []
    with db.get_conn() as conn:
        for s in services:
            sid = str(s.get("service_id") or "").strip()
            if not sid:
                continue
            seen_ids.add(sid)
            existing = conn.execute(
                "SELECT service_id, selling_price, profit_margin FROM yl_services WHERE service_id = ?",
                (sid,),
            ).fetchone()
            req_json = json.dumps(s.get("requires_custom") or [], ensure_ascii=False)
            raw_json = json.dumps(s.get("raw") or {}, ensure_ascii=False)
            pprice = round(float(s.get("provider_price") or 0), 4)
            if existing:
                conn.execute(
                    """
                    UPDATE yl_services
                    SET group_name = ?, service_name = ?, provider_price = ?, delivery_time = ?,
                        requires_custom_json = ?, raw_info_json = ?, is_available = 1, updated_at = ?
                    WHERE service_id = ?
                    """,
                    (
                        str(s.get("group_name") or "General"),
                        str(s.get("service_name") or "Service"),
                        pprice,
                        str(s.get("delivery_time") or ""),
                        req_json,
                        raw_json,
                        now,
                        sid,
                    ),
                )
                # Update supplier_price/name on imported record without touching Admin selling_price
                conn.execute(
                    """
                    UPDATE yl_imported_services
                    SET original_name = ?, supplier_price = ?, profit = (selling_price - ?), raw_api_info = ?, updated_at = ?
                    WHERE provider_id = 'younlocker' AND service_id = ?
                    """,
                    (str(s.get("service_name") or "Service"), pprice, pprice, raw_json, now, sid),
                )
                imp_back = conn.execute(
                    """
                    SELECT tool_id FROM yl_imported_services
                    WHERE provider_id = 'younlocker' AND service_id = ? AND is_active = 1 AND is_hidden = 0
                    """,
                    (sid,),
                ).fetchone()
                if imp_back:
                    conn.execute(
                        "UPDATE tools SET is_available = 1, updated_at = ? WHERE id = ? AND is_deleted = 0",
                        (now, int(imp_back["tool_id"])),
                    )
                updated += 1
            else:
                conn.execute(
                    """
                    INSERT INTO yl_services (
                        service_id, group_name, service_name, provider_price, selling_price,
                        profit_margin, delivery_time, requires_custom_json, is_enabled, is_available, raw_info_json, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, 0, ?, ?, 0, 1, ?, ?)
                    """,
                    (
                        sid,
                        str(s.get("group_name") or "General"),
                        str(s.get("service_name") or "Service"),
                        pprice,
                        round(pprice, 2),
                        str(s.get("delivery_time") or ""),
                        req_json,
                        raw_json,
                        now,
                    ),
                )
                added += 1

        if seen_ids:
            all_rows = conn.execute("SELECT service_id, service_name, is_available FROM yl_services").fetchall()
            for r in all_rows:
                if str(r["service_id"]) not in seen_ids and int(r["is_available"] or 0) == 1:
                    conn.execute("UPDATE yl_services SET is_available = 0, updated_at = ? WHERE service_id = ?", (now, r["service_id"]))
                    newly_unavail.append(str(r["service_name"]))
                    imp = conn.execute(
                        "SELECT tool_id FROM yl_imported_services WHERE provider_id = 'younlocker' AND service_id = ? AND is_active = 1",
                        (r["service_id"],),
                    ).fetchone()
                    if imp:
                        conn.execute("UPDATE tools SET is_available = 0, updated_at = ? WHERE id = ?", (now, int(imp["tool_id"])))

        conn.execute(
            """
            INSERT INTO yl_service_sync_history (synced_by, added_count, updated_count, unavailable_count, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (str(synced_by), added, updated, len(newly_unavail), ", ".join(newly_unavail[:5]), now),
        )
    return added, updated, newly_unavail


def list_groups(enabled_only: bool = True) -> list[str]:
    with db.get_conn() as conn:
        if enabled_only:
            rows = conn.execute(
                """
                SELECT DISTINCT group_name FROM yl_services s
                WHERE s.is_enabled = 1 AND s.is_available = 1
                  AND NOT EXISTS (
                      SELECT 1 FROM yl_imported_services imp
                      JOIN tools t ON t.id = imp.tool_id
                      WHERE imp.provider_id = 'younlocker' AND imp.service_id = s.service_id AND imp.is_active = 1 AND t.is_deleted = 0
                  )
                ORDER BY group_name ASC
                """
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT DISTINCT group_name FROM yl_services ORDER BY group_name ASC"
            ).fetchall()
        return [str(r["group_name"]) for r in rows]


def list_services(group_name: str | None = None, enabled_only: bool = True) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        conds = []
        params: list[Any] = []
        if enabled_only:
            # Global Duplicate Protection: hide original YounLocker entry when actively imported into Buy/Rent
            conds.append("s.is_enabled = 1")
            conds.append("s.is_available = 1")
            conds.append(
                "NOT EXISTS (SELECT 1 FROM yl_imported_services imp JOIN tools t ON t.id = imp.tool_id WHERE imp.provider_id = 'younlocker' AND imp.service_id = s.service_id AND imp.is_active = 1 AND t.is_deleted = 0)"
            )
        if group_name:
            conds.append("s.group_name = ?")
            params.append(group_name)
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        rows = conn.execute(
            f"""
            SELECT s.*,
                   (SELECT imp.destination FROM yl_imported_services imp JOIN tools t ON t.id = imp.tool_id WHERE imp.provider_id = 'younlocker' AND imp.service_id = s.service_id AND imp.is_active = 1 AND t.is_deleted = 0 LIMIT 1) AS imported_dest,
                   (SELECT imp.tool_id FROM yl_imported_services imp JOIN tools t ON t.id = imp.tool_id WHERE imp.provider_id = 'younlocker' AND imp.service_id = s.service_id AND imp.is_active = 1 AND t.is_deleted = 0 LIMIT 1) AS imported_tool_id
            FROM yl_services s
            {where}
            ORDER BY s.group_name ASC, s.service_name ASC
            """,
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]


def import_service(service_id: str, destination: str, admin_id: int = 0) -> dict[str, Any] | None:
    """Smart Import: upsert (provider_id='younlocker', service_id) into tools + yl_imported_services without duplicates."""
    import buy_rent_db as brdb
    svc = get_service(service_id)
    if not svc:
        return None
    dest = str(destination or "BUY").upper()
    if dest not in ("BUY", "RENT", "BOTH"):
        dest = "BUY"
    now = _now()
    buy_en = 1 if dest in ("BUY", "BOTH") else 0
    rent_en = 1 if dest in ("RENT", "BOTH") else 0
    sprice = round(float(svc.get("selling_price") or svc.get("provider_price") or 0), 2)
    pprice = round(float(svc.get("provider_price") or 0), 4)
    profit = round(sprice - pprice, 2)
    cat = str(svc.get("group_name") or "Digital Tool").strip()[:60]
    desc = f"⚡ Instant\n⏱️ Est. Time: {svc.get('delivery_time') or 'Fast'}"

    with db.get_conn() as conn:
        existing = conn.execute(
            "SELECT * FROM yl_imported_services WHERE provider_id = 'younlocker' AND service_id = ?",
            (str(service_id),),
        ).fetchone()
        if existing:
            ex = dict(existing)
            tid = int(ex["tool_id"])
            eff_price = sprice if sprice > 0 else float(ex.get("selling_price") or 0)
            ex_profit = round(eff_price - pprice, 2)
            conn.execute(
                """
                UPDATE tools
                SET name = ?, category = ?, buy_enabled = ?, buy_price = CASE WHEN ? > 0 THEN ? ELSE buy_price END,
                    buy_delivery_mode = 'INSTANT',
                    rent_enabled = ?, rent_daily_price = CASE WHEN ? > 0 THEN ? ELSE rent_daily_price END,
                    rent_delivery_mode = 'INSTANT',
                    is_available = 1, is_deleted = 0, updated_at = ?
                WHERE id = ?
                """,
                (svc["service_name"], cat, buy_en, eff_price, eff_price, rent_en, eff_price, eff_price, now, tid),
            )
            conn.execute(
                """
                UPDATE yl_imported_services
                SET destination = ?, original_name = ?, supplier_price = ?, selling_price = ?, profit = ?,
                    category = ?, raw_api_info = ?, is_active = 1, is_hidden = 0, updated_at = ?
                WHERE id = ?
                """,
                (dest, svc["service_name"], pprice, eff_price, ex_profit, cat, svc.get("raw_info_json") or "{}", now, int(ex["id"])),
            )
            row = conn.execute("SELECT * FROM yl_imported_services WHERE id = ?", (int(ex["id"]),)).fetchone()
            out_row = dict(row)
        else:
            out_row = None

    if out_row is not None:
        try:
            if not brdb.list_tool_fields(int(out_row["tool_id"]), scope="BOTH", include_skip=True):
                req_fields = json.loads(svc.get("requires_custom_json") or "[]")
                for cf in req_fields:
                    if isinstance(cf, dict) and cf.get("fieldname"):
                        fn = str(cf["fieldname"]).strip()
                        ft = "EMAIL" if any(k in fn.lower() for k in ("email", "gmail", "mail")) else "TEXT"
                        md = "REQUIRED" if cf.get("required") else "OPTIONAL"
                        brdb.add_tool_field(int(out_row["tool_id"]), fn, str(cf.get("description") or ""), ft, md, "BOTH")
        except Exception:
            pass
        return out_row

    # New import -> create tool + dynamic fields + imported record
    tid = brdb.create_tool(
        {
            "name": svc["service_name"],
            "category": cat,
            "description": desc,
            "buy_enabled": bool(buy_en),
            "buy_price": sprice if buy_en else 0.0,
            "buy_delivery_mode": "INSTANT",
            "rent_enabled": bool(rent_en),
            "rent_hourly_price": 0.0,
            "rent_daily_price": sprice if rent_en else 0.0,
            "rent_monthly_price": 0.0,
            "rent_yearly_price": 0.0,
            "rent_delivery_mode": "INSTANT",
            "is_available": True,
        }
    )
    try:
        req_fields = json.loads(svc.get("requires_custom_json") or "[]")
        for cf in req_fields:
            if isinstance(cf, dict) and cf.get("fieldname"):
                fn = str(cf["fieldname"]).strip()
                ft = "EMAIL" if any(k in fn.lower() for k in ("email", "gmail", "mail")) else "TEXT"
                md = "REQUIRED" if cf.get("required") else "OPTIONAL"
                brdb.add_tool_field(tid, fn, str(cf.get("description") or ""), ft, md, "BOTH")
    except Exception:
        pass

    with db.get_conn() as conn:
        params = (
            "younlocker",
            str(service_id),
            tid,
            dest,
            svc["service_name"],
            pprice,
            sprice,
            "USD",
            profit,
            cat,
            svc.get("raw_info_json") or "{}",
            1,
            0,
            now,
            now,
        )
        if getattr(conn, "is_postgres", False):
            cur = conn.execute(
                """
                INSERT INTO yl_imported_services (
                    provider_id, service_id, tool_id, destination, original_name,
                    supplier_price, selling_price, currency, profit, category,
                    raw_api_info, is_active, is_hidden, imported_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id
                """,
                params,
            )
            imp_id = int(cur.fetchone()[0])
        else:
            cur = conn.execute(
                """
                INSERT INTO yl_imported_services (
                    provider_id, service_id, tool_id, destination, original_name,
                    supplier_price, selling_price, currency, profit, category,
                    raw_api_info, is_active, is_hidden, imported_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                params,
            )
            imp_id = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM yl_imported_services WHERE id = ?", (imp_id,)).fetchone()
        log_audit(admin_id, "YL_IMPORT_SERVICE", str(service_id), f"dest={dest} tool_id={tid}")
        return dict(row)


def list_imported_services(active_only: bool = True) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        where = "WHERE is_active = 1" if active_only else ""
        rows = conn.execute(f"SELECT * FROM yl_imported_services {where} ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]


def get_imported_by_id(imp_id: int) -> dict[str, Any] | None:
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM yl_imported_services WHERE id = ?", (int(imp_id),)).fetchone()
        return dict(row) if row else None


def get_imported_by_tool_id(tool_id: int) -> dict[str, Any] | None:
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM yl_imported_services WHERE tool_id = ? AND is_active = 1",
            (int(tool_id),),
        ).fetchone()
        return dict(row) if row else None


def toggle_imported_visibility(imp_id: int) -> bool | None:
    with db.get_conn() as conn:
        row = conn.execute("SELECT tool_id, is_hidden FROM yl_imported_services WHERE id = ?", (int(imp_id),)).fetchone()
        if not row:
            return None
        new_hidden = 0 if int(row["is_hidden"]) == 1 else 1
        now = _now()
        conn.execute("UPDATE yl_imported_services SET is_hidden = ?, updated_at = ? WHERE id = ?", (new_hidden, now, int(imp_id)))
        conn.execute("UPDATE tools SET is_available = ?, updated_at = ? WHERE id = ?", (0 if new_hidden else 1, now, int(row["tool_id"])))
        return bool(new_hidden)


def get_imported_by_service_id(service_id: str) -> dict[str, Any] | None:
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM yl_imported_services WHERE provider_id = 'younlocker' AND service_id = ? LIMIT 1",
            (str(service_id),),
        ).fetchone()
        return dict(row) if row else None


def remove_imported_service(imp_id: int) -> bool:
    """Safely remove import (preserves historical orders) and restores original YounLocker catalog visibility."""
    with db.get_conn() as conn:
        row = conn.execute("SELECT tool_id FROM yl_imported_services WHERE id = ?", (int(imp_id),)).fetchone()
        if not row:
            return False
        now = _now()
        conn.execute("UPDATE yl_imported_services SET is_active = 0, updated_at = ? WHERE id = ?", (now, int(imp_id)))
        conn.execute("UPDATE tools SET is_deleted = 1, is_available = 0, updated_at = ? WHERE id = ?", (now, int(row["tool_id"])))
        return True


def restore_imported_service(imp_id: int) -> bool:
    with db.get_conn() as conn:
        row = conn.execute("SELECT tool_id FROM yl_imported_services WHERE id = ?", (int(imp_id),)).fetchone()
        if not row:
            return False
        now = _now()
        conn.execute("UPDATE yl_imported_services SET is_active = 1, is_hidden = 0, updated_at = ? WHERE id = ?", (now, int(imp_id)))
        conn.execute("UPDATE tools SET is_deleted = 0, is_available = 1, updated_at = ? WHERE id = ?", (now, int(row["tool_id"])))
        return True


def update_imported_selling_price(imp_id: int, new_price: float) -> bool:
    with db.get_conn() as conn:
        row = conn.execute("SELECT tool_id, supplier_price FROM yl_imported_services WHERE id = ?", (int(imp_id),)).fetchone()
        if not row:
            return False
        sp = round(float(new_price), 2)
        sup = float(row["supplier_price"] or 0)
        prof = round(sp - sup, 2)
        now = _now()
        conn.execute(
            "UPDATE yl_imported_services SET selling_price = ?, profit = ?, updated_at = ? WHERE id = ?",
            (sp, prof, now, int(imp_id)),
        )
        conn.execute(
            "UPDATE tools SET buy_price = CASE WHEN buy_enabled = 1 THEN ? ELSE buy_price END, rent_daily_price = CASE WHEN rent_enabled = 1 THEN ? ELSE rent_daily_price END, updated_at = ? WHERE id = ?",
            (sp, sp, now, int(row["tool_id"])),
        )
        return True


def list_sync_history(limit: int = 15) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        rows = conn.execute("SELECT * FROM yl_service_sync_history ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]


def detect_possible_duplicates() -> list[dict[str, Any]]:
    """Flag services with different IDs but identical normalized names (never auto-deletes)."""
    with db.get_conn() as conn:
        yl_rows = conn.execute("SELECT service_id, service_name FROM yl_services WHERE is_available = 1").fetchall()
        tool_rows = conn.execute("SELECT id, name FROM tools WHERE is_deleted = 0").fetchall()
    by_name: dict[str, list[str]] = {}
    for r in yl_rows:
        key = str(r["service_name"] or "").strip().lower()
        if key:
            by_name.setdefault(key, []).append(f"YL:{r['service_id']}")
    for r in tool_rows:
        key = str(r["name"] or "").strip().lower()
        if key:
            by_name.setdefault(key, []).append(f"TOOL:{r['id']}")
    return [{"name": k, "ids": v} for k, v in by_name.items() if len(v) > 1]


def get_service(service_id: str) -> dict[str, Any] | None:
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM yl_services WHERE service_id = ?", (str(service_id),)).fetchone()
        return dict(row) if row else None


def toggle_service(service_id: str) -> bool | None:
    with db.get_conn() as conn:
        row = conn.execute("SELECT is_enabled FROM yl_services WHERE service_id = ?", (str(service_id),)).fetchone()
        if not row:
            return None
        nxt = 0 if int(row["is_enabled"]) == 1 else 1
        conn.execute(
            "UPDATE yl_services SET is_enabled = ?, updated_at = ? WHERE service_id = ?",
            (nxt, _now(), str(service_id)),
        )
        return bool(nxt)


def _sync_imported_price_in_conn(conn, service_id: str, sprice: float, now: str) -> None:
    """Keep yl_imported_services and linked Buy/Rent tools in sync when Admin edits price."""
    conn.execute(
        "UPDATE yl_imported_services SET selling_price = ?, profit = (? - supplier_price), updated_at = ? WHERE service_id = ? AND is_active = 1",
        (sprice, sprice, now, str(service_id)),
    )
    rows = conn.execute(
        "SELECT tool_id FROM yl_imported_services WHERE service_id = ? AND is_active = 1 AND tool_id IS NOT NULL",
        (str(service_id),),
    ).fetchall()
    for r in rows:
        tid = int(r["tool_id"])
        conn.execute(
            """
            UPDATE tools
            SET buy_price = CASE WHEN buy_enabled = 1 THEN ? ELSE buy_price END,
                rent_hourly_price = CASE WHEN rent_enabled = 1 AND rent_hourly_price > 0 THEN ? ELSE rent_hourly_price END,
                rent_daily_price = CASE WHEN rent_enabled = 1 AND (rent_daily_price > 0 OR (rent_hourly_price <= 0 AND rent_monthly_price <= 0 AND rent_yearly_price <= 0)) THEN ? ELSE rent_daily_price END,
                rent_monthly_price = CASE WHEN rent_enabled = 1 AND rent_monthly_price > 0 THEN ? ELSE rent_monthly_price END,
                rent_yearly_price = CASE WHEN rent_enabled = 1 AND rent_yearly_price > 0 THEN ? ELSE rent_yearly_price END,
                updated_at = ?
            WHERE id = ?
            """,
            (sprice, sprice, sprice, sprice, sprice, now, tid),
        )


def set_service_price(service_id: str, selling_price: float) -> bool:
    with db.get_conn() as conn:
        row = conn.execute("SELECT provider_price FROM yl_services WHERE service_id = ?", (str(service_id),)).fetchone()
        if not row:
            return False
        pprice = float(row["provider_price"] or 0)
        sprice = round(float(selling_price), 2)
        margin = round(sprice - pprice, 2)
        now = _now()
        conn.execute(
            "UPDATE yl_services SET selling_price = ?, profit_margin = ?, updated_at = ? WHERE service_id = ?",
            (sprice, margin, now, str(service_id)),
        )
        _sync_imported_price_in_conn(conn, str(service_id), sprice, now)
        return True


def set_service_margin_pct(service_id: str, pct: float) -> float | None:
    with db.get_conn() as conn:
        row = conn.execute("SELECT provider_price FROM yl_services WHERE service_id = ?", (str(service_id),)).fetchone()
        if not row:
            return None
        pprice = float(row["provider_price"] or 0)
        sprice = round(pprice * (1.0 + float(pct) / 100.0), 2)
        margin = round(sprice - pprice, 2)
        now = _now()
        conn.execute(
            "UPDATE yl_services SET selling_price = ?, profit_margin = ?, updated_at = ? WHERE service_id = ?",
            (sprice, margin, now, str(service_id)),
        )
        _sync_imported_price_in_conn(conn, str(service_id), sprice, now)
        return sprice


def create_order_with_payment(
    user_id: int,
    username: str | None,
    customer_name: str,
    service_id: str,
    service_name: str,
    amount_paid: float,
    custom_fields: dict[str, str],
    md5: str,
    to_account: str,
    currency: str = "USD",
    expire_minutes: int = 30,
) -> dict[str, Any]:
    now = _now()
    exp = _now_plus(expire_minutes)
    cur_code = str(currency or "USD").upper()
    amt_val = int(round(float(amount_paid))) if cur_code == "KHR" else round(float(amount_paid), 2)
    code = f"YL{int(time.time() * 1000) % 100000000}"
    cf_json = json.dumps(custom_fields or {}, ensure_ascii=False)
    lock_key = f"yl:{user_id}:{md5}"
    with db.get_conn() as conn:
        existing = conn.execute("SELECT * FROM yl_orders WHERE payment_md5 = ?", (md5,)).fetchone()
        if existing:
            return dict(existing)
        params = (
            code,
            int(user_id),
            username,
            customer_name,
            str(service_id),
            service_name,
            amt_val,
            cf_json,
            md5,
            "PENDING",
            "",
            "AWAITING_PAYMENT",
            lock_key,
            now,
            now,
        )
        if getattr(conn, "is_postgres", False):
            cur = conn.execute(
                """
                INSERT INTO yl_orders (
                    order_code, user_id, username, customer_name, service_id, service_name,
                    amount_paid, custom_fields_json, payment_md5, payment_status,
                    api_reference_id, api_status, submission_lock_key, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                params,
            )
            oid = int(cur.fetchone()[0])
        else:
            cur = conn.execute(
                """
                INSERT INTO yl_orders (
                    order_code, user_id, username, customer_name, service_id, service_name,
                    amount_paid, custom_fields_json, payment_md5, payment_status,
                    api_reference_id, api_status, submission_lock_key, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                params,
            )
            oid = int(cur.lastrowid)
        conn.execute(
            """
            INSERT INTO yl_payments (md5, order_id, user_id, amount, currency, to_account, status, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
            """,
            (md5, oid, int(user_id), amt_val, cur_code, str(to_account or ""), now, exp),
        )
        row = conn.execute("SELECT * FROM yl_orders WHERE id = ?", (oid,)).fetchone()
        return dict(row)


def expire_old_pending_payments() -> int:
    now = _now()
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT md5, order_id FROM yl_payments WHERE status = 'PENDING' AND expires_at != '' AND expires_at < ?",
            (now,),
        ).fetchall()
        if not rows:
            return 0
        for r in rows:
            conn.execute(
                "UPDATE yl_payments SET status = 'EXPIRED' WHERE md5 = ? AND status = 'PENDING'",
                (r["md5"],),
            )
            conn.execute(
                "UPDATE yl_orders SET payment_status = 'EXPIRED', api_status = 'EXPIRED', updated_at = ? WHERE id = ? AND payment_status = 'PENDING'",
                (now, int(r["order_id"])),
            )
        return len(rows)


def find_eligible_pending_payments(amount: float, currency: str = "USD") -> list[dict[str, Any]]:
    expire_old_pending_payments()
    now = _now()
    cur_code = str(currency or "USD").upper()
    target_amt = int(round(float(amount))) if cur_code == "KHR" else round(float(amount), 2)
    with db.get_conn() as conn:
        rows = conn.execute(
            """
            SELECT p.*, o.order_code, o.customer_name, o.username, o.service_id, o.service_name, o.custom_fields_json
            FROM yl_payments p
            JOIN yl_orders o ON o.id = p.order_id
            WHERE p.status = 'PENDING'
              AND UPPER(p.currency) = ?
              AND (p.expires_at IS NULL OR p.expires_at = '' OR p.expires_at >= ?)
            ORDER BY p.id ASC
            """,
            (cur_code, now),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            p_amt = int(round(float(d["amount"]))) if cur_code == "KHR" else round(float(d["amount"]), 2)
            if p_amt == target_amt:
                out.append(d)
        return out


def record_macrodroid_notif(
    notif_hash: str,
    amount: float | None,
    currency: str,
    tx_ref: str,
    status: str,
    matched_md5: str,
    raw_title: str,
    raw_body: str,
) -> bool:
    """Record MacroDroid webhook notification; returns False if duplicate notif_hash."""
    with db.get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM yl_macrodroid_logs WHERE notif_hash = ?", (notif_hash,)
        ).fetchone()
        if existing:
            return False
        conn.execute(
            """
            INSERT INTO yl_macrodroid_logs (
                notif_hash, amount, currency, tx_ref, status, matched_md5, raw_title, raw_body, received_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                notif_hash,
                amount,
                str(currency or "USD").upper(),
                str(tx_ref or "")[:120],
                str(status or "UNMATCHED").upper(),
                str(matched_md5 or ""),
                str(raw_title or "")[:200],
                str(raw_body or "")[:500],
                _now(),
            ),
        )
        return True


def update_macrodroid_notif_status(notif_hash: str, status: str, matched_md5: str = "") -> None:
    with db.get_conn() as conn:
        conn.execute(
            "UPDATE yl_macrodroid_logs SET status = ?, matched_md5 = ? WHERE notif_hash = ?",
            (status.upper(), matched_md5, notif_hash),
        )


def claim_paid_order(
    md5: str,
    tx_id: str,
    matched_by: str = "BAKONG_API",
    raw_notification: str = "",
) -> tuple[bool, dict[str, Any] | None]:
    """Atomically transition payment_status PENDING -> PAID so an order is never submitted twice."""
    expire_old_pending_payments()
    now = _now()
    with db.get_conn() as conn:
        cur = conn.execute(
            """
            UPDATE yl_payments
            SET status = 'PAID', tx_id = ?, paid_at = ?, matched_by = ?, raw_notification = ?
            WHERE md5 = ? AND status = 'PENDING' AND (expires_at IS NULL OR expires_at = '' OR expires_at >= ?)
            """,
            (str(tx_id or md5), now, matched_by, str(raw_notification or "")[:500], md5, now),
        )
        if getattr(cur, "rowcount", 0) != 1:
            row = conn.execute("SELECT * FROM yl_orders WHERE payment_md5 = ?", (md5,)).fetchone()
            return False, (dict(row) if row else None)
        conn.execute(
            "UPDATE yl_orders SET payment_status = 'PAID', api_status = 'SUBMITTING', updated_at = ? WHERE payment_md5 = ?",
            (now, md5),
        )
        row = conn.execute("SELECT * FROM yl_orders WHERE payment_md5 = ?", (md5,)).fetchone()
        return True, (dict(row) if row else None)


def reject_payment(md5: str, admin_id: int, reason: str = "Rejected by Admin") -> bool:
    now = _now()
    with db.get_conn() as conn:
        cur = conn.execute(
            "UPDATE yl_payments SET status = 'REJECTED', reject_reason = ?, matched_by = ? WHERE md5 = ? AND status = 'PENDING'",
            (str(reason)[:200], f"ADMIN:{admin_id}", md5),
        )
        if getattr(cur, "rowcount", 0) != 1:
            return False
        conn.execute(
            "UPDATE yl_orders SET payment_status = 'REJECTED', api_status = 'REJECTED', updated_at = ? WHERE payment_md5 = ?",
            (now, md5),
        )
        return True


def get_payment_by_md5(md5: str) -> dict[str, Any] | None:
    with db.get_conn() as conn:
        row = conn.execute(
            """
            SELECT p.*, o.order_code, o.customer_name, o.username, o.service_name, o.api_status, o.api_reference_id
            FROM yl_payments p
            LEFT JOIN yl_orders o ON o.id = p.order_id
            WHERE p.md5 = ?
            """,
            (md5,),
        ).fetchone()
        return dict(row) if row else None


def list_payments(status_filter: str | None = None, limit: int = 25) -> list[dict[str, Any]]:
    expire_old_pending_payments()
    with db.get_conn() as conn:
        if status_filter and status_filter.upper() == "MATCHED":
            rows = conn.execute(
                """
                SELECT p.*, o.order_code, o.customer_name, o.service_name, o.api_status
                FROM yl_payments p
                LEFT JOIN yl_orders o ON o.id = p.order_id
                WHERE p.status = 'PAID' AND p.matched_by != ''
                ORDER BY p.id DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        elif status_filter and status_filter.upper() != "ALL":
            rows = conn.execute(
                """
                SELECT p.*, o.order_code, o.customer_name, o.service_name, o.api_status
                FROM yl_payments p
                LEFT JOIN yl_orders o ON o.id = p.order_id
                WHERE p.status = ?
                ORDER BY p.id DESC LIMIT ?
                """,
                (status_filter.upper(), limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT p.*, o.order_code, o.customer_name, o.service_name, o.api_status
                FROM yl_payments p
                LEFT JOIN yl_orders o ON o.id = p.order_id
                ORDER BY p.id DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]


def list_macrodroid_logs(status_filter: str | None = None, limit: int = 25) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        if status_filter:
            rows = conn.execute(
                "SELECT * FROM yl_macrodroid_logs WHERE status = ? ORDER BY id DESC LIMIT ?",
                (status_filter.upper(), limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM yl_macrodroid_logs ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]


def get_user_payments(user_id: int, limit: int = 20) -> list[dict[str, Any]]:
    expire_old_pending_payments()
    with db.get_conn() as conn:
        rows = conn.execute(
            """
            SELECT p.*, o.order_code, o.service_name, o.api_status
            FROM yl_payments p
            LEFT JOIN yl_orders o ON o.id = p.order_id
            WHERE p.user_id = ?
            ORDER BY p.id DESC LIMIT ?
            """,
            (int(user_id), limit),
        ).fetchall()
        return [dict(r) for r in rows]


def update_order_api_result(
    order_id: int,
    api_status: str,
    reference_id: str = "",
    response_code: str = "",
    result_text: str = "",
) -> None:
    with db.get_conn() as conn:
        if reference_id:
            conn.execute(
                """
                UPDATE yl_orders
                SET api_reference_id = ?, api_status = ?, api_response_code = ?, api_result_text = ?, updated_at = ?
                WHERE id = ?
                """,
                (str(reference_id), api_status, str(response_code), str(result_text)[:2000], _now(), int(order_id)),
            )
        else:
            conn.execute(
                """
                UPDATE yl_orders
                SET api_status = ?, api_response_code = ?, api_result_text = ?, updated_at = ?
                WHERE id = ?
                """,
                (api_status, str(response_code), str(result_text)[:2000], _now(), int(order_id)),
            )


def update_order_delivery_status(order_id: int, delivery_status: str) -> None:
    with db.get_conn() as conn:
        conn.execute(
            "UPDATE yl_orders SET delivery_status = ?, updated_at = ? WHERE id = ?",
            (str(delivery_status).upper(), _now(), int(order_id)),
        )


def get_order_by_md5(md5: str) -> dict[str, Any] | None:
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM yl_orders WHERE payment_md5 = ?", (md5,)).fetchone()
        return dict(row) if row else None


def get_order(order_id: int) -> dict[str, Any] | None:
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM yl_orders WHERE id = ?", (int(order_id),)).fetchone()
        return dict(row) if row else None


def get_user_orders(user_id: int, limit: int = 20) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM yl_orders WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (int(user_id), limit),
        ).fetchall()
        return [dict(r) for r in rows]


def list_orders(status_filter: str | None = None, limit: int = 25) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        if status_filter:
            rows = conn.execute(
                "SELECT * FROM yl_orders WHERE api_status = ? ORDER BY id DESC LIMIT ?",
                (status_filter, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM yl_orders ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]


def list_pending_api_orders() -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM yl_orders
            WHERE payment_status = 'PAID'
              AND api_reference_id != ''
              AND api_status IN ('SUBMITTED', 'IN_PROGRESS', 'PENDING')
            ORDER BY id ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]
