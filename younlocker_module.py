"""Modular YounLocker API Integration for HomeUnlock Store.

Operates independently from old Buy/Rent & Deposit systems while reusing
the existing Bakong KHQR generation/verification and Admin authorization.
"""
from __future__ import annotations

import asyncio
import base64
import html
import json
import logging
import re
import time
from typing import Any, Callable

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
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

YL_STATUS_MAP = {
    "0": "IN_PROGRESS",
    "1": "IN_PROGRESS",
    "2": "IN_PROGRESS",
    "3": "REJECTED",
    "4": "COMPLETED",
}

YL_STATUS_BADGES = {
    "AWAITING_PAYMENT": "💳 Awaiting Payment",
    "SUBMITTING": "⏳ Submitting",
    "SUBMITTED": "🚀 Submitted",
    "IN_PROGRESS": "⚙️ In Progress",
    "COMPLETED": "✅ Completed",
    "REJECTED": "❌ Rejected",
    "MANUAL_REVIEW": "⚠️ Manual Review",
}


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
    async def show_customer_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        groups = yldb.list_groups(enabled_only=True)
        rows = [
            [InlineKeyboardButton(f"📂 {g}", callback_data=f"yl:grp:{i}:0", style="primary")]
            for i, g in enumerate(groups[:20])
        ]
        # Store group index map in bot_data for short callback_data
        context.bot_data["yl_groups_pub"] = groups
        rows.append([InlineKeyboardButton("📦 My YounLocker Orders", callback_data="yl:my_orders:0", style="success")])
        rows.append([InlineKeyboardButton("🔙 Back to Main Menu", callback_data="menu:home", style="danger")])
        msg = (
            "🌐 <b>YounLocker Services</b>\n\n"
            + ("សូមជ្រើសរើសប្រភេទសេវាកម្មខាងក្រោម៖" if groups else "<i>មិនទាន់មានសេវាកម្មដែលបានបើកដំណើរការនៅឡើយទេ។</i>")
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
        if not s or not s.get("is_enabled"):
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
                [InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl:menu", style="danger")],
            ]
        )
        await _edit_or_send(update, txt, kb)

    # ---------------- DYNAMIC CUSTOM FIELDS ORDER FLOW ----------------
    async def yl_order_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        sid = q.data.split("yl:order:", 1)[1]
        s = yldb.get_service(sid)
        if not s or not s.get("is_enabled"):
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
            raw_code = str(st_obj.get("STATUS") or "").strip()
            code_txt = str(st_obj.get("CODE") or "").strip()
            mapped = YL_STATUS_MAP.get(raw_code, "IN_PROGRESS")
            if mapped == "COMPLETED" and o["api_status"] != "COMPLETED":
                yldb.update_order_api_result(o["id"], "COMPLETED", response_code=raw_code, result_text=code_txt)
                completed_cnt += 1
                try:
                    await bot.send_message(
                        chat_id=o["user_id"],
                        text=(
                            f"✅ <b>YounLocker Order Completed!</b>\n\n"
                            f"🧾 Order: <b>#{html.escape(o['order_code'])}</b>\n"
                            f"🛠️ Service: <b>{html.escape(o['service_name'])}</b>\n"
                            f"🎁 Result:\n<code>{html.escape(code_txt or 'Completed')}</code>"
                        ),
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
            elif mapped == "REJECTED" and o["api_status"] != "REJECTED":
                yldb.update_order_api_result(o["id"], "REJECTED", response_code=raw_code, result_text=code_txt)
                rejected_cnt += 1
                await _notify_admins(
                    bot,
                    f"❌ <b>YounLocker Order REJECTED #{html.escape(o['order_code'])}</b>\n"
                    f"👤 ID: <code>{o['user_id']}</code> • Ref: <code>{html.escape(rid)}</code>\n"
                    f"Reason: <code>{html.escape(code_txt or 'Rejected by provider')}</code>",
                )
            elif mapped == "IN_PROGRESS" and o["api_status"] != "IN_PROGRESS":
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
                    InlineKeyboardButton("🔄 Sync Services", callback_data="yl_adm:sync", style="success"),
                    InlineKeyboardButton("🛠️ Manage Services", callback_data="yl_adm:services:0", style="primary"),
                ],
                [
                    InlineKeyboardButton("💵 Set Selling Prices", callback_data="yl_adm:prices:0", style="primary"),
                    InlineKeyboardButton("📦 View YounLocker Orders", callback_data="yl_adm:orders:0", style="primary"),
                ],
                [InlineKeyboardButton("⏳ Check Pending Orders", callback_data="yl_adm:check_pending", style="success")],
                [InlineKeyboardButton("🔙 Back to Admin Panel", callback_data="admin:menu", style="danger")],
            ]
        )
        await _edit_or_send(update, "🌐 <b>YounLocker Management (Admin)</b>\nសូមជ្រើសរើសមុខងារគ្រប់គ្រងខាងក្រោម៖", kb)

    async def show_admin_services(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0, mode: str = "manage") -> None:
        svcs = yldb.list_services(enabled_only=False)
        per_page = 8
        total = len(svcs)
        max_page = max(0, (total - 1) // per_page)
        page = max(0, min(page, max_page))
        chunk = svcs[page * per_page : (page + 1) * per_page]
        rows = []
        for s in chunk:
            st = "🟢" if s["is_enabled"] else "🔴"
            if mode == "prices":
                cb = f"yl_adm:setp:{s['service_id']}"
                lbl = f"{st} {s['service_name'][:26]} | API:{_fmt(s['provider_price'], currency)} -> Sell:{_fmt(s['selling_price'], currency)}"
            else:
                cb = f"yl_adm:tog:{s['service_id']}:{page}"
                lbl = f"{st} {s['service_name'][:32]} ({_fmt(s['selling_price'], currency)})"
            rows.append([InlineKeyboardButton(lbl, callback_data=cb)])
        nav = []
        prefix = "yl_adm:prices" if mode == "prices" else "yl_adm:services"
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️ មុន", callback_data=f"{prefix}:{page - 1}"))
        if page < max_page:
            nav.append(InlineKeyboardButton("បន្ទាប់ ➡️", callback_data=f"{prefix}:{page + 1}"))
        if nav:
            rows.append(nav)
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
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 បោះបង់", callback_data="yl_adm:menu", style="danger")]]),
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
        await show_admin_menu(update, context)
        return ConversationHandler.END

    async def show_admin_orders(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0) -> None:
        orders = yldb.list_orders(limit=30)
        per_page = 8
        total = len(orders)
        max_page = max(0, (total - 1) // per_page)
        page = max(0, min(page, max_page))
        chunk = orders[page * per_page : (page + 1) * per_page]
        rows = [
            [InlineKeyboardButton(f"#{o['order_code']} • {YL_STATUS_BADGES.get(o['api_status'], o['api_status'])}", callback_data=f"yl_adm:ord:{o['id']}")]
            for o in chunk
        ]
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu", style="danger")])
        await _edit_or_send(update, f"📦 <b>YounLocker Orders</b> (សរុប {total})៖", InlineKeyboardMarkup(rows))

    async def show_admin_order_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, oid: int) -> None:
        o = yldb.get_order(oid)
        if not o:
            await _edit_or_send(update, "⚠️ រកមិនឃើញ Order ទេ។", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:orders:0")]]))
            return
        badge = YL_STATUS_BADGES.get(o["api_status"], o["api_status"])
        txt = (
            f"📦 <b>YounLocker Order #{html.escape(o['order_code'])}</b>\n"
            f"👤 Customer: {html.escape(str(o.get('customer_name') or o['user_id']))} (ID: <code>{o['user_id']}</code>)\n"
            f"🛠️ Service: <b>{html.escape(o['service_name'])}</b>\n"
            f"💵 Paid: <b>{_fmt(o['amount_paid'], currency)}</b> ({o['payment_status']})\n"
            f"📊 API Status: <b>{badge}</b>\n"
            f"🔖 Ref ID: <code>{html.escape(o.get('api_reference_id') or '-')}</code>\n"
            f"📝 Custom Fields: <code>{html.escape(o.get('custom_fields_json') or '{}')}</code>\n"
            + (f"\n📄 API Result/Error:\n<code>{html.escape(o['api_result_text'])}</code>" if o.get("api_result_text") else "")
        )
        rows = []
        if o["api_status"] == "MANUAL_REVIEW" and o["payment_status"] == "PAID" and not o.get("api_reference_id"):
            rows.append([InlineKeyboardButton("🚀 Submit to YounLocker Now", callback_data=f"yl_adm:submit:{oid}", style="success")])
        if o.get("api_reference_id") and o["api_status"] in ("SUBMITTED", "IN_PROGRESS"):
            rows.append([InlineKeyboardButton("🔄 Check Status", callback_data=f"yl_adm:chk_one:{oid}", style="primary")])
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:orders:0", style="danger")])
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
            await show_customer_menu(update, context)
        elif data.startswith("yl:grp:"):
            await q.answer()
            _, _, gi, pg = data.split(":", 3)
            await show_group_services(update, context, int(gi), int(pg))
        elif data.startswith("yl:svc:"):
            await q.answer()
            await show_service_detail(update, context, data.split("yl:svc:", 1)[1])
        elif data == "yl:confirm_pay":
            await yl_confirm_pay(update, context)
        elif data.startswith("yl:check_pay:"):
            await yl_check_payment(update, context, data.split("yl:check_pay:", 1)[1])
        elif data.startswith("yl:my_orders:"):
            await q.answer()
            await show_my_orders(update, context)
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
                await _edit_or_send(update, "🔌 <b>API Connection Status</b>\n\n🔴 Missing `YOUNLOCKER_API_URL`, `YOUNLOCKER_API_USERNAME`, or `YOUNLOCKER_API_KEY` in `.env`.", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu")]]))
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
            added, updated = yldb.sync_services(res.get("services") or [])
            await _edit_or_send(
                update,
                f"✅ <b>Sync Services រួចរាល់!</b>\n\n• បន្ថែមថ្មី៖ <b>{added}</b>\n• ធ្វើបច្ចុប្បន្នភាព៖ <b>{updated}</b>\n<i>(តម្លៃលក់ដែល Admin បានកំណត់មិនត្រូវបានប្តូរទេ)</i>",
                InlineKeyboardMarkup([[InlineKeyboardButton("🛠️ Manage Services", callback_data="yl_adm:services:0", style="primary")], [InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu")]]),
            )
        elif data.startswith("yl_adm:services:"):
            await q.answer()
            await show_admin_services(update, context, int(data.rsplit(":", 1)[1]), mode="manage")
        elif data.startswith("yl_adm:prices:"):
            await q.answer()
            await show_admin_services(update, context, int(data.rsplit(":", 1)[1]), mode="prices")
        elif data.startswith("yl_adm:tog:"):
            _, _, sid, pg = data.split(":", 3)
            nxt = yldb.toggle_service(sid)
            await q.answer("✅ Enabled" if nxt else "🔴 Disabled")
            await show_admin_services(update, context, int(pg), mode="manage")
        elif data.startswith("yl_adm:orders:"):
            await q.answer()
            await show_admin_orders(update, context, int(data.rsplit(":", 1)[1]))
        elif data.startswith("yl_adm:ord:"):
            await q.answer()
            await show_admin_order_detail(update, context, int(data.rsplit(":", 1)[1]))
        elif data.startswith("yl_adm:submit:"):
            oid = int(data.rsplit(":", 1)[1])
            o = yldb.get_order(oid)
            if not o or o["api_status"] != "MANUAL_REVIEW" or o.get("api_reference_id"):
                await q.answer("⚠️ Order នេះមិនអាច Submit ម្តងទៀតបានទេ!", show_alert=True)
                return
            await q.answer("🚀 កំពុងបញ្ជូន...")
            await _submit_younlocker_order(context.bot, o, chat_to_notify=o["user_id"])
            await show_admin_order_detail(update, context, oid)
        elif data.startswith("yl_adm:chk_one:"):
            oid = int(data.rsplit(":", 1)[1])
            o = yldb.get_order(oid)
            if o and o.get("api_reference_id"):
                await _sync_pending_orders(context.bot, [o["api_reference_id"]])
            await q.answer("🔄 Checked!")
            await show_admin_order_detail(update, context, oid)
        elif data == "yl_adm:check_pending":
            await q.answer("⏳ កំពុងពិនិត្យ Pending Orders...")
            tot, comp, rej = await _sync_pending_orders(context.bot)
            await _edit_or_send(
                update,
                f"⏳ <b>Check Pending Orders រួចរាល់!</b>\n\n• ពិនិត្យសរុប៖ <b>{tot}</b>\n• ✅ Completed៖ <b>{comp}</b>\n• ❌ Rejected៖ <b>{rej}</b>",
                InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="yl_adm:menu")]]),
            )

    app.add_handler(
        ConversationHandler(
            entry_points=[CallbackQueryHandler(yl_order_start, pattern="^yl:order:")],
            states={
                YL_CUSTOM_INPUT: [
                    CallbackQueryHandler(yl_custom_skip, pattern="^yl:cf_skip$"),
                    MessageHandler(filters.TEXT & ~filters.COMMAND, yl_custom_input_txt),
                ],
            },
            fallbacks=[CallbackQueryHandler(yl_custom_cancel, pattern="^yl:cf_cancel$")],
            allow_reentry=True,
        )
    )
    app.add_handler(
        ConversationHandler(
            entry_points=[CallbackQueryHandler(adm_set_price_start, pattern="^yl_adm:setp:")],
            states={
                YL_ADM_SET_PRICE: [MessageHandler(filters.TEXT & ~filters.COMMAND, adm_set_price_save)],
            },
            fallbacks=[CallbackQueryHandler(yl_callback_router, pattern="^yl_adm:menu$")],
            allow_reentry=True,
        )
    )
    app.add_handler(CallbackQueryHandler(yl_callback_router, pattern="^(yl:|yl_adm:)"))
