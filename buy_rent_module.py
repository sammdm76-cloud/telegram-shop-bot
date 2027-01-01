"""Modular Customer & Admin Buy/Rent Tool System for HomeUnlock Store.

Connects to existing Credit Wallet (db.get_user_credit / db.deduct_user_credit),
Admin auth (is_admin), and Customer Support/Refund system without modifying them.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from typing import Callable

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

import buy_rent_db as brdb
import db
import order_notifier

logger = logging.getLogger(__name__)

# In-flight duplicate-click protection per (user_id, action_key)
_IN_FLIGHT: set[tuple[int, str]] = set()

DUR_LABELS = {
    "HOURLY": "⏱️ Hourly (ម៉ោង)",
    "DAILY": "📅 Daily (ថ្ងៃ)",
    "MONTHLY": "🗓️ Monthly (ខែ)",
    "YEARLY": "📆 Yearly (ឆ្នាំ)",
}

STATUS_BADGES = {
    "PENDING": "⏳ PENDING",
    "PROCESSING": "⚙️ PROCESSING",
    "COMPLETED": "✅ COMPLETED",
    "CANCELLED": "❌ CANCELLED",
    "DELIVERY_FAILED": "⚠️ DELIVERY_FAILED",
}

# Conversation states (isolated 200-240 range so zero collision with bot.py)
(
    AT_NAME,
    AT_CAT,
    AT_DESC,
    AT_IMG,
    AT_BUY_EN,
    AT_BUY_PRICE,
    AT_BUY_MODE,
    AT_RENT_EN,
    AT_RENT_H,
    AT_RENT_D,
    AT_RENT_M,
    AT_RENT_Y,
    AT_RENT_MODE,
    AT_LINK,
    AT_FILE,
    AT_INSTR,
    AT_AVAIL,
) = range(200, 217)

ET_VAL = 220
MD_LINK, MD_FILE, MD_INSTR, MD_ACT = range(221, 225)
SO_QUERY = 225
ST_QUERY = 226
CB_USERNAME, CB_GMAIL, CB_PHONE, CB_CONFIRM = range(227, 231)
DF_INPUT, DF_CONFIRM = range(231, 233)
ADM_DF_NAME, ADM_DF_DESC, ADM_DF_TYPE, ADM_DF_MODE, ADM_DF_SCOPE, ADM_DF_EDIT_TXT = range(233, 239)

FIELD_TYPES = ("TEXT", "EMAIL", "USERNAME", "PHONE", "PASSWORD", "NUMBER")
FIELD_MODES = ("REQUIRED", "OPTIONAL", "SKIP")
FIELD_SCOPES = ("BOTH", "BUY", "RENT")


def validate_dynamic_field_value(field_type: str, field_name: str, mode: str, raw_val: str) -> str | None:
    """Validate a single dynamic field value by mode & field_type. Returns error string or None."""
    val = str(raw_val or "").strip()
    m = str(mode or "REQUIRED").upper()
    ft = str(field_type or "TEXT").upper()
    if m == "REQUIRED" and not val:
        return f"⚠️ {field_name} ត្រូវតែបំពេញ!"
    if not val:
        return None
    if len(val) > 300:
        return f"⚠️ {field_name} វែងពេក (អតិបរមា 300 តួអក្សរ)!"
    if ft == "EMAIL" and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", val):
        return f"⚠️ សូមវាយបញ្ចូល {field_name} ជា Email ត្រឹមត្រូវ (ឧ. name@gmail.com)!"
    if ft == "PHONE" and not re.match(r"^[+\d\s().-]{6,20}$", val):
        return f"⚠️ សូមវាយបញ្ចូល {field_name} ជាលេខទូរស័ព្ទត្រឹមត្រូវ!"
    if ft == "NUMBER" and not re.match(r"^-?\d+(?:\.\d+)?$", val.replace(" ", "")):
        return f"⚠️ សូមវាយបញ្ចូល {field_name} ជាលេខត្រឹមត្រូវ!"
    if ft == "USERNAME" and (" " in val or len(val) < 2):
        return f"⚠️ {field_name} មិនត្រូវមានដកឃ្លាទេ (យ៉ាងតិច ២ តួអក្សរ)!"
    return None


def format_dynamic_fields_html(o: dict, for_admin: bool = True) -> str:
    """Format dynamic_fields_json (and fallback legacy cust_* fields) cleanly for Admin/Customer."""
    raw = o.get("dynamic_fields_json") or "{}"
    try:
        df = json.loads(raw) if isinstance(raw, str) else (raw if isinstance(raw, dict) else {})
    except Exception:
        df = {}
    if isinstance(df, dict) and df:
        lines = []
        for k, v in df.items():
            if v is None or str(v) == "":
                lines.append(f"🔹 {html.escape(str(k))}: <i>Skipped (Optional)</i>")
            else:
                lines.append(f"🔹 {html.escape(str(k))}: <code>{html.escape(str(v))}</code>")
        return "\n".join(lines)
    if o.get("order_type") == "BUY" or o.get("cust_username") or o.get("cust_gmail") or o.get("cust_phone"):
        return _cust_info_html(o)
    return ""


def _cust_info_html(o: dict) -> str:
    u = (o.get("cust_username") or "").strip() or "Not Provided"
    g = (o.get("cust_gmail") or "").strip() or "Not Provided"
    p = (o.get("cust_phone") or "").strip() or "Not Provided"
    return (
        f"👤 Username: <code>{html.escape(u)}</code>\n"
        f"📧 Gmail: <code>{html.escape(g)}</code>\n"
        f"📞 Phone: <code>{html.escape(p)}</code>"
    )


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
                await q.message.chat.send_message(text=text, reply_markup=reply_markup, parse_mode="HTML", disable_web_page_preview=True)
                return
            await q.edit_message_text(text=text, reply_markup=reply_markup, parse_mode="HTML", disable_web_page_preview=True)
            return
        except Exception:
            try:
                await q.message.chat.send_message(text=text, reply_markup=reply_markup, parse_mode="HTML", disable_web_page_preview=True)
                return
            except Exception:
                pass
    if update.effective_chat:
        await update.effective_chat.send_message(text=text, reply_markup=reply_markup, parse_mode="HTML", disable_web_page_preview=True)


async def _deliver_order_to_customer(
    bot,
    order: dict,
    access_link: str,
    file_id: str | None,
    login_instructions: str,
    rental_activation_info: str = "",
    delivered_by: int | None = None,
) -> tuple[bool, str]:
    """Send tool link/file/instructions to customer. Marks COMPLETED or DELIVERY_FAILED without re-charging."""
    oid = int(order["id"])
    uid = int(order["user_id"])
    otype = "TOOL_RENT" if str(order.get("order_type", "")).upper() == "RENT" else "TOOL_BUY"
    dmode = str(order.get("delivery_mode") or "MANUAL").upper()
    info_parts = []
    if rental_activation_info:
        info_parts.append(f"Activation: {rental_activation_info}")
    if access_link:
        info_parts.append(f"Link: {access_link}")
    if login_instructions:
        info_parts.append(f"Instructions:\n{login_instructions}")
    msg_txt = order_notifier.build_customer_order_message(
        order_id=order["order_code"],
        item_name=order["tool_name"],
        amount=float(order.get("amount_paid") or 0),
        order_type=otype,
        delivery_mode=dmode,
        status="COMPLETED",
        duration=order.get("rental_duration") or "",
        delivery_info="\n\n".join(info_parts),
    )

    try:
        if order_notifier._claim_notif_key(otype, order["order_code"], "COMPLETED"):
            if file_id:
                await bot.send_document(chat_id=uid, document=file_id, caption=msg_txt[:1000], parse_mode="HTML")
                if len(msg_txt) > 1000:
                    await bot.send_message(chat_id=uid, text=msg_txt, parse_mode="HTML", disable_web_page_preview=True)
            else:
                await bot.send_message(chat_id=uid, text=msg_txt, parse_mode="HTML", disable_web_page_preview=True)
        brdb.save_order_delivery(
            oid,
            access_link=access_link,
            file_id=file_id,
            login_instructions=login_instructions,
            rental_activation_info=rental_activation_info,
            delivered_by=delivered_by,
            error_message=None,
        )
        brdb.update_br_order_status(oid, "COMPLETED", changed_by=delivered_by, note="Delivered to customer")
        return True, "ok"
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"[:300]
        logger.warning("Order %s delivery failed: %s", oid, err)
        brdb.save_order_delivery(
            oid,
            access_link=access_link,
            file_id=file_id,
            login_instructions=login_instructions,
            rental_activation_info=rental_activation_info,
            delivered_by=delivered_by,
            error_message=err,
        )
        brdb.update_br_order_status(oid, "DELIVERY_FAILED", changed_by=delivered_by, note=err)
        return False, err


def register_buy_rent_handlers(
    app: Application,
    is_admin_fn: Callable[[int], bool],
    admin_ids: list[int],
    currency: str = "$",
) -> None:
    """Register all Customer & Admin Buy/Rent handlers cleanly onto the Telegram Application."""
    brdb.init_br_db()

    async def _notify_admins(bot, text: str, kb: InlineKeyboardMarkup | None = None) -> None:
        for aid in admin_ids:
            try:
                await bot.send_message(chat_id=aid, text=text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True)
            except Exception:
                pass

    # ---------------- CUSTOMER MENU ----------------
    async def show_customer_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        uid = update.effective_user.id
        bal = db.get_user_credit(uid)
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🛒 Buy Tool", callback_data="br:buy_list:0", style="success"),
                    InlineKeyboardButton("⏳ Rent Tool", callback_data="br:rent_list:0", style="primary"),
                ],
                [
                    InlineKeyboardButton("📦 My Orders", callback_data="br:my_orders:0", style="primary"),
                    InlineKeyboardButton("🆘 Contact Support", callback_data="support:menu", style="primary"),
                ],
                [InlineKeyboardButton("🔙 Back to Main Menu", callback_data="menu:home", style="danger")],
            ]
        )
        await _edit_or_send(
            update,
            f"🏪 <b>HOMEUNLOCK STORE — BUY &amp; RENT</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"💰 Credit Wallet: <b>{_fmt(bal, currency)}</b>\n"
            f"⚡ Instant &amp; Manual Digital Services\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            "👇 សូមជ្រើសរើសសេវាកម្មខាងក្រោម៖",
            kb,
        )

    async def show_tool_list(update: Update, context: ContextTypes.DEFAULT_TYPE, mode: str, page: int = 0) -> None:
        is_buy = mode == "BUY"
        tools = brdb.list_tools(buy_only=is_buy, rent_only=not is_buy, available_only=True)
        per_page = 8
        max_page = max(0, (len(tools) - 1) // per_page)
        page = max(0, min(page, max_page))
        context.user_data[f"br_last_page_{mode}"] = page
        chunk = tools[page * per_page : (page + 1) * per_page]

        rows = []
        for t in chunk:
            if is_buy:
                price_txt = _fmt(t["buy_price"], currency)
                cb = f"br:buy_view:{t['id']}"
            else:
                hrs_lbl = str(t.get("rent_hours_label") or "").strip()
                day_lbl = str(t.get("rent_daily_label") or "").strip()
                mon_lbl = str(t.get("rent_monthly_label") or "").strip()
                yr_lbl = str(t.get("rent_yearly_label") or "").strip()
                tier_items = [
                    ("HOURLY", float(t["rent_hourly_price"] or 0), hrs_lbl),
                    ("DAILY", float(t["rent_daily_price"] or 0), day_lbl),
                    ("MONTHLY", float(t["rent_monthly_price"] or 0), mon_lbl),
                    ("YEARLY", float(t["rent_yearly_price"] or 0), yr_lbl),
                ]
                active = [(k, p, lbl) for k, p, lbl in tier_items if p > 0]
                if active:
                    best_k, best_p, best_lbl = min(active, key=lambda x: x[1])
                    if best_k == "DAILY" and not best_lbl and len(active) == 1 and hrs_lbl:
                        best_lbl = hrs_lbl
                    price_txt = f"{best_lbl}/{_fmt(best_p, currency)}" if best_lbl else (f"ពី {_fmt(best_p, currency)}" if len(active) > 1 else _fmt(best_p, currency))
                else:
                    price_txt = "N/A"
                cb = f"br:rent_view:{t['id']}"
            btn_style = "success" if (is_buy and str(t.get("buy_delivery_mode") or "").upper() == "INSTANT") else "primary"
            icon_p = "⚡" if (is_buy and str(t.get("buy_delivery_mode") or "").upper() == "INSTANT") else ("🛒" if is_buy else "⏳")
            rows.append([InlineKeyboardButton(f"{icon_p} {t['name']} • {price_txt}", callback_data=cb, style=btn_style)])

        nav = []
        prefix = "br:buy_list" if is_buy else "br:rent_list"
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️ មុន", callback_data=f"{prefix}:{page - 1}", style="primary"))
        if page < max_page:
            nav.append(InlineKeyboardButton("បន្ទាប់ ➡️", callback_data=f"{prefix}:{page + 1}", style="primary"))
        if nav:
            rows.append(nav)
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="br:menu", style="danger")])

        title = (
            f"🛒 <b>BUY TOOL STORE</b> (ទំព័រ {page + 1}/{max_page + 1})\n━━━━━━━━━━━━━━━━━━"
            if is_buy
            else f"⏳ <b>RENT TOOL CENTER</b> (ទំព័រ {page + 1}/{max_page + 1})\n━━━━━━━━━━━━━━━━━━"
        )
        body = f"{title}\n\n" + ("👇 សូមជ្រើសរើស Tool ខាងក្រោមដើម្បីមើលព័ត៌មាន៖" if chunk else "😔 មិនទាន់មាន Tool នៅក្នុងផ្នែកនេះទេ។")
        await _edit_or_send(update, body, InlineKeyboardMarkup(rows))

    async def show_buy_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, tid: int) -> None:
        last_pg = int(context.user_data.get("br_last_page_BUY", 0) or 0)
        t = brdb.get_tool(tid)
        if not t or not t["buy_enabled"] or not t["is_available"]:
            await _edit_or_send(update, "⚠️ Tool នេះមិនអាចទិញបានទេ។", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data=f"br:buy_list:{last_pg}")]]))
            return
        bal = db.get_user_credit(update.effective_user.id)
        mode_lbl = "⚡ Instant Delivery (ទទួលភ្លាមៗ)" if t["buy_delivery_mode"] == "INSTANT" else "👨‍💻 Manual Delivery (Admin រៀបចំ)"
        desc_txt = str(t.get("description") or "").replace("Instant YounLocker Service", "Instant").replace("YounLocker Service", "Instant")
        txt = (
            f"🛒 <b>{html.escape(t['name'])}</b>\n"
            f"📂 Category: <b>{html.escape(t['category'])}</b>\n"
            f"💵 Buy Price: <b>{_fmt(t['buy_price'], currency)}</b>\n"
            f"🚚 Delivery: <b>{mode_lbl}</b>\n"
            f"💰 Credit របស់អ្នក: <b>{_fmt(bal, currency)}</b>\n\n"
            + (f"📝 {html.escape(desc_txt)}\n\n" if desc_txt else "")
            + "💡 <i>ចំណាំ៖ សម្រាប់ Tool ដែលតម្រូវឱ្យមាន Username ឬ Gmail ដើម្បីបើកដំណើរការ ភ្ញៀវគួរបំពេញព័ត៌មានចាំបាច់នោះ មុនពេល Admin បញ្ជាក់ការកម្មង់។</i>"
        )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(f"✅ Confirm Purchase ({_fmt(t['buy_price'], currency)})", callback_data=f"br:buy_start:{tid}", style="success")],
                [InlineKeyboardButton("🔙 ត្រឡប់", callback_data=f"br:buy_list:{last_pg}", style="danger")],
            ]
        )
        q = update.callback_query
        if t.get("image_file_id") and q and q.message:
            try:
                await q.message.delete()
            except Exception:
                pass
            await q.message.chat.send_photo(photo=t["image_file_id"], caption=txt[:1024], reply_markup=kb, parse_mode="HTML")
        else:
            await _edit_or_send(update, txt, kb)

    async def execute_buy(
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        tid: int,
        cust_username: str = "",
        cust_gmail: str = "",
        cust_phone: str = "",
        dynamic_fields: dict | None = None,
    ) -> None:
        q = update.callback_query
        user = update.effective_user
        lock_key = (user.id, f"buy:{tid}")
        if lock_key in _IN_FLIGHT:
            await q.answer("⏳ កំពុងដំណើរការ សូមរង់ចាំបន្តិច!", show_alert=True)
            return
        _IN_FLIGHT.add(lock_key)
        try:
            t = brdb.get_tool(tid)
            if not t or not t["buy_enabled"] or not t["is_available"]:
                await q.answer("⚠️ Tool នេះមិនអាចទិញបានទេ!", show_alert=True)
                return
            price = round(float(t["buy_price"]), 2)
            if price <= 0:
                await q.answer("⚠️ តម្លៃមិនត្រឹមត្រូវ!", show_alert=True)
                return
            if not db.deduct_user_credit(user.id, price):
                bal = db.get_user_credit(user.id)
                await q.answer(f"⚠️ Credit មិនគ្រប់គ្រាន់! (មាន {_fmt(bal, currency)} / ត្រូវការ {_fmt(price, currency)})", show_alert=True)
                return

            mode = str(t["buy_delivery_mode"]).upper()
            tx_ref = f"br_buy:{user.id}:{tid}:{int(q.message.message_id) if q.message else 0}:{q.id}"
            order = brdb.create_br_order(
                user_id=user.id,
                username=user.username,
                customer_name=user.first_name or "Customer",
                tool_id=tid,
                tool_name=t["name"],
                order_type="BUY",
                rental_duration="",
                amount_paid=price,
                delivery_mode=mode,
                payment_tx_ref=tx_ref,
                initial_status="PENDING",
                cust_username=cust_username,
                cust_gmail=cust_gmail,
                cust_phone=cust_phone,
                dynamic_fields=dynamic_fields,
            )
            await q.answer("✅ បង់ប្រាក់ជោគជ័យ!", show_alert=False)
            info_block = format_dynamic_fields_html(order, for_admin=True)
            import younlocker_db as yldb, younlocker_module as ylm
            imp = yldb.get_imported_by_tool_id(tid)
            if imp:
                ok_yl, ref_or_err = await asyncio.to_thread(ylm.submit_imported_br_order_sync, order, str(imp["service_id"]))
                if ok_yl:
                    done_now, code_now = await asyncio.to_thread(ylm.poll_single_imported_br_order_sync, order["id"], getattr(context.bot, "token", ""))
                    if done_now:
                        await _edit_or_send(
                            update,
                            f"✅ <b>ទិញ Tool ជោគជ័យ! Order #{order['order_code']}</b>\n\n"
                            f"🛠️ Tool: <b>{html.escape(t['name'])}</b>\n"
                            f"🔖 Provider Ref: <code>{html.escape(ref_or_err)}</code>\n"
                            f"📊 Status: <b>✅ COMPLETED</b>\n"
                            f"🎁 Result:\n<code>{html.escape(code_now or 'Completed')}</code>",
                            InlineKeyboardMarkup([[InlineKeyboardButton("📦 My Orders", callback_data="br:my_orders:0", style="primary")], [InlineKeyboardButton("🔙 Menu", callback_data="br:menu")]]),
                        )
                    else:
                        await _edit_or_send(
                            update,
                            f"✅ <b>បង់ប្រាក់ជោគជ័យ! Order #{order['order_code']}</b>\n\n"
                            f"🛠️ Tool: <b>{html.escape(t['name'])}</b>\n"
                            f"🔖 Provider Ref: <code>{html.escape(ref_or_err)}</code>\n"
                            f"📊 Status: <b>⚙️ PROCESSING</b>\n\n"
                            f"{info_block}",
                            InlineKeyboardMarkup([[InlineKeyboardButton("📦 My Orders", callback_data="br:my_orders:0", style="primary")], [InlineKeyboardButton("🔙 Menu", callback_data="br:menu")]]),
                        )
                    await _notify_admins(
                        context.bot,
                        f"🌐 <b>Imported YounLocker Buy #{order['order_code']}</b>\n👤 {html.escape(user.first_name or str(user.id))} (ID: <code>{user.id}</code>)\n🛠️ {html.escape(t['name'])}\n💵 {_fmt(price, currency)} • Ref: <code>{html.escape(ref_or_err)}</code>\n\n{info_block}",
                    )
                else:
                    await _edit_or_send(
                        update,
                        f"⚠️ <b>Order #{order['order_code']} បង់ប្រាក់ជោគជ័យ ប៉ុន្តែកំពុងរង់ចាំ Admin ពិនិត្យ!</b>\nAdmin នឹងដោះស្រាយជូនអ្នកភ្លាមៗ (មិនកាត់ Credit ម្តងទៀតទេ)។",
                        InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Menu", callback_data="br:menu")]]),
                    )
                    await _notify_admins(
                        context.bot,
                        f"⚠️ <b>Imported YL Buy Failed #{order['order_code']}</b>\n🛠️ {html.escape(t['name'])}\nError: <code>{html.escape(ref_or_err)}</code>\n\n{info_block}",
                        InlineKeyboardMarkup([[InlineKeyboardButton("📦 Open Order", callback_data=f"br_adm:ord_view:{order['id']}", style="danger")]]),
                    )
                return

            if mode == "INSTANT":
                ok, err = await _deliver_order_to_customer(
                    context.bot,
                    order,
                    access_link=t.get("access_link", ""),
                    file_id=t.get("file_id"),
                    login_instructions=t.get("login_instructions", ""),
                    delivered_by=0,
                )
                if ok:
                    await _edit_or_send(
                        update,
                        f"✅ <b>ទិញជោគជ័យ! Order #{order['order_code']}</b>\n\n"
                        f"🛠️ Tool: <b>{html.escape(t['name'])}</b>\n"
                        f"💵 ចំនួនប្រាក់: <b>{_fmt(price, currency)}</b>\n"
                        f"📌 ស្ថានភាព: <b>✅ COMPLETED</b>\n\n"
                        f"{info_block}\n\n"
                        "🎁 Link/File ត្រូវបានផ្ញើជូនអ្នករួចរាល់!",
                        InlineKeyboardMarkup([[InlineKeyboardButton("📦 My Orders", callback_data="br:my_orders:0", style="primary")], [InlineKeyboardButton("🔙 Menu", callback_data="br:menu")]]),
                    )
                    await _notify_admins(
                        context.bot,
                        f"🛒 <b>New Instant Buy #{order['order_code']}</b>\n👤 {html.escape(user.first_name or str(user.id))} (ID: <code>{user.id}</code>)\n🛠️ {html.escape(t['name'])}\n💵 {_fmt(price, currency)} • ✅ COMPLETED\n\n{info_block}",
                    )
                else:
                    await _edit_or_send(
                        update,
                        f"⚠️ <b>Order #{order['order_code']} បង់ប្រាក់ជោគជ័យ ប៉ុន្តែផ្ញើ File មិនបាន!</b>\nAdmin នឹងផ្ញើជូនអ្នកម្តងទៀតភ្លាមៗ (មិនកាត់ Credit ស្ទួនទេ)។",
                        InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Menu", callback_data="br:menu")]]),
                    )
                    await _notify_admins(
                        context.bot,
                        f"⚠️ <b>DELIVERY_FAILED #{order['order_code']}</b>\n🛠️ {html.escape(t['name'])}\n{info_block}\nError: <code>{html.escape(err)}</code>",
                        InlineKeyboardMarkup([[InlineKeyboardButton("🔁 Retry Delivery", callback_data=f"br_adm:retry:{order['id']}", style="success")]]),
                    )
            else:
                if order_notifier._claim_notif_key("TOOL_BUY", order["order_code"], "PENDING"):
                    pend_txt = order_notifier.build_customer_order_message(
                        order["order_code"], t["name"], price, "TOOL_BUY", "MANUAL", "PENDING", currency=currency
                    )
                    await _edit_or_send(
                        update,
                        pend_txt + f"\n\n{info_block}",
                        InlineKeyboardMarkup([[InlineKeyboardButton("📦 My Orders", callback_data="br:my_orders:0", style="primary")], [InlineKeyboardButton("🔙 Menu", callback_data="br:menu")]]),
                    )
                await _notify_admins(
                    context.bot,
                    f"🛒 <b>New Manual Buy Order #{order['order_code']}</b>\n"
                    f"👤 {html.escape(user.first_name or str(user.id))} (ID: <code>{user.id}</code>)\n"
                    f"🛠️ {html.escape(t['name'])}\n💵 {_fmt(price, currency)} • ⏳ PENDING\n\n{info_block}",
                    InlineKeyboardMarkup([[InlineKeyboardButton("📦 Open Order", callback_data=f"br_adm:ord_view:{order['id']}", style="primary")]]),
                )
        finally:
            _IN_FLIGHT.discard(lock_key)

    # ---------------- OPTIONAL & DYNAMIC CUSTOMER INFO FLOW ----------------
    async def _df_ask_next(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        draft = context.user_data.get("br_df_draft") or {}
        fields = draft.get("fields") or []
        idx = int(draft.get("idx") or 0)
        if idx >= len(fields):
            return await _df_show_summary(update, context)
        f = fields[idx]
        fname = str(f.get("field_name") or f"Field {idx + 1}")
        fdesc = str(f.get("field_desc") or "").strip()
        ftype = str(f.get("field_type") or "TEXT").upper()
        fmode = str(f.get("mode") or "REQUIRED").upper()
        kb_rows = []
        if fmode == "OPTIONAL":
            kb_rows.append([InlineKeyboardButton("⏭️ Skip (Optional)", callback_data="br:df_skip", style="primary")])
        kb_rows.append([InlineKeyboardButton("🔙 Cancel", callback_data="br:df_cancel", style="danger")])
        msg = (
            f"📝 <b>បំពេញព័ត៌មាន ({idx + 1}/{len(fields)})</b>\n\n"
            f"🔹 <b>{html.escape(fname)}</b> ({ftype}) — "
            + ("<b>REQUIRED</b>" if fmode == "REQUIRED" else "<i>OPTIONAL</i>")
            + (f"\nℹ️ {html.escape(fdesc)}" if fdesc else "")
            + "\n\n👇 សូមវាយបញ្ចូលព័ត៌មានខាងក្រោម៖"
        )
        if update.callback_query:
            await _edit_or_send(update, msg, InlineKeyboardMarkup(kb_rows))
        else:
            await update.message.reply_text(msg, reply_markup=InlineKeyboardMarkup(kb_rows), parse_mode="HTML")
        return DF_INPUT

    async def df_input_txt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        draft = context.user_data.get("br_df_draft")
        if not draft:
            return ConversationHandler.END
        fields = draft.get("fields") or []
        idx = int(draft.get("idx") or 0)
        if idx >= len(fields):
            return await _df_show_summary(update, context)
        f = fields[idx]
        val = (update.message.text or "").strip()
        err = validate_dynamic_field_value(f.get("field_type", "TEXT"), f.get("field_name", ""), f.get("mode", "REQUIRED"), val)
        if err:
            await update.message.reply_text(err)
            return DF_INPUT
        draft["values"][str(f["field_name"])] = val
        draft["idx"] = idx + 1
        return await _df_ask_next(update, context)

    async def df_skip_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        draft = context.user_data.get("br_df_draft")
        if not draft:
            await q.answer()
            return ConversationHandler.END
        fields = draft.get("fields") or []
        idx = int(draft.get("idx") or 0)
        if idx < len(fields) and str(fields[idx].get("mode", "")).upper() == "REQUIRED":
            await q.answer("⚠️ Field នេះជា REQUIRED មិនអាច Skip បានទេ!", show_alert=True)
            return DF_INPUT
        await q.answer()
        if idx < len(fields):
            draft["values"][str(fields[idx]["field_name"])] = ""
        draft["idx"] = idx + 1
        return await _df_ask_next(update, context)

    async def _df_show_summary(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        draft = context.user_data.get("br_df_draft") or {}
        tid = int(draft.get("tid") or 0)
        otype = str(draft.get("order_type") or "BUY")
        dur = str(draft.get("dur") or "")
        t = brdb.get_tool(tid)
        if not t:
            return ConversationHandler.END
        if otype == "RENT":
            pmap = {"HOURLY": t["rent_hourly_price"], "DAILY": t["rent_daily_price"], "MONTHLY": t["rent_monthly_price"], "YEARLY": t["rent_yearly_price"]}
            price = round(float(pmap.get(dur, 0) or 0), 2)
        else:
            price = round(float(t.get("buy_price") or 0), 2)
        vals = draft.get("values") or {}
        val_lines = "\n".join(
            f"• {html.escape(k)}: " + (f"<code>{html.escape(str(v))}</code>" if v else "<i>Skipped (Optional)</i>")
            for k, v in vals.items()
        ) or "<i>(No fields)</i>"
        dur_line = f"⏱️ Duration: <b>{DUR_LABELS.get(dur, dur)}</b>\n" if otype == "RENT" else ""
        msg = (
            f"📋 <b>សង្ខេបការកម្ម៉ង់ ({otype})</b>\n\n"
            f"🛠️ Product: <b>{html.escape(t['name'])}</b>\n"
            f"{dur_line}"
            f"💵 Amount: <b>{_fmt(price, currency)}</b>\n\n"
            f"📝 <b>Submitted Info:</b>\n{val_lines}\n\n"
            "👇 ចុច Confirm ដើម្បីបន្តបង់ប្រាក់៖"
        )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(f"✅ Confirm & Pay ({_fmt(price, currency)})", callback_data="br:df_pay", style="success")],
                [InlineKeyboardButton("🔙 Cancel", callback_data="br:df_cancel", style="danger")],
            ]
        )
        if update.callback_query:
            await _edit_or_send(update, msg, kb)
        else:
            await update.message.reply_text(msg, reply_markup=kb, parse_mode="HTML")
        return DF_CONFIRM

    async def df_pay_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        draft = context.user_data.pop("br_df_draft", None) or {}
        tid = int(draft.get("tid") or 0)
        otype = str(draft.get("order_type") or "BUY")
        dur = str(draft.get("dur") or "")
        vals = draft.get("values") or {}
        if otype == "RENT":
            await execute_rent(update, context, tid, dur, dynamic_fields=vals)
        else:
            await execute_buy(update, context, tid, dynamic_fields=vals)
        return ConversationHandler.END

    async def df_cancel_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        await q.answer()
        draft = context.user_data.pop("br_df_draft", None) or {}
        tid = int(draft.get("tid") or 0)
        otype = str(draft.get("order_type") or "BUY")
        if tid and otype == "RENT":
            await show_rent_detail(update, context, tid)
        elif tid:
            await show_buy_detail(update, context, tid)
        else:
            await show_customer_menu(update, context)
        return ConversationHandler.END

    async def cb_buy_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        try:
            tid = int(q.data.rsplit(":", 1)[1])
            t = brdb.get_tool(tid)
            if not t or not t["buy_enabled"] or not t["is_available"]:
                await q.answer("⚠️ Tool នេះមិនអាចទិញបានទេ!", show_alert=True)
                return ConversationHandler.END
            dyn_fields = brdb.list_tool_fields(tid, scope="BUY", include_skip=False)
            if dyn_fields:
                await q.answer()
                context.user_data["br_df_draft"] = {"tid": tid, "order_type": "BUY", "dur": "", "fields": dyn_fields, "idx": 0, "values": {}}
                return await _df_ask_next(update, context)
            await q.answer()
            context.user_data["br_buy_info"] = {"tid": tid, "username": "", "gmail": "", "phone": ""}
            kb = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("⏭️ Skip", callback_data="br:buy_skip:username", style="primary"),
                        InlineKeyboardButton("✅ Continue & Pay Now", callback_data="br:buy_skip:all", style="success"),
                    ],
                    [InlineKeyboardButton("🔙 ត្រឡប់", callback_data="br:buy_cancel", style="danger")],
                ]
            )
            await _edit_or_send(
                update,
                f"👤 <b>ព័ត៌មានអតិថិជន (Optional — 1/3)</b>\n"
                f"🛠️ Tool: <b>{html.escape(t['name'])}</b>\n\n"
                "សូមវាយបញ្ចូល <b>Username</b> (ប្រសិនបើ Tool ត្រូវការបើកដំណើរការ)\n"
                "ឬចុច <b>Skip</b> ដើម្បីរំលង៖",
                kb,
            )
            return CB_USERNAME
        except Exception:
            logger.exception("cb_buy_start failed")
            try:
                await q.answer("⚠️ មានបញ្ហា សូមសាកល្បងម្តងទៀត!", show_alert=True)
            except Exception:
                pass
            return ConversationHandler.END

    async def cb_buy_username_txt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        info = context.user_data.setdefault("br_buy_info", {})
        info["username"] = (update.message.text or "").strip()[:120]
        return await _cb_ask_gmail(update, context)

    async def _cb_ask_gmail(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("⏭️ Skip", callback_data="br:buy_skip:gmail", style="primary"),
                    InlineKeyboardButton("✅ Continue", callback_data="br:buy_skip:all", style="success"),
                ],
                [InlineKeyboardButton("🔙 ត្រឡប់", callback_data="br:buy_cancel", style="danger")],
            ]
        )
        msg = (
            "📧 <b>ព័ត៌មានអតិថិជន (Optional — 2/3)</b>\n\n"
            "សូមវាយបញ្ចូល <b>Gmail</b> ឬចុច <b>Skip</b> ដើម្បីរំលង៖"
        )
        if update.callback_query:
            await _edit_or_send(update, msg, kb)
        else:
            await update.message.reply_text(msg, reply_markup=kb, parse_mode="HTML")
        return CB_GMAIL

    async def cb_buy_gmail_txt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        info = context.user_data.setdefault("br_buy_info", {})
        info["gmail"] = (update.message.text or "").strip()[:160]
        return await _cb_ask_phone(update, context)

    async def _cb_ask_phone(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("⏭️ Skip", callback_data="br:buy_skip:phone", style="primary"),
                    InlineKeyboardButton("✅ Continue", callback_data="br:buy_skip:all", style="success"),
                ],
                [InlineKeyboardButton("🔙 ត្រឡប់", callback_data="br:buy_cancel", style="danger")],
            ]
        )
        msg = (
            "📞 <b>ព័ត៌មានអតិថិជន (Optional — 3/3)</b>\n\n"
            "សូមវាយបញ្ចូល <b>Phone Number</b> ឬចុច <b>Skip</b> ដើម្បីរំលង៖"
        )
        if update.callback_query:
            await _edit_or_send(update, msg, kb)
        else:
            await update.message.reply_text(msg, reply_markup=kb, parse_mode="HTML")
        return CB_PHONE

    async def cb_buy_phone_txt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        info = context.user_data.setdefault("br_buy_info", {})
        info["phone"] = (update.message.text or "").strip()[:60]
        return await _cb_show_confirm(update, context)

    async def _cb_show_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        info = context.user_data.get("br_buy_info") or {}
        tid = int(info.get("tid") or 0)
        t = brdb.get_tool(tid)
        if not t:
            return ConversationHandler.END
        price = round(float(t["buy_price"]), 2)
        u_txt = html.escape(info.get("username") or "Not Provided")
        g_txt = html.escape(info.get("gmail") or "Not Provided")
        p_txt = html.escape(info.get("phone") or "Not Provided")
        msg = (
            f"🛒 <b>បញ្ជាក់ការទិញ {html.escape(t['name'])}</b>\n"
            f"💵 តម្លៃ: <b>{_fmt(price, currency)}</b>\n\n"
            f"👤 Username: <code>{u_txt}</code>\n"
            f"📧 Gmail: <code>{g_txt}</code>\n"
            f"📞 Phone: <code>{p_txt}</code>\n\n"
            "👇 ចុច <b>Continue</b> ដើម្បីបង់ប្រាក់ ឬ <b>Skip</b> ដើម្បីរំលងព័ត៌មាន៖"
        )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(f"✅ Continue & Pay ({_fmt(price, currency)})", callback_data="br:buy_pay:use", style="success")],
                [InlineKeyboardButton(f"⏭️ Skip Info & Pay ({_fmt(price, currency)})", callback_data="br:buy_pay:skip", style="primary")],
                [InlineKeyboardButton("🔙 ត្រឡប់", callback_data="br:buy_cancel", style="danger")],
            ]
        )
        if update.callback_query:
            await _edit_or_send(update, msg, kb)
        else:
            await update.message.reply_text(msg, reply_markup=kb, parse_mode="HTML")
        return CB_CONFIRM

    async def cb_buy_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        await q.answer()
        step = q.data.rsplit(":", 1)[1]
        if step == "username":
            return await _cb_ask_gmail(update, context)
        if step == "gmail":
            return await _cb_ask_phone(update, context)
        return await _cb_show_confirm(update, context)

    async def cb_buy_pay(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        mode = q.data.rsplit(":", 1)[1]
        info = context.user_data.pop("br_buy_info", {}) or {}
        tid = int(info.get("tid") or 0)
        if mode == "skip":
            await execute_buy(update, context, tid)
        else:
            await execute_buy(
                update,
                context,
                tid,
                cust_username=str(info.get("username") or ""),
                cust_gmail=str(info.get("gmail") or ""),
                cust_phone=str(info.get("phone") or ""),
            )
        return ConversationHandler.END

    async def cb_buy_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        await q.answer()
        info = context.user_data.pop("br_buy_info", {}) or {}
        tid = int(info.get("tid") or 0)
        if tid:
            await show_buy_detail(update, context, tid)
        else:
            await show_customer_menu(update, context)
        return ConversationHandler.END

    async def show_rent_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, tid: int) -> None:
        last_pg = int(context.user_data.get("br_last_page_RENT", 0) or 0)
        t = brdb.get_tool(tid)
        if not t or not t["rent_enabled"] or not t["is_available"]:
            await _edit_or_send(update, "⚠️ Tool នេះមិនអាចជួលបានទេ។", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data=f"br:rent_list:{last_pg}")]]))
            return
        durs = [
            ("HOURLY", t["rent_hourly_price"]),
            ("DAILY", t["rent_daily_price"]),
            ("MONTHLY", t["rent_monthly_price"]),
            ("YEARLY", t["rent_yearly_price"]),
        ]
        hrs_lbl = str(t.get("rent_hours_label") or "").strip()
        day_lbl = str(t.get("rent_daily_label") or "").strip()
        mon_lbl = str(t.get("rent_monthly_label") or "").strip()
        yr_lbl = str(t.get("rent_yearly_label") or "").strip()
        active_durs = [(d, p) for d, p in durs if float(p or 0) > 0]
        rows = []
        for d, p in active_durs:
            if hrs_lbl and (d == "HOURLY" or (not day_lbl and len(active_durs) == 1 and d == "DAILY")):
                rows.append([InlineKeyboardButton(f"⏱️ {hrs_lbl}/{_fmt(p, currency)}", callback_data=f"br:rent_pick:{tid}:{d}", style="primary")])
            elif day_lbl and d == "DAILY":
                rows.append([InlineKeyboardButton(f"📅 {day_lbl}/{_fmt(p, currency)}", callback_data=f"br:rent_pick:{tid}:{d}", style="primary")])
            elif mon_lbl and d == "MONTHLY":
                rows.append([InlineKeyboardButton(f"🗓️ {mon_lbl}/{_fmt(p, currency)}", callback_data=f"br:rent_pick:{tid}:{d}", style="primary")])
            elif yr_lbl and d == "YEARLY":
                rows.append([InlineKeyboardButton(f"📆 {yr_lbl}/{_fmt(p, currency)}", callback_data=f"br:rent_pick:{tid}:{d}", style="primary")])
            elif len(active_durs) == 1 and d == "DAILY":
                rows.append([InlineKeyboardButton(f"⏳ Rent • {_fmt(p, currency)}", callback_data=f"br:rent_pick:{tid}:{d}", style="primary")])
            else:
                rows.append([InlineKeyboardButton(f"{DUR_LABELS[d]} • {_fmt(p, currency)}", callback_data=f"br:rent_pick:{tid}:{d}", style="primary")])
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data=f"br:rent_list:{last_pg}", style="danger")])
        mode_lbl = "⚡ Instant Delivery" if t["rent_delivery_mode"] == "INSTANT" else "👨‍💻 Manual Delivery"
        desc_txt = str(t.get("description") or "").replace("Instant YounLocker Service", "Instant").replace("YounLocker Service", "Instant")
        txt = (
            f"⏳ <b>{html.escape(t['name'])}</b>\n"
            f"📂 Category: <b>{html.escape(t['category'])}</b>\n"
            f"🚚 Delivery: <b>{mode_lbl}</b>\n\n"
            + (f"📝 {html.escape(desc_txt)}\n\n" if desc_txt else "")
            + "👇 សូមជ្រើសរើសរយៈពេលជួល៖"
        )
        q = update.callback_query
        if t.get("image_file_id") and q and q.message:
            try:
                await q.message.delete()
            except Exception:
                pass
            await q.message.chat.send_photo(photo=t["image_file_id"], caption=txt[:1024], reply_markup=InlineKeyboardMarkup(rows), parse_mode="HTML")
        else:
            await _edit_or_send(update, txt, InlineKeyboardMarkup(rows))

    async def show_rent_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE, tid: int, dur: str) -> None:
        t = brdb.get_tool(tid)
        price_map = {
            "HOURLY": t["rent_hourly_price"] if t else 0,
            "DAILY": t["rent_daily_price"] if t else 0,
            "MONTHLY": t["rent_monthly_price"] if t else 0,
            "YEARLY": t["rent_yearly_price"] if t else 0,
        }
        price = float(price_map.get(dur, 0) or 0)
        if not t or price <= 0:
            last_pg = int(context.user_data.get("br_last_page_RENT", 0) or 0)
            await _edit_or_send(update, "⚠️ ជម្រើសជួលមិនត្រឹមត្រូវ។", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data=f"br:rent_list:{last_pg}")]]))
            return
        bal = db.get_user_credit(update.effective_user.id)
        txt = (
            f"⏳ <b>បញ្ជាក់ការជួល Tool</b>\n\n"
            f"🛠️ Tool: <b>{html.escape(t['name'])}</b>\n"
            f"⏱️ រយៈពេល: <b>{DUR_LABELS.get(dur, dur)}</b>\n"
            f"💵 តម្លៃសរុប: <b>{_fmt(price, currency)}</b>\n"
            f"💰 Credit របស់អ្នក: <b>{_fmt(bal, currency)}</b>"
        )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(f"✅ Confirm Rental ({_fmt(price, currency)})", callback_data=f"br:rent_confirm:{tid}:{dur}", style="success")],
                [InlineKeyboardButton("🔙 ត្រឡប់", callback_data=f"br:rent_view:{tid}", style="danger")],
            ]
        )
        await _edit_or_send(update, txt, kb)

    async def cb_rent_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        _, _, tid_s, dur = q.data.split(":", 3)
        tid = int(tid_s)
        dyn_fields = brdb.list_tool_fields(tid, scope="RENT", include_skip=False)
        if dyn_fields:
            await q.answer()
            context.user_data["br_df_draft"] = {"tid": tid, "order_type": "RENT", "dur": dur, "fields": dyn_fields, "idx": 0, "values": {}}
            return await _df_ask_next(update, context)
        await q.answer()
        await show_rent_confirm(update, context, tid, dur)
        return ConversationHandler.END

    async def execute_rent(
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        tid: int,
        dur: str,
        dynamic_fields: dict | None = None,
    ) -> None:
        q = update.callback_query
        user = update.effective_user
        lock_key = (user.id, f"rent:{tid}:{dur}")
        if lock_key in _IN_FLIGHT:
            await q.answer("⏳ កំពុងដំណើរការ សូមរង់ចាំបន្តិច!", show_alert=True)
            return
        _IN_FLIGHT.add(lock_key)
        try:
            t = brdb.get_tool(tid)
            price_map = {
                "HOURLY": t["rent_hourly_price"] if t else 0,
                "DAILY": t["rent_daily_price"] if t else 0,
                "MONTHLY": t["rent_monthly_price"] if t else 0,
                "YEARLY": t["rent_yearly_price"] if t else 0,
            }
            price = round(float(price_map.get(dur, 0) or 0), 2)
            if not t or not t["rent_enabled"] or not t["is_available"] or price <= 0:
                await q.answer("⚠️ Tool នេះមិនអាចជួលបានទេ!", show_alert=True)
                return
            if not db.deduct_user_credit(user.id, price):
                bal = db.get_user_credit(user.id)
                await q.answer(f"⚠️ Credit មិនគ្រប់គ្រាន់! (មាន {_fmt(bal, currency)} / ត្រូវការ {_fmt(price, currency)})", show_alert=True)
                return

            mode = str(t["rent_delivery_mode"]).upper()
            tx_ref = f"br_rent:{user.id}:{tid}:{dur}:{int(q.message.message_id) if q.message else 0}:{q.id}"
            order = brdb.create_br_order(
                user_id=user.id,
                username=user.username,
                customer_name=user.first_name or "Customer",
                tool_id=tid,
                tool_name=t["name"],
                order_type="RENT",
                rental_duration=dur,
                amount_paid=price,
                delivery_mode=mode,
                payment_tx_ref=tx_ref,
                initial_status="PENDING",
                dynamic_fields=dynamic_fields,
            )
            await q.answer("✅ បង់ប្រាក់ជោគជ័យ!", show_alert=False)
            df_block = format_dynamic_fields_html(order, for_admin=True)
            df_suffix = f"\n\n{df_block}" if df_block else ""
            import younlocker_db as yldb, younlocker_module as ylm
            imp = yldb.get_imported_by_tool_id(tid)
            if imp:
                ok_yl, ref_or_err = await asyncio.to_thread(ylm.submit_imported_br_order_sync, order, str(imp["service_id"]))
                if ok_yl:
                    done_now, code_now = await asyncio.to_thread(ylm.poll_single_imported_br_order_sync, order["id"], getattr(context.bot, "token", ""))
                    if done_now:
                        await _edit_or_send(
                            update,
                            f"✅ <b>ជួល Tool ជោគជ័យ! Order #{order['order_code']}</b>\n\n"
                            f"🛠️ Tool: <b>{html.escape(t['name'])}</b> ({DUR_LABELS.get(dur, dur)})\n"
                            f"🔖 Provider Ref: <code>{html.escape(ref_or_err)}</code>\n"
                            f"📊 Status: <b>✅ COMPLETED</b>\n"
                            f"🎁 Result:\n<code>{html.escape(code_now or 'Completed')}</code>",
                            InlineKeyboardMarkup([[InlineKeyboardButton("📦 My Orders", callback_data="br:my_orders:0", style="primary")], [InlineKeyboardButton("🔙 Menu", callback_data="br:menu")]]),
                        )
                    else:
                        await _edit_or_send(
                            update,
                            f"✅ <b>បង់ប្រាក់ជោគជ័យ! Order #{order['order_code']}</b>\n\n"
                            f"🛠️ Tool: <b>{html.escape(t['name'])}</b> ({DUR_LABELS.get(dur, dur)})\n"
                            f"🔖 Provider Ref: <code>{html.escape(ref_or_err)}</code>\n"
                            f"📊 Status: <b>⚙️ PROCESSING</b>{df_suffix}",
                            InlineKeyboardMarkup([[InlineKeyboardButton("📦 My Orders", callback_data="br:my_orders:0", style="primary")], [InlineKeyboardButton("🔙 Menu", callback_data="br:menu")]]),
                        )
                    await _notify_admins(
                        context.bot,
                        f"🌐 <b>Imported YounLocker Rent #{order['order_code']}</b>\n👤 {html.escape(user.first_name or str(user.id))} (ID: <code>{user.id}</code>)\n🛠️ {html.escape(t['name'])} ({dur})\n💵 {_fmt(price, currency)} • Ref: <code>{html.escape(ref_or_err)}</code>{df_suffix}",
                    )
                else:
                    await _edit_or_send(
                        update,
                        f"⚠️ <b>Order #{order['order_code']} បង់ប្រាក់ជោគជ័យ ប៉ុន្តែកំពុងរង់ចាំ Admin ពិនិត្យ!</b>\nAdmin នឹងដោះស្រាយជូនអ្នកភ្លាមៗ (មិនកាត់ Credit ម្តងទៀតទេ)។",
                        InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Menu", callback_data="br:menu")]]),
                    )
                    await _notify_admins(
                        context.bot,
                        f"⚠️ <b>Imported YL Rent Failed #{order['order_code']}</b>\n🛠️ {html.escape(t['name'])} ({dur})\nError: <code>{html.escape(ref_or_err)}</code>{df_suffix}",
                        InlineKeyboardMarkup([[InlineKeyboardButton("📦 Open Order", callback_data=f"br_adm:ord_view:{order['id']}", style="danger")]]),
                    )
                return

            if mode == "INSTANT":
                # IMPORTANT TIMER RULE: No parallel timer; source tool starts its own timer on login.
                ok, err = await _deliver_order_to_customer(
                    context.bot,
                    order,
                    access_link=t.get("access_link", ""),
                    file_id=t.get("file_id"),
                    login_instructions=t.get("login_instructions", ""),
                    rental_activation_info="",
                    delivered_by=0,
                )
                if ok:
                    await _edit_or_send(
                        update,
                        f"✅ <b>ជួល Tool ជោគជ័យ! Order #{order['order_code']}</b>\n\n"
                        f"🛠️ Tool: <b>{html.escape(t['name'])}</b>\n"
                        f"⏱️ រយៈពេល: <b>{DUR_LABELS.get(dur, dur)}</b>\n"
                        f"💵 ចំនួនប្រាក់: <b>{_fmt(price, currency)}</b>\n"
                        f"📌 ស្ថានភាព: <b>✅ COMPLETED</b>\n\n"
                        "🎁 Link/ព័ត៌មាន Login ត្រូវបានផ្ញើជូនអ្នករួចរាល់! (ម៉ោងជួលនឹងរាប់ដោយស្វ័យប្រវត្តិនៅក្នុង Tool ផ្ទាល់ពេលអ្នក Login)",
                        InlineKeyboardMarkup([[InlineKeyboardButton("📦 My Orders", callback_data="br:my_orders:0", style="primary")], [InlineKeyboardButton("🔙 Menu", callback_data="br:menu")]]),
                    )
                    await _notify_admins(
                        context.bot,
                        f"⏳ <b>New Instant Rent #{order['order_code']}</b>\n👤 {html.escape(user.first_name or str(user.id))}\n🛠️ {html.escape(t['name'])} ({dur})\n💵 {_fmt(price, currency)} • ✅ COMPLETED{df_suffix}",
                    )
                else:
                    await _edit_or_send(
                        update,
                        f"⚠️ <b>Order #{order['order_code']} បង់ប្រាក់ជោគជ័យ ប៉ុន្តែផ្ញើមិនបាន!</b> Admin នឹងផ្ញើជូនអ្នកម្តងទៀតភ្លាមៗ។",
                        InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Menu", callback_data="br:menu")]]),
                    )
                    await _notify_admins(
                        context.bot,
                        f"⚠️ <b>DELIVERY_FAILED #{order['order_code']}</b>\n🛠️ {html.escape(t['name'])}\nError: <code>{html.escape(err)}</code>",
                        InlineKeyboardMarkup([[InlineKeyboardButton("🔁 Retry Delivery", callback_data=f"br_adm:retry:{order['id']}", style="success")]]),
                    )
            else:
                if order_notifier._claim_notif_key("TOOL_RENT", order["order_code"], "PENDING"):
                    pend_txt = order_notifier.build_customer_order_message(
                        order["order_code"], t["name"], price, "TOOL_RENT", "MANUAL", "PENDING", duration=dur, currency=currency
                    )
                    await _edit_or_send(
                        update,
                        pend_txt,
                        InlineKeyboardMarkup([[InlineKeyboardButton("📦 My Orders", callback_data="br:my_orders:0", style="primary")], [InlineKeyboardButton("🔙 Menu", callback_data="br:menu")]]),
                    )
                await _notify_admins(
                    context.bot,
                    f"⏳ <b>New Manual Rent Order #{order['order_code']}</b>\n"
                    f"👤 {html.escape(user.first_name or str(user.id))} (ID: <code>{user.id}</code>)\n"
                    f"🛠️ {html.escape(t['name'])} ({dur})\n💵 {_fmt(price, currency)} • ⏳ PENDING{df_suffix}",
                    InlineKeyboardMarkup([[InlineKeyboardButton("📦 Open Order", callback_data=f"br_adm:ord_view:{order['id']}", style="primary")]]),
                )
        finally:
            _IN_FLIGHT.discard(lock_key)

    async def show_my_orders(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0) -> None:
        uid = update.effective_user.id
        orders = brdb.get_user_br_orders(uid, limit=30)
        per_page = 6
        max_page = max(0, (len(orders) - 1) // per_page)
        page = max(0, min(page, max_page))
        chunk = orders[page * per_page : (page + 1) * per_page]
        rows = [
            [InlineKeyboardButton(f"{STATUS_BADGES.get(o['status'], o['status'])} • #{o['order_code']} • {o['tool_name'][:18]}", callback_data=f"br:ord_view:{o['id']}")]
            for o in chunk
        ]
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️ មុន", callback_data=f"br:my_orders:{page - 1}"))
        if page < max_page:
            nav.append(InlineKeyboardButton("បន្ទាប់ ➡️", callback_data=f"br:my_orders:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="br:menu", style="danger")])
        await _edit_or_send(
            update,
            f"📦 <b>My Orders ({len(orders)})</b>\n" + ("ចុចលើការកម្ម៉ង់ដើម្បីមើលព័ត៌មានលម្អិត៖" if chunk else "អ្នកមិនទាន់មានការកម្ម៉ង់ទេ។"),
            InlineKeyboardMarkup(rows),
        )

    async def show_my_order_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, oid: int) -> None:
        uid = update.effective_user.id
        o = brdb.get_br_order(oid)
        if not o or int(o["user_id"]) != int(uid):
            await _edit_or_send(update, "⛔ រកមិនឃើញ Order នេះទេ។", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="br:my_orders:0")]]))
            return
        d = brdb.get_br_order_delivery(oid)
        lines = [
            f"📦 <b>Order #{html.escape(o['order_code'])}</b>",
            f"🛠️ Tool: <b>{html.escape(o['tool_name'])}</b>",
            f"📌 Type: <b>{o['order_type']}</b>" + (f" ({DUR_LABELS.get(o['rental_duration'], o['rental_duration'])})" if o.get("rental_duration") else ""),
            f"💵 Amount Paid: <b>{_fmt(o['amount_paid'], currency)}</b>",
            f"🕒 Order Date: <code>{o['created_at']}</code>",
            f"📊 Status: <b>{STATUS_BADGES.get(o['status'], o['status'])}</b>",
        ]
        df_block = format_dynamic_fields_html(o, for_admin=False)
        if df_block:
            lines.append("\n" + df_block)
        if d and o["status"] == "COMPLETED":
            lines.append("\n🎁 <b>Delivery Information:</b>")
            if d.get("rental_activation_info"):
                lines.append(f"📅 Activation: <code>{html.escape(d['rental_activation_info'])}</code>")
            if d.get("access_link"):
                lines.append(f"🔗 Link: {html.escape(d['access_link'])}")
            if d.get("login_instructions"):
                lines.append(f"📋 Instructions:\n<code>{html.escape(d['login_instructions'])}</code>")
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("💰 Request Refund / Support", callback_data="support:menu", style="primary")],
                [InlineKeyboardButton("🔙 My Orders", callback_data="br:my_orders:0", style="danger")],
            ]
        )
        await _edit_or_send(update, "\n".join(lines), kb)

    # ---------------- ADMIN MANAGEMENT ROOM ----------------
    async def show_admin_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_admin_fn(update.effective_user.id):
            return
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("➕ Add New Tool", callback_data="br_adm:add_tool", style="success")],
                [
                    InlineKeyboardButton("🛒 Manage Buy Tools", callback_data="br_adm:tools:buy:0", style="primary"),
                    InlineKeyboardButton("⏳ Manage Rent Tools", callback_data="br_adm:tools:rent:0", style="primary"),
                ],
                [InlineKeyboardButton("🔎 Search / Edit / Delete Tool", callback_data="br_adm:search_tool", style="primary")],
                [
                    InlineKeyboardButton("⏳ Pending Orders", callback_data="br_adm:ords:PENDING:0", style="primary"),
                    InlineKeyboardButton("⚙️ Processing Orders", callback_data="br_adm:ords:PROCESSING:0", style="primary"),
                ],
                [
                    InlineKeyboardButton("✅ Completed Orders", callback_data="br_adm:ords:COMPLETED:0", style="success"),
                    InlineKeyboardButton("❌ Cancelled Orders", callback_data="br_adm:ords:CANCELLED:0", style="danger"),
                ],
                [
                    InlineKeyboardButton("⚠️ Delivery Failed", callback_data="br_adm:ords:DELIVERY_FAILED:0", style="danger"),
                    InlineKeyboardButton("🔍 Search Orders", callback_data="br_adm:search_ord", style="primary"),
                ],
                [InlineKeyboardButton("📜 Order History (All)", callback_data="br_adm:ords:ALL:0", style="primary")],
                [InlineKeyboardButton("🔙 Back to Admin Menu", callback_data="admin:menu", style="danger")],
            ]
        )
        await _edit_or_send(update, "🛠️ <b>Buy & Rent Management Room (Admin)</b>", kb)

    async def show_admin_tools_list(update: Update, context: ContextTypes.DEFAULT_TYPE, kind: str, page: int = 0) -> None:
        if not is_admin_fn(update.effective_user.id):
            return
        tools = brdb.list_tools(buy_only=(kind == "buy"), rent_only=(kind == "rent"))
        per_page = 8
        max_page = max(0, (len(tools) - 1) // per_page)
        page = max(0, min(page, max_page))
        context.user_data["br_adm_last_tools"] = (kind, page)
        chunk = tools[page * per_page : (page + 1) * per_page]
        rows = [
            [InlineKeyboardButton(f"{'🟢' if t['is_available'] else '🔴'} {t['name']} • Buy:{_fmt(t['buy_price'], currency)}", callback_data=f"br_adm:tool_view:{t['id']}")]
            for t in chunk
        ]
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️", callback_data=f"br_adm:tools:{kind}:{page - 1}"))
        if page < max_page:
            nav.append(InlineKeyboardButton("➡️", callback_data=f"br_adm:tools:{kind}:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="br_adm:menu", style="danger")])
        await _edit_or_send(update, f"📋 <b>Manage {'Buy' if kind == 'buy' else 'Rent'} Tools ({len(tools)})</b>", InlineKeyboardMarkup(rows))

    async def show_admin_tool_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, tid: int) -> None:
        if not is_admin_fn(update.effective_user.id):
            return
        t = brdb.get_tool(tid)
        if not t:
            await _edit_or_send(update, "⚠️ រកមិនឃើញ Tool នេះទេ។", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="br_adm:menu")]]))
            return
        rent_prices = [float(t[k] or 0) for k in ("rent_hourly_price", "rent_daily_price", "rent_monthly_price", "rent_yearly_price") if float(t[k] or 0) > 0]
        main_price = float(t["buy_price"] or 0) if t["buy_enabled"] else (min(rent_prices) if rent_prices else 0.0)
        yl_cost_line = ""
        try:
            import younlocker_db as yldb
            imp = yldb.get_imported_by_tool_id(tid)
            if imp:
                sup_p = float(imp.get("supplier_price") or 0)
                prof_p = round(main_price - sup_p, 2)
                yl_cost_line = (
                    f"🌐 YounLocker Cost: <b>{_fmt(sup_p, currency)}</b> (ID: <code>{html.escape(str(imp.get('service_id') or ''))}</code>)\n"
                    f"📈 Profit: <b>{_fmt(prof_p, currency)}</b>\n"
                )
        except Exception:
            pass
        txt = (
            f"🛠️ <b>{html.escape(t['name'])}</b> (ID: {t['id']})\n"
            f"📂 Category: <b>{html.escape(t['category'])}</b>\n"
            f"{yl_cost_line}"
            f"💵 Price: <b>{_fmt(main_price, currency)}</b>\n"
            f"📊 Available: <b>{'✅ YES' if t['is_available'] else '🔴 NO'}</b>\n"
            f"🛒 Buy: <b>{'ON' if t['buy_enabled'] else 'OFF'}</b> • <b>{t['buy_delivery_mode']}</b>\n"
            f"⏳ Rent: <b>{'ON' if t['rent_enabled'] else 'OFF'}</b> • <b>{t['rent_delivery_mode']}</b>\n"
            f"   • Labels: H=<b>{html.escape(str(t.get('rent_hours_label') or '-'))}</b> | D=<b>{html.escape(str(t.get('rent_daily_label') or '-'))}</b> | M=<b>{html.escape(str(t.get('rent_monthly_label') or '-'))}</b> | Y=<b>{html.escape(str(t.get('rent_yearly_label') or '-'))}</b>\n"
            f"🔗 Link: <code>{html.escape(t.get('access_link') or '-')}</code>\n"
            f"📎 File: <b>{'Yes' if t.get('file_id') else 'No'}</b>\n"
            f"🕒 Updated: <code>{t['updated_at']}</code>"
        )
        last_adm = context.user_data.get("br_adm_last_tools")
        adm_back_cb = f"br_adm:tools:{last_adm[0]}:{last_adm[1]}" if isinstance(last_adm, (list, tuple)) and len(last_adm) == 2 else "br_adm:menu"
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✏️ Edit Name", callback_data=f"br_adm:ef:{tid}:name"),
                    InlineKeyboardButton("📂 Category", callback_data=f"br_adm:ef:{tid}:category"),
                ],
                [
                    InlineKeyboardButton("💵 Set Price (រួម)", callback_data=f"br_adm:ef:{tid}:common_price", style="success"),
                    InlineKeyboardButton("⏱️ Hourly (ម៉ោង)", callback_data=f"br_adm:ef:{tid}:rent_hours_label", style="primary"),
                ],
                [
                    InlineKeyboardButton("📅 Day (ថ្ងៃ)", callback_data=f"br_adm:ef:{tid}:rent_daily_label", style="primary"),
                    InlineKeyboardButton("🗓️ Month (ខែ)", callback_data=f"br_adm:ef:{tid}:rent_monthly_label", style="primary"),
                ],
                [
                    InlineKeyboardButton("📆 Year (ឆ្នាំ)", callback_data=f"br_adm:ef:{tid}:rent_yearly_label", style="primary"),
                ],
                [
                    InlineKeyboardButton("🔗 Edit Link", callback_data=f"br_adm:ef:{tid}:access_link"),
                    InlineKeyboardButton("📋 Instructions", callback_data=f"br_adm:ef:{tid}:login_instructions"),
                ],
                [
                    InlineKeyboardButton("🧩 Dynamic Fields Manager", callback_data=f"br_adm:df_menu:{tid}", style="primary"),
                ],
                [
                    InlineKeyboardButton("🗑️ Delete Tool", callback_data=f"br_adm:del_ask:{tid}", style="danger"),
                    InlineKeyboardButton("🔙 ត្រឡប់", callback_data=adm_back_cb),
                ],
            ]
        )
        await _edit_or_send(update, txt, kb)

    async def show_admin_orders_list(update: Update, context: ContextTypes.DEFAULT_TYPE, status: str, page: int = 0) -> None:
        if not is_admin_fn(update.effective_user.id):
            return
        orders = brdb.list_br_orders(None if status == "ALL" else status, limit=50)
        per_page = 8
        max_page = max(0, (len(orders) - 1) // per_page)
        page = max(0, min(page, max_page))
        context.user_data["br_ord_back_cb"] = f"br_adm:ords:{status}:{page}"
        chunk = orders[page * per_page : (page + 1) * per_page]
        rows = [
            [
                InlineKeyboardButton(
                    f"{STATUS_BADGES.get(o['status'], o['status'])} • #{o['order_code']} • {_fmt(o['amount_paid'], currency)}",
                    callback_data=f"br_adm:ord_view:{o['id']}:br:{status}:{page}",
                )
            ]
            for o in chunk
        ]
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️", callback_data=f"br_adm:ords:{status}:{page - 1}"))
        if page < max_page:
            nav.append(InlineKeyboardButton("➡️", callback_data=f"br_adm:ords:{status}:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="br_adm:menu", style="danger")])
        await _edit_or_send(update, f"📋 <b>Orders [{status}] ({len(orders)})</b>", InlineKeyboardMarkup(rows))

    async def show_admin_order_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, oid: int) -> None:
        if not is_admin_fn(update.effective_user.id):
            return
        back_cb = str(context.user_data.get("br_ord_back_cb") or "br_adm:menu")
        o = brdb.get_br_order(oid)
        if not o:
            await _edit_or_send(update, "⚠️ រកមិនឃើញ Order ទេ។", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data=back_cb, style="danger")]]))
            return
        d = brdb.get_br_order_delivery(oid)
        uname = f"@{o['username']}" if o.get("username") else f"ID: {o['user_id']}"
        txt = (
            f"📦 <b>Order #{html.escape(o['order_code'])}</b> (ID: {o['id']})\n"
            f"👤 Customer: {html.escape(str(o.get('customer_name') or o['user_id']))} ({html.escape(uname)})\n"
            f"🛠️ Tool: <b>{html.escape(o['tool_name'])}</b>\n"
            f"📌 Type: <b>{o['order_type']}</b> {o.get('rental_duration') or ''} • Mode: <b>{o['delivery_mode']}</b>\n"
            f"💵 Paid: <b>{_fmt(o['amount_paid'], currency)}</b>\n"
            f"📊 Status: <b>{STATUS_BADGES.get(o['status'], o['status'])}</b>\n"
            f"🕒 Created: <code>{o['created_at']}</code>"
        )
        df_block = format_dynamic_fields_html(o, for_admin=True)
        if df_block:
            txt += "\n\n" + df_block
        if o.get("api_reference_id"):
            txt += f"\n🔖 YounLocker Ref: <code>{html.escape(str(o['api_reference_id']))}</code>"
        if d and d.get("error_message"):
            txt += f"\n⚠️ Last Error: <code>{html.escape(d['error_message'])}</code>"
        rows = []
        import younlocker_db as yldb
        imp_tool = yldb.get_imported_by_tool_id(int(o["tool_id"]))
        if imp_tool and not o.get("api_reference_id") and o["status"] in ("PENDING", "DELIVERY_FAILED"):
            rows.append([InlineKeyboardButton("🚀 Submit to YounLocker Now", callback_data=f"br_adm:yl_retry:{oid}", style="success")])
        if o["status"] in ("PENDING", "PROCESSING"):
            if o["status"] == "PENDING":
                rows.append([InlineKeyboardButton("⚙️ Mark PROCESSING", callback_data=f"br_adm:mark_proc:{oid}", style="primary")])
            rows.append([InlineKeyboardButton("✅ COMPLETE & SEND", callback_data=f"br_adm:complete:{oid}", style="success")])
            rows.append([InlineKeyboardButton("❌ Cancel Order", callback_data=f"br_adm:cancel_ord:{oid}", style="danger")])
        elif o["status"] == "DELIVERY_FAILED":
            rows.append([InlineKeyboardButton("🔁 Retry Delivery (No Re-charge)", callback_data=f"br_adm:retry:{oid}", style="success")])
        rows.append([InlineKeyboardButton("📜 Status History", callback_data=f"br_adm:ord_hist:{oid}")])
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data=back_cb, style="danger")])
        await _edit_or_send(update, txt, InlineKeyboardMarkup(rows))

    # ---------------- ADD TOOL WIZARD ----------------
    async def at_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        if not is_admin_fn(update.effective_user.id):
            return ConversationHandler.END
        await update.callback_query.answer()
        context.user_data["new_tool"] = {}
        await _edit_or_send(update, "➕ <b>Add New Tool (1/17)</b>\n\nសូមវាយ <b>Tool Name</b>៖", InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="br_adm:menu", style="danger")]]))
        return AT_NAME

    async def at_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["new_tool"]["name"] = update.message.text.strip()
        await update.message.reply_text("2/17៖ សូមវាយ <b>Category</b> (ឧ. Digital Tools / UnlockBox)៖", parse_mode="HTML")
        return AT_CAT

    async def at_cat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["new_tool"]["category"] = update.message.text.strip() or "General"
        await update.message.reply_text("3/17៖ សូមវាយ <b>Description</b> (ឬចុច Skip)៖", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⏭️ Skip", callback_data="br_adm:at_skip_desc")]]), parse_mode="HTML")
        return AT_DESC

    async def at_desc_txt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["new_tool"]["description"] = update.message.text.strip()
        return await _at_ask_img(update, context)

    async def at_desc_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        context.user_data["new_tool"]["description"] = ""
        return await _at_ask_img(update, context)

    async def _at_ask_img(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("⏭️ Skip Image", callback_data="br_adm:at_skip_img")]])
        if update.callback_query:
            await _edit_or_send(update, "4/17៖ សូមផ្ញើ <b>Product Image</b> (Optional) ឬ Skip៖", kb)
        else:
            await update.message.reply_text("4/17៖ សូមផ្ញើ <b>Product Image</b> (Optional) ឬ Skip៖", reply_markup=kb, parse_mode="HTML")
        return AT_IMG

    async def at_img_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["new_tool"]["image_file_id"] = update.message.photo[-1].file_id
        return await _at_ask_buy_en(update, context)

    async def at_img_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        context.user_data["new_tool"]["image_file_id"] = None
        return await _at_ask_buy_en(update, context)

    async def _at_ask_buy_en(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Yes (Enable Buy)", callback_data="br_adm:at_buy_yes", style="success"), InlineKeyboardButton("❌ No", callback_data="br_adm:at_buy_no", style="danger")]])
        if update.callback_query:
            await _edit_or_send(update, "5/17៖ <b>Enable Buy?</b>", kb)
        else:
            await update.message.reply_text("5/17៖ <b>Enable Buy?</b>", reply_markup=kb, parse_mode="HTML")
        return AT_BUY_EN

    async def at_buy_en(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        yes = update.callback_query.data.endswith("_yes")
        context.user_data["new_tool"]["buy_enabled"] = yes
        if yes:
            await _edit_or_send(update, "6/17៖ សូមវាយ <b>Buy Price ($)</b> (ឧ. <code>10</code>)៖")
            return AT_BUY_PRICE
        context.user_data["new_tool"]["buy_price"] = 0.0
        context.user_data["new_tool"]["buy_delivery_mode"] = "INSTANT"
        return await _at_ask_rent_en(update, context)

    async def at_buy_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        try:
            val = float(update.message.text.strip().replace("$", ""))
            if val <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ សូមវាយតម្លៃត្រឹមត្រូវ (> 0)៖")
            return AT_BUY_PRICE
        context.user_data["new_tool"]["buy_price"] = val
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("⚡ INSTANT", callback_data="br_adm:at_bmode:INSTANT", style="success"), InlineKeyboardButton("👨‍💻 MANUAL", callback_data="br_adm:at_bmode:MANUAL", style="primary")]])
        await update.message.reply_text("7/17៖ ជ្រើសរើស <b>Buy Delivery Mode</b>៖", reply_markup=kb, parse_mode="HTML")
        return AT_BUY_MODE

    async def at_buy_mode(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        context.user_data["new_tool"]["buy_delivery_mode"] = update.callback_query.data.rsplit(":", 1)[1]
        return await _at_ask_rent_en(update, context)

    async def _at_ask_rent_en(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Yes (Enable Rent)", callback_data="br_adm:at_rent_yes", style="success"), InlineKeyboardButton("❌ No", callback_data="br_adm:at_rent_no", style="danger")]])
        await _edit_or_send(update, "8/17៖ <b>Enable Rent?</b>", kb)
        return AT_RENT_EN

    async def at_rent_en(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        yes = update.callback_query.data.endswith("_yes")
        context.user_data["new_tool"]["rent_enabled"] = yes
        if yes:
            await _edit_or_send(update, "9/17៖ វាយ <b>Hourly Price ($)</b> (0 = បិទជម្រើសនេះ)៖")
            return AT_RENT_H
        for k in ("rent_hourly_price", "rent_daily_price", "rent_monthly_price", "rent_yearly_price"):
            context.user_data["new_tool"][k] = 0.0
        context.user_data["new_tool"]["rent_delivery_mode"] = "MANUAL"
        return await _at_ask_link(update, context)

    async def _parse_nonneg(update: Update, next_prompt: str, field: str, cur_state: int, next_state: int) -> int:
        try:
            v = float(update.message.text.strip().replace("$", ""))
            if v < 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ សូមវាយលេខ >= 0៖")
            return cur_state
        update.effective_user  # keep
        return -1  # handled inline below

    async def at_rent_h(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        try:
            v = float(update.message.text.strip().replace("$", ""))
            if v < 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ សូមវាយលេខ >= 0៖")
            return AT_RENT_H
        context.user_data["new_tool"]["rent_hourly_price"] = v
        await update.message.reply_text("10/17៖ វាយ <b>Daily Price ($)</b> (0 = បិទ)៖", parse_mode="HTML")
        return AT_RENT_D

    async def at_rent_d(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        try:
            v = float(update.message.text.strip().replace("$", ""))
            if v < 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ សូមវាយលេខ >= 0៖")
            return AT_RENT_D
        context.user_data["new_tool"]["rent_daily_price"] = v
        await update.message.reply_text("11/17៖ វាយ <b>Monthly Price ($)</b> (0 = បិទ)៖", parse_mode="HTML")
        return AT_RENT_M

    async def at_rent_m(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        try:
            v = float(update.message.text.strip().replace("$", ""))
            if v < 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ សូមវាយលេខ >= 0៖")
            return AT_RENT_M
        context.user_data["new_tool"]["rent_monthly_price"] = v
        await update.message.reply_text("12/17៖ វាយ <b>Yearly Price ($)</b> (0 = បិទ)៖", parse_mode="HTML")
        return AT_RENT_Y

    async def at_rent_y(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        try:
            v = float(update.message.text.strip().replace("$", ""))
            if v < 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ សូមវាយលេខ >= 0៖")
            return AT_RENT_Y
        context.user_data["new_tool"]["rent_yearly_price"] = v
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("⚡ INSTANT", callback_data="br_adm:at_rmode:INSTANT", style="success"), InlineKeyboardButton("👨‍💻 MANUAL", callback_data="br_adm:at_rmode:MANUAL", style="primary")]])
        await update.message.reply_text("13/17៖ ជ្រើសរើស <b>Rent Delivery Mode</b>៖", reply_markup=kb, parse_mode="HTML")
        return AT_RENT_MODE

    async def at_rent_mode(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        context.user_data["new_tool"]["rent_delivery_mode"] = update.callback_query.data.rsplit(":", 1)[1]
        return await _at_ask_link(update, context)

    async def _at_ask_link(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await _edit_or_send(update, "14/17៖ សូមវាយ <b>Access / Download Link</b> (ឬ Skip)៖", InlineKeyboardMarkup([[InlineKeyboardButton("⏭️ Skip", callback_data="br_adm:at_skip_link")]]))
        return AT_LINK

    async def at_link_txt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["new_tool"]["access_link"] = update.message.text.strip()
        return await _at_ask_file(update, context)

    async def at_link_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        context.user_data["new_tool"]["access_link"] = ""
        return await _at_ask_file(update, context)

    async def _at_ask_file(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("⏭️ Skip File", callback_data="br_adm:at_skip_file")]])
        if update.callback_query:
            await _edit_or_send(update, "15/17៖ សូមផ្ញើ <b>Optional File</b> (Document) ឬ Skip៖", kb)
        else:
            await update.message.reply_text("15/17៖ សូមផ្ញើ <b>Optional File</b> (Document) ឬ Skip៖", reply_markup=kb, parse_mode="HTML")
        return AT_FILE

    async def at_file_doc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["new_tool"]["file_id"] = update.message.document.file_id
        return await _at_ask_instr(update, context)

    async def at_file_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        context.user_data["new_tool"]["file_id"] = None
        return await _at_ask_instr(update, context)

    async def _at_ask_instr(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("⏭️ Skip", callback_data="br_adm:at_skip_instr")]])
        if update.callback_query:
            await _edit_or_send(update, "16/17៖ សូមវាយ <b>Login Instructions</b> (ឬ Skip)៖", kb)
        else:
            await update.message.reply_text("16/17៖ សូមវាយ <b>Login Instructions</b> (ឬ Skip)៖", reply_markup=kb, parse_mode="HTML")
        return AT_INSTR

    async def at_instr_txt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["new_tool"]["login_instructions"] = update.message.text.strip()
        return await _at_ask_avail(update, context)

    async def at_instr_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        context.user_data["new_tool"]["login_instructions"] = ""
        return await _at_ask_avail(update, context)

    async def _at_ask_avail(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Available", callback_data="br_adm:at_avail:1", style="success"), InlineKeyboardButton("🔴 Unavailable", callback_data="br_adm:at_avail:0", style="danger")]])
        if update.callback_query:
            await _edit_or_send(update, "17/17៖ កំណត់ <b>Availability</b>៖", kb)
        else:
            await update.message.reply_text("17/17៖ កំណត់ <b>Availability</b>៖", reply_markup=kb, parse_mode="HTML")
        return AT_AVAIL

    async def at_finish(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        data = context.user_data.pop("new_tool", {})
        data["is_available"] = update.callback_query.data.endswith(":1")
        tid = brdb.create_tool(data)
        await _edit_or_send(
            update,
            f"✅ <b>បានបង្កើត Tool ថ្មីរួចរាល់! (ID: {tid})</b>\n🛠️ {html.escape(data.get('name', ''))}",
            InlineKeyboardMarkup([[InlineKeyboardButton("🛠️ View Tool", callback_data=f"br_adm:tool_view:{tid}", style="primary")], [InlineKeyboardButton("🔙 Admin Buy/Rent", callback_data="br_adm:menu")]]),
        )
        return ConversationHandler.END

    # ---------------- EDIT TOOL / MANUAL DELIVERY / SEARCH ----------------
    async def et_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        if not is_admin_fn(update.effective_user.id):
            return ConversationHandler.END
        await update.callback_query.answer()
        _, _, tid_s, field = update.callback_query.data.split(":", 3)
        context.user_data["et_tid"] = int(tid_s)
        context.user_data["et_field"] = field
        if field == "rent_hours_label":
            prompt = "⏱️ សូមវាយបញ្ចូល <b>ចំនួនម៉ោង</b> ដែលត្រូវជួល (ឧ. <code>7</code> ឬ <code>7H</code> ឬ <code>0</code> ដើម្បីលុប)៖"
        elif field == "rent_daily_label":
            prompt = "📅 សូមវាយបញ្ចូល <b>ចំនួនថ្ងៃ</b> ដែលត្រូវជួល (ឧ. <code>1</code>, <code>3D</code>, <code>7 Days</code> ឬ <code>0</code> ដើម្បីលុប)៖"
        elif field == "rent_monthly_label":
            prompt = "🗓️ សូមវាយបញ្ចូល <b>ចំនួនខែ</b> ដែលត្រូវជួល (ឧ. <code>3</code>, <code>6M</code>, <code>3 Months</code> ឬ <code>0</code> ដើម្បីលុប)៖"
        elif field == "rent_yearly_label":
            prompt = "📆 សូមវាយបញ្ចូល <b>ចំនួនឆ្នាំ</b> ដែលត្រូវជួល (ឧ. <code>1</code>, <code>2Y</code>, <code>1 Year</code> ឬ <code>0</code> ដើម្បីលុប)៖"
        elif field == "common_price":
            cost_hint = ""
            try:
                import younlocker_db as yldb
                imp = yldb.get_imported_by_tool_id(int(tid_s))
                if imp:
                    cost_hint = f"🌐 តម្លៃដើម YounLocker: <b>{_fmt(imp.get('supplier_price') or 0, currency)}</b>\n"
            except Exception:
                pass
            prompt = f"{cost_hint}💵 សូមវាយបញ្ចូល <b>តម្លៃរួម ($)</b> ថ្មី (ឧ. <code>1</code> ឬ <code>1.5</code>)៖"
        elif field == "rent_price":
            prompt = "💵 សូមវាយបញ្ចូល <b>Rent Price ($)</b> ថ្មី (ឧ. <code>1.5</code> ឬ <code>2</code>)៖"
        else:
            prompt = f"✏️ សូមវាយតម្លៃថ្មីសម្រាប់ <b>{html.escape(field)}</b>៖"
        await _edit_or_send(update, prompt)
        return ET_VAL

    async def et_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        tid = int(context.user_data.get("et_tid", 0) or 0)
        field = str(context.user_data.get("et_field", ""))
        raw = update.message.text.strip()
        if field == "common_price":
            try:
                val_f = float(raw.replace("$", ""))
                if val_f <= 0:
                    raise ValueError
            except ValueError:
                await update.message.reply_text("⚠️ សូមវាយតម្លៃជាលេខ > 0៖")
                return ET_VAL
            context.user_data.pop("et_tid", None)
            context.user_data.pop("et_field", None)
            brdb.set_tool_common_price(tid, val_f)
            await update.message.reply_text(f"✅ បានកំណត់តម្លៃរួម: <b>{_fmt(val_f, currency)}</b>", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 View Tool", callback_data=f"br_adm:tool_view:{tid}")]]), parse_mode="HTML")
            return ConversationHandler.END
        if field == "rent_price":
            try:
                val_f = float(raw.replace("$", ""))
                if val_f <= 0:
                    raise ValueError
            except ValueError:
                await update.message.reply_text("⚠️ សូមវាយ Rent Price ជាលេខ > 0៖")
                return ET_VAL
            context.user_data.pop("et_tid", None)
            context.user_data.pop("et_field", None)
            brdb.set_tool_rent_price(tid, val_f)
            await update.message.reply_text(f"✅ បានកំណត់ Rent Price: <b>{_fmt(val_f, currency)}</b>", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 View Tool", callback_data=f"br_adm:tool_view:{tid}")]]), parse_mode="HTML")
            return ConversationHandler.END
        if field in ("rent_hours_label", "rent_daily_label", "rent_monthly_label", "rent_yearly_label"):
            context.user_data.pop("et_tid", None)
            context.user_data.pop("et_field", None)
            suffix_map = {"rent_hours_label": "H", "rent_daily_label": "D", "rent_monthly_label": "M", "rent_yearly_label": "Y"}
            if raw in ("0", "-", "clear", "none"):
                lbl = ""
            elif raw.isdigit():
                lbl = f"{raw}{suffix_map[field]}"
            else:
                lbl = raw[:40]
            brdb.update_tool_field(tid, field, lbl)
            await update.message.reply_text(
                f"✅ បានកំណត់រយៈពេល: <b>{html.escape(lbl or 'Cleared')}</b>",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 View Tool", callback_data=f"br_adm:tool_view:{tid}")]]),
                parse_mode="HTML",
            )
            return ConversationHandler.END
        if field.endswith("_price"):
            try:
                val: object = float(raw.replace("$", ""))
                if val < 0:
                    raise ValueError
            except ValueError:
                await update.message.reply_text("⚠️ សូមវាយតម្លៃជាលេខ >= 0៖")
                return ET_VAL
        else:
            val = raw
        context.user_data.pop("et_tid", None)
        context.user_data.pop("et_field", None)
        brdb.update_tool_field(tid, field, val)
        await update.message.reply_text("✅ បានកែប្រែរួចរាល់!", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 View Tool", callback_data=f"br_adm:tool_view:{tid}")]]))
        return ConversationHandler.END

    async def md_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        if not is_admin_fn(update.effective_user.id):
            return ConversationHandler.END
        oid = int(update.callback_query.data.rsplit(":", 1)[1])
        o = brdb.get_br_order(oid)
        if not o or o["status"] == "COMPLETED":
            await update.callback_query.answer("⚠️ Order នេះ Complete រួចហើយ!", show_alert=True)
            return ConversationHandler.END
        await update.callback_query.answer()
        context.user_data["md_oid"] = oid
        context.user_data["md_type"] = o["order_type"]
        await _edit_or_send(update, f"📦 <b>Complete & Send (Order #{o['order_code']})</b>\n\n1/4៖ សូមវាយ <b>Access Link</b> (ឬ Skip)៖", InlineKeyboardMarkup([[InlineKeyboardButton("⏭️ Skip", callback_data="br_adm:md_skip_link")]]))
        return MD_LINK

    async def md_link_txt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["md_link"] = update.message.text.strip()
        return await _md_ask_file(update, context)

    async def md_link_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        context.user_data["md_link"] = ""
        return await _md_ask_file(update, context)

    async def _md_ask_file(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("⏭️ Skip File", callback_data="br_adm:md_skip_file")]])
        if update.callback_query:
            await _edit_or_send(update, "2/4៖ សូមផ្ញើ <b>File</b> (Document) ឬ Skip៖", kb)
        else:
            await update.message.reply_text("2/4៖ សូមផ្ញើ <b>File</b> (Document) ឬ Skip៖", reply_markup=kb, parse_mode="HTML")
        return MD_FILE

    async def md_file_doc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["md_file"] = update.message.document.file_id
        return await _md_ask_instr(update, context)

    async def md_file_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        context.user_data["md_file"] = None
        return await _md_ask_instr(update, context)

    async def _md_ask_instr(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("⏭️ Skip", callback_data="br_adm:md_skip_instr")]])
        if update.callback_query:
            await _edit_or_send(update, "3/4៖ សូមវាយ <b>Login Instructions / ព័ត៌មានប្រើប្រាស់</b> (ឬ Skip)៖", kb)
        else:
            await update.message.reply_text("3/4៖ សូមវាយ <b>Login Instructions / ព័ត៌មានប្រើប្រាស់</b> (ឬ Skip)៖", reply_markup=kb, parse_mode="HTML")
        return MD_INSTR

    async def md_instr_txt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["md_instr"] = update.message.text.strip()
        return await _md_ask_act(update, context)

    async def md_instr_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        context.user_data["md_instr"] = ""
        return await _md_ask_act(update, context)

    async def _md_ask_act(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        if context.user_data.get("md_type") == "RENT":
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("⏭️ Skip", callback_data="br_adm:md_skip_act")]])
            if update.callback_query:
                await _edit_or_send(update, "4/4៖ សូមវាយ <b>Rental Activation / Start & Agreed Duration</b> (ឧ. <code>ចាប់ផ្តើម 2026-12-23 ដល់ 2026-12-24</code>)៖", kb)
            else:
                await update.message.reply_text("4/4៖ សូមវាយ <b>Rental Activation / Start & Agreed Duration</b>៖", reply_markup=kb, parse_mode="HTML")
            return MD_ACT
        return await _md_finish(update, context, "")

    async def md_act_txt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        return await _md_finish(update, context, update.message.text.strip())

    async def md_act_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        return await _md_finish(update, context, "")

    async def _md_finish(update: Update, context: ContextTypes.DEFAULT_TYPE, act_info: str) -> int:
        oid = int(context.user_data.pop("md_oid", 0) or 0)
        link = str(context.user_data.pop("md_link", "") or "")
        fid = context.user_data.pop("md_file", None)
        instr = str(context.user_data.pop("md_instr", "") or "")
        o = brdb.get_br_order(oid)
        if not o or o["status"] == "COMPLETED":
            return ConversationHandler.END
        ok, err = await _deliver_order_to_customer(
            context.bot, o, link, fid, instr, rental_activation_info=act_info, delivered_by=update.effective_user.id
        )
        msg = f"✅ <b>COMPLETED & SENT (#{o['order_code']})</b>" if ok else f"⚠️ <b>DELIVERY_FAILED</b>: <code>{html.escape(err)}</code>"
        await _edit_or_send(update, msg, InlineKeyboardMarkup([[InlineKeyboardButton("📦 Open Order", callback_data=f"br_adm:ord_view:{oid}")]]))
        return ConversationHandler.END

    async def so_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        if not is_admin_fn(update.effective_user.id):
            return ConversationHandler.END
        await update.callback_query.answer()
        await _edit_or_send(update, "🔍 សូមវាយ <b>Order Code, Order ID, User ID, ឬ Tool Name</b>៖")
        return SO_QUERY

    async def so_run(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        res = brdb.search_br_orders(update.message.text.strip(), limit=15)
        rows = [[InlineKeyboardButton(f"{STATUS_BADGES.get(o['status'], o['status'])} • #{o['order_code']} • {o['tool_name'][:18]}", callback_data=f"br_adm:ord_view:{o['id']}")] for o in res]
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="br_adm:menu")])
        await update.message.reply_text(f"🔍 លទ្ធផលស្វែងរក ({len(res)})៖", reply_markup=InlineKeyboardMarkup(rows))
        return ConversationHandler.END

    async def st_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        if not is_admin_fn(update.effective_user.id):
            return ConversationHandler.END
        await update.callback_query.answer()
        await _edit_or_send(update, "🔎 សូមវាយ <b>ឈ្មោះ ឬ Category របស់ Tool</b>៖")
        return ST_QUERY

    async def st_run(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        res = brdb.list_tools(search=update.message.text.strip())
        rows = [[InlineKeyboardButton(f"{'🟢' if t['is_available'] else '🔴'} {t['name']}", callback_data=f"br_adm:tool_view:{t['id']}")] for t in res[:15]]
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="br_adm:menu")])
        await update.message.reply_text(f"🔎 Tool ដែលរកឃើញ ({len(res)})៖", reply_markup=InlineKeyboardMarkup(rows))
        return ConversationHandler.END

    # ---------------- ROUTER ----------------
    async def br_callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        q = update.callback_query
        data = q.data or ""
        uid = update.effective_user.id

        if data.startswith("br_adm:") and not is_admin_fn(uid):
            await q.answer("⛔ Admin Only!", show_alert=True)
            return

        if data == "br:menu":
            await q.answer()
            await show_customer_menu(update, context)
        elif data.startswith("br:buy_list:"):
            await q.answer()
            await show_tool_list(update, context, "BUY", int(data.rsplit(":", 1)[1]))
        elif data.startswith("br:rent_list:"):
            await q.answer()
            await show_tool_list(update, context, "RENT", int(data.rsplit(":", 1)[1]))
        elif data.startswith("br:buy_view:"):
            await q.answer()
            await show_buy_detail(update, context, int(data.rsplit(":", 1)[1]))
        elif data.startswith("br:buy_confirm:"):
            await execute_buy(update, context, int(data.rsplit(":", 1)[1]))
        elif data.startswith("br:rent_view:"):
            await q.answer()
            await show_rent_detail(update, context, int(data.rsplit(":", 1)[1]))
        elif data.startswith("br:rent_pick:"):
            await q.answer()
            _, _, tid_s, dur = data.split(":", 3)
            await show_rent_confirm(update, context, int(tid_s), dur)
        elif data.startswith("br:rent_confirm:"):
            _, _, tid_s, dur = data.split(":", 3)
            await execute_rent(update, context, int(tid_s), dur)
        elif data.startswith("br:my_orders:"):
            await q.answer()
            await show_my_orders(update, context, int(data.rsplit(":", 1)[1]))
        elif data.startswith("br:ord_view:"):
            await q.answer()
            await show_my_order_detail(update, context, int(data.rsplit(":", 1)[1]))
        elif data == "br_adm:menu":
            await q.answer()
            await show_admin_menu(update, context)
        elif data.startswith("br_adm:tools:"):
            await q.answer()
            _, _, kind, pg = data.split(":", 3)
            await show_admin_tools_list(update, context, kind, int(pg))
        elif data.startswith("br_adm:tool_view:"):
            await q.answer()
            await show_admin_tool_detail(update, context, int(data.rsplit(":", 1)[1]))
        elif data.startswith("br_adm:toggle_mode:"):
            _, _, tid_s, kind = data.split(":", 3)
            tid = int(tid_s)
            t = brdb.get_tool(tid)
            if t:
                field = "buy_delivery_mode" if kind == "buy" else "rent_delivery_mode"
                nxt = "MANUAL" if t[field] == "INSTANT" else "INSTANT"
                brdb.update_tool_field(tid, field, nxt)
                await q.answer(f"✅ {field} -> {nxt}")
                await show_admin_tool_detail(update, context, tid)
        elif data.startswith("br_adm:toggle_avail:"):
            tid = int(data.rsplit(":", 1)[1])
            t = brdb.get_tool(tid)
            if t:
                brdb.update_tool_field(tid, "is_available", 0 if t["is_available"] else 1)
                await q.answer("✅ Updated Availability")
                await show_admin_tool_detail(update, context, tid)
        elif data.startswith("br_adm:toggle_en:"):
            _, _, tid_s, field = data.split(":", 3)
            tid = int(tid_s)
            t = brdb.get_tool(tid)
            if t:
                brdb.update_tool_field(tid, field, 0 if t[field] else 1)
                await q.answer("✅ Updated!")
                await show_admin_tool_detail(update, context, tid)
        elif data.startswith("br_adm:del_ask:"):
            await q.answer()
            tid = int(data.rsplit(":", 1)[1])
            await _edit_or_send(update, f"⚠️ បញ្ជាក់លុប Tool ID {tid}? (ប្រវត្តិ Order ចាស់ៗនៅរក្សាទុកដដែល)", InlineKeyboardMarkup([[InlineKeyboardButton("🗑️ Confirm Delete", callback_data=f"br_adm:del_ok:{tid}", style="danger"), InlineKeyboardButton("🔙 Cancel", callback_data=f"br_adm:tool_view:{tid}")]]))
        elif data.startswith("br_adm:del_ok:"):
            tid = int(data.rsplit(":", 1)[1])
            brdb.soft_delete_tool(tid)
            await q.answer("🗑️ Deleted Tool!", show_alert=True)
            await show_admin_menu(update, context)
        elif data.startswith("br_adm:ords:"):
            await q.answer()
            _, _, st, pg = data.split(":", 3)
            await show_admin_orders_list(update, context, st, int(pg))
        elif data.startswith("br_adm:ord_view:"):
            await q.answer()
            parts = data.split(":")
            oid = int(parts[2])
            if len(parts) >= 5 and parts[3] == "adm" and parts[4].isdigit():
                context.user_data["br_ord_back_cb"] = f"admin:orders:{int(parts[4])}"
            elif len(parts) >= 6 and parts[3] == "br" and parts[5].isdigit():
                context.user_data["br_ord_back_cb"] = f"br_adm:ords:{parts[4]}:{int(parts[5])}"
            await show_admin_order_detail(update, context, oid)
        elif data.startswith("br_adm:mark_proc:"):
            oid = int(data.rsplit(":", 1)[1])
            brdb.update_br_order_status(oid, "PROCESSING", changed_by=uid, note="Admin started processing")
            await q.answer("⚙️ Marked PROCESSING")
            await show_admin_order_detail(update, context, oid)
        elif data.startswith("br_adm:cancel_ord:"):
            oid = int(data.rsplit(":", 1)[1])
            brdb.update_br_order_status(oid, "CANCELLED", changed_by=uid, note="Cancelled by Admin")
            await q.answer("❌ Marked CANCELLED")
            await show_admin_order_detail(update, context, oid)
        elif data.startswith("br_adm:ord_hist:"):
            await q.answer()
            oid = int(data.rsplit(":", 1)[1])
            hist = brdb.get_br_order_history(oid)
            lines = [f"📜 <b>Order #{oid} History</b>\n"] + [
                f"• <code>{h['created_at']}</code>: {h['old_status'] or 'NEW'} → <b>{h['new_status']}</b> ({html.escape(h['note'])})"
                for h in hist
            ]
            await _edit_or_send(update, "\n".join(lines), InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data=f"br_adm:ord_view:{oid}")]]))
        elif data.startswith("br_adm:yl_retry:"):
            oid = int(data.rsplit(":", 1)[1])
            o = brdb.get_br_order(oid)
            import younlocker_db as yldb, younlocker_module as ylm
            imp_tool = yldb.get_imported_by_tool_id(int(o["tool_id"])) if o else None
            if not o or not imp_tool or o.get("api_reference_id"):
                await q.answer("⚠️ Order នេះមិនអាច Submit ម្តងទៀតបានទេ!", show_alert=True)
                return
            ok_yl, ref_or_err = await asyncio.to_thread(ylm.submit_imported_br_order_sync, o, str(imp_tool["service_id"]))
            if ok_yl:
                await q.answer(f"✅ Submitted! Ref: {ref_or_err}", show_alert=True)
            else:
                brdb.mark_delivery_failed(oid, ref_or_err)
                await q.answer(f"⚠️ Error: {ref_or_err[:120]}", show_alert=True)
            await show_admin_order_detail(update, context, oid)
        elif data.startswith("br_adm:retry:"):
            oid = int(data.rsplit(":", 1)[1])
            o = brdb.get_br_order(oid)
            d = brdb.get_br_order_delivery(oid)
            t = brdb.get_tool(int(o["tool_id"]), include_deleted=True) if o else None
            if not o or o["status"] == "COMPLETED":
                await q.answer("✅ Order already completed!", show_alert=True)
                return
            link = (d.get("access_link") if d else "") or (t.get("access_link") if t else "")
            fid = (d.get("file_id") if d else None) or (t.get("file_id") if t else None)
            instr = (d.get("login_instructions") if d else "") or (t.get("login_instructions") if t else "")
            act = d.get("rental_activation_info", "") if d else ""
            ok, err = await _deliver_order_to_customer(context.bot, o, link, fid, instr, act, delivered_by=uid)
            await q.answer("✅ Retry Succeeded!" if ok else f"⚠️ Failed: {err}", show_alert=True)
            await show_admin_order_detail(update, context, oid)
        elif data.startswith("br_adm:df_menu:"):
            await q.answer()
            await show_admin_df_menu(update, context, int(data.rsplit(":", 1)[1]))
        elif data.startswith("br_adm:df_view:"):
            await q.answer()
            await show_admin_df_detail(update, context, int(data.rsplit(":", 1)[1]))
        elif data.startswith("br_adm:df_mode:"):
            _, _, fid_s, new_mode = data.split(":", 3)
            fid = int(fid_s)
            brdb.update_tool_field_meta(fid, mode=new_mode)
            await q.answer(f"✅ Mode -> {new_mode}")
            await show_admin_df_detail(update, context, fid)
        elif data.startswith("br_adm:df_type:"):
            _, _, fid_s, new_type = data.split(":", 3)
            fid = int(fid_s)
            brdb.update_tool_field_meta(fid, field_type=new_type)
            await q.answer(f"✅ Type -> {new_type}")
            await show_admin_df_detail(update, context, fid)
        elif data.startswith("br_adm:df_scope:"):
            _, _, fid_s, new_sc = data.split(":", 3)
            fid = int(fid_s)
            brdb.update_tool_field_meta(fid, scope=new_sc)
            await q.answer(f"✅ Scope -> {new_sc}")
            await show_admin_df_detail(update, context, fid)
        elif data.startswith("br_adm:df_mv:"):
            _, _, fid_s, direction = data.split(":", 3)
            fid = int(fid_s)
            f = brdb.get_tool_field(fid)
            brdb.move_tool_field(fid, direction)
            await q.answer("↕️ Reordered")
            if f:
                await show_admin_df_menu(update, context, int(f["tool_id"]))
        elif data.startswith("br_adm:df_del:"):
            fid = int(data.rsplit(":", 1)[1])
            f = brdb.get_tool_field(fid)
            tid = int(f["tool_id"]) if f else 0
            brdb.delete_tool_field(fid)
            await q.answer("🗑️ Deleted Field")
            if tid:
                await show_admin_df_menu(update, context, tid)
            else:
                await show_admin_menu(update, context)

    # ---------------- ADMIN DYNAMIC FIELDS MANAGER ----------------
    async def show_admin_df_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, tid: int) -> None:
        if not is_admin_fn(update.effective_user.id):
            return
        t = brdb.get_tool(tid)
        if not t:
            await show_admin_menu(update, context)
            return
        fields = brdb.list_tool_fields(tid, include_skip=True)
        rows = []
        for idx, f in enumerate(fields, 1):
            badge = {"REQUIRED": "🔴 REQ", "OPTIONAL": "🟡 OPT", "SKIP": "⚪ SKIP"}.get(f["mode"], f["mode"])
            rows.append([
                InlineKeyboardButton(
                    f"{idx}. {badge} • {f['field_name'][:20]} ({f['field_type']})",
                    callback_data=f"br_adm:df_view:{f['id']}",
                )
            ])
        rows.append([InlineKeyboardButton("➕ Add New Field", callback_data=f"br_adm:df_add:{tid}", style="success")])
        rows.append([InlineKeyboardButton("🔙 Back to Tool", callback_data=f"br_adm:tool_view:{tid}", style="danger")])
        txt = (
            f"🧩 <b>Dynamic Fields Manager — {html.escape(t['name'])}</b>\n\n"
            f"• Total Fields: <b>{len(fields)}</b>\n"
            "• <b>REQ</b> = ភ្ញៀវត្រូវតែបំពេញ | <b>OPT</b> = អាច Skip បាន | <b>SKIP</b> = លាក់មិនបង្ហាញ\n"
            "👇 ចុចលើ Field ដើម្បីកែ ឬផ្លាស់ប្តូរលំដាប់៖"
        )
        await _edit_or_send(update, txt, InlineKeyboardMarkup(rows))

    async def show_admin_df_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, fid: int) -> None:
        if not is_admin_fn(update.effective_user.id):
            return
        f = brdb.get_tool_field(fid)
        if not f:
            await show_admin_menu(update, context)
            return
        tid = int(f["tool_id"])
        txt = (
            f"🧩 <b>Field: {html.escape(f['field_name'])}</b>\n"
            f"📝 Desc: <i>{html.escape(f.get('field_desc') or '-')}</i>\n"
            f"🏷️ Type: <b>{f['field_type']}</b>\n"
            f"⚙️ Mode: <b>{f['mode']}</b>\n"
            f"📌 Applies To: <b>{f['scope']}</b>"
        )
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✏️ Edit Name", callback_data=f"br_adm:df_edit:{fid}:field_name"),
                    InlineKeyboardButton("📝 Edit Desc", callback_data=f"br_adm:df_edit:{fid}:field_desc"),
                ],
                [
                    InlineKeyboardButton("✅ REQUIRED" if f["mode"] == "REQUIRED" else "REQUIRED", callback_data=f"br_adm:df_mode:{fid}:REQUIRED", style="success" if f["mode"] == "REQUIRED" else "primary"),
                    InlineKeyboardButton("✅ OPTIONAL" if f["mode"] == "OPTIONAL" else "OPTIONAL", callback_data=f"br_adm:df_mode:{fid}:OPTIONAL", style="success" if f["mode"] == "OPTIONAL" else "primary"),
                    InlineKeyboardButton("✅ SKIP" if f["mode"] == "SKIP" else "SKIP", callback_data=f"br_adm:df_mode:{fid}:SKIP", style="success" if f["mode"] == "SKIP" else "primary"),
                ],
                [
                    InlineKeyboardButton("TEXT", callback_data=f"br_adm:df_type:{fid}:TEXT"),
                    InlineKeyboardButton("EMAIL", callback_data=f"br_adm:df_type:{fid}:EMAIL"),
                    InlineKeyboardButton("USER", callback_data=f"br_adm:df_type:{fid}:USERNAME"),
                ],
                [
                    InlineKeyboardButton("PHONE", callback_data=f"br_adm:df_type:{fid}:PHONE"),
                    InlineKeyboardButton("PASS", callback_data=f"br_adm:df_type:{fid}:PASSWORD"),
                    InlineKeyboardButton("NUM", callback_data=f"br_adm:df_type:{fid}:NUMBER"),
                ],
                [
                    InlineKeyboardButton("BOTH", callback_data=f"br_adm:df_scope:{fid}:BOTH"),
                    InlineKeyboardButton("BUY Only", callback_data=f"br_adm:df_scope:{fid}:BUY"),
                    InlineKeyboardButton("RENT Only", callback_data=f"br_adm:df_scope:{fid}:RENT"),
                ],
                [
                    InlineKeyboardButton("⬆️ Move Up", callback_data=f"br_adm:df_mv:{fid}:up"),
                    InlineKeyboardButton("⬇️ Move Down", callback_data=f"br_adm:df_mv:{fid}:down"),
                ],
                [
                    InlineKeyboardButton("🗑️ Delete Field", callback_data=f"br_adm:df_del:{fid}", style="danger"),
                    InlineKeyboardButton("🔙 Back", callback_data=f"br_adm:df_menu:{tid}"),
                ],
            ]
        )
        await _edit_or_send(update, txt, kb)

    async def adm_df_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        if not is_admin_fn(update.effective_user.id):
            return ConversationHandler.END
        q = update.callback_query
        tid = int(q.data.rsplit(":", 1)[1])
        await q.answer()
        context.user_data["adm_df_new"] = {"tool_id": tid}
        await _edit_or_send(
            update,
            "🧩 <b>Add Dynamic Field (1/5)</b>\n\nសូមវាយបញ្ចូល <b>Field Name</b> (ឧ. <code>UltraViewer ID</code>, <code>Gmail</code>, <code>Username</code>)៖",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data=f"br_adm:df_menu:{tid}", style="danger")]]),
        )
        return ADM_DF_NAME

    async def adm_df_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        txt = (update.message.text or "").strip()[:80]
        if not txt:
            await update.message.reply_text("⚠️ សូមវាយ Field Name៖")
            return ADM_DF_NAME
        context.user_data["adm_df_new"]["field_name"] = txt
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("⏭️ Skip Description", callback_data="br_adm:df_skip_desc")]])
        await update.message.reply_text("🧩 <b>(2/5) Description / Hint</b> (ឬចុច Skip)៖", reply_markup=kb, parse_mode="HTML")
        return ADM_DF_DESC

    async def adm_df_desc_skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        context.user_data["adm_df_new"]["field_desc"] = ""
        return await _adm_df_ask_type(update, context)

    async def adm_df_desc_txt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["adm_df_new"]["field_desc"] = (update.message.text or "").strip()[:200]
        return await _adm_df_ask_type(update, context)

    async def _adm_df_ask_type(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("📝 Text", callback_data="br_adm:df_nt:TEXT"), InlineKeyboardButton("📧 Email", callback_data="br_adm:df_nt:EMAIL")],
                [InlineKeyboardButton("👤 Username", callback_data="br_adm:df_nt:USERNAME"), InlineKeyboardButton("📞 Phone", callback_data="br_adm:df_nt:PHONE")],
                [InlineKeyboardButton("🔑 Password", callback_data="br_adm:df_nt:PASSWORD"), InlineKeyboardButton("🔢 Number", callback_data="br_adm:df_nt:NUMBER")],
            ]
        )
        msg = "🧩 <b>(3/5) Select Field Type៖</b>"
        if update.callback_query:
            await _edit_or_send(update, msg, kb)
        else:
            await update.message.reply_text(msg, reply_markup=kb, parse_mode="HTML")
        return ADM_DF_TYPE

    async def adm_df_type(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        await q.answer()
        context.user_data["adm_df_new"]["field_type"] = q.data.rsplit(":", 1)[1]
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("🔴 REQUIRED", callback_data="br_adm:df_nm:REQUIRED", style="danger")],
                [InlineKeyboardButton("🟡 OPTIONAL", callback_data="br_adm:df_nm:OPTIONAL", style="primary")],
                [InlineKeyboardButton("⚪ SKIP (Hidden)", callback_data="br_adm:df_nm:SKIP")],
            ]
        )
        await _edit_or_send(update, "🧩 <b>(4/5) Select Field Mode៖</b>", kb)
        return ADM_DF_MODE

    async def adm_df_mode(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        await q.answer()
        context.user_data["adm_df_new"]["mode"] = q.data.rsplit(":", 1)[1]
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("🔄 BOTH (Buy & Rent)", callback_data="br_adm:df_ns:BOTH", style="success")],
                [InlineKeyboardButton("🛒 BUY Only", callback_data="br_adm:df_ns:BUY"), InlineKeyboardButton("⏳ RENT Only", callback_data="br_adm:df_ns:RENT")],
            ]
        )
        await _edit_or_send(update, "🧩 <b>(5/5) Applies To៖</b>", kb)
        return ADM_DF_SCOPE

    async def adm_df_scope(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        await q.answer("✅ Field Added!")
        data_new = context.user_data.pop("adm_df_new", {}) or {}
        scope = q.data.rsplit(":", 1)[1]
        tid = int(data_new.get("tool_id") or 0)
        if tid and data_new.get("field_name"):
            brdb.add_tool_field(
                tool_id=tid,
                field_name=data_new["field_name"],
                field_desc=data_new.get("field_desc", ""),
                field_type=data_new.get("field_type", "TEXT"),
                mode=data_new.get("mode", "REQUIRED"),
                scope=scope,
            )
        await show_admin_df_menu(update, context, tid)
        return ConversationHandler.END

    async def adm_df_edit_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        if not is_admin_fn(update.effective_user.id):
            return ConversationHandler.END
        q = update.callback_query
        _, _, fid_s, col = q.data.split(":", 3)
        fid = int(fid_s)
        await q.answer()
        context.user_data["adm_df_edit"] = (fid, col)
        await _edit_or_send(
            update,
            f"✏️ សូមវាយតម្លៃថ្មីសម្រាប់ <b>{col}</b>៖",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Cancel", callback_data=f"br_adm:df_view:{fid}", style="danger")]]),
        )
        return ADM_DF_EDIT_TXT

    async def adm_df_edit_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        fid, col = context.user_data.pop("adm_df_edit", (0, ""))
        val = (update.message.text or "").strip()[:200]
        if fid and col in ("field_name", "field_desc") and (col == "field_desc" or val):
            brdb.update_tool_field_meta(fid, **{col: val})
            await update.message.reply_text("✅ Updated!")
        await show_admin_df_detail(update, context, fid)
        return ConversationHandler.END

    app.bot_data["_br_callback_router"] = br_callback_router

    async def _br_end_conv_and_route(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await br_callback_router(update, context)
        return ConversationHandler.END

    _br_nav_fallback = CallbackQueryHandler(
        _br_end_conv_and_route,
        pattern="^(br:(menu|buy_list:|rent_list:|buy_view:|rent_view:|my_orders:|ord_view:)|br_adm:)",
    )

    # Register conversations BEFORE the generic br:/br_adm: callback router
    app.add_handler(
        ConversationHandler(
            entry_points=[CallbackQueryHandler(at_start, pattern="^br_adm:add_tool$")],
            states={
                AT_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, at_name)],
                AT_CAT: [MessageHandler(filters.TEXT & ~filters.COMMAND, at_cat)],
                AT_DESC: [CallbackQueryHandler(at_desc_skip, pattern="^br_adm:at_skip_desc$"), MessageHandler(filters.TEXT & ~filters.COMMAND, at_desc_txt)],
                AT_IMG: [CallbackQueryHandler(at_img_skip, pattern="^br_adm:at_skip_img$"), MessageHandler(filters.PHOTO, at_img_photo)],
                AT_BUY_EN: [CallbackQueryHandler(at_buy_en, pattern="^br_adm:at_buy_(yes|no)$")],
                AT_BUY_PRICE: [MessageHandler(filters.TEXT & ~filters.COMMAND, at_buy_price)],
                AT_BUY_MODE: [CallbackQueryHandler(at_buy_mode, pattern="^br_adm:at_bmode:(INSTANT|MANUAL)$")],
                AT_RENT_EN: [CallbackQueryHandler(at_rent_en, pattern="^br_adm:at_rent_(yes|no)$")],
                AT_RENT_H: [MessageHandler(filters.TEXT & ~filters.COMMAND, at_rent_h)],
                AT_RENT_D: [MessageHandler(filters.TEXT & ~filters.COMMAND, at_rent_d)],
                AT_RENT_M: [MessageHandler(filters.TEXT & ~filters.COMMAND, at_rent_m)],
                AT_RENT_Y: [MessageHandler(filters.TEXT & ~filters.COMMAND, at_rent_y)],
                AT_RENT_MODE: [CallbackQueryHandler(at_rent_mode, pattern="^br_adm:at_rmode:(INSTANT|MANUAL)$")],
                AT_LINK: [CallbackQueryHandler(at_link_skip, pattern="^br_adm:at_skip_link$"), MessageHandler(filters.TEXT & ~filters.COMMAND, at_link_txt)],
                AT_FILE: [CallbackQueryHandler(at_file_skip, pattern="^br_adm:at_skip_file$"), MessageHandler(filters.Document.ALL, at_file_doc)],
                AT_INSTR: [CallbackQueryHandler(at_instr_skip, pattern="^br_adm:at_skip_instr$"), MessageHandler(filters.TEXT & ~filters.COMMAND, at_instr_txt)],
                AT_AVAIL: [CallbackQueryHandler(at_finish, pattern="^br_adm:at_avail:[01]$")],
            },
            fallbacks=[_br_nav_fallback],
            allow_reentry=True,
        )
    )
    app.add_handler(
        ConversationHandler(
            entry_points=[CallbackQueryHandler(et_start, pattern="^br_adm:ef:\\d+:")],
            states={ET_VAL: [MessageHandler(filters.TEXT & ~filters.COMMAND, et_save)]},
            fallbacks=[_br_nav_fallback],
            allow_reentry=True,
        )
    )
    app.add_handler(
        ConversationHandler(
            entry_points=[CallbackQueryHandler(md_start, pattern="^br_adm:complete:\\d+$")],
            states={
                MD_LINK: [CallbackQueryHandler(md_link_skip, pattern="^br_adm:md_skip_link$"), MessageHandler(filters.TEXT & ~filters.COMMAND, md_link_txt)],
                MD_FILE: [CallbackQueryHandler(md_file_skip, pattern="^br_adm:md_skip_file$"), MessageHandler(filters.Document.ALL, md_file_doc)],
                MD_INSTR: [CallbackQueryHandler(md_instr_skip, pattern="^br_adm:md_skip_instr$"), MessageHandler(filters.TEXT & ~filters.COMMAND, md_instr_txt)],
                MD_ACT: [CallbackQueryHandler(md_act_skip, pattern="^br_adm:md_skip_act$"), MessageHandler(filters.TEXT & ~filters.COMMAND, md_act_txt)],
            },
            fallbacks=[_br_nav_fallback],
            allow_reentry=True,
        )
    )
    app.add_handler(
        ConversationHandler(
            entry_points=[CallbackQueryHandler(so_start, pattern="^br_adm:search_ord$")],
            states={SO_QUERY: [MessageHandler(filters.TEXT & ~filters.COMMAND, so_run)]},
            fallbacks=[_br_nav_fallback],
            allow_reentry=True,
        )
    )
    app.add_handler(
        ConversationHandler(
            entry_points=[CallbackQueryHandler(st_start, pattern="^br_adm:search_tool$")],
            states={ST_QUERY: [MessageHandler(filters.TEXT & ~filters.COMMAND, st_run)]},
            fallbacks=[_br_nav_fallback],
            allow_reentry=True,
        )
    )
    app.add_handler(
        ConversationHandler(
            entry_points=[
                CallbackQueryHandler(adm_df_add_start, pattern="^br_adm:df_add:\\d+$"),
                CallbackQueryHandler(adm_df_edit_start, pattern="^br_adm:df_edit:\\d+:"),
            ],
            states={
                ADM_DF_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, adm_df_name)],
                ADM_DF_DESC: [
                    CallbackQueryHandler(adm_df_desc_skip, pattern="^br_adm:df_skip_desc$"),
                    MessageHandler(filters.TEXT & ~filters.COMMAND, adm_df_desc_txt),
                ],
                ADM_DF_TYPE: [CallbackQueryHandler(adm_df_type, pattern="^br_adm:df_nt:")],
                ADM_DF_MODE: [CallbackQueryHandler(adm_df_mode, pattern="^br_adm:df_nm:")],
                ADM_DF_SCOPE: [CallbackQueryHandler(adm_df_scope, pattern="^br_adm:df_ns:")],
                ADM_DF_EDIT_TXT: [MessageHandler(filters.TEXT & ~filters.COMMAND, adm_df_edit_save)],
            },
            fallbacks=[_br_nav_fallback],
            allow_reentry=True,
        )
    )
    app.add_handler(
        ConversationHandler(
            entry_points=[
                CallbackQueryHandler(cb_buy_start, pattern="^br:buy_start:\\d+$"),
                CallbackQueryHandler(cb_rent_start, pattern="^br:rent_pick:\\d+:"),
            ],
            states={
                CB_USERNAME: [
                    CallbackQueryHandler(cb_buy_skip, pattern="^br:buy_skip:(username|all)$"),
                    MessageHandler(filters.TEXT & ~filters.COMMAND, cb_buy_username_txt),
                ],
                CB_GMAIL: [
                    CallbackQueryHandler(cb_buy_skip, pattern="^br:buy_skip:(gmail|all)$"),
                    MessageHandler(filters.TEXT & ~filters.COMMAND, cb_buy_gmail_txt),
                ],
                CB_PHONE: [
                    CallbackQueryHandler(cb_buy_skip, pattern="^br:buy_skip:(phone|all)$"),
                    MessageHandler(filters.TEXT & ~filters.COMMAND, cb_buy_phone_txt),
                ],
                CB_CONFIRM: [
                    CallbackQueryHandler(cb_buy_pay, pattern="^br:buy_pay:(use|skip)$"),
                ],
                DF_INPUT: [
                    CallbackQueryHandler(df_skip_cb, pattern="^br:df_skip$"),
                    MessageHandler(filters.TEXT & ~filters.COMMAND, df_input_txt),
                ],
                DF_CONFIRM: [
                    CallbackQueryHandler(df_pay_cb, pattern="^br:df_pay$"),
                ],
            },
            fallbacks=[
                CallbackQueryHandler(cb_buy_cancel, pattern="^br:buy_cancel$"),
                CallbackQueryHandler(df_cancel_cb, pattern="^br:df_cancel$"),
                _br_nav_fallback,
            ],
            allow_reentry=True,
        )
    )
    app.add_handler(CallbackQueryHandler(br_callback_router, pattern="^(br:|br_adm:)"))
