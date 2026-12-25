"""Centralized Global Customer Order Notification System for HomeUnlock Store.

Handles customer notifications uniformly across Mobile Buy, Tool Buy, Tool Rent,
Digital/CamStore Instant & Manual, Mini App, and Telegram Bot without affecting
payment or order persistence if Telegram delivery fails.
"""
from __future__ import annotations

import html
import json
import logging
import os
import urllib.error
import urllib.request
from typing import Any

import db

logger = logging.getLogger(__name__)

_SENT_NOTIFS: set[str] = set()


def _fmt(amount: float, currency: str = "$") -> str:
    val = round(float(amount or 0), 2)
    return f"{currency}{int(val) if val.is_integer() else f'{val:.2f}'.rstrip('0').rstrip('.')}"


def build_customer_order_message(
    order_id: Any,
    item_name: str,
    amount: float,
    order_type: str,
    delivery_mode: str,
    status: str,
    duration: str = "",
    delivery_info: str = "",
    currency: str = "$",
) -> str:
    """Build standardized customer order message by order_type, delivery_mode, and status."""
    otype = order_type.upper()
    dmode = delivery_mode.upper()
    st = status.upper()

    type_labels = {
        "MOBILE_BUY": "📱 ទិញទូរស័ព្ទ (Mobile Buy)",
        "TOOL_BUY": "🛒 ទិញ Tool (Buy Tool)",
        "TOOL_RENT": "⏳ ជួល Tool (Rent Tool)",
        "DIGITAL_BUY": "🌐 ទិញសេវាកម្មឌីជីថល (Digital)",
    }
    type_lbl = type_labels.get(otype, otype)
    dur_line = f"\n⏱️ រយៈពេលជួល៖ <b>{html.escape(duration)}</b>" if duration else ""

    if st == "COMPLETED":
        header = "✅ <b>ការបញ្ជាទិញបានជោគជ័យ & ប្រគល់រួចរាល់! (COMPLETED)</b>"
        tail = (
            f"\n\n🎁 <b>ព័ត៌មានទទួលទំនិញ៖</b>\n<code>{html.escape(delivery_info[:3000])}</code>"
            if delivery_info
            else "\n\n🎉 សូមអរគុណសម្រាប់ការគាំទ្រ!"
        )
    elif st == "DELIVERY_FAILED":
        header = "⚠️ <b>បង់ប្រាក់ជោគជ័យ ប៉ុន្តែការផ្ញើទំនិញមានបញ្ហាបណ្ដោះអាសន្ន</b>"
        tail = "\n\n⏳ Admin នឹងផ្ញើជូនអ្នកម្ដងទៀតភ្លាមៗ (មិនកាត់ប្រាក់ម្ដងទៀតទេ)។"
    elif st == "PROCESSING":
        header = "⚙️ <b>ការកម្ម៉ង់កំពុងដំណើរការ (PROCESSING)</b>"
        tail = "\n\n⏳ Admin កំពុងរៀបចំទំនិញជូនអ្នក។"
    elif st == "CANCELLED":
        header = "❌ <b>ការកម្ម៉ង់ត្រូវបានបោះបង់ (CANCELLED)</b>"
        tail = f"\n\nℹ️ {html.escape(delivery_info)}" if delivery_info else ""
    else:  # PENDING
        if otype == "TOOL_RENT" and dmode == "MANUAL":
            header = "✅ <b>ការជួល Tool បានជោគជ័យ! (PENDING)</b>"
            tail = "\n\n⏳ Admin កំពុងរៀបចំ Tool ជូនអ្នក។ <i>(ថ្ងៃជួលនឹងចាប់ផ្តើមរាប់ពេលប្រគល់ជាក់ស្តែង)</i>"
        elif dmode == "MANUAL" or otype == "MOBILE_BUY":
            header = "✅ <b>ការបង់ប្រាក់ជោគជ័យ — កំពុងរៀបចំ! (PENDING)</b>"
            tail = "\n\n⏳ Admin បានទទួលការកម្ម៉ង់ និងកំពុងរៀបចំជូនអ្នក។"
        else:
            header = "✅ <b>ការបង់ប្រាក់ជោគជ័យ! (PENDING)</b>"
            tail = "\n\n⏳ កំពុងដំណើរការផ្តល់ទំនិញជូនអ្នក។"

    return (
        f"{header}\n\n"
        f"🆔 Order ID៖ <b>#{html.escape(str(order_id))}</b>\n"
        f"📌 ប្រភេទ៖ <b>{type_lbl}</b>\n"
        f"📦 ទំនិញ៖ <b>{html.escape(item_name)}</b>"
        f"{dur_line}\n"
        f"💵 ទឹកប្រាក់៖ <b>{_fmt(amount, currency)}</b>\n"
        f"📊 ស្ថានភាព៖ <b>{html.escape(st)}</b>"
        f"{tail}"
    )


def _claim_notif_key(order_type: str, order_id: Any, status: str) -> str | None:
    key = f"notif:{order_type.upper()}:{order_id}:{status.upper()}"
    if key in _SENT_NOTIFS:
        return None
    try:
        if db.get_setting(key):
            _SENT_NOTIFS.add(key)
            return None
        db.set_setting(key, "1")
    except Exception:
        pass
    _SENT_NOTIFS.add(key)
    return key


def notify_customer_order_sync(
    user_id: int,
    order_id: Any,
    item_name: str,
    amount: float,
    order_type: str,
    delivery_mode: str,
    status: str,
    duration: str = "",
    delivery_info: str = "",
    currency: str = "$",
    bot_token: str = "",
) -> bool:
    """Thread-safe synchronous notification. Never raises on Telegram failure."""
    if not _claim_notif_key(order_type, order_id, status):
        return False
    token = (bot_token or os.getenv("BOT_TOKEN", "")).strip()
    if not token or not user_id:
        return False
    text = build_customer_order_message(
        order_id, item_name, amount, order_type, delivery_mode, status, duration, delivery_info, currency
    )
    try:
        payload = json.dumps(
            {
                "chat_id": int(user_id),
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8):
            pass
        return True
    except urllib.error.HTTPError as exc:
        logger.warning("Global Order Notifier (sync) failed for %s: HTTP %s", order_id, exc.code)
        return False
    except Exception as exc:
        logger.warning("Global Order Notifier (sync) failed for %s: %s", order_id, type(exc).__name__)
        return False


async def notify_customer_order_async(
    bot: Any,
    user_id: int,
    order_id: Any,
    item_name: str,
    amount: float,
    order_type: str,
    delivery_mode: str,
    status: str,
    duration: str = "",
    delivery_info: str = "",
    currency: str = "$",
) -> bool:
    """Async notification for Telegram Bot handlers. Never raises on Telegram failure."""
    if not _claim_notif_key(order_type, order_id, status):
        return False
    if not bot or not user_id:
        return False
    text = build_customer_order_message(
        order_id, item_name, amount, order_type, delivery_mode, status, duration, delivery_info, currency
    )
    try:
        await bot.send_message(
            chat_id=int(user_id),
            text=text,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
        return True
    except Exception as exc:
        logger.warning("Global Order Notifier (async) failed for %s: %s", order_id, type(exc).__name__)
        return False
