"""All-in-One Marketplace Module for HomeUnlock Store.

Implements Mobile Phone Shop (New/Used, multi-photo, stock guard), Promotions/VIP,
Unified My Orders, My Account, and Admin Executive Dashboard without touching
existing Bakong, Credit Wallet, CamStore KH, Refund, Security, or Backup code.
"""
from __future__ import annotations

import html
import json
import logging
from typing import Callable

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

import all_in_one_db as aiodb
import buy_rent_db as brdb
import db
import order_notifier

logger = logging.getLogger(__name__)

# Isolated conversation states (300-320)
(
    PH_BRAND,
    PH_MODEL,
    PH_COND,
    PH_STORAGE,
    PH_COLOR,
    PH_SPECS,
    PH_COND_DESC,
    PH_PRICE,
    PH_STOCK,
    PH_PHOTOS,
) = range(300, 310)
PH_ORDER_QTY = 316
PH_ORDER_NOTE = 310
PH_EDIT_VAL = 311
PR_TITLE, PR_DESC, PR_CODE, PR_DISC = range(312, 316)
PH_SEARCH_Q = 317
PH_ADM_SEARCH_Q = 318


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


def register_all_in_one_handlers(
    app: Application,
    is_admin_fn: Callable[[int], bool],
    admin_ids: list[int],
    currency: str = "$",
    camstore_enabled: bool = False,
) -> None:
    aiodb.init_aio_db()

    async def _notify_admins(bot, text: str, kb: InlineKeyboardMarkup | None = None) -> None:
        for aid in admin_ids:
            try:
                await bot.send_message(chat_id=aid, text=text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True)
            except Exception:
                pass

    # ---------------- CUSTOMER: MOBILE PHONES (BRAND ROOMS) ----------------
    async def show_phones(update: Update, context: ContextTypes.DEFAULT_TYPE, filt: str = "ALL", page: int = 0) -> None:
        all_avail = aiodb.list_mobile_phones(available_only=True)
        counts: dict[str, int] = {b: 0 for b in aiodb.PHONE_BRANDS}
        for p in all_avail:
            b = aiodb.normalize_phone_brand(p.get("brand", ""), p.get("model_name", ""))
            counts[b] = counts.get(b, 0) + 1
        rows = [[InlineKeyboardButton("🔎 Search Phone (តាម Brand / Model)", callback_data="aio:ph_search", style="success")]]
        brands = aiodb.PHONE_BRANDS
        for i in range(0, len(brands), 2):
            pair = brands[i : i + 2]
            rows.append(
                [
                    InlineKeyboardButton(
                        f"📱 {b} ({counts.get(b, 0)})",
                        callback_data=f"aio:ph_brand:{brands.index(b)}:ALL:0",
                        style="primary",
                    )
                    for b in pair
                ]
            )
        rows.append([InlineKeyboardButton("🔙 ម៉ឺនុយដើម", callback_data="menu:home", style="danger")])
        await _edit_or_send(
            update,
            f"📱 <b>Mobile Phone Shop — ជ្រើសរើសម៉ាក ({len(all_avail)})</b>\n\n"
            "សូមជ្រើសរើសបន្ទប់ Brand ខាងក្រោម៖",
            InlineKeyboardMarkup(rows),
        )

    async def show_brand_phones(update: Update, context: ContextTypes.DEFAULT_TYPE, b_idx: int, filt: str = "ALL", page: int = 0) -> None:
        brand = aiodb.PHONE_BRANDS[b_idx] if 0 <= b_idx < len(aiodb.PHONE_BRANDS) else "OTHER BRANDS"
        cond = None if filt == "ALL" else filt
        phones = aiodb.list_mobile_phones(condition=cond, brand=brand, available_only=False)
        per_page = 6
        max_page = max(0, (len(phones) - 1) // per_page)
        page = max(0, min(page, max_page))
        chunk = phones[page * per_page : (page + 1) * per_page]
        rows = [
            [
                InlineKeyboardButton(("• " if filt == "ALL" else "") + "All", callback_data=f"aio:ph_brand:{b_idx}:ALL:0", style="primary" if filt == "ALL" else None),
                InlineKeyboardButton(("• " if filt == "NEW" else "") + "✨ New", callback_data=f"aio:ph_brand:{b_idx}:NEW:0", style="primary" if filt == "NEW" else None),
                InlineKeyboardButton(("• " if filt == "USED" else "") + "♻️ Used", callback_data=f"aio:ph_brand:{b_idx}:USED:0", style="primary" if filt == "USED" else None),
            ]
        ]
        for p in chunk:
            avail = int(p["stock"]) > 0 and p["status"] == "AVAILABLE"
            st_lbl = f"x{p['stock']}" if avail else "Sold Out"
            meta = " ".join([x for x in [p.get("storage"), p.get("color")] if x])
            rows.append([InlineKeyboardButton(f"{'🟢' if avail else '🔴'} {p['model_name']} ({meta or '-'}) • {_fmt(p['price'], currency)} [{st_lbl}]", callback_data=f"aio:ph_view:{p['id']}")])
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️", callback_data=f"aio:ph_brand:{b_idx}:{filt}:{page - 1}"))
        if page < max_page:
            nav.append(InlineKeyboardButton("➡️", callback_data=f"aio:ph_brand:{b_idx}:{filt}:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់ Brand Rooms", callback_data="aio:phones:ALL:0", style="danger")])
        body = f"📱 <b>{html.escape(brand)} Room ({len(phones)})</b>\n\n" + ("សូមជ្រើសរើសទូរស័ព្ទខាងក្រោម៖" if chunk else "😔 មិនទាន់មានទូរស័ព្ទក្នុងបន្ទប់នេះទេ។")
        await _edit_or_send(update, body, InlineKeyboardMarkup(rows))

    async def show_phone_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, pid: int) -> None:
        p = aiodb.get_mobile_phone(pid)
        if not p:
            await _edit_or_send(update, "⚠️ រកមិនឃើញទូរស័ព្ទនេះទេ។", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="aio:phones:ALL:0")]]))
            return
        cond_lbl = "✨ ថ្មី (New)" if p["condition"] == "NEW" else "♻️ មួយទឹក (Used)"
        bal = db.get_user_credit(update.effective_user.id)
        txt = (
            f"📱 <b>{html.escape(p['brand'])} {html.escape(p['model_name'])}</b>\n"
            f"🏷️ ស្ថានភាព៖ <b>{cond_lbl}</b>\n"
            f"💾 Storage: <b>{html.escape(p['storage'] or '-')}</b> | 🎨 Color: <b>{html.escape(p['color'] or '-')}</b>\n"
            f"💵 តម្លៃ៖ <b>{_fmt(p['price'], currency)}</b>\n"
            f"📦 ស្តុកនៅសល់៖ <b>{p['stock']}</b>\n"
            f"💰 Credit របស់អ្នក៖ <b>{_fmt(bal, currency)}</b>\n\n"
            + (f"⚙️ Specs:\n{html.escape(p['specs'])}\n\n" if p.get("specs") else "")
            + (f"📝 Condition:\n{html.escape(p['condition_desc'])}" if p.get("condition_desc") else "")
        )
        rows = []
        if int(p["stock"]) > 0 and p["status"] == "AVAILABLE":
            rows.append([InlineKeyboardButton(f"🛒 ទិញឥឡូវ ({_fmt(p['price'], currency)})", callback_data=f"aio:ph_buy:{pid}", style="success")])
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់", callback_data="aio:phones:ALL:0", style="danger")])
        kb = InlineKeyboardMarkup(rows)

        photos = p.get("photos") or []
        q = update.callback_query
        if photos and q and q.message:
            try:
                await q.message.delete()
            except Exception:
                pass
            if len(photos) > 1:
                try:
                    await q.message.chat.send_media_group([InputMediaPhoto(fid) for fid in photos[:5]])
                except Exception:
                    pass
            await q.message.chat.send_photo(photo=photos[0], caption=txt[:1024], reply_markup=kb, parse_mode="HTML")
        else:
            await _edit_or_send(update, txt, kb)

    # ---------------- MOBILE ORDER CHECKOUT ----------------
    async def _render_ph_qty(update: Update, p: dict, qty: int, selected_color: str = "") -> None:
        total = round(float(p["price"]) * qty, 2)
        colors = aiodb.parse_phone_colors(p.get("color"))
        chosen = selected_color or (colors[0] if colors else "")
        rows: list[list[InlineKeyboardButton]] = []
        if len(colors) > 1:
            for i in range(0, len(colors), 2):
                row_btns = []
                for j, col in enumerate(colors[i : i + 2], start=i):
                    is_sel = col.lower() == chosen.lower()
                    row_btns.append(
                        InlineKeyboardButton(
                            f"{'✅ ' if is_sel else '🎨 '}{col}",
                            callback_data=f"aio:ph_col:{j}",
                            style="success" if is_sel else "primary",
                        )
                    )
                rows.append(row_btns)
        rows.extend(
            [
                [
                    InlineKeyboardButton("➖", callback_data="aio:ph_qty_dec"),
                    InlineKeyboardButton(f"ចំនួន៖ {qty}/{p['stock']}", callback_data="aio:ph_qty_noop"),
                    InlineKeyboardButton("➕", callback_data="aio:ph_qty_inc"),
                ],
                [InlineKeyboardButton(f"✅ បន្ត ({_fmt(total, currency)})", callback_data="aio:ph_qty_ok", style="success")],
                [InlineKeyboardButton("❌ បោះបង់", callback_data="aio:phones:ALL:0", style="danger")],
            ]
        )
        color_line = f"🎨 ពណ៌៖ <b>{html.escape(chosen)}</b>\n" if chosen else ""
        pick_hint = (
            "សូមជ្រើសរើស <b>ពណ៌</b> និង <b>ចំនួន</b> (➖ / ➕) រួចចុច <b>✅ បន្ត</b>៖"
            if len(colors) > 1
            else "សូមជ្រើសរើសចំនួន (➖ / ➕) រួចចុច <b>✅ បន្ត</b>៖"
        )
        await _edit_or_send(
            update,
            f"📱 <b>បញ្ជាទិញ៖ {html.escape(p['brand'])} {html.escape(p['model_name'])}</b>\n"
            f"{color_line}"
            f"📦 ស្តុកនៅសល់៖ <b>{p['stock']}</b>\n"
            f"💵 សរុបត្រូវបង់៖ <b>{_fmt(total, currency)}</b>\n\n"
            f"{pick_hint}",
            InlineKeyboardMarkup(rows),
        )

    async def ph_buy_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        pid = int(q.data.rsplit(":", 1)[1])
        p = aiodb.get_mobile_phone(pid)
        if not p or int(p["stock"]) <= 0:
            await q.answer("😔 សូមអភ័យទោស! ទូរស័ព្ទនេះអស់ស្តុកហើយ។", show_alert=True)
            return ConversationHandler.END
        bal = db.get_user_credit(update.effective_user.id)
        if bal < float(p["price"]):
            await q.answer(f"⚠️ Credit មិនគ្រប់គ្រាន់! (មាន {_fmt(bal, currency)} / ត្រូវការ {_fmt(p['price'], currency)})", show_alert=True)
            return ConversationHandler.END
        await q.answer()
        colors = aiodb.parse_phone_colors(p.get("color"))
        first_col = colors[0] if colors else ""
        context.user_data["ph_buy_id"] = pid
        context.user_data["ph_buy_qty"] = 1
        context.user_data["ph_buy_color"] = first_col
        await _render_ph_qty(update, p, 1, first_col)
        return PH_ORDER_QTY

    async def ph_qty_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        pid = int(context.user_data.get("ph_buy_id") or 0)
        qty = int(context.user_data.get("ph_buy_qty") or 1)
        chosen_color = str(context.user_data.get("ph_buy_color") or "")
        p = aiodb.get_mobile_phone(pid)
        if not p:
            await q.answer()
            return ConversationHandler.END
        if q.data.startswith("aio:ph_col:"):
            colors = aiodb.parse_phone_colors(p.get("color"))
            idx = int(q.data.rsplit(":", 1)[1])
            if 0 <= idx < len(colors):
                chosen_color = colors[idx]
                context.user_data["ph_buy_color"] = chosen_color
            await q.answer(f"🎨 ពណ៌៖ {chosen_color}" if chosen_color else "")
            await _render_ph_qty(update, p, qty, chosen_color)
            return PH_ORDER_QTY
        if q.data == "aio:ph_qty_noop":
            await q.answer()
            return PH_ORDER_QTY
        if q.data == "aio:ph_qty_dec":
            qty = max(1, qty - 1)
            context.user_data["ph_buy_qty"] = qty
            await q.answer()
            await _render_ph_qty(update, p, qty, chosen_color)
            return PH_ORDER_QTY
        if q.data == "aio:ph_qty_inc":
            if qty >= int(p["stock"]):
                await q.answer(f"⚠️ មានស្តុកតែ {p['stock']} ប៉ុណ្ណោះ!", show_alert=True)
                return PH_ORDER_QTY
            qty += 1
            context.user_data["ph_buy_qty"] = qty
            await q.answer()
            await _render_ph_qty(update, p, qty, chosen_color)
            return PH_ORDER_QTY
        total = round(float(p["price"]) * qty, 2)
        bal = db.get_user_credit(update.effective_user.id)
        if bal < total:
            await q.answer(f"⚠️ Credit មិនគ្រប់គ្រាន់! (មាន {_fmt(bal, currency)} / ត្រូវការ {_fmt(total, currency)})", show_alert=True)
            return PH_ORDER_QTY
        await q.answer()
        col_line = f"🎨 ពណ៌៖ <b>{html.escape(chosen_color)}</b>\n" if chosen_color else ""
        await _edit_or_send(
            update,
            f"📱 <b>{html.escape(p['brand'])} {html.escape(p['model_name'])} x{qty}</b>\n"
            f"{col_line}"
            f"💵 សរុប៖ <b>{_fmt(total, currency)}</b>\n\n"
            "សូមផ្ញើ <b>លេខទូរស័ព្ទ និងទីតាំងដឹកជញ្ជូន</b> របស់អ្នក៖",
            InlineKeyboardMarkup([[InlineKeyboardButton("❌ បោះបង់", callback_data="aio:phones:ALL:0", style="danger")]]),
        )
        return PH_ORDER_NOTE

    async def ph_buy_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        pid = int(context.user_data.pop("ph_buy_id", 0) or 0)
        qty = max(1, int(context.user_data.pop("ph_buy_qty", 1) or 1))
        chosen_color = str(context.user_data.pop("ph_buy_color", "") or "")
        note = (update.message.text or "").strip()[:250]
        user = update.effective_user
        p = aiodb.get_mobile_phone(pid)
        if not p or int(p["stock"]) < qty:
            await update.message.reply_text("😔 ទូរស័ព្ទនេះស្តុកមិនគ្រប់គ្រាន់ទេ។")
            return ConversationHandler.END
        price = round(float(p["price"]) * qty, 2)
        if not db.deduct_user_credit(user.id, price):
            await update.message.reply_text("⚠️ Credit របស់អ្នកមិនគ្រប់គ្រាន់ទេ។")
            return ConversationHandler.END
        tx_ref = f"mob:{user.id}:{pid}:{update.message.message_id}"
        ok, order, err = aiodb.create_mobile_order(
            user_id=user.id,
            username=user.username,
            customer_name=user.first_name or "Customer",
            phone_id=pid,
            quantity=qty,
            delivery_note=note,
            tx_ref=tx_ref,
            selected_color=chosen_color,
        )
        if not ok or not order:
            db.add_user_credit(user.id, price)
            await update.message.reply_text(f"⚠️ មិនអាចបង្កើត Order បានទេ ({err}) — Credit ត្រូវបានបង្វិលវិញហើយ។")
            return ConversationHandler.END

        aiodb.add_loyalty_points(user.id, max(1, int(price)))
        aiodb.log_audit(user.id, "MOBILE_ORDER", order["order_code"], f"{order['phone_title']} ({_fmt(price, currency)})")
        await order_notifier.notify_customer_order_async(
            context.bot,
            user.id,
            order["order_code"],
            f"{order['phone_title']} x{qty}",
            price,
            "MOBILE_BUY",
            "MANUAL",
            "PENDING",
            currency=currency,
        )
        await _notify_admins(
            context.bot,
            f"📱 <b>New Mobile Order #{order['order_code']}</b>\n"
            f"👤 {html.escape(user.first_name or str(user.id))} (ID: <code>{user.id}</code>)\n"
            f"📱 {html.escape(order['phone_title'])} x{qty}\n💵 {_fmt(price, currency)}\n📍 <code>{html.escape(note)}</code>",
            InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("📦 Open Mobile Order", callback_data=f"aio_adm:m_view:{order['id']}", style="primary")],
                    [InlineKeyboardButton("📱 Manage Mobile Orders", callback_data="aio_adm:m_orders", style="success")],
                ]
            ),
        )
        return ConversationHandler.END

    # ---------------- CUSTOMER: PROMOTIONS, MY ORDERS, MY ACCOUNT ----------------
    async def show_promotions(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        promos = aiodb.list_promotions(active_only=True)
        lines = ["🎁 <b>Promotions & Coupons</b>\n"]
        for pr in promos[:10]:
            cp = f" | 🎟️ Code: <code>{html.escape(pr['coupon_code'])}</code>" if pr.get("coupon_code") else ""
            lines.append(f"• <b>{html.escape(pr['title'])}</b>{cp}\n  {html.escape(pr['description'])}")
        if not promos:
            lines.append("មិនទាន់មានកម្មវិធីប្រម៉ូសិនថ្មីនៅឡើយទេ។")
        await _edit_or_send(update, "\n".join(lines), InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ម៉ឺនុយដើម", callback_data="menu:home", style="danger")]]))

    async def show_unified_my_orders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        uid = update.effective_user.id
        lines = ["📦 <b>My Orders — ប្រវត្តិការកម្ម៉ង់របស់អ្នក</b>\n"]
        rows = []
        mob = aiodb.get_user_mobile_orders(uid, limit=5)
        br = brdb.get_user_br_orders(uid, limit=5)
        shop = db.get_user_orders(uid, limit=5)
        for m in mob:
            lines.append(f"📱 <b>#{m['order_code']}</b> | {html.escape(m['phone_title'])} | {_fmt(m['total_amount'], currency)} | <b>{m['status']}</b>")
        for b in br:
            lines.append(f"🛠️ <b>#{b['order_code']}</b> | [{b['order_type']}] {html.escape(b['tool_name'])} | {_fmt(b['amount_paid'], currency)} | <b>{b['status']}</b>")
            rows.append([InlineKeyboardButton(f"👁️ View #{b['order_code']}", callback_data=f"br:ord_view:{b['id']}")])
        for s in shop:
            lines.append(f"🌐 <b>#{s['id']}</b> | Digital/Shop | {_fmt(s['total_amount'], currency)} | <b>{s['status']}</b>")
        if not (mob or br or shop):
            lines.append("អ្នកមិនទាន់មានការកម្ម៉ង់នៅឡើយទេ។")
        rows.append([InlineKeyboardButton("🔙 ម៉ឺនុយដើម", callback_data="menu:home", style="danger")])
        await _edit_or_send(update, "\n".join(lines), InlineKeyboardMarkup(rows))

    async def show_my_account(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = update.effective_user
        bal = db.get_user_credit(user.id)
        loy = aiodb.get_loyalty(user.id)
        bot_uname = (await context.bot.get_me()).username
        ref_link = f"https://t.me/{bot_uname}?start=ref_{user.id}"
        txt = (
            f"👤 <b>My Account — គណនីរបស់ខ្ញុំ</b>\n\n"
            f"🆔 User ID: <code>{user.id}</code>\n"
            f"👤 Name: <b>{html.escape(user.first_name or 'Customer')}</b>\n"
            f"💰 Credit Wallet: <b>{_fmt(bal, currency)}</b>\n"
            f"🏅 VIP Level: <b>{loy['vip_level']}</b> ({loy['points']} pts)\n\n"
            f"🔗 Referral Link:\n<code>{ref_link}</code>"
        )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("💰 Topup Wallet", callback_data="credit:topup", style="success"), InlineKeyboardButton("📦 My Orders", callback_data="aio:my_orders", style="primary")],
                [InlineKeyboardButton("🔙 ម៉ឺនុយដើម", callback_data="menu:home", style="danger")],
            ]
        )
        await _edit_or_send(update, txt, kb)

    # ---------------- ADMIN EXECUTIVE DASHBOARD ----------------
    async def show_admin_dashboard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not is_admin_fn(update.effective_user.id):
            return
        st = aiodb.get_dashboard_stats()
        api_st = "🟢 Connected" if camstore_enabled else "⚪ Not Configured"
        txt = (
            "📊 <b>HOMEUNLOCK STORE — ADMIN DASHBOARD</b>\n\n"
            f"👥 Total Customers: <b>{st['total_customers']}</b>\n"
            f"📦 Total Products/Tools: <b>{st['total_products']}</b>\n"
            f"📱 Available Mobile Phones: <b>{st['available_phones']}</b>\n"
            f"🧾 Total Orders: <b>{st['total_orders']}</b> (⏳ {st['pending_orders']} Pending | ✅ {st['completed_orders']} Done)\n"
            f"💰 Total Sales: <b>{_fmt(st['total_sales'], currency)}</b>\n"
            f"🌐 CamStore Digital API: <b>{api_st}</b>"
        )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("📱 Manage Mobile Phones", callback_data="aio_adm:phones:0", style="primary"), InlineKeyboardButton("🧾 Mobile Orders", callback_data="aio_adm:m_orders", style="primary")],
                [InlineKeyboardButton("🎁 Manage Promotions", callback_data="aio_adm:promos", style="success"), InlineKeyboardButton("📜 Audit Logs", callback_data="aio_adm:audit", style="primary")],
                [InlineKeyboardButton("🔙 Back to Admin Panel", callback_data="admin:menu", style="danger")],
            ]
        )
        await _edit_or_send(update, txt, kb)

    async def show_admin_phones(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0) -> None:
        if not is_admin_fn(update.effective_user.id):
            return
        all_ph = aiodb.list_mobile_phones()
        counts: dict[str, int] = {b: 0 for b in aiodb.PHONE_BRANDS}
        for p in all_ph:
            b = aiodb.normalize_phone_brand(p.get("brand", ""), p.get("model_name", ""))
            counts[b] = counts.get(b, 0) + 1
        rows = [
            [
                InlineKeyboardButton("➕ Add Mobile Phone", callback_data="aio_adm:ph_add", style="success"),
                InlineKeyboardButton("🔎 Search Phone", callback_data="aio_adm:ph_search", style="primary"),
            ]
        ]
        brands = aiodb.PHONE_BRANDS
        for i in range(0, len(brands), 2):
            pair = brands[i : i + 2]
            rows.append(
                [
                    InlineKeyboardButton(
                        f"📱 {b} ({counts.get(b, 0)})",
                        callback_data=f"aio_adm:ph_brand:{brands.index(b)}:0",
                        style="primary",
                    )
                    for b in pair
                ]
            )
        rows.append([InlineKeyboardButton("🔙 Dashboard", callback_data="aio_adm:dashboard", style="danger")])
        await _edit_or_send(update, f"📱 <b>Mobile Brand Rooms ({len(all_ph)})</b>", InlineKeyboardMarkup(rows))

    async def show_admin_brand_phones(update: Update, context: ContextTypes.DEFAULT_TYPE, b_idx: int, page: int = 0) -> None:
        if not is_admin_fn(update.effective_user.id):
            return
        brand = aiodb.PHONE_BRANDS[b_idx] if 0 <= b_idx < len(aiodb.PHONE_BRANDS) else "OTHER BRANDS"
        phones = aiodb.list_mobile_phones(brand=brand)
        per_page = 8
        max_page = max(0, (len(phones) - 1) // per_page)
        page = max(0, min(page, max_page))
        rows = [[InlineKeyboardButton(f"➕ Add {brand}", callback_data=f"aio_adm:ph_add_b:{b_idx}", style="success")]]
        for p in phones[page * per_page : (page + 1) * per_page]:
            avail = int(p["stock"]) > 0 and p["status"] == "AVAILABLE"
            ico = "🟢" if avail else "🔴"
            st_lbl = f"x{p['stock']}" if avail else "Sold Out"
            rows.append([InlineKeyboardButton(f"{ico} {p['model_name']} ({p['storage'] or '-'}) • {_fmt(p['price'], currency)} [{st_lbl}]", callback_data=f"aio_adm:ph_view:{p['id']}")])
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️", callback_data=f"aio_adm:ph_brand:{b_idx}:{page - 1}"))
        if page < max_page:
            nav.append(InlineKeyboardButton("➡️", callback_data=f"aio_adm:ph_brand:{b_idx}:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([InlineKeyboardButton("🔙 Brand Rooms", callback_data="aio_adm:phones:0", style="danger")])
        await _edit_or_send(update, f"📱 <b>{html.escape(brand)} Room ({len(phones)})</b>", InlineKeyboardMarkup(rows))

    async def show_admin_phone_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, pid: int) -> None:
        if not is_admin_fn(update.effective_user.id):
            return
        p = aiodb.get_mobile_phone(pid)
        if not p:
            await _edit_or_send(update, "⚠️ Not found", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="aio_adm:phones:0")]]))
            return
        b_idx = aiodb.PHONE_BRANDS.index(p["brand"]) if p["brand"] in aiodb.PHONE_BRANDS else len(aiodb.PHONE_BRANDS) - 1
        avail = int(p["stock"]) > 0 and p["status"] == "AVAILABLE"
        txt = (
            f"📱 <b>{html.escape(p['brand'])} — {html.escape(p['model_name'])}</b> (ID: {pid})\n"
            f"Condition: <b>{p['condition']}</b> | RAM/ROM: <b>{html.escape(p['storage'] or '-')}</b> | Color: <b>{html.escape(p['color'] or '-')}</b>\n"
            f"Price: <b>{_fmt(p['price'], currency)}</b> | Stock: <b>{p['stock']}</b> | Status: <b>{'🟢 Available' if avail else '🔴 Sold Out'}</b>\n"
            f"Photos: <b>{len(p.get('photos') or [])}</b>"
        )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("✏️ Model Name", callback_data=f"aio_adm:ph_ef:{pid}:model_name"), InlineKeyboardButton("💾 RAM/ROM", callback_data=f"aio_adm:ph_ef:{pid}:storage")],
                [InlineKeyboardButton("🎨 Color", callback_data=f"aio_adm:ph_ef:{pid}:color"), InlineKeyboardButton("💵 Edit Price", callback_data=f"aio_adm:ph_ef:{pid}:price")],
                [InlineKeyboardButton("📦 Edit Stock", callback_data=f"aio_adm:ph_ef:{pid}:stock"), InlineKeyboardButton("🔴 Mark Sold Out", callback_data=f"aio_adm:ph_sold:{pid}", style="danger")],
                [InlineKeyboardButton("🗑️ Delete", callback_data=f"aio_adm:ph_del:{pid}", style="danger"), InlineKeyboardButton("🔙 Brand Room", callback_data=f"aio_adm:ph_brand:{b_idx}:0")],
            ]
        )
        await _edit_or_send(update, txt, kb)

    # ---------------- ADD MOBILE PHONE WIZARD ----------------
    async def ph_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        if not is_admin_fn(update.effective_user.id):
            return ConversationHandler.END
        await update.callback_query.answer()
        context.user_data["new_ph"] = {"photos": []}
        cb_data = update.callback_query.data or ""
        if cb_data.startswith("aio_adm:ph_add_b:"):
            b_idx = int(cb_data.rsplit(":", 1)[1])
            brand = aiodb.PHONE_BRANDS[b_idx] if 0 <= b_idx < len(aiodb.PHONE_BRANDS) else "OTHER BRANDS"
            context.user_data["new_ph"]["brand"] = brand
            await _edit_or_send(update, f"📱 <b>Add Phone to {html.escape(brand)} Room (2/10)</b>\n\nវាយ <b>Model Name</b> (ឧ. A5s / Redmi 6A)៖")
            return PH_MODEL
        brands = aiodb.PHONE_BRANDS
        rows = [
            [InlineKeyboardButton(f"📱 {b}", callback_data=f"aio_adm:ph_set_b:{brands.index(b)}", style="primary") for b in brands[i : i + 2]]
            for i in range(0, len(brands), 2)
        ]
        rows.append([InlineKeyboardButton("❌ Cancel", callback_data="aio_adm:phones:0", style="danger")])
        await _edit_or_send(update, "📱 <b>Add Phone (1/10)</b>\n\nសូមជ្រើសរើស <b>Brand Category</b>៖", InlineKeyboardMarkup(rows))
        return PH_BRAND

    async def ph_brand_pick(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        b_idx = int(update.callback_query.data.rsplit(":", 1)[1])
        brand = aiodb.PHONE_BRANDS[b_idx] if 0 <= b_idx < len(aiodb.PHONE_BRANDS) else "OTHER BRANDS"
        context.user_data["new_ph"]["brand"] = brand
        await _edit_or_send(update, f"📱 Brand: <b>{html.escape(brand)}</b>\n\n2/10៖ វាយ <b>Model Name</b> (ឧ. OPPO A5s / XIAOMI REDMI 6A)៖")
        return PH_MODEL

    async def ph_brand(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["new_ph"]["brand"] = aiodb.normalize_phone_brand(update.message.text.strip())
        await update.message.reply_text("2/10៖ វាយ <b>Model Name</b> (ឧ. iPhone 15 Pro Max)៖", parse_mode="HTML")
        return PH_MODEL

    async def ph_model(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["new_ph"]["model_name"] = update.message.text.strip()
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("✨ NEW", callback_data="aio_adm:ph_c:NEW", style="success"), InlineKeyboardButton("♻️ USED", callback_data="aio_adm:ph_c:USED", style="primary")]])
        await update.message.reply_text("3/10៖ ជ្រើសរើស <b>Condition</b>៖", reply_markup=kb, parse_mode="HTML")
        return PH_COND

    async def ph_cond(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        context.user_data["new_ph"]["condition"] = update.callback_query.data.rsplit(":", 1)[1]
        await _edit_or_send(update, "4/10៖ វាយ <b>Storage</b> (ឧ. 256GB)៖")
        return PH_STORAGE

    async def ph_storage(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["new_ph"]["storage"] = update.message.text.strip()
        await update.message.reply_text(
            "5/10៖ វាយ <b>Color</b>\n"
            "<i>(បើមានច្រើនពណ៌ ផ្តាច់ដោយ <code>,</code> ឬ <code>/</code> ឧ. <code>Black, Blue, Green</code> ដើម្បីឲ្យភ្ញៀវចុចរើសពណ៌បាន)</i>៖",
            parse_mode="HTML",
        )
        return PH_COLOR

    async def ph_color(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["new_ph"]["color"] = update.message.text.strip()
        await update.message.reply_text("6/10៖ វាយ <b>Specifications</b> (Battery, Screen, Chip...)៖", parse_mode="HTML")
        return PH_SPECS

    async def ph_specs(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["new_ph"]["specs"] = update.message.text.strip()
        await update.message.reply_text("7/10៖ វាយ <b>Condition Description</b> (សភាពទូរស័ព្ទ)៖", parse_mode="HTML")
        return PH_COND_DESC

    async def ph_cond_desc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["new_ph"]["condition_desc"] = update.message.text.strip()
        await update.message.reply_text("8/10៖ វាយ <b>Selling Price ($)</b>៖", parse_mode="HTML")
        return PH_PRICE

    async def ph_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        try:
            v = float(update.message.text.strip().replace("$", ""))
            if v <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ សូមវាយតម្លៃ > 0៖")
            return PH_PRICE
        context.user_data["new_ph"]["price"] = v
        await update.message.reply_text("9/10៖ វាយ <b>Stock Quantity</b> (ឧ. 1)៖", parse_mode="HTML")
        return PH_STOCK

    async def ph_stock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        try:
            s = int(update.message.text.strip())
            if s < 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ សូមវាយចំនួនស្តុក >= 0៖")
            return PH_STOCK
        context.user_data["new_ph"]["stock"] = s
        await update.message.reply_text(
            "10/10៖ ផ្ញើ <b>រូបភាពទូរស័ព្ទ (អាចផ្ញើច្រើនសន្លឹក)</b> រួចចុច <b>✅ Done / Save</b>៖",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ Done / Save Phone", callback_data="aio_adm:ph_save", style="success")]]),
            parse_mode="HTML",
        )
        return PH_PHOTOS

    async def ph_add_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        fid = update.message.photo[-1].file_id
        context.user_data["new_ph"]["photos"].append(fid)
        cnt = len(context.user_data["new_ph"]["photos"])
        await update.message.reply_text(
            f"📸 បានទទួលរូបទី {cnt}! អាចផ្ញើបន្ថែម ឬចុច Save៖",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ Done / Save Phone", callback_data="aio_adm:ph_save", style="success")]]),
        )
        return PH_PHOTOS

    async def ph_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        data = context.user_data.pop("new_ph", {})
        pid = aiodb.add_mobile_phone(data)
        aiodb.log_audit(update.effective_user.id, "ADD_PHONE", str(pid), f"{data.get('brand')} {data.get('model_name')}")
        await _edit_or_send(update, f"✅ បានបន្ថែមទូរស័ព្ទថ្មី (ID: {pid}) រួចរាល់!", InlineKeyboardMarkup([[InlineKeyboardButton("📱 Manage Phones", callback_data="aio_adm:phones:0")]]))
        return ConversationHandler.END

    async def ph_ef_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        if not is_admin_fn(update.effective_user.id):
            return ConversationHandler.END
        await update.callback_query.answer()
        _, _, pid_s, field = update.callback_query.data.split(":", 3)
        context.user_data["ph_ef"] = (int(pid_s), field)
        hint = (
            "\n<i>(បើមានច្រើនពណ៌ ផ្តាច់ដោយ <code>,</code> ឬ <code>/</code> ឧ. <code>Black, Blue, Green</code> ដើម្បីឲ្យភ្ញៀវរើសពណ៌បាន)</i>"
            if field == "color"
            else ""
        )
        await _edit_or_send(update, f"✏️ សូមវាយតម្លៃថ្មីសម្រាប់ <b>{html.escape(field)}</b>{hint}៖")
        return PH_EDIT_VAL

    async def ph_ef_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        pid, field = context.user_data.pop("ph_ef", (0, ""))
        raw = update.message.text.strip().replace("$", "")
        try:
            if field == "price":
                val: object = round(float(raw), 2)
                aiodb.update_mobile_phone(pid, price=val)
            elif field == "stock":
                st = max(0, int(raw))
                aiodb.update_mobile_phone(pid, stock=st, status="AVAILABLE" if st > 0 else "SOLD_OUT")
            else:
                aiodb.update_mobile_phone(pid, **{field: update.message.text.strip()})
        except ValueError:
            await update.message.reply_text("⚠️ តម្លៃមិនត្រឹមត្រូវ!")
            return PH_EDIT_VAL
        aiodb.log_audit(update.effective_user.id, "EDIT_PHONE", str(pid), f"{field}={raw}")
        await update.message.reply_text("✅ បានកែប្រែ!", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("📱 View Phone", callback_data=f"aio_adm:ph_view:{pid}")]]))
        return ConversationHandler.END

    async def pr_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        if not is_admin_fn(update.effective_user.id):
            return ConversationHandler.END
        await update.callback_query.answer()
        context.user_data["new_pr"] = {}
        await _edit_or_send(update, "🎁 វាយ <b>Promotion Title</b>៖")
        return PR_TITLE

    async def pr_title(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["new_pr"]["title"] = update.message.text.strip()
        await update.message.reply_text("វាយ <b>Description</b>៖", parse_mode="HTML")
        return PR_DESC

    async def pr_desc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        context.user_data["new_pr"]["desc"] = update.message.text.strip()
        await update.message.reply_text("វាយ <b>Coupon Code</b> (ឬ `-` បើគ្មាន)៖", parse_mode="HTML")
        return PR_CODE

    async def pr_code(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        c = update.message.text.strip()
        d = context.user_data.pop("new_pr", {})
        pr_id = aiodb.add_promotion(d.get("title", "Promo"), d.get("desc", ""), "" if c == "-" else c, 0.0)
        aiodb.log_audit(update.effective_user.id, "ADD_PROMO", str(pr_id), d.get("title", ""))
        await update.message.reply_text("✅ បានបន្ថែម Promotion!", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Dashboard", callback_data="aio_adm:dashboard")]]))
        return ConversationHandler.END

    # ---------------- ROUTER ----------------
    async def aio_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        q = update.callback_query
        data = q.data or ""
        uid = update.effective_user.id
        if data.startswith("aio_adm:") and not is_admin_fn(uid):
            await q.answer("⛔ Admin Only!", show_alert=True)
            return

        if data.startswith("aio:phones:"):
            await q.answer()
            _, _, filt, pg = data.split(":", 3)
            await show_phones(update, context, filt, int(pg))
        elif data.startswith("aio:ph_brand:"):
            await q.answer()
            _, _, b_idx_s, filt, pg = data.split(":", 4)
            await show_brand_phones(update, context, int(b_idx_s), filt, int(pg))
        elif data.startswith("aio:ph_view:"):
            await q.answer()
            await show_phone_detail(update, context, int(data.rsplit(":", 1)[1]))
        elif data == "aio:promos":
            await q.answer()
            await show_promotions(update, context)
        elif data == "aio:my_orders":
            await q.answer()
            await show_unified_my_orders(update, context)
        elif data == "aio:account":
            await q.answer()
            await show_my_account(update, context)
        elif data == "aio_adm:dashboard":
            await q.answer()
            await show_admin_dashboard(update, context)
        elif data.startswith("aio_adm:phones:"):
            await q.answer()
            await show_admin_phones(update, context, int(data.rsplit(":", 1)[1]))
        elif data.startswith("aio_adm:ph_brand:"):
            await q.answer()
            _, _, b_idx_s, pg = data.split(":", 3)
            await show_admin_brand_phones(update, context, int(b_idx_s), int(pg))
        elif data.startswith("aio_adm:ph_view:"):
            await q.answer()
            await show_admin_phone_detail(update, context, int(data.rsplit(":", 1)[1]))
        elif data.startswith("aio_adm:ph_sold:"):
            pid = int(data.rsplit(":", 1)[1])
            aiodb.update_mobile_phone(pid, stock=0, status="SOLD_OUT")
            aiodb.log_audit(uid, "PHONE_SOLD_OUT", str(pid))
            await q.answer("🔴 Marked SOLD_OUT!")
            await show_admin_phone_detail(update, context, pid)
        elif data.startswith("aio_adm:ph_del:"):
            pid = int(data.rsplit(":", 1)[1])
            aiodb.update_mobile_phone(pid, is_deleted=1, stock=0, status="SOLD_OUT")
            aiodb.log_audit(uid, "DELETE_PHONE", str(pid))
            await q.answer("🗑️ Deleted!")
            await show_admin_phones(update, context, 0)
        elif data == "aio_adm:m_orders":
            await q.answer()
            mos = aiodb.list_mobile_orders(15)
            lines = ["📱 <b>Manage Mobile Orders</b>\n"] + [
                f"• <b>#{m['order_code']}</b> | User <code>{m['user_id']}</code> | {html.escape(m['phone_title'])} | {_fmt(m['total_amount'], currency)} | <b>{m['status']}</b>"
                for m in mos
            ]
            rows = [
                [InlineKeyboardButton(f"👁️ #{m['order_code']} ({m['status']})", callback_data=f"aio_adm:m_view:{m['id']}", style="primary")]
                for m in mos
            ]
            rows.append([InlineKeyboardButton("🔙 Dashboard", callback_data="aio_adm:dashboard")])
            await _edit_or_send(update, "\n".join(lines), InlineKeyboardMarkup(rows))
        elif data.startswith("aio_adm:m_view:"):
            await q.answer()
            oid = int(data.rsplit(":", 1)[1])
            m = aiodb.get_mobile_order(oid)
            if not m:
                await _edit_or_send(update, "⚠️ រកមិនឃើញ Mobile Order នេះទេ។", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="aio_adm:m_orders")]]))
                return
            txt = (
                f"📱 <b>Mobile Order #{html.escape(m['order_code'])}</b>\n\n"
                f"👤 Customer: <b>{html.escape(str(m.get('customer_name') or m['user_id']))}</b> (User ID: <code>{m['user_id']}</code>)\n"
                f"📱 Phone: <b>{html.escape(m['phone_title'])}</b> x{m['quantity']}\n"
                f"💵 Total: <b>{_fmt(m['total_amount'], currency)}</b>\n"
                f"📍 Location/Phone: <code>{html.escape(m.get('delivery_note') or '-')}</code>\n"
                f"📊 Status: <b>{html.escape(m['status'])}</b>\n"
                f"🕒 Date: <code>{html.escape(m['created_at'])}</code>"
            )
            kb = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("📩 Send Customer Notification", callback_data=f"aio_adm:m_notify:{oid}", style="primary")],
                    [
                        InlineKeyboardButton("📦 Processing Order", callback_data=f"aio_adm:m_act:{oid}:PROCESSING", style="primary"),
                        InlineKeyboardButton("🚚 Order Shipped", callback_data=f"aio_adm:m_act:{oid}:SHIPPED", style="primary"),
                    ],
                    [InlineKeyboardButton("✅ Complete Order", callback_data=f"aio_adm:m_act:{oid}:COMPLETED", style="success")],
                    [InlineKeyboardButton("📱 Manage Mobile Orders", callback_data="aio_adm:m_orders")],
                ]
            )
            await _edit_or_send(update, txt, kb)
        elif data.startswith("aio_adm:m_notify:"):
            oid = int(data.rsplit(":", 1)[1])
            m = aiodb.get_mobile_order(oid)
            if not m:
                await q.answer("⚠️ Order not found!", show_alert=True)
                return
            cname = html.escape(str(m.get("customer_name") or "Customer"))
            msg_txt = (
                f"📦 <b>HOMEUNLOCK STORE</b>\n\n"
                f"សួស្តី {cname}!\n\n"
                f"យើងខ្ញុំបានទទួលការកម្មង់របស់អ្នកហើយ (ស្ថានភាព៖ <b>{html.escape(m['status'])}</b>)។\n\n"
                f"🧾 Order ID: <b>#{html.escape(m['order_code'])}</b>\n"
                f"📱 ទំនិញ៖ <b>{html.escape(m['phone_title'])}</b>\n\n"
                f"❤️ សូមអរគុណដែលគាំទ្រហាងយើងខ្ញុំ។"
            )
            try:
                await context.bot.send_message(chat_id=int(m["user_id"]), text=msg_txt, parse_mode="HTML")
                aiodb.log_audit(uid, "MOBILE_NOTIF", m["order_code"], f"manual_notify -> user={m['user_id']}")
                await q.answer(f"📩 បានផ្ញើសារជូន User {m['user_id']} រួចរាល់!", show_alert=True)
            except Exception as exc:
                await q.answer(f"⚠️ ផ្ញើមិនបាន៖ {type(exc).__name__}", show_alert=True)
        elif data.startswith("aio_adm:m_act:"):
            _, _, oid_s, new_st = data.split(":", 3)
            oid = int(oid_s)
            m = aiodb.get_mobile_order(oid)
            if not m:
                await q.answer("⚠️ Order not found!", show_alert=True)
                return
            aiodb.update_mobile_order_status(oid, new_st)
            cname = html.escape(str(m.get("customer_name") or "Customer"))
            oc = html.escape(m["order_code"])
            if new_st == "PROCESSING":
                msg_txt = (
                    f"📦 <b>HOMEUNLOCK STORE</b>\n\n"
                    f"សួស្តី {cname}!\n\n"
                    f"យើងខ្ញុំបានទទួលការកម្មង់របស់អ្នកហើយ។\n\n"
                    f"⏳ ពេលនេះយើងកំពុងពិនិត្យ និងរៀបចំទំនិញដើម្បីផ្ញើជូនអ្នក។\n\n"
                    f"🧾 Order ID: <b>#{oc}</b>\n\n"
                    f"❤️ សូមអរគុណដែលគាំទ្រហាងយើងខ្ញុំ។"
                )
            elif new_st == "SHIPPED":
                msg_txt = (
                    f"🚚 <b>HOMEUNLOCK STORE</b>\n\n"
                    f"សួស្តី {cname}!\n\n"
                    f"ទំនិញរបស់អ្នកត្រូវបានដឹកជញ្ជូនចេញហើយ! 🚚\n\n"
                    f"📱 ទំនិញ៖ <b>{html.escape(m['phone_title'])}</b>\n"
                    f"🧾 Order ID: <b>#{oc}</b>\n\n"
                    f"❤️ សូមអរគុណដែលគាំទ្រហាងយើងខ្ញុំ។"
                )
            else:  # COMPLETED
                msg_txt = (
                    f"✅ <b>HOMEUNLOCK STORE</b>\n\n"
                    f"សួស្តី {cname}!\n\n"
                    f"ការកម្មង់របស់អ្នកត្រូវបានបញ្ចប់ដោយជោគជ័យ! 🎉\n\n"
                    f"📱 ទំនិញ៖ <b>{html.escape(m['phone_title'])}</b>\n"
                    f"🧾 Order ID: <b>#{oc}</b>\n\n"
                    f"❤️ សូមអរគុណដែលគាំទ្រហាងយើងខ្ញុំ។"
                )
            try:
                await context.bot.send_message(chat_id=int(m["user_id"]), text=msg_txt, parse_mode="HTML")
                aiodb.log_audit(uid, "MOBILE_STATUS_NOTIF", m["order_code"], f"{new_st} -> user={m['user_id']}")
                await q.answer(f"✅ Updated {new_st} & ផ្ញើសារជូនភ្ញៀវរួចរាល់!", show_alert=True)
            except Exception as exc:
                aiodb.log_audit(uid, "MOBILE_STATUS_ONLY", m["order_code"], f"{new_st} (send failed: {type(exc).__name__})")
                await q.answer(f"✅ Updated {new_st} (ផ្ញើសារមិនបាន៖ {type(exc).__name__})", show_alert=True)
            # Refresh detail view
            q.data = f"aio_adm:m_view:{oid}"
            await aio_router(update, context)
        elif data == "aio_adm:promos":
            await q.answer()
            prs = aiodb.list_promotions(active_only=False)
            lines = ["🎁 <b>Promotions</b>\n"] + [f"• <b>{html.escape(p['title'])}</b> ({p['coupon_code'] or '-'})" for p in prs[:10]]
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("➕ Add Promotion", callback_data="aio_adm:pr_add", style="success")], [InlineKeyboardButton("🔙 Dashboard", callback_data="aio_adm:dashboard")]])
            await _edit_or_send(update, "\n".join(lines), kb)
        elif data == "aio_adm:audit":
            await q.answer()
            logs = aiodb.get_recent_audit_logs(15)
            lines = ["📜 <b>Audit Logs (Latest 15)</b>\n"] + [f"• <code>{l['created_at']}</code> | {l['actor_id']} | <b>{html.escape(l['action'])}</b> {html.escape(l['target'])}" for l in logs]
            await _edit_or_send(update, "\n".join(lines), InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Dashboard", callback_data="aio_adm:dashboard")]]))

    async def ph_search_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        await update.callback_query.answer()
        await _edit_or_send(update, "🔎 សូមវាយ <b>Brand ឬ Model Name</b> ដែលអ្នកចង់រក (ឧ. OPPO A5s ឬ Redmi)៖")
        return PH_SEARCH_Q

    async def ph_search_run(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        res = aiodb.list_mobile_phones(search=update.message.text.strip())
        rows = [[InlineKeyboardButton(f"{'🟢' if int(p['stock'])>0 else '🔴'} {p['brand']} {p['model_name']} • {_fmt(p['price'], currency)}", callback_data=f"aio:ph_view:{p['id']}")] for p in res[:15]]
        rows.append([InlineKeyboardButton("🔙 Brand Rooms", callback_data="aio:phones:ALL:0")])
        await update.message.reply_text(f"🔎 រកឃើញ {len(res)} គ្រឿង៖", reply_markup=InlineKeyboardMarkup(rows))
        return ConversationHandler.END

    async def ph_adm_search_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        if not is_admin_fn(update.effective_user.id):
            return ConversationHandler.END
        await update.callback_query.answer()
        await _edit_or_send(update, "🔎 Admin Search — វាយ <b>Brand ឬ Model Name</b>៖")
        return PH_ADM_SEARCH_Q

    async def ph_adm_search_run(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
        res = aiodb.list_mobile_phones(search=update.message.text.strip())
        rows = [[InlineKeyboardButton(f"{'🟢' if int(p['stock'])>0 else '🔴'} {p['brand']} {p['model_name']} (x{p['stock']})", callback_data=f"aio_adm:ph_view:{p['id']}")] for p in res[:15]]
        rows.append([InlineKeyboardButton("🔙 Brand Rooms", callback_data="aio_adm:phones:0")])
        await update.message.reply_text(f"🔎 រកឃើញ {len(res)} គ្រឿង៖", reply_markup=InlineKeyboardMarkup(rows))
        return ConversationHandler.END

    app.add_handler(
        ConversationHandler(
            entry_points=[CallbackQueryHandler(ph_search_start, pattern="^aio:ph_search$")],
            states={PH_SEARCH_Q: [MessageHandler(filters.TEXT & ~filters.COMMAND, ph_search_run)]},
            fallbacks=[CallbackQueryHandler(aio_router, pattern="^aio:")],
            allow_reentry=True,
        )
    )
    app.add_handler(
        ConversationHandler(
            entry_points=[CallbackQueryHandler(ph_adm_search_start, pattern="^aio_adm:ph_search$")],
            states={PH_ADM_SEARCH_Q: [MessageHandler(filters.TEXT & ~filters.COMMAND, ph_adm_search_run)]},
            fallbacks=[CallbackQueryHandler(aio_router, pattern="^aio_adm:")],
            allow_reentry=True,
        )
    )
    app.add_handler(
        ConversationHandler(
            entry_points=[CallbackQueryHandler(ph_buy_start, pattern="^aio:ph_buy:\\d+$")],
            states={
                PH_ORDER_QTY: [CallbackQueryHandler(ph_qty_action, pattern="^aio:ph_(qty_|col:)")],
                PH_ORDER_NOTE: [MessageHandler(filters.TEXT & ~filters.COMMAND, ph_buy_confirm)],
            },
            fallbacks=[CallbackQueryHandler(aio_router, pattern="^aio:phones:")],
            allow_reentry=True,
        )
    )
    app.add_handler(
        ConversationHandler(
            entry_points=[
                CallbackQueryHandler(ph_add_start, pattern="^aio_adm:ph_add$"),
                CallbackQueryHandler(ph_add_start, pattern="^aio_adm:ph_add_b:\\d+$"),
            ],
            states={
                PH_BRAND: [
                    CallbackQueryHandler(ph_brand_pick, pattern="^aio_adm:ph_set_b:\\d+$"),
                    MessageHandler(filters.TEXT & ~filters.COMMAND, ph_brand),
                ],
                PH_MODEL: [MessageHandler(filters.TEXT & ~filters.COMMAND, ph_model)],
                PH_COND: [CallbackQueryHandler(ph_cond, pattern="^aio_adm:ph_c:(NEW|USED)$")],
                PH_STORAGE: [MessageHandler(filters.TEXT & ~filters.COMMAND, ph_storage)],
                PH_COLOR: [MessageHandler(filters.TEXT & ~filters.COMMAND, ph_color)],
                PH_SPECS: [MessageHandler(filters.TEXT & ~filters.COMMAND, ph_specs)],
                PH_COND_DESC: [MessageHandler(filters.TEXT & ~filters.COMMAND, ph_cond_desc)],
                PH_PRICE: [MessageHandler(filters.TEXT & ~filters.COMMAND, ph_price)],
                PH_STOCK: [MessageHandler(filters.TEXT & ~filters.COMMAND, ph_stock)],
                PH_PHOTOS: [
                    CallbackQueryHandler(ph_save, pattern="^aio_adm:ph_save$"),
                    MessageHandler(filters.PHOTO, ph_add_photo),
                ],
            },
            fallbacks=[CallbackQueryHandler(aio_router, pattern="^aio_adm:")],
            allow_reentry=True,
        )
    )
    app.add_handler(
        ConversationHandler(
            entry_points=[CallbackQueryHandler(ph_ef_start, pattern="^aio_adm:ph_ef:\\d+:")],
            states={PH_EDIT_VAL: [MessageHandler(filters.TEXT & ~filters.COMMAND, ph_ef_save)]},
            fallbacks=[CallbackQueryHandler(aio_router, pattern="^aio_adm:")],
            allow_reentry=True,
        )
    )
    app.add_handler(
        ConversationHandler(
            entry_points=[CallbackQueryHandler(pr_start, pattern="^aio_adm:pr_add$")],
            states={
                PR_TITLE: [MessageHandler(filters.TEXT & ~filters.COMMAND, pr_title)],
                PR_DESC: [MessageHandler(filters.TEXT & ~filters.COMMAND, pr_desc)],
                PR_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, pr_code)],
            },
            fallbacks=[CallbackQueryHandler(aio_router, pattern="^aio_adm:")],
            allow_reentry=True,
        )
    )
    app.add_handler(CallbackQueryHandler(aio_router, pattern="^(aio:|aio_adm:)"))
