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
                """
            )
        # Safe backward-compatible migrations for existing yl_orders & yl_payments tables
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


def sync_services(services: list[dict[str, Any]]) -> tuple[int, int]:
    """Upsert services from YounLocker API WITHOUT overwriting Admin selling_price or is_enabled."""
    now = _now()
    added = 0
    updated = 0
    with db.get_conn() as conn:
        for s in services:
            sid = str(s.get("service_id") or "").strip()
            if not sid:
                continue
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
                        requires_custom_json = ?, raw_info_json = ?, updated_at = ?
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
                updated += 1
            else:
                # Default selling price = provider price until Admin sets selling price / margin
                conn.execute(
                    """
                    INSERT INTO yl_services (
                        service_id, group_name, service_name, provider_price, selling_price,
                        profit_margin, delivery_time, requires_custom_json, is_enabled, raw_info_json, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, 0, ?, ?, 0, ?, ?)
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
    return added, updated


def list_groups(enabled_only: bool = True) -> list[str]:
    with db.get_conn() as conn:
        if enabled_only:
            rows = conn.execute(
                "SELECT DISTINCT group_name FROM yl_services WHERE is_enabled = 1 ORDER BY group_name ASC"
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
            conds.append("is_enabled = 1")
        if group_name:
            conds.append("group_name = ?")
            params.append(group_name)
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        rows = conn.execute(
            f"SELECT * FROM yl_services {where} ORDER BY group_name ASC, service_name ASC",
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]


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


def set_service_price(service_id: str, selling_price: float) -> bool:
    with db.get_conn() as conn:
        row = conn.execute("SELECT provider_price FROM yl_services WHERE service_id = ?", (str(service_id),)).fetchone()
        if not row:
            return False
        pprice = float(row["provider_price"] or 0)
        sprice = round(float(selling_price), 2)
        margin = round(sprice - pprice, 2)
        conn.execute(
            "UPDATE yl_services SET selling_price = ?, profit_margin = ?, updated_at = ? WHERE service_id = ?",
            (sprice, margin, _now(), str(service_id)),
        )
        return True


def set_service_margin_pct(service_id: str, pct: float) -> float | None:
    with db.get_conn() as conn:
        row = conn.execute("SELECT provider_price FROM yl_services WHERE service_id = ?", (str(service_id),)).fetchone()
        if not row:
            return None
        pprice = float(row["provider_price"] or 0)
        sprice = round(pprice * (1.0 + float(pct) / 100.0), 2)
        margin = round(sprice - pprice, 2)
        conn.execute(
            "UPDATE yl_services SET selling_price = ?, profit_margin = ?, updated_at = ? WHERE service_id = ?",
            (sprice, margin, _now(), str(service_id)),
        )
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
