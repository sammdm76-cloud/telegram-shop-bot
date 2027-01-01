"""Customer Support database & read-only catalog/order query layer.

Supports both SQLite (local) and PostgreSQL (when DATABASE_URL is set) via db.get_conn().
Never modifies customer wallet balances, never approves refunds, and never exposes
another user's order or payment records.
"""

from __future__ import annotations

import hashlib
import logging
import time
from datetime import datetime
from typing import Any

import db

logger = logging.getLogger(__name__)

# In-memory deduplication cache for Admin handover notifications:
# (user_id, msg_hash) -> last_notified_timestamp
_HANDOVER_THROTTLE: dict[tuple[int, str], float] = {}


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def init_support_db() -> None:
    """Create cs_logs and cs_handovers tables safely if they do not exist."""
    with db.get_conn() as conn:
        is_pg = bool(getattr(conn, "is_postgres", False))
        if is_pg:
            stmts = [
                """
                CREATE TABLE IF NOT EXISTS cs_logs (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    username TEXT NOT NULL DEFAULT '',
                    lang TEXT NOT NULL DEFAULT 'km',
                    user_message TEXT NOT NULL DEFAULT '',
                    matched_intent TEXT NOT NULL DEFAULT '',
                    bot_reply TEXT NOT NULL DEFAULT '',
                    escalated INTEGER NOT NULL DEFAULT 0,
                    is_test INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS cs_handovers (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    msg_hash TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """,
            ]
        else:
            stmts = [
                """
                CREATE TABLE IF NOT EXISTS cs_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    username TEXT NOT NULL DEFAULT '',
                    lang TEXT NOT NULL DEFAULT 'km',
                    user_message TEXT NOT NULL DEFAULT '',
                    matched_intent TEXT NOT NULL DEFAULT '',
                    bot_reply TEXT NOT NULL DEFAULT '',
                    escalated INTEGER NOT NULL DEFAULT 0,
                    is_test INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS cs_handovers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    msg_hash TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """,
            ]
        for sql in stmts:
            conn.execute(sql)


# ---------------------------------------------------------------------------
# Admin Settings: Enable/Disable & Test Mode
# ---------------------------------------------------------------------------

def is_support_enabled() -> bool:
    return (db.get_setting("cs_enabled", "1") or "1") == "1"


def set_support_enabled(enabled: bool) -> None:
    db.set_setting("cs_enabled", "1" if enabled else "0")


def is_test_mode() -> bool:
    return (db.get_setting("cs_test_mode", "0") or "0") == "1"


def set_test_mode(enabled: bool) -> None:
    db.set_setting("cs_test_mode", "1" if enabled else "0")


# ---------------------------------------------------------------------------
# Logging & Handover Deduplication
# ---------------------------------------------------------------------------

