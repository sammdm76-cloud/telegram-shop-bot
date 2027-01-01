"""Modular YounLocker API Integration for HomeUnlock Store.

Operates independently from old Buy/Rent & Deposit systems while reusing
the existing Bakong KHQR generation/verification and Admin authorization.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import json
import logging
import os
import re
import threading
import time
import urllib.request
from typing import Any, Callable

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

import younlocker_api as ylapi
import younlocker_db as yldb

logger = logging.getLogger(__name__)

# In-flight duplicate-click protection
_YL_IN_FLIGHT: set[tuple[int, str]] = set()

# Isolated conversation states (300-310)
YL_CUSTOM_INPUT = 300
YL_ADM_SET_PRICE = 301
YL_PUB_SEARCH = 302
YL_ADM_SEARCH = 303


def _btn_svc_label(name: str, price: float, currency: str = "$", prefix: str = "⚡") -> str:
    p_txt = _fmt(price, currency)
    max_nm = max(12, 28 - len(p_txt))
    nm = str(name or "").strip()
    if len(nm) > max_nm:
        nm = nm[: max_nm - 1].rstrip() + "…"
    return f"{prefix} {p_txt} | {nm}"

YL_STATUS_MAP = {
    "0": "IN_PROGRESS",
    "1": "IN_PROGRESS",
    "2": "IN_PROGRESS",
    "3": "REJECTED",
    "4": "COMPLETED",
}


def _map_yl_status(raw_status: str) -> str:
    s = str(raw_status or "").strip()
    if s in YL_STATUS_MAP:
        return YL_STATUS_MAP[s]
    low = s.lower()
    if any(k in low for k in ("complet", "success", "replied", "done", "deliver", "avail")):
        return "COMPLETED"
    if any(k in low for k in ("reject", "cancel", "fail", "refund", "error")):
        return "REJECTED"
    return "IN_PROGRESS"

YL_STATUS_BADGES = {
    "AWAITING_PAYMENT": "💳 Awaiting Payment",
    "SUBMITTING": "⏳ Submitting",
    "SUBMITTED": "🚀 Submitted",
    "IN_PROGRESS": "⚙️ In Progress",
    "COMPLETED": "✅ Completed",
    "REJECTED": "❌ Rejected",
    "EXPIRED": "⌛ Expired",
    "MANUAL_REVIEW": "⚠️ Manual Review",
}


def submit_imported_br_order_sync(order: dict[str, Any], service_id: str) -> tuple[bool, str]:
    """Submit an imported Buy/Rent order from br_orders to YounLocker API once."""
    import buy_rent_db as brdb
    if order.get("api_reference_id"):
        return True, str(order["api_reference_id"])
    cfields: dict[str, str] = {}
    try:
        df = json.loads(order.get("dynamic_fields_json") or "{}")
        if isinstance(df, dict):
            for k, v in df.items():
                if v is not None and str(v).strip():
                    cfields[str(k)] = str(v).strip()
    except Exception:
        pass
    if not cfields:
        for k_col, k_lbl in (("cust_username", "Username"), ("cust_gmail", "Gmail"), ("cust_phone", "Phone")):
            if order.get(k_col):
                cfields[k_lbl] = str(order[k_col]).strip()

    item_payload: dict[str, Any] = {"ID": str(service_id)}
    if cfields:
        for k, v in cfields.items():
            if str(k).strip().lower() == "imei":
                item_payload["IMEI"] = str(v)
                break
        item_payload["CUSTOMFIELD"] = base64.b64encode(json.dumps(cfields, ensure_ascii=False).encode("utf-8")).decode("ascii")

    api_res = ylapi.place_bulk_order([item_payload])
    if api_res.get("ok") and api_res.get("reference_id"):
        ref_id = str(api_res["reference_id"])
        brdb.update_br_order_provider_ref(order["id"], "younlocker", str(service_id), ref_id)
        brdb.update_br_order_status(order["id"], "PROCESSING", changed_by=0, note=f"YounLocker Ref: {ref_id}")
        return True, ref_id
    return False, str(api_res.get("error") or "YounLocker API error")


def poll_single_imported_br_order_sync(order_id: int, bot_token: str = "", wait_sec: float = 2.5) -> tuple[bool, str]:
    """Quickly check an imported YounLocker br_order and deliver immediately if already completed."""
    import buy_rent_db as brdb
    if wait_sec > 0:
        time.sleep(wait_sec)
    o = brdb.get_br_order(int(order_id))
    if not o or not o.get("api_reference_id") or o.get("status") == "COMPLETED":
        return False, ""
    rid = str(o["api_reference_id"])
    res = ylapi.get_imei_order_bulk([rid])
    if not res.get("ok"):
        return False, ""
    st_obj = (res.get("statuses") or {}).get(rid)
    if not isinstance(st_obj, dict):
        return False, ""
    raw_code = str(st_obj.get("STATUS") or st_obj.get("status") or "").strip()
    code_txt = str(st_obj.get("CODE") or st_obj.get("code") or st_obj.get("REPLY") or st_obj.get("reply") or "").strip()
    mapped = _map_yl_status(raw_code)
    if mapped == "COMPLETED":
        brdb.save_order_delivery(o["id"], login_instructions=code_txt, delivered_by=0)
        brdb.update_br_order_status(o["id"], "COMPLETED", changed_by=0, note=f"YounLocker Ref {rid} Completed")
        tok = bot_token or os.getenv("BOT_TOKEN", "")
        if tok:
            _send_tg_sync(
                tok,
                int(o["user_id"]),
                f"✅ <b>YounLocker Order Completed!</b>\n\n"
                f"🧾 Order: <b>#{html.escape(str(o['order_code']))}</b>\n"
                f"🛠️ Product: <b>{html.escape(str(o['tool_name']))}</b>\n"
                f"🎁 Result:\n<code>{html.escape(code_txt or 'Completed')}</code>",
            )
        return True, code_txt
    if mapped == "REJECTED":
        brdb.update_br_order_status(o["id"], "CANCELLED", changed_by=0, note=f"YounLocker Rejected: {code_txt}")
        tok = bot_token or os.getenv("BOT_TOKEN", "")
        if tok:
            _send_tg_sync(
                tok,
                int(o["user_id"]),
                f"❌ <b>ការកម្ម៉ង់ #{html.escape(str(o['order_code']))} ត្រូវបានបដិសេធដោយប្រព័ន្ធមេ</b>\n\n"
                f"🛠️ Product: <b>{html.escape(str(o['tool_name']))}</b>\n"
                + (f"ℹ️ Reason: <code>{html.escape(code_txt[:300])}</code>\n\n" if code_txt else "\n")
                + "💬 សូមទាក់ទង Admin ដើម្បីត្រួតពិនិត្យ ឬសង Credit វិញ។",
            )
    return False, ""


def _send_tg_sync(token: str, chat_id: int, text: str, reply_markup: dict | None = None) -> bool:
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload: dict[str, Any] = {
        "chat_id": int(chat_id),
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8):
            return True
    except Exception:
        return False


def _build_placebulk_payload(order: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        cfields = json.loads(order.get("custom_fields_json") or "{}")
    except Exception:
        cfields = {}
    item_payload: dict[str, Any] = {"ID": str(order["service_id"])}
    if isinstance(cfields, dict) and cfields:
        for k, v in cfields.items():
            if str(k).strip().lower() == "imei":
                item_payload["IMEI"] = str(v)
                break
        cf_b64 = base64.b64encode(json.dumps(cfields, ensure_ascii=False).encode("utf-8")).decode("ascii")
        item_payload["CUSTOMFIELD"] = cf_b64
    return [item_payload]


def submit_younlocker_order_sync(
    order: dict[str, Any],
    bot_token: str = "",
    admin_ids: list[int] | None = None,
    currency: str = "$",
) -> tuple[bool, str]:
    """Synchronously submit a PAID YounLocker order once (no auto-retry)."""
    payload = _build_placebulk_payload(order)
    api_res = ylapi.place_bulk_order(payload)
    if api_res.get("ok") and api_res.get("reference_id"):
        ref_id = str(api_res["reference_id"])
        yldb.update_order_api_result(order["id"], "SUBMITTED", reference_id=ref_id, result_text=api_res.get("message", ""))
        yldb.log_audit(order["user_id"], "YL_API_SUBMITTED", order["order_code"], f"ref={ref_id}")
        _send_tg_sync(
            bot_token,
            int(order["user_id"]),
            f"✅ <b>Payment received. Your order is being processed.</b>\n\n"
            f"🧾 Order: <b>#{html.escape(order['order_code'])}</b>\n"
            f"🛠️ Service: <b>{html.escape(order['service_name'])}</b>\n"
            f"💵 Amount: <b>{_fmt(order['amount_paid'], currency)}</b>\n"
            f"🔖 Reference ID: <code>{html.escape(ref_id)}</code>\n"
            f"📊 Status: <b>🚀 SUBMITTED</b>",
            {"inline_keyboard": [[{"text": "📦 My Orders", "callback_data": "yl:my_orders:0"}]]},
        )
        for aid in (admin_ids or []):
            _send_tg_sync(
                bot_token,
                aid,
                f"🌐 <b>New YounLocker Order #{html.escape(order['order_code'])}</b>\n"
                f"👤 {html.escape(str(order.get('customer_name') or order['user_id']))} (ID: <code>{order['user_id']}</code>)\n"
                f"🛠️ {html.escape(order['service_name'])}\n"
                f"💵 {_fmt(order['amount_paid'], currency)} • Ref: <code>{html.escape(ref_id)}</code>",
                {"inline_keyboard": [[{"text": "📦 Open Order", "callback_data": f"yl_adm:ord:{order['id']}"}]]},
            )
        return True, ref_id

    err = str(api_res.get("error") or "Unknown API error")
    yldb.update_order_api_result(order["id"], "MANUAL_REVIEW", result_text=err)
    yldb.log_audit(order["user_id"], "YL_API_MANUAL_REVIEW", order["order_code"], err)
    _send_tg_sync(
        bot_token,
        int(order["user_id"]),
        f"⚠️ <b>Payment received. Your order #{html.escape(order['order_code'])} is being processed manually.</b>\n"
        "សូមកុំបង់ប្រាក់ម្តងទៀត Admin នឹងដោះស្រាយជូនអ្នកភ្លាមៗ។",
    )
    for aid in (admin_ids or []):
        _send_tg_sync(
            bot_token,
            aid,
            f"⚠️ <b>YounLocker MANUAL_REVIEW #{html.escape(order['order_code'])}</b>\n"
            f"👤 ID: <code>{order['user_id']}</code>\n"
            f"🛠️ {html.escape(order['service_name'])}\n"
            f"💵 {_fmt(order['amount_paid'], currency)} (PAID)\n"
            f"❌ Error: <code>{html.escape(err)}</code>",
            {"inline_keyboard": [[{"text": "🔁 Retry Delivery", "callback_data": f"yl_adm:ord:{order['id']}"}]]},
        )
    return False, err


def handle_macrodroid_payment_sync(
    amt: float | None,
    cur: str,
    tx_ref: str,
    raw_title: str,
    raw_body: str,
    ts: str,
    bot_token: str,
    admin_ids: list[int],
    check_bakong_paid_fn: Callable[[str, float, str, str], tuple[bool, str | None, str]],
    get_bakong_account_fn: Callable[[], str],
    is_bakong_paused_fn: Callable[[], bool],
    currency: str = "$",
) -> dict[str, Any]:
    """Match MacroDroid Bakong notification against eligible PENDING YounLocker invoices.

    Returns dict with keys: matched (bool), status ('PAID'|'PENDING_ADMIN'|'AMBIGUOUS'|'DUPLICATE'|'UNMATCHED').
    """
    if amt is None:
        return {"matched": False, "status": "UNMATCHED"}

    candidates = yldb.find_eligible_pending_payments(amt, cur)
    if not candidates:
        return {"matched": False, "status": "UNMATCHED"}

    raw_combined = f"{raw_title} {raw_body}".strip()
    notif_hash = hashlib.sha256(f"{amt}|{cur}|{tx_ref}|{ts}|{raw_body[:200]}".encode("utf-8")).hexdigest()[:32]
    if not yldb.record_macrodroid_notif(notif_hash, amt, cur, tx_ref, "PROCESSING", "", raw_title, raw_body):
        return {"matched": True, "status": "DUPLICATE"}

    # Try official Bakong API verification first (with 1 short 2s retry for bank propagation)
    if not is_bakong_paused_fn():
        to_acc = get_bakong_account_fn()
        for attempt in range(2):
            for c in candidates:
                md5 = str(c["md5"])
                paid, api_tx, _reason = check_bakong_paid_fn(md5, float(c["amount"]), str(c.get("currency", cur)), to_acc)
                if paid:
                    claimed, ord_row = yldb.claim_paid_order(
                        md5,
                        api_tx or tx_ref or md5,
                        matched_by="MACRODROID+BAKONG",
                        raw_notification=raw_combined,
                    )
                    if claimed and ord_row:
                        yldb.update_macrodroid_notif_status(notif_hash, "MATCHED", md5)
                        yldb.log_audit(ord_row["user_id"], "YL_MACRODROID_PAID", ord_row["order_code"], f"tx={api_tx or tx_ref or md5}")
                        submit_younlocker_order_sync(ord_row, bot_token=bot_token, admin_ids=admin_ids, currency=currency)
                        return {"matched": True, "status": "PAID", "md5": md5}
            if attempt == 0 and not is_bakong_paused_fn():
                time.sleep(2.0)

    # Check if any Deposit KHQR invoice collides on the same amount/currency
    khqr_collisions = []
    try:
        import db as _main_db
        if hasattr(_main_db, "get_recent_pending_khqr_by_amount"):
            khqr_collisions = _main_db.get_recent_pending_khqr_by_amount(amt, cur, max_age_minutes=30, limit=3) or []
    except Exception:
        khqr_collisions = []

    # Uniquely matched 1-to-1 via authenticated MacroDroid webhook (no duplicate/collision) -> auto-process
    if len(candidates) == 1 and not khqr_collisions:
        c = candidates[0]
        md5 = str(c["md5"])
        claimed, ord_row = yldb.claim_paid_order(
            md5,
            tx_ref or md5,
            matched_by="MACRODROID_UNIQUE",
            raw_notification=raw_combined,
        )
        if claimed and ord_row:
            yldb.update_macrodroid_notif_status(notif_hash, "MATCHED", md5)
            yldb.log_audit(ord_row["user_id"], "YL_MACRODROID_AUTO", ord_row["order_code"], f"ref={tx_ref or md5}")
            submit_younlocker_order_sync(ord_row, bot_token=bot_token, admin_ids=admin_ids, currency=currency)
            return {"matched": True, "status": "PAID", "md5": md5}

    # Multiple invoices with identical amount/currency -> keep unmatched & PENDING, notify Admin
    yldb.update_macrodroid_notif_status(notif_hash, "AMBIGUOUS", "")
    lines = [
        f"⚠️ <b>YounLocker Ambiguous Payment ({len(candidates)} PENDING invoices match {amt} {cur})</b>",
        f"🕒 Time: <code>{html.escape(ts)}</code>",
        f"📝 Body: {html.escape(raw_body[:240])}",
        "<i>Keep PENDING — Admin please verify manually:</i>",
    ]
    kb_rows = []
    for idx, c in enumerate(candidates[:5], 1):
        md5 = str(c["md5"])
        lines.append(f"{idx}. #{html.escape(str(c['order_code']))} • {html.escape(str(c.get('customer_name') or c['user_id']))} • {c['amount']} {c['currency']}")
        kb_rows.append([
            {"text": f"✅ #{idx} {c['order_code']}", "callback_data": f"yl_adm:pay_ok:{md5}"},
            {"text": f"❌ Reject #{idx}", "callback_data": f"yl_adm:pay_no:{md5}"},
        ])
    for aid in admin_ids:
        _send_tg_sync(bot_token, aid, "\n".join(lines), {"inline_keyboard": kb_rows})
    return {"matched": True, "status": "AMBIGUOUS"}


def _kw_match(kw: str, *fields: Any) -> bool:
    """Match search query with or without spaces/punctuation."""
    q = (kw or "").strip().lower()
    if not q:
        return True
    hay = " ".join(str(f or "") for f in fields).lower()
    if q in hay:
        return True
    nq = re.sub(r"[\s_\-.]+", "", q)
    if nq and nq in re.sub(r"[\s_\-.]+", "", hay):
        return True
    words = [w for w in q.split() if w]
    return len(words) > 1 and all(w in hay for w in words)


def _fmt(amount: float, currency: str = "$") -> str:
    val = round(float(amount or 0), 2)
    return f"{currency}{int(val) if val.is_integer() else f'{val:.2f}'.rstrip('0').rstrip('.')}"


async def _edit_or_send(update: Update, text: str, reply_markup: InlineKeyboardMarkup | None = None) -> None:
    q = update.callback_query
    if q and q.message:
        try:
            if getattr(q.message, "photo", None) or getattr(q.message, "document", None):
                try:
                    await q.message.delete()
                except Exception:
                    pass
                await q.message.chat.send_message(
                    text=text, reply_markup=reply_markup, parse_mode="HTML", disable_web_page_preview=True
                )
                return
            await q.edit_message_text(
                text=text, reply_markup=reply_markup, parse_mode="HTML", disable_web_page_preview=True
            )
            return
        except Exception:
            pass
    if update.effective_chat:
        await update.effective_chat.send_message(
            text=text, reply_markup=reply_markup, parse_mode="HTML", disable_web_page_preview=True
        )


def register_younlocker_handlers(
    app: Application,
    is_admin_fn: Callable[[int], bool],
    admin_ids: list[int],
    create_bakong_qr_fn: Callable[[float, str], tuple[bytes, str] | None],
    check_bakong_paid_fn: Callable[[str, float, str, str], tuple[bool, str | None, str]],
    get_bakong_account_fn: Callable[[], str],
    currency: str = "$",
) -> None:
    """Register all YounLocker customer & admin handlers cleanly."""
    yldb.init_yl_db()

    async def _notify_admins(bot, text: str, kb: InlineKeyboardMarkup | None = None) -> None:
        for aid in admin_ids:
            try:
                await bot.send_message(chat_id=aid, text=text, reply_markup=kb, parse_mode="HTML")
            except Exception:
                pass

    # ---------------- CUSTOMER FLOW ----------------
    async def _render_pub_search_results(update: Update, context: ContextTypes.DEFAULT_TYPE, kw: str) -> None:
        context.user_data["yl_pub_last_ctx"] = ("search", kw)
        svcs = [
            s
            for s in yldb.list_services(enabled_only=True)
            if _kw_match(kw, s.get("service_name", ""), s.get("group_name", ""))
        ]
        rows = [
            [InlineKeyboardButton(_btn_svc_label(s["service_name"], s["selling_price"], currency, "⚡"), callback_data=f"yl:svc:{s['service_id']}", style="primary")]
            for s in svcs[:15]
        ]
        rows.append([InlineKeyboardButton("🔎 ស្វែងរកម្តងទៀត", callback_data="yl:search", style="success")])
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl:menu", style="danger")])
        txt = f"🔎 លទ្ធផលស្វែងរក «<b>{html.escape(kw)}</b>» ({len(svcs)})៖"
        if update.callback_query:
            await _edit_or_send(update, txt, InlineKeyboardMarkup(rows))
        else:
            await update.message.reply_text(txt, reply_markup=InlineKeyboardMarkup(rows), parse_mode="HTML")

    async def _return_to_last_pub_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        last = context.user_data.get("yl_pub_last_ctx")
        if isinstance(last, tuple) and len(last) == 2:
            kind, val = last
            if kind == "search":
                await _render_pub_search_results(update, context, str(val))
                return
            if kind == "all":
                await show_customer_menu(update, context, int(val))
                return
        await show_customer_menu(update, context, 0)

    async def show_customer_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0) -> None:
        context.user_data["yl_pub_last_ctx"] = ("all", page)
        svcs = yldb.list_services(enabled_only=True)
        per_page = 10
        total = len(svcs)
        max_page = max(0, (total - 1) // per_page)
        page = max(0, min(page, max_page))
        chunk = svcs[page * per_page : (page + 1) * per_page]
        rows = [
            [
                InlineKeyboardButton(
                    _btn_svc_label(s["service_name"], s["selling_price"], currency, "⚡"),
                    callback_data=f"yl:svc:{s['service_id']}",
                    style="primary",
                )
            ]
            for s in chunk
        ]
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️ មុន", callback_data=f"yl:all:{page - 1}"))
        if page < max_page:
            nav.append(InlineKeyboardButton("បន្ទាប់ ➡️", callback_data=f"yl:all:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([InlineKeyboardButton("🔎 Search Product (ស្វែងរក)", callback_data="yl:search", style="success")])
        rows.append([
            InlineKeyboardButton("📦 My Orders", callback_data="yl:my_orders:0", style="success"),
            InlineKeyboardButton("💳 Payment History", callback_data="yl:my_payments:0", style="primary"),
        ])
        rows.append([
            InlineKeyboardButton("💬 Contact Admin", callback_data="support:menu", style="primary"),
            InlineKeyboardButton("🔙 Back to Main Menu", callback_data="menu:home", style="danger"),
        ])
        msg = (
            f"⚡ <b>Instant Source</b> ({total})\n\n"
            + (f"សូមជ្រើសរើសសេវាកម្មខាងក្រោម (ទំព័រ {page + 1}/{max_page + 1})៖" if svcs else "<i>មិនទាន់មានសេវាកម្មដែលបានបើកដំណើរការនៅឡើយទេ។</i>")
        )
        await _edit_or_send(update, msg, InlineKeyboardMarkup(rows))

    async def show_group_services(update: Update, context: ContextTypes.DEFAULT_TYPE, grp_idx: int, page: int = 0) -> None:
        groups = context.bot_data.get("yl_groups_pub") or yldb.list_groups(enabled_only=True)
        if grp_idx < 0 or grp_idx >= len(groups):
            await show_customer_menu(update, context)
            return
        gname = groups[grp_idx]
        svcs = yldb.list_services(group_name=gname, enabled_only=True)
        per_page = 8
        total = len(svcs)
        max_page = max(0, (total - 1) // per_page)
        page = max(0, min(page, max_page))
        chunk = svcs[page * per_page : (page + 1) * per_page]
        rows = [
            [
                InlineKeyboardButton(
                    f"⚡ {s['service_name'][:34]} • {_fmt(s['selling_price'], currency)}",
                    callback_data=f"yl:svc:{s['service_id']}",
                )
            ]
            for s in chunk
        ]
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️ មុន", callback_data=f"yl:grp:{grp_idx}:{page - 1}"))
        if page < max_page:
            nav.append(InlineKeyboardButton("បន្ទាប់ ➡️", callback_data=f"yl:grp:{grp_idx}:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl:menu", style="danger")])
        await _edit_or_send(
            update,
            f"📂 <b>{html.escape(gname)}</b> (ទំព័រ {page + 1}/{max_page + 1})\nសូមជ្រើសរើសសេវាកម្ម៖",
            InlineKeyboardMarkup(rows),
        )

    async def show_service_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, sid: str) -> None:
        s = yldb.get_service(sid)
        if not s or not s.get("is_enabled") or int(s.get("is_available", 1)) != 1:
            await _edit_or_send(
                update,
                "⚠️ សេវាកម្មនេះមិនអាចប្រើបានទេ។",
                InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl:menu")]]),
            )
            return
        try:
            req_fields = json.loads(s.get("requires_custom_json") or "[]")
        except Exception:
            req_fields = []
        req_txt = ", ".join(f.get("fieldname", "") for f in req_fields if f.get("fieldname")) or "None"
        txt = (
            f"🌐 <b>{html.escape(s['service_name'])}</b>\n"
            f"📂 Group: <b>{html.escape(s['group_name'])}</b>\n"
            f"💵 Selling Price: <b>{_fmt(s['selling_price'], currency)}</b>\n"
            f"⏱️ Est. Time: <b>{html.escape(s.get('delivery_time') or 'N/A')}</b>\n"
            f"📝 Required Fields: <code>{html.escape(req_txt)}</code>\n\n"
            "💳 <i>ការទូទាត់ប្រើ Bakong KHQR ដោយផ្ទាល់តាមតម្លៃសេវាកម្ម។</i>"
        )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(f"🛒 Order Now ({_fmt(s['selling_price'], currency)})", callback_data=f"yl:order:{sid}", style="success")],
                [InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl:back_list", style="danger")],
            ]
        )
        await _edit_or_send(update, txt, kb)

    # ---------------- DYNAMIC CUSTOM FIELDS ORDER FLOW ----------------
    async def yl_order_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        sid = q.data.split("yl:order:", 1)[1]
        s = yldb.get_service(sid)
        if not s or not s.get("is_enabled") or int(s.get("is_available", 1)) != 1:
            await q.answer("⚠️ សេវាកម្មនេះមិនអាចប្រើបានទេ!", show_alert=True)
            return ConversationHandler.END
        await q.answer()
        try:
            req_fields = json.loads(s.get("requires_custom_json") or "[]")
        except Exception:
            req_fields = []
        context.user_data["yl_draft"] = {
            "service_id": sid,
            "fields": req_fields,
            "idx": 0,
            "values": {},
        }
        return await _yl_ask_next_field(update, context)

    async def _yl_ask_next_field(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        draft = context.user_data.get("yl_draft") or {}
        fields = draft.get("fields") or []
        idx = int(draft.get("idx") or 0)
        if idx >= len(fields):
            return await _yl_show_summary(update, context)
        cf = fields[idx]
        fname = str(cf.get("fieldname") or f"Field {idx + 1}")
        desc = str(cf.get("description") or "").strip()
        is_req = bool(cf.get("required"))
        kb_rows = []
        if not is_req:
            kb_rows.append([InlineKeyboardButton("⏭️ Skip (Optional)", callback_data="yl:cf_skip", style="primary")])
        kb_rows.append([InlineKeyboardButton("❌ Cancel", callback_data="yl:cf_cancel", style="danger")])
        msg = (
            f"📝 <b>បំពេញព័ត៌មាន ({idx + 1}/{len(fields)})</b>\n\n"
            f"🔹 Field: <b>{html.escape(fname)}</b>"
            + (" <i>(Required)</i>" if is_req else " <i>(Optional)</i>")
            + (f"\nℹ️ {html.escape(desc)}" if desc else "")
            + "\n\n👇 សូមវាយបញ្ចូលតម្លៃខាងក្រោម៖"
        )
        if update.callback_query:
            await _edit_or_send(update, msg, InlineKeyboardMarkup(kb_rows))
        else:
            await update.message.reply_text(msg, reply_markup=InlineKeyboardMarkup(kb_rows), parse_mode="HTML")
        return YL_CUSTOM_INPUT

    def _validate_custom_value(cf: dict[str, Any], val: str) -> str | None:
        fname = str(cf.get("fieldname") or "")
        is_req = bool(cf.get("required"))
        if is_req and not val:
            return f"⚠️ {fname} ត្រូវតែបំពេញ!"
        if not val:
            return None
        if len(val) > 200:
            return f"⚠️ {fname} វែងពេក (អតិបរមា 200 តួអក្សរ)!"
        if any(k in fname.lower() for k in ("email", "gmail", "mail")):
            if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", val):
                return f"⚠️ សូមវាយបញ្ចូល {fname} ឱ្យបានត្រឹមត្រូវ (ឧ. name@gmail.com)!"
        reg = str(cf.get("regexpr") or "").strip()
        if reg:
            try:
                if not re.match(reg, val):
                    return f"⚠️ ទម្រង់ {fname} មិនត្រឹមត្រូវទេ!"
            except re.error:
                pass
        return None

    async def yl_custom_input_txt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        draft = context.user_data.get("yl_draft")
        if not draft:
            return ConversationHandler.END
        fields = draft.get("fields") or []
        idx = int(draft.get("idx") or 0)
        if idx >= len(fields):
            return await _yl_show_summary(update, context)
        cf = fields[idx]
        val = (update.message.text or "").strip()
        err = _validate_custom_value(cf, val)
        if err:
            await update.message.reply_text(err)
            return YL_CUSTOM_INPUT
        if val:
            draft["values"][str(cf["fieldname"])] = val
        draft["idx"] = idx + 1
        return await _yl_ask_next_field(update, context)

    async def yl_custom_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        await q.answer()
        draft = context.user_data.get("yl_draft")
        if not draft:
            return ConversationHandler.END
        fields = draft.get("fields") or []
        idx = int(draft.get("idx") or 0)
        if idx < len(fields) and fields[idx].get("required"):
            await q.answer("⚠️ Field នេះមិនអាច Skip បានទេ!", show_alert=True)
            return YL_CUSTOM_INPUT
        draft["idx"] = idx + 1
        return await _yl_ask_next_field(update, context)

    async def yl_custom_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        await q.answer()
        context.user_data.pop("yl_draft", None)
        await show_customer_menu(update, context)
        return ConversationHandler.END

    async def _yl_show_summary(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        draft = context.user_data.get("yl_draft") or {}
        sid = str(draft.get("service_id") or "")
        s = yldb.get_service(sid)
        if not s:
            return ConversationHandler.END
        vals = draft.get("values") or {}
        val_lines = "\n".join(f"• {html.escape(k)}: <code>{html.escape(v)}</code>" for k, v in vals.items()) or "<i>(No custom fields required)</i>"
        msg = (
            f"📋 <b>សង្ខេបការកម្ម៉ង់ YounLocker</b>\n\n"
            f"🛠️ Service: <b>{html.escape(s['service_name'])}</b>\n"
            f"💵 Amount: <b>{_fmt(s['selling_price'], currency)}</b>\n"
            f"⏱️ Est. Time: <b>{html.escape(s.get('delivery_time') or 'N/A')}</b>\n\n"
            f"📝 <b>Details:</b>\n{val_lines}\n\n"
            "👇 ចុច Confirm ដើម្បីបង្កើត Bakong KHQR បង់ប្រាក់៖"
        )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(f"✅ Confirm & Pay ({_fmt(s['selling_price'], currency)})", callback_data="yl:confirm_pay", style="success")],
                [InlineKeyboardButton("❌ Cancel", callback_data="yl:cf_cancel", style="danger")],
            ]
        )
        if update.callback_query:
            await _edit_or_send(update, msg, kb)
        else:
            await update.message.reply_text(msg, reply_markup=kb, parse_mode="HTML")
        return ConversationHandler.END

    # ---------------- BAKONG PAYMENT & AUTO API SUBMISSION ----------------
    async def yl_confirm_pay(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        q = update.callback_query
        user = update.effective_user
        draft = context.user_data.get("yl_draft")
        if not draft:
            await q.answer("⚠️ សូមជ្រើសរើសសេវាកម្មម្តងទៀត!", show_alert=True)
            return
        sid = str(draft.get("service_id") or "")
        s = yldb.get_service(sid)
        if not s or not s.get("is_enabled"):
            await q.answer("⚠️ សេវាកម្មនេះមិនអាចប្រើបានទេ!", show_alert=True)
            return
        amount = round(float(s.get("selling_price") or 0), 2)
        if amount <= 0:
            await q.answer("⚠️ តម្លៃសេវាកម្មមិនត្រឹមត្រូវ!", show_alert=True)
            return

        lock_key = (user.id, f"yl_qr:{sid}")
        if lock_key in _YL_IN_FLIGHT:
            await q.answer("⏳ កំពុងបង្កើត KHQR...", show_alert=True)
            return
        _YL_IN_FLIGHT.add(lock_key)
        try:
            await q.answer()
            bill_ref = f"YL{user.id}{int(time.time()) % 100000}"
            qr_res = await asyncio.to_thread(create_bakong_qr_fn, amount, bill_ref)
            if not qr_res:
                await _edit_or_send(
                    update,
                    "⚠️ មិនអាចបង្កើត Bakong KHQR បានទេនៅពេលនេះ។ សូមទាក់ទង Admin។",
                    InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl:menu")]]),
                )
                return
            png_bytes, md5 = qr_res
            custom_vals = draft.get("values") or {}
            context.user_data.pop("yl_draft", None)
            order = yldb.create_order_with_payment(
                user_id=user.id,
                username=user.username,
                customer_name=user.first_name or "Customer",
                service_id=sid,
                service_name=s["service_name"],
                amount_paid=amount,
                custom_fields=custom_vals,
                md5=md5,
                to_account=get_bakong_account_fn(),
            )
            yldb.log_audit(user.id, "YL_ORDER_CREATED", order["order_code"], f"svc={sid} amt={amount}")
            if q.message:
                try:
                    await q.message.delete()
                except Exception:
                    pass
            kb = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("🔄 ពិនិត្យការទូទាត់ (Check Paid)", callback_data=f"yl:check_pay:{md5}", style="success")],
                    [InlineKeyboardButton("❌ បោះបង់", callback_data="yl:menu", style="danger")],
                ]
            )
            await q.message.chat.send_photo(
                photo=png_bytes,
                caption=(
                    f"💳 <b>Bakong KHQR — YounLocker Order #{order['order_code']}</b>\n\n"
                    f"🛠️ Service: <b>{html.escape(s['service_name'])}</b>\n"
                    f"💵 ចំនួនទឹកប្រាក់៖ <b>{_fmt(amount, currency)}</b>\n\n"
                    "⏳ សូមស្កេនបង់ប្រាក់ រួចចុច <b>Check Paid</b> ខាងក្រោម៖"
                ),
                reply_markup=kb,
                parse_mode="HTML",
            )
        finally:
            _YL_IN_FLIGHT.discard(lock_key)

    async def yl_check_payment(update: Update, context: ContextTypes.DEFAULT_TYPE, md5: str) -> None:
        q = update.callback_query
        user = update.effective_user
        lock_key = (user.id, f"yl_chk:{md5}")
        if lock_key in _YL_IN_FLIGHT:
            await q.answer("⏳ កំពុងពិនិត្យ...", show_alert=True)
            return
        _YL_IN_FLIGHT.add(lock_key)
        try:
            ord_row = yldb.get_order_by_md5(md5)
            if not ord_row or int(ord_row["user_id"]) != int(user.id):
                await q.answer("⚠️ រកមិនឃើញវិក្កយបត្រនេះទេ!", show_alert=True)
                return
            if ord_row["payment_status"] == "PAID":
                await q.answer("✅ វិក្កយបត្រនេះបានបង់ប្រាក់ និងដំណើរការរួចហើយ!", show_alert=True)
                return

            paid, tx_id, reason = await asyncio.to_thread(
                check_bakong_paid_fn,
                md5,
                float(ord_row["amount_paid"]),
                "USD",
                get_bakong_account_fn(),
            )
            if not paid:
                await q.answer(f"⏳ មិនទាន់ឃើញការទូទាត់ទេ ({reason[:50]})", show_alert=True)
                return

            claimed, claimed_ord = yldb.claim_paid_order(md5, tx_id or md5)
            if not claimed or not claimed_ord:
                await q.answer("✅ ការកម្ម៉ង់នេះត្រូវបានដំណើរការរួចហើយ!", show_alert=True)
                return

            await q.answer("✅ ទទួលប្រាក់ជោគជ័យ! កំពុងបញ្ជូនទៅ YounLocker...", show_alert=False)
            yldb.log_audit(user.id, "YL_PAYMENT_VERIFIED", claimed_ord["order_code"], f"tx={tx_id or md5}")

            await _submit_younlocker_order(context.bot, claimed_ord, chat_to_notify=user.id)
            if q.message:
                try:
                    await q.message.delete()
                except Exception:
                    pass
        finally:
            _YL_IN_FLIGHT.discard(lock_key)

    async def _submit_younlocker_order(bot, order: dict[str, Any], chat_to_notify: int) -> None:
        """Submit a paid YounLocker order via placebulkorder (single shot, no auto-retry)."""
        try:
            cfields = json.loads(order.get("custom_fields_json") or "{}")
        except Exception:
            cfields = {}

        item_payload: dict[str, Any] = {"ID": str(order["service_id"])}
        if isinstance(cfields, dict) and cfields:
            for k, v in cfields.items():
                if str(k).strip().lower() == "imei":
                    item_payload["IMEI"] = str(v)
                    break
            cf_b64 = base64.b64encode(json.dumps(cfields, ensure_ascii=False).encode("utf-8")).decode("ascii")
            item_payload["CUSTOMFIELD"] = cf_b64

        api_res = await asyncio.to_thread(ylapi.place_bulk_order, [item_payload])
        if api_res.get("ok") and api_res.get("reference_id"):
            ref_id = str(api_res["reference_id"])
            yldb.update_order_api_result(order["id"], "SUBMITTED", reference_id=ref_id, result_text=api_res.get("message", ""))
            yldb.log_audit(order["user_id"], "YL_API_SUBMITTED", order["order_code"], f"ref={ref_id}")
            await bot.send_message(
                chat_id=chat_to_notify,
                text=(
                    f"✅ <b>បង់ប្រាក់ និងបញ្ជូនការកម្ម៉ង់ជោគជ័យ!</b>\n\n"
                    f"🧾 Order: <b>#{html.escape(order['order_code'])}</b>\n"
                    f"🛠️ Service: <b>{html.escape(order['service_name'])}</b>\n"
                    f"💵 Amount: <b>{_fmt(order['amount_paid'], currency)}</b>\n"
                    f"🔖 Reference ID: <code>{html.escape(ref_id)}</code>\n"
                    f"📊 Status: <b>🚀 SUBMITTED</b>"
                ),
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("📦 My YounLocker Orders", callback_data="yl:my_orders:0", style="primary")]]),
                parse_mode="HTML",
            )
            await _notify_admins(
                bot,
                f"🌐 <b>New YounLocker Order #{html.escape(order['order_code'])}</b>\n"
                f"👤 {html.escape(str(order.get('customer_name') or order['user_id']))} (ID: <code>{order['user_id']}</code>)\n"
                f"🛠️ {html.escape(order['service_name'])}\n"
                f"💵 {_fmt(order['amount_paid'], currency)} • Ref: <code>{html.escape(ref_id)}</code>",
                InlineKeyboardMarkup([[InlineKeyboardButton("📦 Open Order", callback_data=f"yl_adm:ord:{order['id']}", style="primary")]]),
            )
        else:
            err = str(api_res.get("error") or "Unknown API error")
            yldb.update_order_api_result(order["id"], "MANUAL_REVIEW", result_text=err)
            yldb.log_audit(order["user_id"], "YL_API_MANUAL_REVIEW", order["order_code"], err)
            await bot.send_message(
                chat_id=chat_to_notify,
                text=(
                    f"⚠️ <b>Order #{html.escape(order['order_code'])} បានបង់ប្រាក់ជោគជ័យ ប៉ុន្តែប្រព័ន្ធ API កំពុងរង់ចាំ Admin ពិនិត្យ!</b>\n\n"
                    "សូមកុំបង់ប្រាក់ម្តងទៀត Admin នឹងដោះស្រាយជូនអ្នកភ្លាមៗ។"
                ),
                parse_mode="HTML",
            )
            await _notify_admins(
                bot,
                f"⚠️ <b>YounLocker MANUAL_REVIEW #{html.escape(order['order_code'])}</b>\n"
                f"👤 ID: <code>{order['user_id']}</code>\n"
                f"🛠️ {html.escape(order['service_name'])}\n"
                f"💵 {_fmt(order['amount_paid'], currency)} (PAID)\n"
                f"❌ Error: <code>{html.escape(err)}</code>",
                InlineKeyboardMarkup([[InlineKeyboardButton("📦 Open Order", callback_data=f"yl_adm:ord:{order['id']}", style="danger")]]),
            )

    # ---------------- CUSTOMER MY ORDERS ----------------
    async def show_my_orders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        uid = update.effective_user.id
        orders = yldb.get_user_orders(uid, limit=15)
        rows = []
        for o in orders:
            badge = YL_STATUS_BADGES.get(o["api_status"], o["api_status"])
            rows.append([InlineKeyboardButton(f"#{o['order_code']} • {badge}", callback_data=f"yl:ord:{o['id']}")])
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl:menu", style="danger")])
        await _edit_or_send(
            update,
            "📦 <b>My YounLocker Orders</b>\n" + ("ចុចលើការកម្ម៉ង់ដើម្បីពិនិត្យស្ថានភាព៖" if orders else "<i>អ្នកមិនទាន់មានការកម្ម៉ង់ YounLocker ទេ។</i>"),
            InlineKeyboardMarkup(rows),
        )

    async def show_customer_order_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, oid: int) -> None:
        uid = update.effective_user.id
        o = yldb.get_order(oid)
        if not o or int(o["user_id"]) != int(uid):
            await _edit_or_send(update, "⛔ រកមិនឃើញ Order នេះទេ។", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl:my_orders:0")]]))
            return
        badge = YL_STATUS_BADGES.get(o["api_status"], o["api_status"])
        txt = (
            f"🧾 <b>Order #{html.escape(o['order_code'])}</b>\n"
            f"🛠️ Service: <b>{html.escape(o['service_name'])}</b>\n"
            f"💵 Amount: <b>{_fmt(o['amount_paid'], currency)}</b>\n"
            f"💳 Payment: <b>{o['payment_status']}</b>\n"
            f"📊 Status: <b>{badge}</b>\n"
            + (f"🔖 Ref ID: <code>{html.escape(o['api_reference_id'])}</code>\n" if o.get("api_reference_id") else "")
            + (f"\n🎁 Result:\n<code>{html.escape(o['api_result_text'])}</code>" if o.get("api_result_text") else "")
        )
        rows = []
        if o.get("api_reference_id") and o["api_status"] in ("SUBMITTED", "IN_PROGRESS"):
            rows.append([InlineKeyboardButton("🔄 Check Status", callback_data=f"yl:chk_ord:{oid}", style="primary")])
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl:my_orders:0", style="danger")])
        await _edit_or_send(update, txt, InlineKeyboardMarkup(rows))

    async def send_customer_delivery(
        bot,
        customer_id: int,
        order_code: str,
        product_name: str,
        api_result: str,
    ) -> bool:
        try:
            await bot.send_message(
                chat_id=int(customer_id),
                text=(
                    f"✅ <b>YounLocker Order Completed!</b>\n\n"
                    f"🧾 Order: <b>#{html.escape(order_code)}</b>\n"
                    f"🛠️ Product: <b>{html.escape(product_name)}</b>\n"
                    f"🎁 Result:\n<code>{html.escape(api_result or 'Completed')}</code>"
                ),
                parse_mode="HTML",
            )
            return True
        except Exception as exc:
            logger.warning("Customer delivery failed for #%s (%s): %s", order_code, customer_id, type(exc).__name__)
            return False

    async def _sync_pending_orders(bot, ref_ids: list[str] | None = None) -> tuple[int, int, int]:
        pending = yldb.list_pending_api_orders()
        if ref_ids is not None:
            pending = [o for o in pending if o.get("api_reference_id") in ref_ids]
        if not pending:
            return 0, 0, 0
        ids = [o["api_reference_id"] for o in pending if o.get("api_reference_id")]
        res = await asyncio.to_thread(ylapi.get_imei_order_bulk, ids)
        if not res.get("ok"):
            return 0, 0, 0
        statuses = res.get("statuses") or {}
        completed_cnt = 0
        rejected_cnt = 0
        for o in pending:
            rid = str(o.get("api_reference_id") or "")
            st_obj = statuses.get(rid)
            if not isinstance(st_obj, dict):
                continue
            raw_code = str(st_obj.get("STATUS") or st_obj.get("status") or "").strip()
            code_txt = str(st_obj.get("CODE") or st_obj.get("code") or st_obj.get("REPLY") or st_obj.get("reply") or "").strip()
            mapped = _map_yl_status(raw_code)
            logger.info("YounLocker poll #%s ref=%s raw_status=%r mapped=%s code_len=%d", o["order_code"], rid, raw_code, mapped, len(code_txt))
            if mapped == "COMPLETED" and o["api_status"] != "COMPLETED":
                yldb.update_order_api_result(o["id"], "COMPLETED", response_code=raw_code, result_text=code_txt)
                completed_cnt += 1
                success = await send_customer_delivery(
                    bot=bot,
                    customer_id=int(o["user_id"]),
                    order_code=str(o["order_code"]),
                    product_name=str(o["service_name"]),
                    api_result=code_txt,
                )
                deliv_status = "DELIVERED" if success else "DELIVERY_FAILED"
                yldb.update_order_delivery_status(o["id"], deliv_status)
                yldb.log_audit(o["user_id"], f"YL_{deliv_status}", o["order_code"], f"ref={rid}")
                adm_kb = (
                    InlineKeyboardMarkup([[InlineKeyboardButton("🔁 Retry Delivery", callback_data=f"yl_adm:retry_del:{o['id']}", style="danger")]])
                    if not success
                    else InlineKeyboardMarkup([[InlineKeyboardButton("📦 Open Order", callback_data=f"yl_adm:ord:{o['id']}", style="primary")]])
                )
                await _notify_admins(
                    bot,
                    f"{'📬' if success else '⚠️'} <b>YounLocker Order #{html.escape(o['order_code'])} — {deliv_status}</b>\n"
                    f"👤 Customer ID: <code>{o['user_id']}</code>\n"
                    f"🛠️ Product: <b>{html.escape(o['service_name'])}</b>\n"
                    f"🔖 Ref: <code>{html.escape(rid)}</code>",
                    adm_kb,
                )
            elif mapped == "REJECTED" and o["api_status"] != "REJECTED":
                yldb.update_order_api_result(o["id"], "REJECTED", response_code=raw_code, result_text=code_txt)
                rejected_cnt += 1
                try:
                    await bot.send_message(
                        chat_id=int(o["user_id"]),
                        text=(
                            f"❌ <b>ការកម្ម៉ង់ YounLocker #{html.escape(str(o['order_code']))} ត្រូវបានបដិសេធ</b>\n\n"
                            f"🛠️ Service: <b>{html.escape(str(o['service_name']))}</b>\n"
                            + (f"ℹ️ Reason: <code>{html.escape(code_txt[:300])}</code>\n\n" if code_txt else "\n")
                            + "💬 សូមទាក់ទង Admin ដើម្បីត្រួតពិនិត្យ ឬដោះស្រាយជូនវិញ។"
                        ),
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
                await _notify_admins(
                    bot,
                    f"❌ <b>YounLocker Order REJECTED #{html.escape(o['order_code'])}</b>\n"
                    f"👤 ID: <code>{o['user_id']}</code> • Ref: <code>{html.escape(rid)}</code>\n"
                    f"Reason: <code>{html.escape(code_txt or 'Rejected by provider')}</code>",
                )
            elif mapped == "IN_PROGRESS":
                if o["api_status"] != "IN_PROGRESS" or o.get("api_response_code") != raw_code or (code_txt and o.get("api_result_text") != code_txt):
                    yldb.update_order_api_result(o["id"], "IN_PROGRESS", response_code=raw_code, result_text=code_txt)
        return len(pending), completed_cnt, rejected_cnt

    # ---------------- ADMIN MANAGEMENT PANEL ----------------
    async def show_admin_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_admin_fn(update.effective_user.id):
            return
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("💰 API Account Balance", callback_data="yl_adm:balance", style="success"),
                    InlineKeyboardButton("🔌 API Connection Status", callback_data="yl_adm:status", style="primary"),
                ],
                [
                    InlineKeyboardButton("🔄 Sync YounLocker Services", callback_data="yl_adm:sync", style="success"),
                    InlineKeyboardButton("📋 View All Services", callback_data="yl_adm:services:0", style="primary"),
                ],
                [
                    InlineKeyboardButton("🔍 Search Services", callback_data="yl_adm:search", style="primary"),
                    InlineKeyboardButton("📦 Imported Services", callback_data="yl_adm:imported:0", style="success"),
                ],
                [
                    InlineKeyboardButton("💵 Manage Selling Prices", callback_data="yl_adm:prices:0", style="primary"),
                    InlineKeyboardButton("⏳ Check Pending Orders", callback_data="yl_adm:check_pending", style="success"),
                ],
                [
                    InlineKeyboardButton("🧾 Import History", callback_data="yl_adm:sync_hist", style="primary"),
                    InlineKeyboardButton("⚠️ Duplicate Detection", callback_data="yl_adm:dupes", style="danger"),
                ],
                [
                    InlineKeyboardButton("📦 All YL Orders", callback_data="yl_adm:orders:ALL:0", style="primary"),
                    InlineKeyboardButton("⚠️ Failed API Orders", callback_data="yl_adm:orders:MANUAL_REVIEW:0", style="danger"),
                ],
                [
                    InlineKeyboardButton("💳 All Payments", callback_data="yl_adm:pays:ALL:0", style="primary"),
                    InlineKeyboardButton("⏳ Pending Payments", callback_data="yl_adm:pays:PENDING:0", style="primary"),
                ],
                [
                    InlineKeyboardButton("✅ Matched / Paid", callback_data="yl_adm:pays:MATCHED:0", style="success"),
                    InlineKeyboardButton("❓ Unmatched Logs", callback_data="yl_adm:unmatched:0", style="danger"),
                ],
                [InlineKeyboardButton("🔙 Back to Admin Panel", callback_data="admin:menu", style="danger")],
            ]
        )
        await _edit_or_send(update, "🌐 <b>YounLocker Management (Admin)</b>\nសូមជ្រើសរើសមុខងារគ្រប់គ្រងខាងក្រោម៖", kb)

    def _append_bulk_controls(rows: list[list[InlineKeyboardButton]], visible_sids: list[str], context: ContextTypes.DEFAULT_TYPE) -> None:
        context.user_data["yl_adm_vis"] = list(visible_sids)
        sel_mode = bool(context.user_data.get("yl_adm_sel_mode"))
        sel_set = set(context.user_data.get("yl_adm_sel") or [])
        if not sel_mode:
            rows.append([InlineKeyboardButton("☑️ Multi-Select (ជ្រើសច្រើន)", callback_data="yl_adm:sel_mode", style="primary")])
            return
        rows.append([
            InlineKeyboardButton("☑️ Select All (Page)", callback_data="yl_adm:sel_all"),
            InlineKeyboardButton("🧹 Clear", callback_data="yl_adm:sel_clr"),
        ])
        n = len(sel_set)
        if n > 0:
            rows.append([
                InlineKeyboardButton(f"📥 Import ({n}) BUY", callback_data="yl_adm:bulk_imp:BUY", style="success"),
                InlineKeyboardButton(f"⏳ Import ({n}) RENT", callback_data="yl_adm:bulk_imp:RENT", style="primary"),
            ])
            rows.append([
                InlineKeyboardButton(f"🔀 Import ({n}) BOTH", callback_data="yl_adm:bulk_imp:BOTH", style="success"),
                InlineKeyboardButton(f"♻️ Restore ({n})", callback_data="yl_adm:bulk_res", style="danger"),
            ])
        rows.append([InlineKeyboardButton("❌ Exit Multi-Select", callback_data="yl_adm:sel_mode", style="danger")])

    async def _render_adm_search_results(update: Update, context: ContextTypes.DEFAULT_TYPE, kw: str) -> None:
        context.user_data["yl_adm_last_ctx"] = ("search", kw)
        svcs = [
            s
            for s in yldb.list_services(enabled_only=False)
            if _kw_match(kw, s.get("service_name", ""), s.get("group_name", ""))
        ]
        sel_mode = bool(context.user_data.get("yl_adm_sel_mode"))
        sel_set = set(context.user_data.get("yl_adm_sel") or [])
        chunk = svcs[:12]
        rows = []
        for s in chunk:
            sid = str(s["service_id"])
            st = "🟢" if s["is_enabled"] else "🔴"
            imp_mark = "📦" if s.get("imported_dest") else "📥"
            if sel_mode:
                chk = "☑️" if sid in sel_set else "⬜"
                rows.append([InlineKeyboardButton(f"{chk} {imp_mark} {s['service_name'][:28]} • {_fmt(s['selling_price'], currency)}", callback_data=f"yl_adm:sel_tog:{sid}")])
            else:
                rows.append([
                    InlineKeyboardButton(_btn_svc_label(s["service_name"], s["selling_price"], currency, st), callback_data=f"yl_adm:stog:{sid}"),
                    InlineKeyboardButton("💵", callback_data=f"yl_adm:setp:{sid}"),
                    InlineKeyboardButton(imp_mark, callback_data=f"yl_adm:imp_pick:{sid}"),
                ])
        _append_bulk_controls(rows, [str(s["service_id"]) for s in chunk], context)
        rows.append([InlineKeyboardButton("🔎 ស្វែងរកផ្សេង", callback_data="yl_adm:search", style="success")])
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu", style="danger")])
        sel_note = f"\n☑️ បានជ្រើស <b>{len(sel_set)}</b> (ចុចដើម្បីជ្រើស/ដក)" if sel_mode else ""
        txt = f"🔎 លទ្ធផល Admin «<b>{html.escape(kw)}</b>» ({len(svcs)}){sel_note}"
        if update.callback_query:
            await _edit_or_send(update, txt, InlineKeyboardMarkup(rows))
        else:
            await update.message.reply_text(txt, reply_markup=InlineKeyboardMarkup(rows), parse_mode="HTML")

    async def _return_to_last_adm_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        last = context.user_data.get("yl_adm_last_ctx")
        if isinstance(last, tuple) and len(last) == 2:
            kind, val = last
            if kind == "search":
                await _render_adm_search_results(update, context, str(val))
                return
            if kind in ("prices", "manage"):
                await show_admin_services(update, context, int(val), mode=kind)
                return
        await show_admin_menu(update, context)

    async def show_admin_services(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0, mode: str = "manage") -> None:
        context.user_data["yl_adm_last_ctx"] = (mode, page)
        svcs = yldb.list_services(enabled_only=False)
        per_page = 8
        total = len(svcs)
        max_page = max(0, (total - 1) // per_page)
        page = max(0, min(page, max_page))
        chunk = svcs[page * per_page : (page + 1) * per_page]
        sel_mode = bool(context.user_data.get("yl_adm_sel_mode")) and mode != "prices"
        sel_set = set(context.user_data.get("yl_adm_sel") or [])
        rows = []
        for s in chunk:
            sid = str(s["service_id"])
            st = "🟢" if s["is_enabled"] else "🔴"
            imp_tag = f"[{s['imported_dest']}] " if s.get("imported_dest") else ""
            if mode == "prices":
                cb = f"yl_adm:setp:{sid}"
                lbl = f"{st} {imp_tag}{s['service_name'][:22]} | {_fmt(s['provider_price'], currency)}->{_fmt(s['selling_price'], currency)}"
                rows.append([InlineKeyboardButton(lbl, callback_data=cb)])
            elif sel_mode:
                chk = "☑️" if sid in sel_set else "⬜"
                imp_mark = "📦" if s.get("imported_dest") else "📥"
                rows.append([InlineKeyboardButton(f"{chk} {imp_mark} {s['service_name'][:28]} ({_fmt(s['selling_price'], currency)})", callback_data=f"yl_adm:sel_tog:{sid}")])
            else:
                cb = f"yl_adm:tog:{sid}:{page}"
                lbl = f"{st} {imp_tag}{s['service_name'][:26]} ({_fmt(s['selling_price'], currency)})"
                imp_mark = "📦" if s.get("imported_dest") else "📥"
                rows.append([
                    InlineKeyboardButton(lbl, callback_data=cb),
                    InlineKeyboardButton(imp_mark, callback_data=f"yl_adm:imp_pick:{sid}"),
                ])
        nav = []
        prefix = "yl_adm:prices" if mode == "prices" else "yl_adm:services"
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️ មុន", callback_data=f"{prefix}:{page - 1}"))
        if page < max_page:
            nav.append(InlineKeyboardButton("បន្ទាប់ ➡️", callback_data=f"{prefix}:{page + 1}"))
        if nav:
            rows.append(nav)
        if mode != "prices":
            _append_bulk_controls(rows, [str(s["service_id"]) for s in chunk], context)
        rows.append([InlineKeyboardButton("🔎 Search Service (Admin)", callback_data="yl_adm:search", style="success")])
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu", style="danger")])
        title = "💵 <b>Set Selling Prices</b> (ចុចលើ Service ដើម្បីកំណត់តម្លៃ ឬ % Profit)" if mode == "prices" else "🛠️ <b>Manage Services</b> (ចុចដើម្បី Enable/Disable)"
        await _edit_or_send(update, f"{title}\nសរុប {total} Services (ទំព័រ {page + 1}/{max_page + 1})៖", InlineKeyboardMarkup(rows))

    async def adm_set_price_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        if not is_admin_fn(update.effective_user.id):
            return ConversationHandler.END
        q = update.callback_query
        sid = q.data.split("yl_adm:setp:", 1)[1]
        s = yldb.get_service(sid)
        if not s:
            await q.answer("⚠️ រកមិនឃើញ Service ទេ", show_alert=True)
            return ConversationHandler.END
        await q.answer()
        context.user_data["yl_price_sid"] = sid
        await _edit_or_send(
            update,
            f"💵 <b>កំណត់តម្លៃលក់៖ {html.escape(s['service_name'])}</b>\n\n"
            f"• API Price: <b>{_fmt(s['provider_price'], currency)}</b>\n"
            f"• Selling Price បច្ចុប្បន្ន: <b>{_fmt(s['selling_price'], currency)}</b>\n\n"
            "សូមវាយបញ្ចូលតម្លៃលក់ថ្មី (ឧ. <code>5.50</code>) ឬភាគរយ Profit (ឧ. <code>+20%</code>)៖",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 បោះបង់", callback_data="yl_adm:back_list", style="danger")]]),
        )
        return YL_ADM_SET_PRICE

    async def adm_set_price_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        if not is_admin_fn(update.effective_user.id):
            return ConversationHandler.END
        sid = str(context.user_data.get("yl_price_sid") or "")
        raw = (update.message.text or "").strip().replace("$", "")
        if raw.endswith("%"):
            try:
                pct = float(raw[:-1].replace("+", "").strip())
            except ValueError:
                await update.message.reply_text("⚠️ សូមវាយភាគរយឱ្យត្រឹមត្រូវ (ឧ. +20%)៖")
                return YL_ADM_SET_PRICE
            new_p = yldb.set_service_margin_pct(sid, pct)
            if new_p is None:
                await update.message.reply_text("⚠️ រកមិនឃើញ Service ទេ។")
                return ConversationHandler.END
            await update.message.reply_text(f"✅ បានកំណត់ Profit +{pct:g}% -> Selling Price: <b>{_fmt(new_p, currency)}</b>", parse_mode="HTML")
        else:
            try:
                val = float(raw)
                if val <= 0:
                    raise ValueError
            except ValueError:
                await update.message.reply_text("⚠️ សូមវាយតម្លៃឱ្យត្រឹមត្រូវ (> 0)៖")
                return YL_ADM_SET_PRICE
            yldb.set_service_price(sid, val)
            await update.message.reply_text(f"✅ បានកំណត់ Selling Price: <b>{_fmt(val, currency)}</b>", parse_mode="HTML")
        context.user_data.pop("yl_price_sid", None)
        await _return_to_last_adm_list(update, context)
        return ConversationHandler.END

    async def show_my_payments(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        uid = update.effective_user.id
        pays = yldb.get_user_payments(uid, limit=15)
        lines = ["💳 <b>YounLocker Payment History</b>\n"]
        if not pays:
            lines.append("<i>អ្នកមិនទាន់មានប្រវត្តិទូទាត់ YounLocker ទេ។</i>")
        else:
            for p in pays:
                st_icon = {"PAID": "✅", "PENDING": "⏳", "EXPIRED": "⌛", "REJECTED": "❌"}.get(p["status"], "ℹ️")
                lines.append(
                    f"{st_icon} <b>#{html.escape(str(p.get('order_code') or '-'))}</b> • "
                    f"<b>{p['amount']} {p['currency']}</b> • <code>{p['status']}</code>\n"
                    f"   🕒 {p['created_at']}" + (f" | TX: <code>{html.escape(str(p['tx_id'])[:18])}</code>" if p.get("tx_id") else "")
                )
        await _edit_or_send(
            update,
            "\n".join(lines),
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl:menu", style="danger")]]),
        )

    async def show_admin_orders(update: Update, context: ContextTypes.DEFAULT_TYPE, status_filter: str = "ALL", page: int = 0) -> None:
        sf = None if status_filter == "ALL" else status_filter
        orders = yldb.list_orders(status_filter=sf, limit=40)
        per_page = 8
        total = len(orders)
        max_page = max(0, (total - 1) // per_page)
        page = max(0, min(page, max_page))
        context.user_data["yl_ord_back_cb"] = f"yl_adm:orders:{status_filter}:{page}"
        chunk = orders[page * per_page : (page + 1) * per_page]
        rows = [
            [
                InlineKeyboardButton(
                    f"#{o['order_code']} • {YL_STATUS_BADGES.get(o['api_status'], o['api_status'])}",
                    callback_data=f"yl_adm:ord:{o['id']}:{status_filter}:{page}",
                )
            ]
            for o in chunk
        ]
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️ មុន", callback_data=f"yl_adm:orders:{status_filter}:{page - 1}"))
        if page < max_page:
            nav.append(InlineKeyboardButton("បន្ទាប់ ➡️", callback_data=f"yl_adm:orders:{status_filter}:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([InlineKeyboardButton("🔎 Search Service (Admin)", callback_data="yl_adm:search", style="success")])
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu", style="danger")])
        await _edit_or_send(update, f"📦 <b>YounLocker Orders ({status_filter})</b> — សរុប {total}៖", InlineKeyboardMarkup(rows))

    async def show_admin_payments(update: Update, context: ContextTypes.DEFAULT_TYPE, status_filter: str = "ALL", page: int = 0) -> None:
        pays = yldb.list_payments(status_filter=status_filter, limit=40)
        per_page = 8
        total = len(pays)
        max_page = max(0, (total - 1) // per_page)
        page = max(0, min(page, max_page))
        chunk = pays[page * per_page : (page + 1) * per_page]
        rows = []
        for p in chunk:
            st_icon = {"PAID": "✅", "PENDING": "⏳", "EXPIRED": "⌛", "REJECTED": "❌"}.get(p["status"], "ℹ️")
            rows.append([
                InlineKeyboardButton(
                    f"{st_icon} #{p.get('order_code') or p['order_id']} • {p['amount']} {p['currency']} ({p['status']})",
                    callback_data=f"yl_adm:pay:{p['md5']}",
                )
            ])
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️ មុន", callback_data=f"yl_adm:pays:{status_filter}:{page - 1}"))
        if page < max_page:
            nav.append(InlineKeyboardButton("បន្ទាប់ ➡️", callback_data=f"yl_adm:pays:{status_filter}:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([InlineKeyboardButton("🔎 Search Service (Admin)", callback_data="yl_adm:search", style="success")])
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu", style="danger")])
        await _edit_or_send(update, f"💳 <b>YounLocker Payments ({status_filter})</b> — សរុប {total}៖", InlineKeyboardMarkup(rows))

    async def show_admin_payment_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, md5: str) -> None:
        p = yldb.get_payment_by_md5(md5)
        if not p:
            await _edit_or_send(update, "⚠️ រកមិនឃើញ Payment ទេ។", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:pays:ALL:0")]]))
            return
        txt = (
            f"💳 <b>Payment Detail #{html.escape(str(p.get('order_code') or p['order_id']))}</b>\n\n"
            f"👤 Customer: {html.escape(str(p.get('customer_name') or p['user_id']))} (ID: <code>{p['user_id']}</code>)\n"
            f"🛠️ Service: <b>{html.escape(str(p.get('service_name') or '-'))}</b>\n"
            f"💵 Amount: <b>{p['amount']} {p['currency']}</b>\n"
            f"📊 Status: <b>{p['status']}</b>\n"
            f"🔑 MD5: <code>{html.escape(md5)}</code>\n"
            f"🧾 TX ID: <code>{html.escape(str(p.get('tx_id') or '-'))}</code>\n"
            f"🔗 Matched By: <code>{html.escape(str(p.get('matched_by') or '-'))}</code>\n"
            f"🕒 Created: <code>{p['created_at']}</code>\n"
            f"⌛ Expires: <code>{p.get('expires_at') or '-'}</code>\n"
            f"✅ Paid At: <code>{p.get('paid_at') or '-'}</code>"
        )
        rows = []
        if p["status"] == "PENDING":
            rows.append([
                InlineKeyboardButton("✅ Manual Verify & Submit", callback_data=f"yl_adm:pay_ok:{md5}", style="success"),
                InlineKeyboardButton("❌ Reject", callback_data=f"yl_adm:pay_no:{md5}", style="danger"),
            ])
        if p.get("order_id"):
            rows.append([InlineKeyboardButton("📦 Open Order", callback_data=f"yl_adm:ord:{p['order_id']}", style="primary")])
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:pays:ALL:0", style="danger")])
        await _edit_or_send(update, txt, InlineKeyboardMarkup(rows))

    async def show_admin_unmatched(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        logs = yldb.list_macrodroid_logs(limit=20)
        lines = ["❓ <b>MacroDroid Matching Logs (Recent 20)</b>\n"]
        if not logs:
            lines.append("<i>មិនទាន់មាន MacroDroid logs ទេ។</i>")
        else:
            for lg in logs:
                lines.append(
                    f"• <b>[{lg['status']}]</b> {lg.get('amount') or '-'} {lg.get('currency')} | "
                    f"Ref: <code>{html.escape(lg.get('tx_ref') or '-')}</code>\n"
                    f"  🕒 {lg['received_at']} — {html.escape((lg.get('raw_body') or '')[:80])}"
                )
        await _edit_or_send(
            update,
            "\n".join(lines),
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu", style="danger")]]),
        )

    async def show_admin_imported_list(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0) -> None:
        imps = yldb.list_imported_services(active_only=False)
        per_page = 8
        total = len(imps)
        max_page = max(0, (total - 1) // per_page)
        page = max(0, min(page, max_page))
        chunk = imps[page * per_page : (page + 1) * per_page]
        rows = []
        for im in chunk:
            st = "🗑️" if not im["is_active"] else ("🙈" if im["is_hidden"] else "✅")
            rows.append([
                InlineKeyboardButton(
                    f"{st} [{im['destination']}] {im['original_name'][:24]} • {_fmt(im['selling_price'], currency)}",
                    callback_data=f"yl_adm:imp_view:{im['id']}",
                )
            ])
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️ មុន", callback_data=f"yl_adm:imported:{page - 1}"))
        if page < max_page:
            nav.append(InlineKeyboardButton("បន្ទាប់ ➡️", callback_data=f"yl_adm:imported:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu", style="danger")])
        await _edit_or_send(update, f"📦 <b>Imported YounLocker Services</b> (សរុប {total})៖", InlineKeyboardMarkup(rows))

    async def show_admin_imported_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, imp_id: int) -> None:
        im = yldb.get_imported_by_id(imp_id)
        if not im:
            await show_admin_imported_list(update, context, 0)
            return
        st_txt = "🗑️ Removed (Original Restored)" if not im["is_active"] else ("🙈 Hidden" if im["is_hidden"] else "✅ Active & Visible")
        txt = (
            f"📦 <b>Imported Service #{im['id']}</b>\n\n"
            f"🛠️ Name: <b>{html.escape(im['original_name'])}</b>\n"
            f"🆔 YL Service ID: <code>{html.escape(im['service_id'])}</code> | Tool ID: <code>{im['tool_id']}</code>\n"
            f"📌 Destination: <b>{im['destination']}</b>\n"
            f"💵 Supplier: <b>{_fmt(im['supplier_price'], currency)}</b> | Selling: <b>{_fmt(im['selling_price'], currency)}</b> | Profit: <b>{_fmt(im['profit'], currency)}</b>\n"
            f"📊 Status: <b>{st_txt}</b>"
        )
        rows = []
        if im["is_active"]:
            rows.append([
                InlineKeyboardButton("👁 Show / Hide", callback_data=f"yl_adm:imp_vis:{imp_id}", style="primary"),
                InlineKeyboardButton("💵 Edit Price", callback_data=f"yl_adm:setp:{im['service_id']}", style="primary"),
            ])
            rows.append([InlineKeyboardButton("🗑️ Remove Import (Restore Original)", callback_data=f"yl_adm:imp_rm:{imp_id}", style="danger")])
        else:
            rows.append([InlineKeyboardButton("♻️ Restore Import", callback_data=f"yl_adm:imp_res:{imp_id}", style="success")])
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់ទៅបញ្ជីមុន", callback_data="yl_adm:back_list", style="primary")])
        rows.append([InlineKeyboardButton("📦 All Imported", callback_data="yl_adm:imported:0")])
        await _edit_or_send(update, txt, InlineKeyboardMarkup(rows))

    async def show_admin_order_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, oid: int) -> None:
        back_cb = str(context.user_data.get("yl_ord_back_cb") or "yl_adm:orders:ALL:0")
        o = yldb.get_order(oid)
        if not o:
            await _edit_or_send(update, "⚠️ រកមិនឃើញ Order ទេ។", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data=back_cb, style="danger")]]))
            return
        badge = YL_STATUS_BADGES.get(o["api_status"], o["api_status"])
        txt = (
            f"📦 <b>YounLocker Order #{html.escape(o['order_code'])}</b>\n"
            f"👤 Customer: {html.escape(str(o.get('customer_name') or o['user_id']))} (ID: <code>{o['user_id']}</code>)\n"
            f"🛠️ Service: <b>{html.escape(o['service_name'])}</b>\n"
            f"💵 Paid: <b>{_fmt(o['amount_paid'], currency)}</b> ({o['payment_status']})\n"
            f"📊 API Status: <b>{badge}</b>" + (f" (<code>{html.escape(o['api_response_code'])}</code>)" if o.get("api_response_code") else "") + "\n"
            f"📬 Delivery: <b>{html.escape(str(o.get('delivery_status') or 'PENDING'))}</b>\n"
            f"🔖 Ref ID: <code>{html.escape(o.get('api_reference_id') or '-')}</code>\n"
            f"📝 Custom Fields: <code>{html.escape(o.get('custom_fields_json') or '{}')}</code>\n"
            + (f"\n📄 API Result/Error:\n<code>{html.escape(o['api_result_text'])}</code>" if o.get("api_result_text") else "")
        )
        rows = []
        if o["api_status"] == "MANUAL_REVIEW" and o["payment_status"] == "PAID" and not o.get("api_reference_id"):
            rows.append([InlineKeyboardButton("🚀 Submit to YounLocker Now", callback_data=f"yl_adm:submit:{oid}", style="success")])
        if o["api_status"] == "COMPLETED" and str(o.get("delivery_status") or "") != "DELIVERED":
            rows.append([InlineKeyboardButton("🔁 Retry Customer Delivery", callback_data=f"yl_adm:retry_del:{oid}", style="danger")])
        if o.get("api_reference_id") and o["api_status"] in ("SUBMITTED", "IN_PROGRESS"):
            rows.append([InlineKeyboardButton("🔄 Check Status", callback_data=f"yl_adm:chk_one:{oid}", style="primary")])
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data=back_cb, style="danger")])
        await _edit_or_send(update, txt, InlineKeyboardMarkup(rows))

    # ---------------- CALLBACK ROUTER ----------------
    async def yl_callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        q = update.callback_query
        data = q.data or ""
        uid = update.effective_user.id

        if data.startswith("yl_adm:") and not is_admin_fn(uid):
            await q.answer("⛔ Admin Only!", show_alert=True)
            return

        if data == "yl:menu":
            await q.answer()
            await show_customer_menu(update, context, 0)
        elif data == "yl:back_list":
            await q.answer()
            await _return_to_last_pub_list(update, context)
        elif data.startswith("yl:all:"):
            await q.answer()
            await show_customer_menu(update, context, int(data.rsplit(":", 1)[1]))
        elif data.startswith("yl:grp:"):
            await q.answer()
            _, _, gi, pg = data.split(":", 3)
            await show_group_services(update, context, int(gi), int(pg))
        elif data.startswith("yl:svc:"):
            await q.answer()
            await show_service_detail(update, context, data.split("yl:svc:", 1)[1])
        elif data == "yl:confirm_pay":
            await yl_confirm_pay(update, context)
        elif data == "yl:cf_cancel":
            await q.answer()
            context.user_data.pop("yl_draft", None)
            await show_customer_menu(update, context, 0)
        elif data.startswith("yl:check_pay:"):
            await yl_check_payment(update, context, data.split("yl:check_pay:", 1)[1])
        elif data.startswith("yl:my_orders:"):
            await q.answer()
            await show_my_orders(update, context)
        elif data.startswith("yl:my_payments:"):
            await q.answer()
            await show_my_payments(update, context)
        elif data.startswith("yl:ord:"):
            await q.answer()
            await show_customer_order_detail(update, context, int(data.split("yl:ord:", 1)[1]))
        elif data.startswith("yl:chk_ord:"):
            oid = int(data.split("yl:chk_ord:", 1)[1])
            o = yldb.get_order(oid)
            if o and int(o["user_id"]) == int(uid) and o.get("api_reference_id"):
                await _sync_pending_orders(context.bot, [o["api_reference_id"]])
            await q.answer("🔄 បានពិនិត្យរួចរាល់!")
            await show_customer_order_detail(update, context, oid)
        elif data == "yl_adm:menu":
            await q.answer()
            await show_admin_menu(update, context)
        elif data == "yl_adm:status":
            await q.answer()
            cfg = ylapi.is_configured()
            if not cfg:
                await _edit_or_send(update, "🔌 <b>API Connection Status</b>\n\n🔴 Missing <code>YOUNLOCKER_API_URL</code>, <code>YOUNLOCKER_API_USERNAME</code>, or <code>YOUNLOCKER_API_KEY</code> in Environment Variables.", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu")]]))
                return
            res = await asyncio.to_thread(ylapi.account_info)
            st_txt = "🟢 Connected & Authenticated" if res.get("ok") else f"🔴 Error: {html.escape(str(res.get('error')))}"
            await _edit_or_send(update, f"🔌 <b>API Connection Status</b>\n\n{st_txt}", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu")]]))
        elif data == "yl_adm:balance":
            await q.answer()
            res = await asyncio.to_thread(ylapi.account_info)
            if not res.get("ok"):
                await _edit_or_send(update, f"⚠️ Error: <code>{html.escape(str(res.get('error')))}</code>", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu")]]))
                return
            info = res.get("info") or {}
            credit = info.get("credit") or info.get("Credit") or info.get("CREDIT") or "N/A"
            mail = info.get("mail") or info.get("email") or "-"
            await _edit_or_send(
                update,
                f"💰 <b>YounLocker API Account</b>\n\n• Account: <code>{html.escape(str(mail))}</code>\n• Balance: <b>{html.escape(str(credit))}</b>",
                InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu")]]),
            )
        elif data == "yl_adm:sync":
            await q.answer("⏳ កំពុង Sync Services...")
            res = await asyncio.to_thread(ylapi.imei_service_list)
            if not res.get("ok"):
                await _edit_or_send(update, f"⚠️ Sync Failed: <code>{html.escape(str(res.get('error')))}</code>", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu")]]))
                return
            added, updated, unavail = yldb.sync_services(res.get("services") or [], synced_by=f"admin:{uid}")
            unav_txt = f"\n⚠️ បាត់ពី Provider (Unavailable): <b>{len(unavail)}</b>" if unavail else ""
            await _edit_or_send(
                update,
                f"✅ <b>Sync Services រួចរាល់!</b>\n\n• បន្ថែមថ្មី៖ <b>{added}</b>\n• ធ្វើបច្ចុប្បន្នភាព៖ <b>{updated}</b>{unav_txt}\n<i>(តម្លៃលក់ដែល Admin បានកំណត់មិនត្រូវបានប្តូរទេ)</i>",
                InlineKeyboardMarkup([[InlineKeyboardButton("🛠️ View All Services", callback_data="yl_adm:services:0", style="primary")], [InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu")]]),
            )
        elif data.startswith("yl_adm:imp_pick:"):
            sid = data.split("yl_adm:imp_pick:", 1)[1]
            s = yldb.get_service(sid)
            if not s:
                await q.answer("⚠️ Service not found", show_alert=True)
                return
            await q.answer()
            imp = yldb.get_imported_by_service_id(sid)
            is_imp = bool(imp and int(imp.get("is_active") or 0) == 1)
            rows = [
                [InlineKeyboardButton("📥 Import to BUY", callback_data=f"yl_adm:imp_do:{sid}:BUY", style="success")],
                [InlineKeyboardButton("⏳ Import to RENT", callback_data=f"yl_adm:imp_do:{sid}:RENT", style="primary")],
                [InlineKeyboardButton("🔀 Import to BOTH", callback_data=f"yl_adm:imp_do:{sid}:BOTH", style="success")],
            ]
            if is_imp:
                rows.append([InlineKeyboardButton("♻️ Restore to Source (ដកចេញពី Buy/Rent)", callback_data=f"yl_adm:imp_unimp:{imp['id']}", style="danger")])
            rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:back_list", style="danger")])
            imp_line = f"📦 Status: <b>Imported ({html.escape(str(imp.get('destination') or ''))})</b>\n" if is_imp else ""
            await _edit_or_send(
                update,
                f"📥 <b>Smart Import YounLocker Service</b>\n\n"
                f"🛠️ Service: <b>{html.escape(s['service_name'])}</b>\n"
                f"📂 Group: <b>{html.escape(s['group_name'])}</b>\n"
                f"{imp_line}"
                f"💵 Supplier Price: <b>{_fmt(s['provider_price'], currency)}</b> | Selling: <b>{_fmt(s['selling_price'], currency)}</b>\n\n"
                "👇 ជ្រើសរើសកន្លែងដែលត្រូវនាំចូល (ឬ Restore ទៅ Source ដើមវិញ)៖",
                InlineKeyboardMarkup(rows),
            )
        elif data == "yl_adm:sel_mode":
            context.user_data["yl_adm_sel_mode"] = not bool(context.user_data.get("yl_adm_sel_mode"))
            await q.answer("☑️ Multi-Select ON" if context.user_data["yl_adm_sel_mode"] else "❌ Multi-Select OFF")
            await _return_to_last_adm_list(update, context)
        elif data.startswith("yl_adm:sel_tog:"):
            sid = data.split("yl_adm:sel_tog:", 1)[1]
            sel = set(context.user_data.get("yl_adm_sel") or [])
            if sid in sel:
                sel.remove(sid)
            else:
                sel.add(sid)
            context.user_data["yl_adm_sel"] = list(sel)
            await q.answer(f"☑️ Selected: {len(sel)}")
            await _return_to_last_adm_list(update, context)
        elif data == "yl_adm:sel_all":
            sel = set(context.user_data.get("yl_adm_sel") or [])
            for vs in (context.user_data.get("yl_adm_vis") or []):
                sel.add(str(vs))
            context.user_data["yl_adm_sel"] = list(sel)
            await q.answer(f"☑️ Selected: {len(sel)}")
            await _return_to_last_adm_list(update, context)
        elif data == "yl_adm:sel_clr":
            context.user_data["yl_adm_sel"] = []
            await q.answer("🧹 Cleared")
            await _return_to_last_adm_list(update, context)
        elif data.startswith("yl_adm:bulk_imp:"):
            dest = data.rsplit(":", 1)[1]
            sel = list(context.user_data.get("yl_adm_sel") or [])
            cnt = 0
            for sid in sel:
                if yldb.import_service(str(sid), dest, admin_id=uid):
                    cnt += 1
            context.user_data["yl_adm_sel"] = []
            await q.answer(f"✅ Imported {cnt} services to {dest}!", show_alert=True)
            await _return_to_last_adm_list(update, context)
        elif data == "yl_adm:bulk_res":
            sel = list(context.user_data.get("yl_adm_sel") or [])
            cnt = 0
            for sid in sel:
                imp = yldb.get_imported_by_service_id(str(sid))
                if imp and int(imp.get("is_active") or 0) == 1:
                    if yldb.remove_imported_service(int(imp["id"])):
                        cnt += 1
            context.user_data["yl_adm_sel"] = []
            await q.answer(f"♻️ Restored {cnt} services to original Source!", show_alert=True)
            await _return_to_last_adm_list(update, context)
        elif data.startswith("yl_adm:imp_unimp:"):
            imp_id = int(data.rsplit(":", 1)[1])
            yldb.remove_imported_service(imp_id)
            await q.answer("♻️ Restored to original Source!", show_alert=True)
            await _return_to_last_adm_list(update, context)
        elif data.startswith("yl_adm:imp_do:"):
            _, _, sid, dest = data.split(":", 3)
            imp = yldb.import_service(sid, dest, admin_id=uid)
            if not imp:
                await q.answer("⚠️ Import failed", show_alert=True)
                return
            await q.answer(f"✅ Imported to {dest}!", show_alert=True)
            await _return_to_last_adm_list(update, context)
        elif data.startswith("yl_adm:imported:"):
            await q.answer()
            await show_admin_imported_list(update, context, int(data.rsplit(":", 1)[1]))
        elif data.startswith("yl_adm:imp_view:"):
            await q.answer()
            await show_admin_imported_detail(update, context, int(data.rsplit(":", 1)[1]))
        elif data.startswith("yl_adm:imp_vis:"):
            imp_id = int(data.rsplit(":", 1)[1])
            hid = yldb.toggle_imported_visibility(imp_id)
            await q.answer("🙈 Hidden from customers" if hid else "👁 Visible to customers")
            await show_admin_imported_detail(update, context, imp_id)
        elif data.startswith("yl_adm:imp_rm:"):
            imp_id = int(data.rsplit(":", 1)[1])
            yldb.remove_imported_service(imp_id)
            await q.answer("🗑️ Removed Import (Original restored!)")
            await show_admin_imported_detail(update, context, imp_id)
        elif data.startswith("yl_adm:imp_res:"):
            imp_id = int(data.rsplit(":", 1)[1])
            yldb.restore_imported_service(imp_id)
            await q.answer("♻️ Restored Import!")
            await show_admin_imported_detail(update, context, imp_id)
        elif data == "yl_adm:sync_hist":
            await q.answer()
            hist = yldb.list_sync_history(limit=15)
            imps = yldb.list_imported_services(active_only=False)
            lines = ["🧾 <b>Import & Sync History</b>\n"]
            for h in hist[:8]:
                lines.append(f"• {h['created_at']} (+{h['added_count']} / ~{h['updated_count']} / ⚠️{h['unavailable_count']})")
            lines.append(f"\n📦 <b>Imported Records ({len(imps)}):</b>")
            for im in imps[:10]:
                st = "✅" if im["is_active"] else "🗑️Removed"
                lines.append(f"• {st} [{im['destination']}] {html.escape(im['original_name'][:28])} (YL:{im['service_id']} -> Tool:{im['tool_id']})")
            await _edit_or_send(update, "\n".join(lines), InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu", style="danger")]]))
        elif data == "yl_adm:dupes":
            await q.answer()
            dupes = yldb.detect_possible_duplicates()
            lines = [f"⚠️ <b>Duplicate Detection ({len(dupes)} found)</b>\n"]
            if not dupes:
                lines.append("✅ គ្មានឈ្មោះស្ទួនទេ។")
            else:
                for d in dupes[:15]:
                    lines.append(f"• <b>{html.escape(d['name'])}</b> → <code>{', '.join(d['ids'])}</code>")
            await _edit_or_send(update, "\n".join(lines), InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu", style="danger")]]))
        elif data.startswith("yl_adm:services:"):
            await q.answer()
            await show_admin_services(update, context, int(data.rsplit(":", 1)[1]), mode="manage")
        elif data.startswith("yl_adm:prices:"):
            await q.answer()
            await show_admin_services(update, context, int(data.rsplit(":", 1)[1]), mode="prices")
        elif data == "yl_adm:back_list":
            await q.answer()
            await _return_to_last_adm_list(update, context)
        elif data.startswith("yl_adm:stog:"):
            sid = data.split("yl_adm:stog:", 1)[1]
            nxt = yldb.toggle_service(sid)
            await q.answer("✅ Enabled" if nxt else "🔴 Disabled")
            await _return_to_last_adm_list(update, context)
        elif data.startswith("yl_adm:tog:"):
            _, _, sid, pg = data.split(":", 3)
            nxt = yldb.toggle_service(sid)
            await q.answer("✅ Enabled" if nxt else "🔴 Disabled")
            await show_admin_services(update, context, int(pg), mode="manage")
        elif data.startswith("yl_adm:orders:"):
            await q.answer()
            rest = data.split("yl_adm:orders:", 1)[1]
            if ":" in rest:
                sf, pg = rest.split(":", 1)
                await show_admin_orders(update, context, sf, int(pg))
            else:
                await show_admin_orders(update, context, "ALL", int(rest))
        elif data.startswith("yl_adm:pays:"):
            await q.answer()
            _, _, sf, pg = data.split(":", 3)
            await show_admin_payments(update, context, sf, int(pg))
        elif data.startswith("yl_adm:pay:"):
            await q.answer()
            await show_admin_payment_detail(update, context, data.split("yl_adm:pay:", 1)[1])
        elif data.startswith("yl_adm:unmatched:"):
            await q.answer()
            await show_admin_unmatched(update, context)
        elif data.startswith("yl_adm:pay_ok:"):
            md5 = data.split("yl_adm:pay_ok:", 1)[1]
            claimed, ord_row = yldb.claim_paid_order(md5, f"ADM:{uid}", matched_by=f"ADMIN:{uid}")
            if not claimed or not ord_row:
                await q.answer("⚠️ វិក្កយបត្រនេះត្រូវបានដោះស្រាយ ឬផុតកំណត់រួចហើយ!", show_alert=True)
                return
            await q.answer("✅ បានបញ្ជាក់ការទូទាត់! កំពុងបញ្ជូនទៅ YounLocker...", show_alert=False)
            yldb.log_audit(uid, "YL_ADMIN_MANUAL_VERIFY", ord_row["order_code"], f"md5={md5}")
            await _submit_younlocker_order(context.bot, ord_row, chat_to_notify=ord_row["user_id"])
            await show_admin_payment_detail(update, context, md5)
        elif data.startswith("yl_adm:pay_no:"):
            md5 = data.split("yl_adm:pay_no:", 1)[1]
            ok = yldb.reject_payment(md5, uid, "Rejected manually by Admin")
            if not ok:
                await q.answer("⚠️ មិនអាច Reject បានទេ (ប្រហែលជាដោះស្រាយរួចហើយ)!", show_alert=True)
                return
            p = yldb.get_payment_by_md5(md5)
            yldb.log_audit(uid, "YL_ADMIN_MANUAL_REJECT", str((p or {}).get("order_code") or md5), f"md5={md5}")
            if p and p.get("user_id"):
                try:
                    await context.bot.send_message(
                        chat_id=int(p["user_id"]),
                        text=f"❌ <b>ការទូទាត់សម្រាប់ Order #{html.escape(str(p.get('order_code') or md5))} ត្រូវបានបដិសេធដោយ Admin។</b>",
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
            await q.answer("❌ Rejected!")
            await show_admin_payment_detail(update, context, md5)
        elif data.startswith("yl_adm:ord:"):
            await q.answer()
            parts = data.split(":")
            oid = int(parts[2])
            if len(parts) >= 5 and parts[4].isdigit():
                context.user_data["yl_ord_back_cb"] = f"yl_adm:orders:{parts[3]}:{int(parts[4])}"
            await show_admin_order_detail(update, context, oid)
        elif data.startswith("yl_adm:submit:"):
            oid = int(data.rsplit(":", 1)[1])
            lock_key = (0, f"yl_adm_sub:{oid}")
            if lock_key in _YL_IN_FLIGHT:
                await q.answer("⏳ កំពុងបញ្ជូនទៅ YounLocker...", show_alert=True)
                return
            _YL_IN_FLIGHT.add(lock_key)
            try:
                o = yldb.get_order(oid)
                if not o or o["api_status"] != "MANUAL_REVIEW" or o.get("api_reference_id"):
                    await q.answer("⚠️ Order នេះមិនអាច Submit ម្តងទៀតបានទេ!", show_alert=True)
                    return
                await q.answer("🚀 កំពុងបញ្ជូន...")
                await _submit_younlocker_order(context.bot, o, chat_to_notify=o["user_id"])
                await show_admin_order_detail(update, context, oid)
            finally:
                _YL_IN_FLIGHT.discard(lock_key)
        elif data.startswith("yl_adm:chk_one:"):
            oid = int(data.rsplit(":", 1)[1])
            o = yldb.get_order(oid)
            dbg_msg = "🔄 Checked!"
            if o and o.get("api_reference_id"):
                rid = str(o["api_reference_id"])
                _, comp_c, rej_c = await _sync_pending_orders(context.bot, [rid])
                o_after = yldb.get_order(oid)
                if comp_c:
                    dbg_msg = "✅ Order Completed & Delivered!"
                elif rej_c:
                    dbg_msg = "❌ Order Rejected by YounLocker!"
                elif o_after:
                    dbg_msg = f"ℹ️ Status: {o_after['api_status']}" + (f" ({o_after.get('api_response_code')})" if o_after.get("api_response_code") else "")
            await q.answer(dbg_msg, show_alert=True)
            await show_admin_order_detail(update, context, oid)
        elif data.startswith("yl_adm:retry_del:"):
            oid = int(data.rsplit(":", 1)[1])
            o = yldb.get_order(oid)
            if not o or o["api_status"] != "COMPLETED":
                await q.answer("⚠️ Order នេះមិនទាន់ COMPLETED ទេ!", show_alert=True)
                return
            success = await send_customer_delivery(
                bot=context.bot,
                customer_id=int(o["user_id"]),
                order_code=str(o["order_code"]),
                product_name=str(o["service_name"]),
                api_result=str(o.get("api_result_text") or ""),
            )
            deliv_status = "DELIVERED" if success else "DELIVERY_FAILED"
            yldb.update_order_delivery_status(oid, deliv_status)
            yldb.log_audit(uid, f"YL_RETRY_{deliv_status}", o["order_code"], f"by={uid}")
            await q.answer("✅ Delivered!" if success else "⚠️ Delivery Failed!", show_alert=True)
            await show_admin_order_detail(update, context, oid)
        elif data == "yl_adm:check_pending":
            await q.answer("⏳ កំពុងពិនិត្យ Pending Orders...")
            tot, comp, rej = await _sync_pending_orders(context.bot)
            await _edit_or_send(
                update,
                f"⏳ <b>Check Pending Orders រួចរាល់!</b>\n\n• ពិនិត្យសរុប៖ <b>{tot}</b>\n• ✅ Completed៖ <b>{comp}</b>\n• ❌ Rejected៖ <b>{rej}</b>",
                InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu")]]),
            )

    async def yl_pub_search_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        await q.answer()
        await _edit_or_send(
            update,
            "🔎 <b>ស្វែងរកសេវាកម្ម Instant Source</b>\n\nសូមវាយបញ្ចូលឈ្មោះផលិតផល (ឧ. <code>UnlockTool</code>, <code>Android</code>, <code>EFT</code>)៖",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl:back_list", style="danger")]]),
        )
        return YL_PUB_SEARCH

    async def yl_pub_search_run(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        kw = (update.message.text or "").strip().lower()
        await _render_pub_search_results(update, context, kw)
        return ConversationHandler.END

    async def yl_adm_search_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        if not is_admin_fn(update.effective_user.id):
            return ConversationHandler.END
        q = update.callback_query
        await q.answer()
        await _edit_or_send(
            update,
            "🔎 <b>ស្វែងរក Service (Admin)</b>\n\nសូមវាយបញ្ចូលឈ្មោះ Service ដើម្បី Enable/Disable ឬកំណត់តម្លៃ៖",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:back_list", style="danger")]]),
        )
        return YL_ADM_SEARCH

    async def yl_adm_search_run(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        if not is_admin_fn(update.effective_user.id):
            return ConversationHandler.END
        kw = (update.message.text or "").strip().lower()
        await _render_adm_search_results(update, context, kw)
        return ConversationHandler.END

    async def yl_end_conv_and_route(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data.pop("yl_price_sid", None)
        context.user_data.pop("yl_draft", None)
        await yl_callback_router(update, context)
        return ConversationHandler.END

    async def yl_cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data.pop("yl_price_sid", None)
        context.user_data.pop("yl_draft", None)
        if update.message:
            await update.message.reply_text("✅ បានបោះបង់។")
        return ConversationHandler.END

    app.bot_data["_yl_callback_router"] = yl_callback_router
    app.add_handler(
        ConversationHandler(
            entry_points=[
                CallbackQueryHandler(yl_order_start, pattern="^yl:order:"),
                CallbackQueryHandler(yl_pub_search_start, pattern="^yl:search$"),
            ],
            states={
                YL_CUSTOM_INPUT: [
                    CallbackQueryHandler(yl_custom_skip, pattern="^yl:cf_skip$"),
                    MessageHandler(filters.TEXT & ~filters.COMMAND, yl_custom_input_txt),
                ],
                YL_PUB_SEARCH: [MessageHandler(filters.TEXT & ~filters.COMMAND, yl_pub_search_run)],
            },
            fallbacks=[
                CommandHandler("cancel", yl_cmd_cancel),
                CallbackQueryHandler(yl_custom_cancel, pattern="^yl:cf_cancel$"),
                CallbackQueryHandler(yl_end_conv_and_route, pattern="^yl:"),
            ],
            allow_reentry=True,
        )
    )
    app.add_handler(
        ConversationHandler(
            entry_points=[
                CallbackQueryHandler(adm_set_price_start, pattern="^yl_adm:setp:"),
                CallbackQueryHandler(yl_adm_search_start, pattern="^yl_adm:search$"),
            ],
            states={
                YL_ADM_SET_PRICE: [MessageHandler(filters.TEXT & ~filters.COMMAND, adm_set_price_save)],
                YL_ADM_SEARCH: [MessageHandler(filters.TEXT & ~filters.COMMAND, yl_adm_search_run)],
            },
            fallbacks=[
                CommandHandler("cancel", yl_cmd_cancel),
                CallbackQueryHandler(yl_end_conv_and_route, pattern="^yl_adm:"),
            ],
            allow_reentry=True,
        )
    )
    app.add_handler(CallbackQueryHandler(yl_callback_router, pattern="^(yl:|yl_adm:)"))

    def _sync_imported_br_orders_sync(bot_token: str) -> None:
        import buy_rent_db as brdb
        br_pending = brdb.list_pending_provider_br_orders()
        if not br_pending:
            return
        ids = [str(o["api_reference_id"]) for o in br_pending if o.get("api_reference_id")]
        if not ids:
            return
        res = ylapi.get_imei_order_bulk(ids)
        if not res.get("ok"):
            return
        statuses = res.get("statuses") or {}
        for bo in br_pending:
            rid = str(bo.get("api_reference_id") or "")
            st_obj = statuses.get(rid)
            if not isinstance(st_obj, dict):
                continue
            raw_code = str(st_obj.get("STATUS") or st_obj.get("status") or "").strip()
            code_txt = str(st_obj.get("CODE") or st_obj.get("code") or st_obj.get("REPLY") or st_obj.get("reply") or "").strip()
            mapped = _map_yl_status(raw_code)
            if mapped == "COMPLETED":
                brdb.save_order_delivery(bo["id"], login_instructions=code_txt, delivered_by=0)
                brdb.update_br_order_status(bo["id"], "COMPLETED", changed_by=0, note=f"YounLocker Ref {rid} Completed")
                sent_ok = _send_tg_sync(
                    bot_token,
                    int(bo["user_id"]),
                    f"✅ <b>YounLocker Order Completed!</b>\n\n"
                    f"🧾 Order: <b>#{html.escape(str(bo['order_code']))}</b>\n"
                    f"🛠️ Product: <b>{html.escape(str(bo['tool_name']))}</b>\n"
                    f"🎁 Result:\n<code>{html.escape(code_txt or 'Completed')}</code>",
                )
                if not sent_ok:
                    for aid in admin_ids:
                        _send_tg_sync(
                            bot_token,
                            aid,
                            f"⚠️ <b>Imported YL Delivery Failed #{html.escape(str(bo['order_code']))}</b>\n"
                            f"👤 ID: <code>{bo['user_id']}</code> • Ref: <code>{html.escape(rid)}</code>",
                            {"inline_keyboard": [[{"text": "📦 Open Order", "callback_data": f"br_adm:ord_view:{bo['id']}"}]]},
                        )
            elif mapped == "REJECTED":
                brdb.update_br_order_status(bo["id"], "CANCELLED", changed_by=0, note=f"YounLocker Rejected: {code_txt}")
                _send_tg_sync(
                    bot_token,
                    int(bo["user_id"]),
                    f"❌ <b>ការកម្ម៉ង់ #{html.escape(str(bo['order_code']))} ត្រូវបានបដិសេធដោយប្រព័ន្ធមេ</b>\n\n"
                    f"🛠️ Product: <b>{html.escape(str(bo['tool_name']))}</b>\n"
                    + (f"ℹ️ Reason: <code>{html.escape(code_txt[:300])}</code>\n\n" if code_txt else "\n")
                    + "💬 សូមទាក់ទង Admin ដើម្បីត្រួតពិនិត្យ ឬសង Credit វិញ។",
                )
                for aid in admin_ids:
                    _send_tg_sync(
                        bot_token,
                        aid,
                        f"❌ <b>Imported YL Order REJECTED #{html.escape(str(bo['order_code']))}</b>\nRef: <code>{html.escape(rid)}</code>\n<code>{html.escape(code_txt or 'Rejected by provider')}</code>",
                        {"inline_keyboard": [[{"text": "📦 Open Order", "callback_data": f"br_adm:ord_view:{bo['id']}"}]]},
                    )

    async def _yl_auto_poll_job(context: ContextTypes.DEFAULT_TYPE) -> None:
        try:
            if yldb.list_pending_api_orders():
                await _sync_pending_orders(context.bot)
            await asyncio.to_thread(_sync_imported_br_orders_sync, getattr(context.bot, "token", "") or os.getenv("BOT_TOKEN", ""))
        except Exception as exc:
            logger.warning("YounLocker auto-poll error: %s", exc)

    if getattr(app, "job_queue", None) is not None:
        app.job_queue.run_repeating(_yl_auto_poll_job, interval=60, first=20, name="yl_auto_poll")
    else:
        def _yl_thread_poller() -> None:
            tok = getattr(app.bot, "token", "") or os.getenv("BOT_TOKEN", "")
            time.sleep(15)
            while True:
                try:
                    _sync_imported_br_orders_sync(tok)
                    pending = yldb.list_pending_api_orders()
                    if pending:
                        ids = [str(o["api_reference_id"]) for o in pending if o.get("api_reference_id")]
                        if ids:
                            res = ylapi.get_imei_order_bulk(ids)
                            if res.get("ok"):
                                statuses = res.get("statuses") or {}
                                for o in pending:
                                    rid = str(o.get("api_reference_id") or "")
                                    st_obj = statuses.get(rid)
                                    if not isinstance(st_obj, dict):
                                        continue
                                    raw_code = str(st_obj.get("STATUS") or st_obj.get("status") or "").strip()
                                    code_txt = str(st_obj.get("CODE") or st_obj.get("code") or st_obj.get("REPLY") or st_obj.get("reply") or "").strip()
                                    mapped = _map_yl_status(raw_code)
                                    if mapped == "COMPLETED" and o["api_status"] != "COMPLETED":
                                        yldb.update_order_api_result(o["id"], "COMPLETED", response_code=raw_code, result_text=code_txt)
                                        sent_ok = _send_tg_sync(
                                            tok,
                                            int(o["user_id"]),
                                            f"✅ <b>YounLocker Order Completed!</b>\n\n"
                                            f"🧾 Order: <b>#{html.escape(str(o['order_code']))}</b>\n"
                                            f"🛠️ Product: <b>{html.escape(str(o['service_name']))}</b>\n"
                                            f"🎁 Result:\n<code>{html.escape(code_txt or 'Completed')}</code>",
                                        )
                                        deliv_status = "DELIVERED" if sent_ok else "DELIVERY_FAILED"
                                        yldb.update_order_delivery_status(o["id"], deliv_status)
                                        yldb.log_audit(o["user_id"], f"YL_{deliv_status}", o["order_code"], f"ref={rid}")
                                        adm_kb = (
                                            {"inline_keyboard": [[{"text": "🔁 Retry Delivery", "callback_data": f"yl_adm:retry_del:{o['id']}"}]]}
                                            if not sent_ok
                                            else {"inline_keyboard": [[{"text": "📦 Open Order", "callback_data": f"yl_adm:ord:{o['id']}"}]]}
                                        )
                                        for aid in admin_ids:
                                            _send_tg_sync(
                                                tok,
                                                aid,
                                                f"{'📬' if sent_ok else '⚠️'} <b>YounLocker Order #{html.escape(str(o['order_code']))} — {deliv_status}</b>\n"
                                                f"👤 Customer ID: <code>{o['user_id']}</code>\n"
                                                f"🛠️ Product: <b>{html.escape(str(o['service_name']))}</b>\n"
                                                f"🔖 Ref: <code>{html.escape(rid)}</code>",
                                                adm_kb,
                                            )
                                    elif mapped == "REJECTED" and o["api_status"] != "REJECTED":
                                        yldb.update_order_api_result(o["id"], "REJECTED", response_code=raw_code, result_text=code_txt)
                                        _send_tg_sync(
                                            tok,
                                            int(o["user_id"]),
                                            f"❌ <b>ការកម្ម៉ង់ YounLocker #{html.escape(str(o['order_code']))} ត្រូវបានបដិសេធ</b>\n\n"
                                            f"🛠️ Service: <b>{html.escape(str(o['service_name']))}</b>\n"
                                            + (f"ℹ️ Reason: <code>{html.escape(code_txt[:300])}</code>\n\n" if code_txt else "\n")
                                            + "💬 សូមទាក់ទង Admin ដើម្បីត្រួតពិនិត្យ ឬដោះស្រាយជូនវិញ។",
                                        )
                                        for aid in admin_ids:
                                            _send_tg_sync(
                                                tok,
                                                aid,
                                                f"❌ <b>YounLocker Order REJECTED #{html.escape(str(o['order_code']))}</b>\n"
                                                f"👤 ID: <code>{o['user_id']}</code> • Ref: <code>{html.escape(rid)}</code>\n"
                                                f"Reason: <code>{html.escape(code_txt or 'Rejected by provider')}</code>",
                                            )
                                    elif mapped == "IN_PROGRESS" and o["api_status"] != "IN_PROGRESS":
                                        yldb.update_order_api_result(o["id"], "IN_PROGRESS", response_code=raw_code, result_text=code_txt)
                except Exception as exc:
                    logger.warning("YounLocker thread poller error: %s", exc)
                time.sleep(20)

        threading.Thread(target=_yl_thread_poller, daemon=True, name="yl_thread_poller").start()
        logger.info("Started YounLocker background thread poller (every 20s)")
