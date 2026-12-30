"""Database layer for HomeUnlock Store Buy & Rent Tool System.

Uses db.get_conn() so it shares the exact SQLite / PostgreSQL connection
without modifying any existing User, Credit, Payment, Bakong, or Refund tables.
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Any

import db


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def init_br_db() -> None:
    """Create Buy & Rent tables if they do not exist."""
    with db.get_conn() as conn:
        is_pg = getattr(conn, "is_postgres", False)
        if is_pg:
            stmts = [
                """
                CREATE TABLE IF NOT EXISTS tools (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'General',
                    description TEXT NOT NULL DEFAULT '',
                    image_file_id TEXT,
                    buy_enabled INTEGER NOT NULL DEFAULT 0,
                    buy_price DOUBLE PRECISION NOT NULL DEFAULT 0,
                    buy_delivery_mode TEXT NOT NULL DEFAULT 'INSTANT',
                    rent_enabled INTEGER NOT NULL DEFAULT 0,
                    rent_hourly_price DOUBLE PRECISION NOT NULL DEFAULT 0,
                    rent_daily_price DOUBLE PRECISION NOT NULL DEFAULT 0,
                    rent_monthly_price DOUBLE PRECISION NOT NULL DEFAULT 0,
                    rent_yearly_price DOUBLE PRECISION NOT NULL DEFAULT 0,
                    rent_delivery_mode TEXT NOT NULL DEFAULT 'MANUAL',
                    access_link TEXT NOT NULL DEFAULT '',
                    file_id TEXT,
                    login_instructions TEXT NOT NULL DEFAULT '',
                    is_available INTEGER NOT NULL DEFAULT 1,
                    is_deleted INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS br_orders (
                    id SERIAL PRIMARY KEY,
                    order_code TEXT NOT NULL UNIQUE,
                    user_id BIGINT NOT NULL,
                    username TEXT,
                    customer_name TEXT,
                    tool_id INTEGER NOT NULL,
                    tool_name TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    rental_duration TEXT NOT NULL DEFAULT '',
                    amount_paid DOUBLE PRECISION NOT NULL,
                    delivery_mode TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    payment_tx_ref TEXT UNIQUE,
                    cust_username TEXT NOT NULL DEFAULT '',
                    cust_gmail TEXT NOT NULL DEFAULT '',
                    cust_phone TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS order_delivery (
                    id SERIAL PRIMARY KEY,
                    order_id INTEGER NOT NULL UNIQUE,
                    access_link TEXT NOT NULL DEFAULT '',
                    file_id TEXT,
                    login_instructions TEXT NOT NULL DEFAULT '',
                    rental_activation_info TEXT NOT NULL DEFAULT '',
                    delivered_at TEXT,
                    delivered_by BIGINT,
                    error_message TEXT
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS order_status_history (
                    id SERIAL PRIMARY KEY,
                    order_id INTEGER NOT NULL,
                    old_status TEXT,
                    new_status TEXT NOT NULL,
                    changed_by BIGINT,
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS tool_dynamic_fields (
                    id SERIAL PRIMARY KEY,
                    tool_id INTEGER NOT NULL,
                    scope TEXT NOT NULL DEFAULT 'BOTH',
                    field_name TEXT NOT NULL,
                    field_desc TEXT NOT NULL DEFAULT '',
                    field_type TEXT NOT NULL DEFAULT 'TEXT',
                    mode TEXT NOT NULL DEFAULT 'REQUIRED',
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
                """,
            ]
            for sql in stmts:
                conn.execute(sql)
        else:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tools (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'General',
                    description TEXT NOT NULL DEFAULT '',
                    image_file_id TEXT,
                    buy_enabled INTEGER NOT NULL DEFAULT 0,
                    buy_price REAL NOT NULL DEFAULT 0,
                    buy_delivery_mode TEXT NOT NULL DEFAULT 'INSTANT',
                    rent_enabled INTEGER NOT NULL DEFAULT 0,
                    rent_hourly_price REAL NOT NULL DEFAULT 0,
                    rent_daily_price REAL NOT NULL DEFAULT 0,
                    rent_monthly_price REAL NOT NULL DEFAULT 0,
                    rent_yearly_price REAL NOT NULL DEFAULT 0,
                    rent_delivery_mode TEXT NOT NULL DEFAULT 'MANUAL',
                    access_link TEXT NOT NULL DEFAULT '',
                    file_id TEXT,
                    login_instructions TEXT NOT NULL DEFAULT '',
                    is_available INTEGER NOT NULL DEFAULT 1,
                    is_deleted INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS br_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_code TEXT NOT NULL UNIQUE,
                    user_id INTEGER NOT NULL,
                    username TEXT,
                    customer_name TEXT,
                    tool_id INTEGER NOT NULL,
                    tool_name TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    rental_duration TEXT NOT NULL DEFAULT '',
                    amount_paid REAL NOT NULL,
                    delivery_mode TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    payment_tx_ref TEXT UNIQUE,
                    cust_username TEXT NOT NULL DEFAULT '',
                    cust_gmail TEXT NOT NULL DEFAULT '',
                    cust_phone TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS order_delivery (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id INTEGER NOT NULL UNIQUE,
                    access_link TEXT NOT NULL DEFAULT '',
                    file_id TEXT,
                    login_instructions TEXT NOT NULL DEFAULT '',
                    rental_activation_info TEXT NOT NULL DEFAULT '',
                    delivered_at TEXT,
                    delivered_by INTEGER,
                    error_message TEXT
                );

                CREATE TABLE IF NOT EXISTS order_status_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id INTEGER NOT NULL,
                    old_status TEXT,
                    new_status TEXT NOT NULL,
                    changed_by INTEGER,
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tool_dynamic_fields (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tool_id INTEGER NOT NULL,
                    scope TEXT NOT NULL DEFAULT 'BOTH',
                    field_name TEXT NOT NULL,
                    field_desc TEXT NOT NULL DEFAULT '',
                    field_type TEXT NOT NULL DEFAULT 'TEXT',
                    mode TEXT NOT NULL DEFAULT 'REQUIRED',
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                """
            )
        # Safe backward-compatible migration for optional customer info & dynamic fields columns
        for col in ("cust_username", "cust_gmail", "cust_phone"):
            try:
                if getattr(conn, "is_postgres", False):
                    conn.execute(f"ALTER TABLE br_orders ADD COLUMN IF NOT EXISTS {col} TEXT NOT NULL DEFAULT ''")
                else:
                    conn.execute(f"ALTER TABLE br_orders ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            except Exception:
                pass
        try:
            if getattr(conn, "is_postgres", False):
                conn.execute("ALTER TABLE br_orders ADD COLUMN IF NOT EXISTS dynamic_fields_json TEXT NOT NULL DEFAULT '{}'")
            else:
                conn.execute("ALTER TABLE br_orders ADD COLUMN dynamic_fields_json TEXT NOT NULL DEFAULT '{}'")
        except Exception:
            pass
        for col in ("provider_id", "provider_service_id", "api_reference_id"):
            try:
                if getattr(conn, "is_postgres", False):
                    conn.execute(f"ALTER TABLE br_orders ADD COLUMN IF NOT EXISTS {col} TEXT NOT NULL DEFAULT ''")
                else:
                    conn.execute(f"ALTER TABLE br_orders ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            except Exception:
                pass
        for col in ("rent_hours_label", "rent_daily_label", "rent_monthly_label", "rent_yearly_label"):
            try:
                if getattr(conn, "is_postgres", False):
                    conn.execute(f"ALTER TABLE tools ADD COLUMN IF NOT EXISTS {col} TEXT NOT NULL DEFAULT ''")
                else:
                    conn.execute(f"ALTER TABLE tools ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            except Exception:
                pass
        # Replace supplier label in existing imported tool descriptions with 'Instant'
        try:
            conn.execute(
                "UPDATE tools SET description = REPLACE(description, 'Instant YounLocker Service', 'Instant') WHERE description LIKE '%Instant YounLocker Service%'"
            )
        except Exception:
            pass
        # Clear legacy tool_rentals stock so old items never appear in Broadcast or Mini App
        try:
            conn.execute("DELETE FROM tool_rentals")
        except Exception:
            pass


def create_tool(data: dict[str, Any]) -> int:
    now = _now()
    params = (
        str(data["name"]).strip(),
        str(data.get("category") or "General").strip(),
        str(data.get("description") or "").strip(),
        data.get("image_file_id"),
        1 if data.get("buy_enabled") else 0,
        round(float(data.get("buy_price") or 0), 2),
        str(data.get("buy_delivery_mode") or "INSTANT").upper(),
        1 if data.get("rent_enabled") else 0,
        round(float(data.get("rent_hourly_price") or 0), 2),
        round(float(data.get("rent_daily_price") or 0), 2),
        round(float(data.get("rent_monthly_price") or 0), 2),
        round(float(data.get("rent_yearly_price") or 0), 2),
        str(data.get("rent_delivery_mode") or "MANUAL").upper(),
        str(data.get("access_link") or "").strip(),
        data.get("file_id"),
        str(data.get("login_instructions") or "").strip(),
        1 if data.get("is_available", True) else 0,
        now,
        now,
    )
    with db.get_conn() as conn:
        if getattr(conn, "is_postgres", False):
            cur = conn.execute(
                """
                INSERT INTO tools (
                    name, category, description, image_file_id,
                    buy_enabled, buy_price, buy_delivery_mode,
                    rent_enabled, rent_hourly_price, rent_daily_price,
                    rent_monthly_price, rent_yearly_price, rent_delivery_mode,
                    access_link, file_id, login_instructions, is_available,
                    is_deleted, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                RETURNING id
                """,
                params,
            )
            return int(cur.fetchone()[0])
        cur = conn.execute(
            """
            INSERT INTO tools (
                name, category, description, image_file_id,
                buy_enabled, buy_price, buy_delivery_mode,
                rent_enabled, rent_hourly_price, rent_daily_price,
                rent_monthly_price, rent_yearly_price, rent_delivery_mode,
                access_link, file_id, login_instructions, is_available,
                is_deleted, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            params,
        )
        return int(cur.lastrowid)


def get_tool(tool_id: int, include_deleted: bool = False) -> dict[str, Any] | None:
    with db.get_conn() as conn:
        sql = "SELECT * FROM tools WHERE id = ?"
        if not include_deleted:
            sql += " AND is_deleted = 0"
        row = conn.execute(sql, (tool_id,)).fetchone()
        return dict(row) if row else None


def list_tools(
    buy_only: bool = False,
    rent_only: bool = False,
    available_only: bool = False,
    search: str = "",
) -> list[dict[str, Any]]:
    clauses = ["is_deleted = 0"]
    args: list[Any] = []
    if buy_only:
        clauses.append("buy_enabled = 1")
    if rent_only:
        clauses.append("rent_enabled = 1")
    if available_only:
        clauses.append("is_available = 1")
    if search.strip():
        raw_s = search.strip().lower()
        q = f"%{raw_s}%"
        nq = f"%{raw_s.replace(' ', '')}%"
        clauses.append("(LOWER(name) LIKE ? OR LOWER(category) LIKE ? OR REPLACE(LOWER(name), ' ', '') LIKE ? OR REPLACE(LOWER(category), ' ', '') LIKE ?)")
        args.extend([q, q, nq, nq])
    sql = f"SELECT * FROM tools WHERE {' AND '.join(clauses)} ORDER BY id DESC"
    with db.get_conn() as conn:
        return [dict(r) for r in conn.execute(sql, tuple(args)).fetchall()]


_ALLOWED_TOOL_FIELDS = {
    "name",
    "category",
    "description",
    "image_file_id",
    "buy_enabled",
    "buy_price",
    "buy_delivery_mode",
    "rent_enabled",
    "rent_hourly_price",
    "rent_daily_price",
    "rent_monthly_price",
    "rent_yearly_price",
    "rent_hours_label",
    "rent_daily_label",
    "rent_monthly_label",
    "rent_yearly_label",
    "rent_delivery_mode",
    "access_link",
    "file_id",
    "login_instructions",
    "is_available",
}


def update_tool_field(tool_id: int, field: str, value: Any) -> bool:
    if field not in _ALLOWED_TOOL_FIELDS:
        raise ValueError(f"Unsupported tool field: {field}")
    with db.get_conn() as conn:
        cur = conn.execute(
            f"UPDATE tools SET {field} = ?, updated_at = ? WHERE id = ? AND is_deleted = 0",
            (value, _now(), tool_id),
        )
        return getattr(cur._cur if hasattr(cur, "_cur") else cur, "rowcount", 1) > 0


def set_tool_rent_price(tool_id: int, price: float) -> bool:
    """Update active rent price columns for a tool and sync linked YounLocker service price."""
    p = round(float(price), 2)
    now = _now()
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM tools WHERE id = ? AND is_deleted = 0", (int(tool_id),)).fetchone()
        if not row:
            return False
        t = dict(row)
        has_any = any(float(t.get(c) or 0) > 0 for c in ("rent_hourly_price", "rent_daily_price", "rent_monthly_price", "rent_yearly_price"))
        h = p if float(t.get("rent_hourly_price") or 0) > 0 else 0.0
        d = p if (float(t.get("rent_daily_price") or 0) > 0 or not has_any) else 0.0
        m = p if float(t.get("rent_monthly_price") or 0) > 0 else 0.0
        y = p if float(t.get("rent_yearly_price") or 0) > 0 else 0.0
        conn.execute(
            """
            UPDATE tools
            SET rent_enabled = 1,
                rent_hourly_price = ?,
                rent_daily_price = ?,
                rent_monthly_price = ?,
                rent_yearly_price = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (h, d, m, y, now, int(tool_id)),
        )
        try:
            imp = conn.execute(
                "SELECT id, service_id, supplier_price FROM yl_imported_services WHERE tool_id = ? AND is_active = 1",
                (int(tool_id),),
            ).fetchone()
            if imp:
                sup = float(imp["supplier_price"] or 0)
                prof = round(p - sup, 2)
                conn.execute(
                    "UPDATE yl_imported_services SET selling_price = ?, profit = ?, updated_at = ? WHERE id = ?",
                    (p, prof, now, int(imp["id"])),
                )
                conn.execute(
                    "UPDATE yl_services SET selling_price = ?, profit_margin = (? - provider_price), updated_at = ? WHERE service_id = ?",
                    (p, p, now, str(imp["service_id"])),
                )
        except Exception:
            pass
        return True


def set_tool_common_price(tool_id: int, price: float) -> bool:
    """Set unified price across active Buy and/or Rent modes for a tool."""
    p = round(float(price), 2)
    with db.get_conn() as conn:
        row = conn.execute("SELECT buy_enabled, rent_enabled FROM tools WHERE id = ? AND is_deleted = 0", (int(tool_id),)).fetchone()
        if not row:
            return False
        buy_en = bool(row["buy_enabled"])
        rent_en = bool(row["rent_enabled"])
    if buy_en:
        update_tool_field(tool_id, "buy_price", p)
    if rent_en or not buy_en:
        set_tool_rent_price(tool_id, p)
    return True


def soft_delete_tool(tool_id: int) -> bool:
    """Safely archive a tool so historical orders remain intact, and restore YounLocker import visibility."""
    with db.get_conn() as conn:
        cur = conn.execute(
            "UPDATE tools SET is_deleted = 1, is_available = 0, updated_at = ? WHERE id = ?",
            (_now(), tool_id),
        )
        try:
            conn.execute(
                "UPDATE yl_imported_services SET is_active = 0, updated_at = ? WHERE tool_id = ?",
                (_now(), tool_id),
            )
        except Exception:
            pass
        return getattr(cur._cur if hasattr(cur, "_cur") else cur, "rowcount", 1) > 0


def list_tool_fields(
    tool_id: int,
    scope: str | None = None,
    include_skip: bool = True,
) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM tool_dynamic_fields WHERE tool_id = ? ORDER BY sort_order ASC, id ASC",
            (int(tool_id),),
        ).fetchall()
    out = []
    sc = str(scope or "").upper()
    for r in rows:
        d = dict(r)
        if not include_skip and str(d.get("mode", "")).upper() == "SKIP":
            continue
        fscope = str(d.get("scope", "BOTH")).upper()
        if sc and fscope != "BOTH" and fscope != sc:
            continue
        out.append(d)
    return out


def get_tool_field(field_id: int) -> dict[str, Any] | None:
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM tool_dynamic_fields WHERE id = ?", (int(field_id),)).fetchone()
        return dict(row) if row else None


def add_tool_field(
    tool_id: int,
    field_name: str,
    field_desc: str = "",
    field_type: str = "TEXT",
    mode: str = "REQUIRED",
    scope: str = "BOTH",
) -> int:
    now = _now()
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(sort_order), 0) AS m FROM tool_dynamic_fields WHERE tool_id = ?",
            (int(tool_id),),
        ).fetchone()
        nxt_order = int((row["m"] if row else 0) or 0) + 1
        params = (
            int(tool_id),
            str(scope or "BOTH").upper(),
            str(field_name).strip()[:80],
            str(field_desc or "").strip()[:200],
            str(field_type or "TEXT").upper(),
            str(mode or "REQUIRED").upper(),
            nxt_order,
            now,
        )
        if getattr(conn, "is_postgres", False):
            cur = conn.execute(
                """
                INSERT INTO tool_dynamic_fields (tool_id, scope, field_name, field_desc, field_type, mode, sort_order, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id
                """,
                params,
            )
            return int(cur.fetchone()[0])
        cur = conn.execute(
            """
            INSERT INTO tool_dynamic_fields (tool_id, scope, field_name, field_desc, field_type, mode, sort_order, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            params,
        )
        return int(cur.lastrowid)


def update_tool_field_meta(field_id: int, **kwargs: Any) -> bool:
    allowed = {"field_name", "field_desc", "field_type", "mode", "scope", "sort_order"}
    updates = [(k, v) for k, v in kwargs.items() if k in allowed]
    if not updates:
        return False
    sets = ", ".join(f"{k} = ?" for k, _ in updates)
    vals = [v for _, v in updates] + [int(field_id)]
    with db.get_conn() as conn:
        conn.execute(f"UPDATE tool_dynamic_fields SET {sets} WHERE id = ?", tuple(vals))
        return True


def delete_tool_field(field_id: int) -> bool:
    with db.get_conn() as conn:
        conn.execute("DELETE FROM tool_dynamic_fields WHERE id = ?", (int(field_id),))
        return True


def move_tool_field(field_id: int, direction: str) -> bool:
    f = get_tool_field(field_id)
    if not f:
        return False
    fields = list_tool_fields(int(f["tool_id"]), include_skip=True)
    idx = next((i for i, x in enumerate(fields) if int(x["id"]) == int(field_id)), -1)
    if idx < 0:
        return False
    swap_idx = idx - 1 if direction == "up" else idx + 1
    if swap_idx < 0 or swap_idx >= len(fields):
        return False
    other = fields[swap_idx]
    with db.get_conn() as conn:
        conn.execute("UPDATE tool_dynamic_fields SET sort_order = ? WHERE id = ?", (int(other["sort_order"]), int(f["id"])))
        conn.execute("UPDATE tool_dynamic_fields SET sort_order = ? WHERE id = ?", (int(f["sort_order"]), int(other["id"])))
    return True


def create_br_order(
    user_id: int,
    username: str | None,
    customer_name: str,
    tool_id: int,
    tool_name: str,
    order_type: str,
    rental_duration: str,
    amount_paid: float,
    delivery_mode: str,
    payment_tx_ref: str,
    initial_status: str = "PENDING",
    cust_username: str = "",
    cust_gmail: str = "",
    cust_phone: str = "",
    dynamic_fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = _now()
    code = f"HU{int(time.time() * 1000) % 100000000}"
    cu = str(cust_username or "").strip()[:120]
    cg = str(cust_gmail or "").strip()[:160]
    cp = str(cust_phone or "").strip()[:60]
    df_json = json.dumps(dynamic_fields or {}, ensure_ascii=False)
    with db.get_conn() as conn:
        existing = conn.execute(
            "SELECT * FROM br_orders WHERE payment_tx_ref = ?", (payment_tx_ref,)
        ).fetchone()
        if existing:
            return dict(existing)

        params = (
            code,
            int(user_id),
            username,
            customer_name,
            int(tool_id),
            tool_name,
            order_type.upper(),
            rental_duration.upper(),
            round(float(amount_paid), 2),
            delivery_mode.upper(),
            initial_status.upper(),
            payment_tx_ref,
            cu,
            cg,
            cp,
            df_json,
            now,
            now,
        )
        if getattr(conn, "is_postgres", False):
            cur = conn.execute(
                """
                INSERT INTO br_orders (
                    order_code, user_id, username, customer_name,
                    tool_id, tool_name, order_type, rental_duration,
                    amount_paid, delivery_mode, status, payment_tx_ref,
                    cust_username, cust_gmail, cust_phone, dynamic_fields_json,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                params,
            )
            oid = int(cur.fetchone()[0])
        else:
            cur = conn.execute(
                """
                INSERT INTO br_orders (
                    order_code, user_id, username, customer_name,
                    tool_id, tool_name, order_type, rental_duration,
                    amount_paid, delivery_mode, status, payment_tx_ref,
                    cust_username, cust_gmail, cust_phone, dynamic_fields_json,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                params,
            )
            oid = int(cur.lastrowid)

        conn.execute(
            """
            INSERT INTO order_status_history (order_id, old_status, new_status, changed_by, note, created_at)
            VALUES (?, NULL, ?, ?, ?, ?)
            """,
            (oid, initial_status.upper(), int(user_id), f"Order created ({order_type})", now),
        )
        row = conn.execute("SELECT * FROM br_orders WHERE id = ?", (oid,)).fetchone()
        return dict(row)


def update_br_order_status(
    order_id: int, new_status: str, changed_by: int | None = None, note: str = ""
) -> bool:
    now = _now()
    st = new_status.upper()
    with db.get_conn() as conn:
        row = conn.execute("SELECT status FROM br_orders WHERE id = ?", (order_id,)).fetchone()
        if not row:
            return False
        old_st = row["status"]
        conn.execute(
            "UPDATE br_orders SET status = ?, updated_at = ? WHERE id = ?",
            (st, now, order_id),
        )
        conn.execute(
            """
            INSERT INTO order_status_history (order_id, old_status, new_status, changed_by, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (order_id, old_st, st, changed_by, note, now),
        )
        return True


def mark_delivery_failed(order_id: int, error_message: str = "", changed_by: int = 0) -> bool:
    """Mark an order as DELIVERY_FAILED and record the error message."""
    err = str(error_message or "").strip()[:500]
    save_order_delivery(order_id, error_message=err or "Delivery failed")
    return update_br_order_status(order_id, "DELIVERY_FAILED", changed_by=changed_by, note=err or "Delivery failed")


def save_order_delivery(
    order_id: int,
    access_link: str = "",
    file_id: str | None = None,
    login_instructions: str = "",
    rental_activation_info: str = "",
    delivered_by: int | None = None,
    error_message: str | None = None,
) -> None:
    now = _now() if not error_message else None
    with db.get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM order_delivery WHERE order_id = ?", (order_id,)
        ).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE order_delivery
                SET access_link = ?, file_id = ?, login_instructions = ?,
                    rental_activation_info = ?, delivered_at = ?, delivered_by = ?, error_message = ?
                WHERE order_id = ?
                """,
                (
                    access_link,
                    file_id,
                    login_instructions,
                    rental_activation_info,
                    now,
                    delivered_by,
                    error_message,
                    order_id,
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO order_delivery (
                    order_id, access_link, file_id, login_instructions,
                    rental_activation_info, delivered_at, delivered_by, error_message
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order_id,
                    access_link,
                    file_id,
                    login_instructions,
                    rental_activation_info,
                    now,
                    delivered_by,
                    error_message,
                ),
            )


def get_br_order(order_id: int) -> dict[str, Any] | None:
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM br_orders WHERE id = ?", (order_id,)).fetchone()
        return dict(row) if row else None


def get_br_order_delivery(order_id: int) -> dict[str, Any] | None:
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM order_delivery WHERE order_id = ?", (order_id,)
        ).fetchone()
        return dict(row) if row else None


def get_br_order_history(order_id: int) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM order_status_history WHERE order_id = ? ORDER BY id ASC",
            (order_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_user_br_orders(user_id: int, limit: int = 20) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM br_orders WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (int(user_id), limit),
        ).fetchall()
        return [dict(r) for r in rows]


def list_br_orders(status: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM br_orders WHERE status = ? ORDER BY id DESC LIMIT ?",
                (status.upper(), limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM br_orders ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]


def search_br_orders(query: str, limit: int = 20) -> list[dict[str, Any]]:
    q = query.strip()
    if not q:
        return []
    like = f"%{q.lower()}%"
    with db.get_conn() as conn:
        if q.isdigit():
            rows = conn.execute(
                """
                SELECT * FROM br_orders
                WHERE id = ? OR user_id = ? OR LOWER(order_code) LIKE ? OR LOWER(tool_name) LIKE ?
                ORDER BY id DESC LIMIT ?
                """,
                (int(q), int(q), like, like, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM br_orders
                WHERE LOWER(order_code) LIKE ? OR LOWER(tool_name) LIKE ? OR LOWER(COALESCE(customer_name, '')) LIKE ?
                ORDER BY id DESC LIMIT ?
                """,
                (like, like, like, limit),
            ).fetchall()
        return [dict(r) for r in rows]


def update_br_order_provider_ref(
    order_id: int,
    provider_id: str,
    service_id: str,
    api_reference_id: str,
) -> None:
    with db.get_conn() as conn:
        conn.execute(
            """
            UPDATE br_orders
            SET provider_id = ?, provider_service_id = ?, api_reference_id = ?, updated_at = ?
            WHERE id = ?
            """,
            (str(provider_id), str(service_id), str(api_reference_id), _now(), int(order_id)),
        )


def list_pending_provider_br_orders() -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM br_orders
            WHERE provider_id = 'younlocker'
              AND api_reference_id != ''
              AND status IN ('PENDING', 'PROCESSING')
            ORDER BY id ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]