def log_support_interaction(
    user_id: int,
    username: str,
    lang: str,
    user_message: str,
    matched_intent: str,
    bot_reply: str,
    escalated: bool = False,
    is_test: bool = False,
) -> None:
    try:
        with db.get_conn() as conn:
            conn.execute(
                """
                INSERT INTO cs_logs
                (user_id, username, lang, user_message, matched_intent, bot_reply, escalated, is_test, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(user_id),
                    (username or "")[:120],
                    (lang or "km")[:10],
                    (user_message or "")[:1500],
                    (matched_intent or "")[:80],
                    (bot_reply or "")[:2000],
                    1 if escalated else 0,
                    1 if is_test else 0,
                    _now_str(),
                ),
            )
    except Exception as exc:
        logger.warning("Failed to log support interaction: %s", exc)


def get_recent_support_logs(limit: int = 15) -> list[dict[str, Any]]:
    try:
        with db.get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM cs_logs ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
    except Exception as exc:
        logger.warning("Failed to read support logs: %s", exc)
        return []


def get_support_stats() -> dict[str, Any]:
    stats: dict[str, Any] = {
        "total": 0,
        "escalated": 0,
        "today": 0,
        "top_intents": [],
    }
    try:
        today_prefix = datetime.now().strftime("%Y-%m-%d")
        with db.get_conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(escalated), 0) AS esc FROM cs_logs WHERE is_test = 0"
            ).fetchone()
            if row:
                stats["total"] = int(row["cnt"] or 0)
                stats["escalated"] = int(row["esc"] or 0)
            row_today = conn.execute(
                "SELECT COUNT(*) AS cnt FROM cs_logs WHERE is_test = 0 AND created_at LIKE ?",
                (f"{today_prefix}%",),
            ).fetchone()
            if row_today:
                stats["today"] = int(row_today["cnt"] or 0)
            top_rows = conn.execute(
                """
                SELECT matched_intent, COUNT(*) AS cnt
                FROM cs_logs
                WHERE is_test = 0 AND matched_intent != ''
                GROUP BY matched_intent
                ORDER BY cnt DESC
                LIMIT 5
                """
            ).fetchall()
            stats["top_intents"] = [(r["matched_intent"], int(r["cnt"])) for r in top_rows]
    except Exception as exc:
        logger.warning("Failed to read support stats: %s", exc)
    return stats


def make_msg_hash(text: str) -> str:
    norm = " ".join((text or "").strip().lower().split())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def should_notify_admin(user_id: int, msg_hash: str, cooldown_sec: int = 120) -> bool:
    """Prevent duplicate Admin notifications for the same user & message within cooldown."""
    now = time.time()
    key = (int(user_id), msg_hash)
    last = _HANDOVER_THROTTLE.get(key, 0.0)
    if now - last < cooldown_sec:
        return False

    # Prune old entries occasionally
    if len(_HANDOVER_THROTTLE) > 500:
        cutoff = now - cooldown_sec
        stale = [k for k, ts in _HANDOVER_THROTTLE.items() if ts < cutoff]
        for k in stale:
            _HANDOVER_THROTTLE.pop(k, None)

    _HANDOVER_THROTTLE[key] = now
    return True


def record_handover(user_id: int, reason: str, msg_hash: str) -> None:
    try:
        with db.get_conn() as conn:
            conn.execute(
                "INSERT INTO cs_handovers (user_id, reason, msg_hash, created_at) VALUES (?, ?, ?, ?)",
                (int(user_id), (reason or "")[:120], msg_hash, _now_str()),
            )
    except Exception as exc:
        logger.warning("Failed to record handover: %s", exc)


# ---------------------------------------------------------------------------
# Read-only Catalog Queries (Products, Tools, Phones, YounLocker, SICKW)
# ---------------------------------------------------------------------------

def search_tools_and_rentals(keyword: str = "") -> list[dict[str, Any]]:
    """Search buy_rent_db.tools and db.tool_rentals for real prices & availability."""
    results: list[dict[str, Any]] = []
    kw = (keyword or "").strip().lower()

    try:
        import buy_rent_db

        for t in buy_rent_db.list_tools(available_only=False):
            name = (t.get("name") or "").lower()
            cat = (t.get("category") or "").lower()
            desc = (t.get("description") or "").lower()
            if not kw or kw in name or kw in cat or kw in desc:
                results.append(
                    {
                        "source": "buy_rent",
                        "id": t["id"],
                        "name": t["name"],
                        "category": t.get("category") or "Tools",
                        "description": t.get("description") or "",
                        "buy_enabled": bool(t.get("buy_enabled")),
                        "buy_price": float(t.get("buy_price") or 0),
                        "rent_enabled": bool(t.get("rent_enabled")),
                        "rent_hourly_price": float(t.get("rent_hourly_price") or 0),
                        "rent_daily_price": float(t.get("rent_daily_price") or 0),
                        "rent_monthly_price": float(t.get("rent_monthly_price") or 0),
                        "rent_yearly_price": float(t.get("rent_yearly_price") or 0),
                        "available": bool(t.get("is_available", 1)),
                    }
                )
    except Exception as exc:
        logger.warning("Error querying buy_rent_db.tools: %s", exc)

    try:
        for tr in db.get_tool_rentals(active_only=True):
            name = (tr.get("name") or "").lower()
            desc = (tr.get("description") or "").lower()
            dur = (tr.get("duration") or "").lower()
            if not kw or kw in name or kw in desc or kw in dur:
                results.append(
                    {
                        "source": "tool_rentals",
                        "id": tr["id"],
                        "name": tr["name"],
                        "category": f"Tool ({tr.get('deal_type', 'rent')})",
                        "description": tr.get("description") or "",
                        "deal_type": tr.get("deal_type") or "rent",
                        "price": float(tr.get("price") or 0),
                        "duration": tr.get("duration") or "",
                        "stock": int(tr.get("stock") or 0),
                        "available": int(tr.get("stock") or 0) > 0,
                    }
                )
    except Exception as exc:
        logger.warning("Error querying db.tool_rentals: %s", exc)

    return results


def search_shop_products(keyword: str = "") -> list[dict[str, Any]]:
    """Search db.products for real prices & stock."""
    kw = (keyword or "").strip().lower()
    out: list[dict[str, Any]] = []
    try:
        for p in db.get_all_products(active_only=True):
            name = (p.get("name") or "").lower()
            cat = (p.get("category") or "").lower()
            desc = (p.get("description") or "").lower()
            if not kw or kw in name or kw in cat or kw in desc:
                out.append(
                    {
                        "source": "products",
                        "id": p["id"],
                        "name": p["name"],
                        "category": p.get("category") or "General",
                        "description": p.get("description") or "",
                        "price": float(p.get("price") or 0),
                        "stock": int(p.get("stock") or 0),
                        "available": int(p.get("stock") or 0) > 0,
                    }
                )
    except Exception as exc:
        logger.warning("Error querying db.products: %s", exc)
    return out


def list_available_phones(keyword: str = "") -> list[dict[str, Any]]:
    kw = (keyword or "").strip().lower()
    out: list[dict[str, Any]] = []
    try:
        import all_in_one_db

        for ph in all_in_one_db.list_mobile_phones(only_available=False):
            title = f"{ph.get('brand', '')} {ph.get('model_name', '')} {ph.get('storage', '')}".lower()
            if not kw or kw in title or kw in (ph.get("specs") or "").lower():
                out.append(
                    {
                        "id": ph["id"],
                        "brand": ph.get("brand", ""),
                        "model_name": ph.get("model_name", ""),
                        "condition": ph.get("condition", ""),
                        "storage": ph.get("storage", ""),
                        "color": ph.get("color", ""),
                        "price": float(ph.get("price") or 0),
                        "stock": int(ph.get("stock") or 0),
                        "status": ph.get("status", "AVAILABLE"),
                    }
                )
    except Exception as exc:
        logger.warning("Error querying all_in_one_db.mobile_phones: %s", exc)
    return out


def list_sickw_services_safe(keyword: str = "") -> list[dict[str, Any]]:
    kw = (keyword or "").strip().lower()
    out: list[dict[str, Any]] = []
    try:
        import sickw_db

        for s in sickw_db.list_services(enabled_only=True):
            name = (s.get("service_name") or "").lower()
            if not kw or kw in name:
                out.append(
                    {
                        "service_id": s["service_id"],
                        "service_name": s["service_name"],
                        "price": float(s.get("selling_price") or 0),
                    }
                )
    except Exception as exc:
        logger.warning("Error querying sickw_db.list_services: %s", exc)
    return out


def list_younlocker_services_safe(keyword: str = "") -> list[dict[str, Any]]:
    kw = (keyword or "").strip().lower()
    out: list[dict[str, Any]] = []
    try:
        import younlocker_db

        for s in younlocker_db.list_services(enabled_only=True):
            name = (s.get("service_name") or "").lower()
            grp = (s.get("group_name") or "").lower()
            if not kw or kw in name or kw in grp:
                out.append(
                    {
                        "service_id": s["service_id"],
                        "group_name": s.get("group_name", "General"),
                        "service_name": s["service_name"],
                        "price": float(s.get("selling_price") or 0),
                        "delivery_time": s.get("delivery_time", ""),
                    }
                )
    except Exception as exc:
        logger.warning("Error querying younlocker_db.list_services: %s", exc)
    return out


# ---------------------------------------------------------------------------
# Read-only User Order & Wallet Queries (Strict user_id Ownership Verification)
# ---------------------------------------------------------------------------

def get_verified_user_orders(user_id: int, ref: str = "", limit: int = 5) -> list[dict[str, Any]]:
    """Return orders strictly owned by user_id across all store modules."""
    uid = int(user_id)
    ref_clean = (ref or "").strip().lstrip("#").upper()
    collected: list[dict[str, Any]] = []

    # 1) Main shop orders
    try:
        for o in db.get_user_orders(uid, limit=20):
            if int(o.get("user_id", -1)) != uid:
                continue
            oid_str = str(o["id"])
            if ref_clean and ref_clean != oid_str:
                continue
            collected.append(
                {
                    "module": "Shop",
                    "ref": f"#{o['id']}",
                    "title": f"Order #{o['id']}",
                    "amount": float(o.get("total_amount") or 0),
                    "status": str(o.get("status") or "pending"),
                    "created_at": o.get("created_at", ""),
                }
            )
    except Exception as exc:
        logger.warning("Error reading db.get_user_orders: %s", exc)

    # 2) Buy & Rent Tool orders
    try:
        import buy_rent_db

        for o in buy_rent_db.get_user_br_orders(uid, limit=20):
            if int(o.get("user_id", -1)) != uid:
                continue
            code = str(o.get("order_code") or "").upper()
            oid_str = str(o["id"])
            if ref_clean and ref_clean not in (code, oid_str):
                continue
            collected.append(
                {
                    "module": f"Tool ({o.get('order_type', '')})",
                    "ref": o.get("order_code") or f"#{o['id']}",
                    "title": o.get("tool_name") or "Tool Order",
                    "amount": float(o.get("amount_paid") or 0),
                    "status": str(o.get("status") or "PENDING"),
                    "created_at": o.get("created_at", ""),
                }
            )
    except Exception as exc:
        logger.warning("Error reading buy_rent_db.get_user_br_orders: %s", exc)

    # 3) YounLocker orders
    try:
        import younlocker_db

        for o in younlocker_db.get_user_orders(uid, limit=20):
            if int(o.get("user_id", -1)) != uid:
                continue
            code = str(o.get("order_code") or "").upper()
            oid_str = str(o["id"])
            if ref_clean and ref_clean not in (code, oid_str):
                continue
            collected.append(
                {
                    "module": "YounLocker",
                    "ref": o.get("order_code") or f"#{o['id']}",
                    "title": o.get("service_name") or "YounLocker Service",
                    "amount": float(o.get("amount_paid") or 0),
                    "status": f"{o.get('payment_status', '')} / {o.get('delivery_status', '')}".strip(" /"),
                    "created_at": o.get("created_at", ""),
                }
            )
    except Exception as exc:
        logger.warning("Error reading younlocker_db.get_user_orders: %s", exc)

    # 4) Mobile phone orders
    try:
        import all_in_one_db

        for o in all_in_one_db.get_user_mobile_orders(uid, limit=20):
            if int(o.get("user_id", -1)) != uid:
                continue
            code = str(o.get("order_code") or "").upper()
            oid_str = str(o["id"])
            if ref_clean and ref_clean not in (code, oid_str):
                continue
            collected.append(
                {
                    "module": "Mobile Phone",
                    "ref": o.get("order_code") or f"#{o['id']}",
                    "title": o.get("phone_title") or "Mobile Phone",
                    "amount": float(o.get("total_amount") or 0),
                    "status": str(o.get("status") or "PENDING"),
                    "created_at": o.get("created_at", ""),
                }
            )
    except Exception as exc:
        logger.warning("Error reading all_in_one_db.get_user_mobile_orders: %s", exc)

    # 5) SICKW IMEI checks
    try:
        import sickw_db

        for c in sickw_db.list_user_checks(uid, limit=10):
            if int(c.get("user_id", -1)) != uid:
                continue
            cid_str = str(c["id"])
            if ref_clean and ref_clean != cid_str:
                continue
            collected.append(
                {
                    "module": "IMEI Check",
                    "ref": f"IMEI-{c['id']}",
                    "title": f"{c.get('service_name', '')} ({c.get('imei', '')})",
                    "amount": float(c.get("selling_price") or 0),
                    "status": str(c.get("status") or ""),
                    "created_at": c.get("created_at", ""),
                }
            )
    except Exception as exc:
        logger.warning("Error reading sickw_db.list_user_checks: %s", exc)

    collected.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return collected[:limit]


def get_verified_user_wallet_info(user_id: int) -> dict[str, Any]:
    """Read-only wallet balance and recent topups/KHQR payments strictly for user_id."""
    uid = int(user_id)
    balance = 0.0
    recent_topups: list[dict[str, Any]] = []
    try:
        balance = float(db.get_user_credit(uid))
    except Exception:
        balance = 0.0

    try:
        with db.get_conn() as conn:
            rows = conn.execute(
                "SELECT id, amount, status, created_at FROM topups WHERE user_id = ? ORDER BY id DESC LIMIT 3",
                (uid,),
            ).fetchall()
            recent_topups = [dict(r) for r in rows]
    except Exception as exc:
        logger.warning("Error reading user topups: %s", exc)

    return {
        "balance": balance,
        "recent_topups": recent_topups,
    }
