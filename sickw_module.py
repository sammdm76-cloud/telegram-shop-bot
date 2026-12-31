"""SICKW Check IMEI / Serial module: Admin Panel + Sync Check Execution."""
from __future__ import annotations

import html
import json
import logging
import re
import threading
import urllib.request
from typing import Any, Callable

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import CallbackQueryHandler, ContextTypes

import db
import sickw_api
import sickw_db

logger = logging.getLogger(__name__)


def _send_tg_message(bot_token: str, chat_id: int, text: str) -> None:
    if not bot_token or not chat_id:
        return
    try:
        payload = json.dumps(
            {
                "chat_id": int(chat_id),
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
    except Exception as exc:
        logger.debug("SICKW TG notify failed: %s", exc)


def perform_imei_check_sync(
    user_id: int,
    username: str,
    service_id: str,
    imei: str,
    bot_token: str = "",
    currency: str = "$",
) -> dict[str, Any]:
    """Deduct user wallet credit, run SICKW IMEI check, refund on failure."""
    if not sickw_api.is_configured():
        return {"ok": False, "error": "SICKW API មិនទាន់បានកំណត់នៅលើ Server ទេ"}

    clean_imei = re.sub(r"\s+", "", str(imei or "").strip())
    if not clean_imei or len(clean_imei) < 5 or len(clean_imei) > 50:
        return {"ok": False, "error": "សូមបញ្ចូល IMEI ឬ Serial ឲ្យបានត្រឹមត្រូវ"}

    svc = sickw_db.get_service(service_id)
    if not svc or int(svc.get("enabled") or 0) != 1:
        return {"ok": False, "error": "រកមិនឃើញសេវាកម្មនេះ ឬត្រូវបានបិទបណ្ដោះអាសន្ន"}

    sell_price = float(svc.get("selling_price") or 0)
    prov_price = float(svc.get("provider_price") or 0)
    svc_name = str(svc.get("service_name") or service_id)

    deducted = False
    if sell_price > 0:
        if not db.deduct_user_credit(user_id, sell_price):
            bal = db.get_user_credit(user_id)
            return {
                "ok": False,
                "error": f"សមតុល្យមិនគ្រប់គ្រាន់ (ត្រូវការ {currency}{sell_price:.2f} • មាន {currency}{bal:.2f})",
                "insufficient_credit": True,
            }
        deducted = True

    res = sickw_api.check_imei(clean_imei, str(svc["service_id"]))
    if not res.get("ok"):
        if deducted and sell_price > 0:
            db.add_user_credit(user_id, sell_price)
        err = str(res.get("error") or "SICKW check failed")
        sickw_db.log_check(
            user_id=user_id,
            username=username,
            service_id=str(svc["service_id"]),
            service_name=svc_name,
            imei=clean_imei,
            provider_price=prov_price,
            selling_price=sell_price,
            status="FAILED",
            result_text=err,
        )
        return {"ok": False, "error": f"Check មិនជោគជ័យ (បានសងលុយវិញ): {err}"}

    result_text = str(res.get("result_text") or "")
    sickw_id = str(res.get("sickw_id") or "")
    check_id = sickw_db.log_check(
        user_id=user_id,
        username=username,
        service_id=str(svc["service_id"]),
        service_name=svc_name,
        imei=clean_imei,
        provider_price=prov_price,
        selling_price=sell_price,
        status="SUCCESS",
        result_text=result_text,
        sickw_id=sickw_id,
    )
    bal_left = db.get_user_credit(user_id)

    if bot_token:
        msg = (
            f"🔍 <b>លទ្ធផល Check IMEI (#{check_id})</b>\n"
            f"📦 <b>សេវាកម្ម:</b> {html.escape(svc_name)}\n"
            f"📱 <b>IMEI/SN:</b> <code>{html.escape(clean_imei)}</code>\n"
            f"💵 <b>តម្លៃ:</b> {currency}{sell_price:.2f}\n\n"
            f"<code>{html.escape(result_text[:3000])}</code>"
        )
        threading.Thread(target=_send_tg_message, args=(bot_token, user_id, msg), daemon=True).start()

    return {
        "ok": True,
        "check_id": check_id,
        "service_name": svc_name,
        "imei": clean_imei,
        "price": sell_price,
        "result_text": result_text,
        "balance_left": bal_left,
    }


def register_sickw_handlers(
    app: Any,
    is_admin_fn: Callable[[int], bool],
    currency: str = "$",
) -> None:
    """Register SICKW Admin Panel handlers without modifying existing bot flows."""
    sickw_db.init_sickw_db()

    async def _edit(update: Update, text: str, kb: InlineKeyboardMarkup) -> None:
        q = update.callback_query
        if q:
            try:
                await q.edit_message_text(text, parse_mode="HTML", reply_markup=kb)
                return
            except Exception:
                pass
            if q.message:
                await q.message.reply_text(text, parse_mode="HTML", reply_markup=kb)

    async def _render_menu(update: Update, extra_note: str = "") -> None:
        stats = sickw_db.get_stats()
        mode, val = sickw_db.get_markup()
        markup_lbl = f"+{val:g}%" if mode == "percent" else f"+{currency}{val:.2f}"
        cfg_lbl = "🟢 Configured (`SICKW_API_KEY`)" if sickw_api.is_configured() else "🔴 Missing `SICKW_API_KEY` in `.env`"
        text = (
            f"🔍 <b>SICKW Check IMEI Management</b>\n\n"
            f"🔌 <b>API Status:</b> {cfg_lbl}\n"
            f"📦 <b>Services:</b> {stats['enabled_services']} / {stats['total_services']} enabled\n"
            f"💹 <b>Profit Markup:</b> <b>{markup_lbl}</b>\n"
            f"📊 <b>Total Checks:</b> {stats['total_checks']}\n"
            f"💵 <b>Revenue:</b> {currency}{stats['revenue']:.2f} | <b>Net Profit:</b> {currency}{stats['profit']:.2f}"
        )
        if extra_note:
            text += f"\n\n{extra_note}"
        kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("🔄 Sync Services", callback_data="sickw_adm:sync"),
                InlineKeyboardButton("🔌 Test Balance", callback_data="sickw_adm:test"),
            ],
            [
                InlineKeyboardButton("📋 Manage Services", callback_data="sickw_adm:services:0"),
                InlineKeyboardButton("💹 Set Profit Markup", callback_data="sickw_adm:markup"),
            ],
            [InlineKeyboardButton("🔙 ត្រឡប់ Admin Panel", callback_data="admin:menu")],
        ])
        await _edit(update, text, kb)

    async def _render_services(update: Update, page: int = 0) -> None:
        services = sickw_db.list_services(enabled_only=False)
        per_page = 10
        total_pages = max(1, (len(services) + per_page - 1) // per_page)
        page = max(0, min(page, total_pages - 1))
        chunk = services[page * per_page : (page + 1) * per_page]
        rows = []
        for s in chunk:
            icon = "✅" if int(s.get("enabled") or 0) == 1 else "❌"
            label = f"{icon} {s['service_name'][:28]} ({currency}{float(s['selling_price']):.2f})"
            rows.append([InlineKeyboardButton(label, callback_data=f"sickw_adm:toggle:{s['service_id']}:{page}")])
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"sickw_adm:services:{page - 1}"))
        if page + 1 < total_pages:
            nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"sickw_adm:services:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([InlineKeyboardButton("🔙 Back to SICKW Menu", callback_data="sickw_adm:menu")])
        await _edit(
            update,
            f"📋 <b>SICKW Services (Page {page + 1}/{total_pages})</b>\nចុចលើសេវាកម្មដើម្បី បើក (✅) ឬ បិទ (❌)៖",
            InlineKeyboardMarkup(rows),
        )

    async def sickw_admin_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        q = update.callback_query
        if not q or not update.effective_user or not is_admin_fn(update.effective_user.id):
            if q:
                await q.answer("Unauthorized", show_alert=True)
            return
        await q.answer()
        data = q.data or ""
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else "menu"

        if action == "menu":
            await _render_menu(update)
        elif action == "test":
            res = sickw_api.get_balance()
            if res.get("ok"):
                await _render_menu(update, f"✅ <b>SICKW Balance:</b> <code>{html.escape(str(res.get('balance', '')))}</code>")
            else:
                await _render_menu(update, f"❌ <b>Test Failed:</b> <code>{html.escape(str(res.get('error', '')))}</code>")
        elif action == "sync":
            res = sickw_api.get_services()
            if not res.get("ok"):
                await _render_menu(update, f"❌ <b>Sync Failed:</b> <code>{html.escape(str(res.get('error', '')))}</code>")
                return
            synced = sickw_db.sync_services(res.get("services") or [])
            await _render_menu(update, f"✅ <b>Synced {synced} services</b> from SICKW!")
        elif action == "services":
            page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
            await _render_services(update, page)
        elif action == "toggle":
            sid = parts[2] if len(parts) > 2 else ""
            page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
            if sid:
                sickw_db.toggle_service(sid)
            await _render_services(update, page)
        elif action == "markup":
            mode, val = sickw_db.get_markup()
            cur = f"+{val:g}%" if mode == "percent" else f"+{currency}{val:.2f}"
            kb = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton(f"+{currency}0.02", callback_data="sickw_adm:setmk:fixed:0.02"),
                    InlineKeyboardButton(f"+{currency}0.05", callback_data="sickw_adm:setmk:fixed:0.05"),
                    InlineKeyboardButton(f"+{currency}0.10", callback_data="sickw_adm:setmk:fixed:0.10"),
                ],
                [
                    InlineKeyboardButton(f"+{currency}0.25", callback_data="sickw_adm:setmk:fixed:0.25"),
                    InlineKeyboardButton("+50%", callback_data="sickw_adm:setmk:percent:50"),
                    InlineKeyboardButton("+100%", callback_data="sickw_adm:setmk:percent:100"),
                ],
                [InlineKeyboardButton("🔙 Back", callback_data="sickw_adm:menu")],
            ])
            await _edit(
                update,
                f"💹 <b>Profit Markup Settings</b>\nកម្រិតបច្ចុប្បន្ន: <b>{cur}</b>\n\nជ្រើសរើសប្រាក់ចំណេញដែលចង់បូកបន្ថែមលើតម្លៃដើម SICKW៖",
                kb,
            )
        elif action == "setmk":
            mk_mode = parts[2] if len(parts) > 2 else "fixed"
            mk_val = float(parts[3]) if len(parts) > 3 else 0.05
            sickw_db.set_markup(mk_mode, mk_val, apply_to_all=True)
            await _render_menu(update, "✅ <b>Updated profit markup & recalculated service prices!</b>")

    app.add_handler(CallbackQueryHandler(sickw_admin_cb, pattern="^sickw_adm:"))
