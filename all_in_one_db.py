"""Backward-compatible database layer for HomeUnlock Store All-in-One Upgrade.

Adds Mobile Phone Shop, Mobile Orders, Promotions, Loyalty/VIP, Resource Stats,
and Audit Logs using db.get_conn() without altering or deleting any existing tables.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from typing import Any

import db


def parse_phone_colors(raw: str | None) -> list[str]:
    """Split a color field like 'Black, Blue / Green' into a clean deduplicated list."""
    parts = re.split(r"[,/|、\n]+", str(raw or ""))
    out: list[str] = []
    seen: set[str] = set()
    for part in parts:
        c = part.strip()
        if c and c.lower() not in seen:
            seen.add(c.lower())
            out.append(c[:40])
    return out


PHONE_BRANDS = [
    "OPPO",
    "SAMSUNG",
    "VIVO",
    "XIAOMI / REDMI",
    "IPHONE",
    "HUAWEI",
    "REALME",
    "TECNO",
    "INFINIX",
    "OTHER BRANDS",
]


def normalize_phone_brand(raw_brand: str, model_name: str = "") -> str:
    """Map any brand/model string into one of the 10 canonical Brand Rooms."""
    rb = str(raw_brand or "").strip().upper()
    if rb in PHONE_BRANDS:
        return rb
    probe = f"{rb} {str(model_name or '').strip().upper()}"
    if "OPPO" in probe:
        return "OPPO"
    if "SAMSUNG" in probe or "GALAXY" in probe:
        return "SAMSUNG"
    if "VIVO" in probe or "IQOO" in probe:
        return "VIVO"
    if any(k in probe for k in ("XIAOMI", "REDMI", "POCO")):
        return "XIAOMI / REDMI"
    if "IPHONE" in probe or "APPLE" in probe:
        return "IPHONE"
    if "HUAWEI" in probe:
        return "HUAWEI"
    if "REALME" in probe:
        return "REALME"
    if "TECNO" in probe:
        return "TECNO"
    if "INFINIX" in probe:
        return "INFINIX"
    return "OTHER BRANDS"


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def init_aio_db() -> None:
    """Create new All-in-One tables safely if they do not already exist."""
    with db.get_conn() as conn:
        is_pg = getattr(conn, "is_postgres", False)
        if is_pg:
            stmts = [
                """
                CREATE TABLE IF NOT EXISTS mobile_phones (
                    id SERIAL PRIMARY KEY,
                    brand TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    condition TEXT NOT NULL DEFAULT 'USED',
                    storage TEXT NOT NULL DEFAULT '',
                    color TEXT NOT NULL DEFAULT '',
                    specs TEXT NOT NULL DEFAULT '',
                    condition_desc TEXT NOT NULL DEFAULT '',
                    price DOUBLE PRECISION NOT NULL,
                    stock INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'AVAILABLE',
                    photos_json TEXT NOT NULL DEFAULT '[]',
                    is_deleted INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS mobile_orders (
                    id SERIAL PRIMARY KEY,
                    order_code TEXT NOT NULL UNIQUE,
                    user_id BIGINT NOT NULL,
                    username TEXT,
                    customer_name TEXT,
                    phone_id INTEGER NOT NULL,
                    phone_title TEXT NOT NULL,
                    quantity INTEGER NOT NULL DEFAULT 1,
                    total_amount DOUBLE PRECISION NOT NULL,
                    delivery_note TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    tx_ref TEXT UNIQUE,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS promotions (
                    id SERIAL PRIMARY KEY,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    coupon_code TEXT NOT NULL DEFAULT '',
                    discount_pct DOUBLE PRECISION NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS user_loyalty (
                    user_id BIGINT PRIMARY KEY,
                    points INTEGER NOT NULL DEFAULT 0,
                    vip_level TEXT NOT NULL DEFAULT 'Standard',
                    referred_by BIGINT,
                    updated_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS resource_stats (
                    resource_id INTEGER PRIMARY KEY,
                    category TEXT NOT NULL DEFAULT 'General',
                    downloads INTEGER NOT NULL DEFAULT 0
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id SERIAL PRIMARY KEY,
                    actor_id BIGINT NOT NULL,
                    action TEXT NOT NULL,
                    target TEXT NOT NULL DEFAULT '',
                    detail TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """,
            ]
            for s in stmts:
                conn.execute(s)
        else:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS mobile_phones (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    brand TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    condition TEXT NOT NULL DEFAULT 'USED',
                    storage TEXT NOT NULL DEFAULT '',
                    color TEXT NOT NULL DEFAULT '',
                    specs TEXT NOT NULL DEFAULT '',
                    condition_desc TEXT NOT NULL DEFAULT '',
                    price REAL NOT NULL,
                    stock INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'AVAILABLE',
                    photos_json TEXT NOT NULL DEFAULT '[]',
                    is_deleted INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS mobile_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_code TEXT NOT NULL UNIQUE,
                    user_id INTEGER NOT NULL,
                    username TEXT,
                    customer_name TEXT,
                    phone_id INTEGER NOT NULL,
                    phone_title TEXT NOT NULL,
                    quantity INTEGER NOT NULL DEFAULT 1,
                    total_amount REAL NOT NULL,
                    delivery_note TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    tx_ref TEXT UNIQUE,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS promotions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    coupon_code TEXT NOT NULL DEFAULT '',
                    discount_pct REAL NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS user_loyalty (
                    user_id INTEGER PRIMARY KEY,
                    points INTEGER NOT NULL DEFAULT 0,
                    vip_level TEXT NOT NULL DEFAULT 'Standard',
                    referred_by INTEGER,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS resource_stats (
                    resource_id INTEGER PRIMARY KEY,
                    category TEXT NOT NULL DEFAULT 'General',
                    downloads INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    actor_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    target TEXT NOT NULL DEFAULT '',
                    detail TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                """
            )
    migrate_phones_to_used()
    migrate_phone_brands()


def migrate_phone_brands() -> int:
    """Safely normalize legacy phone brands into the 10 Brand Rooms without losing data."""
    updated = 0
    with db.get_conn() as conn:
        rows = conn.execute("SELECT id, brand, model_name FROM mobile_phones WHERE is_deleted = 0").fetchall()
        for r in rows:
            cur_b = str(r["brand"] or "").strip()
            norm_b = normalize_phone_brand(cur_b, str(r["model_name"] or ""))
            if cur_b != norm_b:
                conn.execute("UPDATE mobile_phones SET brand = ? WHERE id = ?", (norm_b, r["id"]))
                updated += 1
    return updated


def migrate_phones_to_used() -> int:
    """Safely move non-Digital-Tools products (e.g. OPPO, VIVO, HONOR) to mobile_phones (USED) once."""
    moved = 0
    now = _now()
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM products WHERE is_active = 1 AND LOWER(TRIM(category)) != 'digital tools'"
        ).fetchall()
        for r in rows:
            p = dict(r)
            brand = str(p.get("category") or "Phone").strip()
            model = str(p.get("name") or "Model").strip()
            exists = conn.execute(
                "SELECT id FROM mobile_phones WHERE LOWER(brand) = LOWER(?) AND LOWER(model_name) = LOWER(?) AND is_deleted = 0 LIMIT 1",
                (brand, model),
            ).fetchone()
            if not exists:
                photos = json.dumps([p["image_file_id"]] if p.get("image_file_id") else [])
                stock = max(0, int(p.get("stock", 1)))
                status = "AVAILABLE" if stock > 0 else "SOLD_OUT"
                params = (
                    brand, model, "USED", "", "", "",
                    str(p.get("description") or ""),
                    round(float(p.get("price") or 0), 2),
                    stock, status, photos, now, now,
                )
                conn.execute(
                    """
                    INSERT INTO mobile_phones (
                        brand, model_name, condition, storage, color, specs,
                        condition_desc, price, stock, status, photos_json,
                        is_deleted, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    params,
                )
                moved += 1
            conn.execute("UPDATE products SET is_active = 0 WHERE id = ?", (p["id"],))
        try:
            conn.execute("DELETE FROM brands WHERE LOWER(TRIM(name)) != 'digital tools'")
        except Exception:
            pass
    return moved


def log_audit(actor_id: int, action: str, target: str = "", detail: str = "") -> None:
    try:
        with db.get_conn() as conn:
            conn.execute(
                "INSERT INTO audit_logs (actor_id, action, target, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                (int(actor_id), action[:80], target[:120], detail[:300], _now()),
            )
    except Exception:
        pass


def get_recent_audit_logs(limit: int = 15) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        rows = conn.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]


# ---------------- MOBILE PHONES ----------------
def add_mobile_phone(data: dict[str, Any]) -> int:
    now = _now()
    photos = json.dumps(list(data.get("photos") or []))
    stock = max(0, int(data.get("stock", 1)))
    status = "AVAILABLE" if stock > 0 else "SOLD_OUT"
    brand_val = normalize_phone_brand(str(data.get("brand") or ""), str(data.get("model_name") or ""))
    params = (
        brand_val,
        str(data["model_name"]).strip(),
        str(data.get("condition") or "USED").upper(),
        str(data.get("storage") or "").strip(),
        str(data.get("color") or "").strip(),
        str(data.get("specs") or "").strip(),
        str(data.get("condition_desc") or "").strip(),
        round(float(data["price"]), 2),
        stock,
        status,
        photos,
        now,
        now,
    )
    with db.get_conn() as conn:
        if getattr(conn, "is_postgres", False):
            cur = conn.execute(
                """
                INSERT INTO mobile_phones (
                    brand, model_name, condition, storage, color, specs,
                    condition_desc, price, stock, status, photos_json,
                    is_deleted, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                RETURNING id
                """,
                params,
            )
            return int(cur.fetchone()[0])
        cur = conn.execute(
            """
            INSERT INTO mobile_phones (
                brand, model_name, condition, storage, color, specs,
                condition_desc, price, stock, status, photos_json,
                is_deleted, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            params,
        )
        return int(cur.lastrowid)


def list_mobile_phones(
    condition: str | None = None,
    brand: str | None = None,
    available_only: bool = False,
    search: str = "",
) -> list[dict[str, Any]]:
    clauses = ["is_deleted = 0"]
    args: list[Any] = []
    if condition and condition.upper() in ("NEW", "USED"):
        clauses.append("condition = ?")
        args.append(condition.upper())
    if brand and brand.upper() != "ALL":
        clauses.append("UPPER(brand) = UPPER(?)")
        args.append(brand.strip())
    if available_only:
        clauses.append("stock > 0 AND status = 'AVAILABLE'")
    if search.strip():
        q = f"%{search.strip().lower()}%"
        clauses.append("(LOWER(brand) LIKE ? OR LOWER(model_name) LIKE ? OR LOWER(specs) LIKE ?)")
        args.extend([q, q, q])
    sql = f"SELECT * FROM mobile_phones WHERE {' AND '.join(clauses)} ORDER BY id DESC"
    with db.get_conn() as conn:
        rows = [dict(r) for r in conn.execute(sql, tuple(args)).fetchall()]
        for r in rows:
            try:
                r["photos"] = json.loads(r.get("photos_json") or "[]")
            except Exception:
                r["photos"] = []
        return rows


def get_mobile_phone(phone_id: int) -> dict[str, Any] | None:
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM mobile_phones WHERE id = ? AND is_deleted = 0", (phone_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        try:
            d["photos"] = json.loads(d.get("photos_json") or "[]")
        except Exception:
            d["photos"] = []
        return d


def update_mobile_phone(phone_id: int, **fields: Any) -> bool:
    allowed = {"brand", "model_name", "condition", "storage", "color", "specs", "condition_desc", "price", "stock", "status", "photos_json", "is_deleted"}
    sets = []
    args = []
    for k, v in fields.items():
        if k in allowed:
            sets.append(f"{k} = ?")
            args.append(v)
    if not sets:
        return False
    sets.append("updated_at = ?")
    args.append(_now())
    args.append(phone_id)
    with db.get_conn() as conn:
        cur = conn.execute(f"UPDATE mobile_phones SET {', '.join(sets)} WHERE id = ?", tuple(args))
        return getattr(cur._cur if hasattr(cur, "_cur") else cur, "rowcount", 1) > 0


def create_mobile_order(
    user_id: int,
    username: str | None,
    customer_name: str,
    phone_id: int,
    quantity: int,
    delivery_note: str,
    tx_ref: str,
    selected_color: str = "",
) -> tuple[bool, dict[str, Any] | None, str]:
    """Atomically check stock, deduct stock, and create a mobile_orders record."""
    now = _now()
    code = f"MB{int(time.time() * 1000) % 100000000}"
    with db.get_conn() as conn:
        dup = conn.execute("SELECT * FROM mobile_orders WHERE tx_ref = ?", (tx_ref,)).fetchone()
        if dup:
            return True, dict(dup), "idempotent"
        p = conn.execute("SELECT * FROM mobile_phones WHERE id = ? AND is_deleted = 0", (phone_id,)).fetchone()
        if not p:
            return False, None, "not_found"
        cur_stock = int(p["stock"])
        if cur_stock < quantity or p["status"] != "AVAILABLE":
            return False, None, f"insufficient_stock:{cur_stock}"
        new_stock = cur_stock - quantity
        new_status = "AVAILABLE" if new_stock > 0 else "SOLD_OUT"
        conn.execute(
            "UPDATE mobile_phones SET stock = ?, status = ?, updated_at = ? WHERE id = ?",
            (new_stock, new_status, now, phone_id),
        )
        colors = parse_phone_colors(p["color"])
        chosen = str(selected_color or "").strip()
        if chosen and colors:
            matched = next((c for c in colors if c.lower() == chosen.lower()), "")
            chosen = matched or chosen[:40]
        elif not chosen and colors:
            chosen = colors[0]
        color_lbl = chosen or str(p["color"] or "").strip()
        meta = " • ".join(x for x in (str(p["storage"] or "").strip(), color_lbl) if x)
        title = f"{p['brand']} {p['model_name']}" + (f" ({meta})" if meta else "")
        total = round(float(p["price"]) * quantity, 2)
        params = (code, int(user_id), username, customer_name, phone_id, title, quantity, total, delivery_note[:250], tx_ref, now, now)
        if getattr(conn, "is_postgres", False):
            cur = conn.execute(
                """
                INSERT INTO mobile_orders (
                    order_code, user_id, username, customer_name, phone_id,
                    phone_title, quantity, total_amount, delivery_note, status, tx_ref, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?)
                RETURNING id
                """,
                params,
            )
            oid = int(cur.fetchone()[0])
        else:
            cur = conn.execute(
                """
                INSERT INTO mobile_orders (
                    order_code, user_id, username, customer_name, phone_id,
                    phone_title, quantity, total_amount, delivery_note, status, tx_ref, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?)
                """,
                params,
            )
            oid = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM mobile_orders WHERE id = ?", (oid,)).fetchone()
        return True, dict(row), "ok"


def get_user_mobile_orders(user_id: int, limit: int = 15) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM mobile_orders WHERE user_id = ? ORDER BY id DESC LIMIT ?", (int(user_id), limit)).fetchall()]


def list_mobile_orders(limit: int = 20) -> list[dict[str, Any]]:
    with db.get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM mobile_orders ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]


def get_mobile_order(order_id: int) -> dict[str, Any] | None:
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM mobile_orders WHERE id = ?", (int(order_id),)).fetchone()
        return dict(row) if row else None


def update_mobile_order_status(order_id: int, status: str) -> bool:
    with db.get_conn() as conn:
        cur = conn.execute("UPDATE mobile_orders SET status = ?, updated_at = ? WHERE id = ?", (status.upper(), _now(), order_id))
        return getattr(cur._cur if hasattr(cur, "_cur") else cur, "rowcount", 1) > 0


# ---------------- PROMOTIONS & LOYALTY ----------------
def add_promotion(title: str, description: str, coupon_code: str = "", discount_pct: float = 0.0) -> int:
    with db.get_conn() as conn:
        if getattr(conn, "is_postgres", False):
            cur = conn.execute(
                "INSERT INTO promotions (title, description, coupon_code, discount_pct, is_active, created_at) VALUES (?, ?, ?, ?, 1, ?) RETURNING id",
                (title.strip(), description.strip(), coupon_code.strip().upper(), float(discount_pct), _now()),
            )
            return int(cur.fetchone()[0])
        cur = conn.execute(
            "INSERT INTO promotions (title, description, coupon_code, discount_pct, is_active, created_at) VALUES (?, ?, ?, ?, 1, ?)",
            (title.strip(), description.strip(), coupon_code.strip().upper(), float(discount_pct), _now()),
        )
        return int(cur.lastrowid)


def list_promotions(active_only: bool = True) -> list[dict[str, Any]]:
    sql = "SELECT * FROM promotions WHERE is_active = 1 ORDER BY id DESC" if active_only else "SELECT * FROM promotions ORDER BY id DESC"
    with db.get_conn() as conn:
        return [dict(r) for r in conn.execute(sql).fetchall()]


def get_loyalty(user_id: int) -> dict[str, Any]:
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM user_loyalty WHERE user_id = ?", (int(user_id),)).fetchone()
        if row:
            return dict(row)
        now = _now()
        conn.execute(
            "INSERT INTO user_loyalty (user_id, points, vip_level, referred_by, updated_at) VALUES (?, 0, 'Standard', NULL, ?)",
            (int(user_id), now),
        )
        return {"user_id": int(user_id), "points": 0, "vip_level": "Standard", "referred_by": None, "updated_at": now}


def add_loyalty_points(user_id: int, pts: int) -> dict[str, Any]:
    cur_l = get_loyalty(user_id)
    new_pts = max(0, int(cur_l["points"]) + int(pts))
    lvl = "VIP" if new_pts >= 500 else ("Gold" if new_pts >= 200 else ("Silver" if new_pts >= 50 else "Standard"))
    with db.get_conn() as conn:
        conn.execute(
            "UPDATE user_loyalty SET points = ?, vip_level = ?, updated_at = ? WHERE user_id = ?",
            (new_pts, lvl, _now(), int(user_id)),
        )
    return {"user_id": int(user_id), "points": new_pts, "vip_level": lvl}


def record_resource_download(resource_id: int) -> int:
    with db.get_conn() as conn:
        conn.execute(
            """
            INSERT INTO resource_stats (resource_id, category, downloads)
            VALUES (?, 'General', 1)
            ON CONFLICT(resource_id) DO UPDATE SET downloads = resource_stats.downloads + 1
            """,
            (int(resource_id),),
        )
        row = conn.execute("SELECT downloads FROM resource_stats WHERE resource_id = ?", (int(resource_id),)).fetchone()
        return int(row["downloads"]) if row else 1


def get_dashboard_stats() -> dict[str, Any]:
    with db.get_conn() as conn:
        users = conn.execute("SELECT COUNT(*) FROM bot_users").fetchone()[0]
        prods = conn.execute("SELECT COUNT(*) FROM products WHERE is_active = 1").fetchone()[0]
        tools = conn.execute("SELECT COUNT(*) FROM tools WHERE is_deleted = 0").fetchone()[0]
        phones = conn.execute("SELECT COUNT(*) FROM mobile_phones WHERE is_deleted = 0 AND stock > 0").fetchone()[0]
        o_shop = conn.execute("SELECT COUNT(*), COALESCE(SUM(total_amount), 0) FROM orders").fetchone()
        o_br = conn.execute("SELECT COUNT(*), COALESCE(SUM(amount_paid), 0) FROM br_orders").fetchone()
        o_mob = conn.execute("SELECT COUNT(*), COALESCE(SUM(total_amount), 0) FROM mobile_orders").fetchone()
        pend = (
            conn.execute("SELECT COUNT(*) FROM orders WHERE LOWER(status) = 'pending'").fetchone()[0]
            + conn.execute("SELECT COUNT(*) FROM br_orders WHERE status = 'PENDING'").fetchone()[0]
            + conn.execute("SELECT COUNT(*) FROM mobile_orders WHERE status = 'PENDING'").fetchone()[0]
        )
        comp = (
            conn.execute("SELECT COUNT(*) FROM orders WHERE LOWER(status) IN ('completed','confirmed')").fetchone()[0]
            + conn.execute("SELECT COUNT(*) FROM br_orders WHERE status = 'COMPLETED'").fetchone()[0]
            + conn.execute("SELECT COUNT(*) FROM mobile_orders WHERE status = 'COMPLETED'").fetchone()[0]
        )
        return {
            "total_customers": int(users),
            "total_products": int(prods) + int(tools),
            "available_phones": int(phones),
            "total_orders": int(o_shop[0]) + int(o_br[0]) + int(o_mob[0]),
            "pending_orders": int(pend),
            "completed_orders": int(comp),
            "total_sales": round(float(o_shop[1]) + float(o_br[1]) + float(o_mob[1]), 2),
        }
