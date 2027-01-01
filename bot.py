"""Telegram Mini Shop Bot (Khmer UI) with Customer Cart, Checkout, and Admin Panel."""

import asyncio
import base64
import hashlib
import hmac
import html
import io
import json
import logging
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse
from dotenv import load_dotenv
from telegram import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    LinkPreviewOptions,
    MenuButtonCommands,
    ReplyKeyboardMarkup,
    Update,
    WebAppInfo,
)
from telegram.error import BadRequest, Forbidden, RetryAfter, TimedOut
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    Defaults,
    MessageHandler,
    TypeHandler,
    filters,
)

import db

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
SHOP_NAME = os.getenv("SHOP_NAME", "កូនហាងតូចរបស់ខ្ញុំ").strip()
CURRENCY = os.getenv("CURRENCY", "$").strip()
PAYMENT_INFO = os.getenv(
    "PAYMENT_INFO", "ABA: 000 123 456 (ឈ្មោះគណនី) ឬ បង់ប្រាក់ពេលទទួលទំនិញ"
).strip()
ADMIN_CONTACT_URL = os.getenv("ADMIN_CONTACT_URL", "https://t.me/Chandarakk011").strip()
BAKONG_TOKEN = os.getenv("BAKONG_TOKEN", "").strip()
BAKONG_ACCOUNT = os.getenv("BAKONG_ACCOUNT", "").strip()
BAKONG_MERCHANT_NAME = os.getenv("BAKONG_MERCHANT_NAME", SHOP_NAME).strip() or "Shop"
BAKONG_MERCHANT_CITY = os.getenv("BAKONG_MERCHANT_CITY", "Phnom Penh").strip() or "Phnom Penh"
CAMSTORE_API_KEY = os.getenv("CAMSTORE_API_KEY", "").strip()
CAMSTORE_BASE_URL = os.getenv("CAMSTORE_BASE_URL", "https://camstorekh.com").strip().rstrip("/")
BOT_LOCKED_ENV = os.getenv("BOT_LOCKED", "").strip() == "1"
ADMIN_PIN_ENV = os.getenv("ADMIN_PIN", "").strip()
SECURITY_ALERT_CHAT_ID = os.getenv("SECURITY_ALERT_CHAT_ID", "").strip()

ADMIN_IDS: set[int] = set()
for raw_id in os.getenv("ADMIN_IDS", "").split(","):
    raw_id = raw_id.strip()
    if raw_id.isdigit():
        ADMIN_IDS.add(int(raw_id))

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# Conversation states for Checkout
CHK_NAME, CHK_PHONE, CHK_ADDRESS, CHK_PAYMENT = range(4)

# Conversation states for Admin Add Product
(
    ADD_BRAND_CHOICE,
    ADD_NEW_BRAND,
    ADD_NAME,
    ADD_PRICE,
    ADD_STOCK,
    ADD_DESC,
    ADD_PHOTO,
    EDIT_BRAND_NAME,
) = range(10, 18)

# Conversation states for Admin Payment & Stock Settings
SET_QR, SET_PAY_INFO, EDIT_STOCK, EDIT_PROD_TEXT, EDIT_PROD_PHOTO, SET_BANNER = range(20, 26)
FREE_TITLE, FREE_CONTENT, FREE_EDIT_TITLE, FREE_EDIT_CONTENT, FREE_ADD_LINK, FREE_EDIT_DESC, FREE_DESC, FREE_ITEM_INFO, FREE_IEDIT_VAL, FREE_IEDIT_NOTE, FREE_BADD_VAL, FREE_BADD_NOTE = range(30, 42)
SET_STOCK_MSG = 42
SET_SHOP_NOTICE, BROADCAST_MSG = range(43, 45)
AR_KEYWORDS, AR_REPLY = range(45, 47)
TOPUP_AMOUNT, TOPUP_PROOF = range(47, 49)
(
    TOOL_ADD_TYPE,
    TOOL_ADD_NAME,
    TOOL_ADD_PRICE,
    TOOL_ADD_STOCK,
    TOOL_ADD_DUR,
    TOOL_ADD_DESC,
    TOOL_ADD_PHOTO,
    TOOL_EDIT_TEXT,
    TOOL_EDIT_PHOTO,
    TOOL_ORDER_NOTE,
    TOOL_ORDER_PROOF,
    TOOL_ORDER_QTY,
) = range(50, 62)
RESELLER_SET_DISC = 62
CAMSTORE_IMPORT_PRICE, CAMSTORE_SEARCH = range(63, 65)
ADMIN_CREDIT_UID, ADMIN_CREDIT_AMT = range(65, 67)
REFUND_ORDER_ID, REFUND_REASON, REFUND_PROOF = range(67, 70)
RENT_DELIVER_INFO, RENT_DELIVER_DATES = range(70, 72)
STOCK_BC_EDIT = 72
STOCK_BC_TARGET_UID = 73

DEAL_TYPE_LABELS = {
    "rent": "⏳ ជួល (Rent)",
    "sale": "🏷️ លក់ (Sale)",
    "both": "🔄 លក់ & ជួល",
}

DEFAULT_STOCK_LIMIT_MSG = "⚠️ សូមអភ័យទោស! ទំនិញ {name} នៅសល់ក្នុងស្តុកតែ {stock} ប៉ុណ្ណោះ។"

BTN_SHOP = "🛍️ មើលទំនិញ"
BTN_CART = "🛒 កន្ត្រកទំនិញ"
BTN_ORDERS = "📦 ការកម្ម៉ង់របស់ខ្ញុំ"
BTN_HOME = "🏠 ម៉ឺនុយដើម"

STATUS_LABELS = {
    "pending": "⏳ កំពុងរង់ចាំ",
    "confirmed": "✅ បានបញ្ជាក់",
    "completed": "🎉 រួចរាល់",
    "cancelled": "❌ បានបោះបង់",
}


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


# ---------------------------------------------------------------------------
# High-Security Protection System (Lockdown, Admin PIN 2FA, Anti-Flood, Alerts)
# ---------------------------------------------------------------------------

_ADMIN_UNLOCKED_UNTIL: dict[int, float] = {}
_PIN_FAIL_COUNT: dict[int, int] = {}
_PIN_LOCKOUT_UNTIL: dict[int, float] = {}
_SEC_ALERT_LAST: dict[tuple[int, str], float] = {}
_FLOOD_TIMESTAMPS: dict[int, list[float]] = {}
_FLOOD_BLOCKED_UNTIL: dict[int, float] = {}


def _hash_pin(pin: str) -> str:
    return hashlib.sha256(f"tgshop_sec:{pin}".encode("utf-8")).hexdigest()


def get_admin_pin_hash() -> str:
    if ADMIN_PIN_ENV:
        return _hash_pin(ADMIN_PIN_ENV)
    return db.get_setting("admin_pin_hash", "") or ""


def has_admin_pin() -> bool:
    return bool(get_admin_pin_hash())


def verify_admin_pin(pin: str) -> bool:
    expected = get_admin_pin_hash()
    return bool(expected) and hmac.compare_digest(_hash_pin(pin), expected)


def is_bot_locked() -> bool:
    return BOT_LOCKED_ENV or (db.get_setting("bot_locked", "0") == "1")


def get_admin_autolock_minutes() -> int:
    raw = db.get_setting("admin_autolock_mins", "30") or "30"
    try:
        mins = int(raw)
        return mins if 1 <= mins <= 1440 else 30
    except ValueError:
        return 30


def is_admin_unlocked(user_id: int) -> bool:
    if not has_admin_pin():
        return True
    return time.time() < _ADMIN_UNLOCKED_UNTIL.get(user_id, 0)


async def send_security_alert(
    bot,
    title: str,
    detail: str,
    throttle_key: tuple[int, str] | None = None,
) -> None:
    now = time.time()
    if throttle_key:
        if now - _SEC_ALERT_LAST.get(throttle_key, 0) < 60:
            return
        _SEC_ALERT_LAST[throttle_key] = now

    targets = set(ADMIN_IDS)
    if SECURITY_ALERT_CHAT_ID:
        try:
            targets.add(int(SECURITY_ALERT_CHAT_ID))
        except ValueError:
            pass

    msg = f"🚨 <b>{title}</b>\n\n{detail}\n\n🕒 <i>{time.strftime('%Y-%m-%d %H:%M:%S')}</i>"
    for chat_id in targets:
        try:
            await bot.send_message(chat_id=chat_id, text=msg, parse_mode="HTML")
        except Exception:
            pass


def _is_admin_action(update: Update) -> bool:
    if update.callback_query and (update.callback_query.data or "").startswith(("admin:", "br_adm:", "aio_adm:")):
        return True
    if update.message and update.message.text:
        txt = update.message.text.strip().lower()
        cmd = txt.split()[0].split("@")[0] if txt.startswith("/") else ""
        if cmd in {"/admin", "/setpin", "/lockadmin", "/autolock", "/broadcast", "/migratelocal", "/backup", "/setbakong", "/testkhqr", "/testnotif", "/setmacrosecret"}:
            return True
    return False


async def security_gate_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or user.is_bot:
        return

    text = (update.message.text or "").strip() if update.message else ""
    cb_data = (update.callback_query.data or "") if update.callback_query else ""
    cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""

    # Always allow security commands to reach their own strict handlers
    if cmd in {"/unlock", "/unlockbot", "/unlockboot", "/lock", "/lockbot", "/lockboot", "/panic", "/pin", "/myid"}:
        return

    now = time.time()
    uname = f"@{user.username}" if user.username else f"ID: {user.id}"

    # 1) Anti-Flood / Brute-force protection
    if now < _FLOOD_BLOCKED_UNTIL.get(user.id, 0):
        if update.callback_query:
            try:
                await update.callback_query.answer(
                    "🚫 អ្នកត្រូវបានបិទបណ្តោះអាសន្នដោយសារផ្ញើសំណើញឹកញាប់ពេក!",
                    show_alert=True,
                )
            except Exception:
                pass
        raise ApplicationHandlerStop

    stamps = [t for t in _FLOOD_TIMESTAMPS.get(user.id, []) if now - t < 10]
    stamps.append(now)
    _FLOOD_TIMESTAMPS[user.id] = stamps
    if len(stamps) > 25 and not is_admin(user.id):
        _FLOOD_BLOCKED_UNTIL[user.id] = now + 300
        await send_security_alert(
            context.bot,
            "ការព្រមានសុវត្ថិភាព៖ ការវាយប្រហារ Spam/Flood!",
            f"👤 {user.first_name} ({uname})\n🆔 <code>{user.id}</code>\n⛔ បានបិទគណនីរយៈពេល ៥ នាទី។",
            throttle_key=(user.id, "flood"),
        )
        if update.effective_chat:
            try:
                await update.effective_chat.send_message(
                    "🚨 <b>ប្រព័ន្ធការពារសុវត្ថិភាព!</b>\nអ្នកបានផ្ញើសំណើញឹកញាប់ពេក។ សូមរង់ចាំ ៥ នាទី។",
                    parse_mode="HTML",
                )
            except Exception:
                pass
        raise ApplicationHandlerStop

    # 2) Full Bot Emergency Lockdown
    if is_bot_locked():
        if update.callback_query:
            try:
                await update.callback_query.answer(
                    "🚨 ប្រព័ន្ធត្រូវបានចាក់សោសុវត្ថិភាព! មិនអាចប្រើប្រាស់បានទេ។",
                    show_alert=True,
                )
            except Exception:
                pass
        elif update.effective_chat:
            try:
                await update.effective_chat.send_message(
                    "🚨 <b>ការព្រមានសុវត្ថិភាព៖ BOT ត្រូវបានចាក់សោបន្ទាន់!</b>\n\n"
                    "⛔ ប្រព័ន្ធកំពុងស្ថិតក្នុងការការពារសុវត្ថិភាពកម្រិតខ្ពស់។ មិនអាចប្រើប្រាស់មុខងារណាមួយបានទេ!\n\n"
                    "<i>(ម្ចាស់ហាងអាចដោះសោវិញដោយវាយ <code>/unlock លេខកូដ</code>)</i>",
                    parse_mode="HTML",
                )
            except Exception:
                pass

        action_desc = cb_data or text[:80] or "ផ្ញើឯកសារ/រូបភាព"
        await send_security_alert(
            context.bot,
            "មានអ្នកព្យាយាមប្រើ Bot ពេលកំពុងចាក់សោ!",
            f"👤 {user.first_name} ({uname})\n🆔 <code>{user.id}</code>\n⚡ សកម្មភាព៖ <code>{action_desc}</code>",
            throttle_key=(user.id, "locked"),
        )
        raise ApplicationHandlerStop

    # 3) Admin 2FA PIN Gate + Unauthorized Admin Access Alert
    if _is_admin_action(update):
        if not is_admin(user.id):
            await send_security_alert(
                context.bot,
                "ការព្រមាន៖ ជនមិនស្គាល់ព្យាយាមចូល Admin Panel!",
                f"👤 {user.first_name} ({uname})\n🆔 <code>{user.id}</code>\n⚡ សកម្មភាព៖ <code>{cb_data or text[:80]}</code>",
                throttle_key=(user.id, "unauth_admin"),
            )
            return
        if not is_admin_unlocked(user.id):
            if update.callback_query:
                try:
                    await update.callback_query.answer(
                        "🔐 Admin ត្រូវបានចាក់សោ! សូមវាយ /pin លេខកូដសម្ងាត់ ជាមុនសិន។",
                        show_alert=True,
                    )
                except Exception:
                    pass
            elif update.effective_chat:
                await _safe_delete(update.message)
                try:
                    await update.effective_chat.send_message(
                        "🔐 <b>ប្រព័ន្ធការពារសុវត្ថិភាព Admin!</b>\n\n"
                        "Admin Panel ត្រូវបានចាក់សោដោយលេខកូដសម្ងាត់ 2FA។\n"
                        f"សូមវាយ៖ <code>/pin លេខកូដរបស់អ្នក</code> ដើម្បីដោះសោ ({get_admin_autolock_minutes()} នាទី)។",
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
            await send_security_alert(
                context.bot,
                "ការព្រមាន៖ មានការព្យាយាមបើក Admin Panel ពេលជាប់សោ PIN!",
                f"👤 {user.first_name} ({uname})\n🆔 <code>{user.id}</code>\n⚡ សកម្មភាព៖ <code>{cb_data or text[:80]}</code>",
                throttle_key=(user.id, "admin_pin_locked"),
            )
            raise ApplicationHandlerStop


async def lock_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if context.args and context.args[0].strip().lower() == "admin":
        await lockadmin_cmd(update, context)
        return
    user = update.effective_user
    await _safe_delete(update.message)
    if not user or not is_admin(user.id):
        await send_security_alert(
            context.bot,
            "ការព្រមាន៖ មានអ្នកព្យាយាមចុច /lock!",
            f"👤 {user.first_name if user else ''} (ID: <code>{user.id if user else 0}</code>)",
            throttle_key=(user.id if user else 0, "unauth_lock"),
        )
        return
    db.set_setting("bot_locked", "1")
    _ADMIN_UNLOCKED_UNTIL.clear()
    if update.effective_chat:
        await update.effective_chat.send_message(
            "🚨 <b>បានចាក់សោ Bot បន្ទាន់រួចរាល់ (LOCKDOWN ON)!</b>\n\n"
            "🔒 គ្មានអ្នកណាម្នាក់អាចប្រើ Bot បានទៀតទេ រហូតដល់អ្នកវាយ <code>/unlock លេខកូដ</code>។",
            parse_mode="HTML",
        )
    await send_security_alert(
        context.bot,
        "Bot ត្រូវបានចាក់សោបន្ទាន់ (/lock)!",
        f"👤 ចាក់សោដោយ៖ {user.first_name} (ID: <code>{user.id}</code>)",
    )


async def unlock_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    await _safe_delete(update.message)
    if not user or not is_admin(user.id):
        return
    now = time.time()
    if now < _PIN_LOCKOUT_UNTIL.get(user.id, 0):
        rem = int((_PIN_LOCKOUT_UNTIL[user.id] - now) // 60) + 1
        if update.effective_chat:
            await update.effective_chat.send_message(
                f"⛔ វាយខុសច្រើនដងពេក! សូមរង់ចាំ {rem} នាទីទៀត។"
            )
        return

    pin = " ".join(context.args).strip() if context.args else ""
    if has_admin_pin() and not verify_admin_pin(pin):
        fails = _PIN_FAIL_COUNT.get(user.id, 0) + 1
        _PIN_FAIL_COUNT[user.id] = fails
        if fails >= 3:
            _PIN_LOCKOUT_UNTIL[user.id] = now + 900
            _PIN_FAIL_COUNT[user.id] = 0
        await send_security_alert(
            context.bot,
            "ការព្រមាន៖ វាយលេខកូដ /unlock ខុស!",
            f"👤 {user.first_name} (ID: <code>{user.id}</code>)\n❌ ចំនួនខុស៖ {fails}/3",
        )
        if update.effective_chat:
            await update.effective_chat.send_message(
                "❌ <b>លេខកូដសម្ងាត់មិនត្រឹមត្រូវ!</b>\nសូមវាយ៖ <code>/unlock លេខកូដរបស់អ្នក</code>",
                parse_mode="HTML",
            )
        return

    _PIN_FAIL_COUNT[user.id] = 0
    if BOT_LOCKED_ENV:
        if update.effective_chat:
            await update.effective_chat.send_message(
                "⚠️ <b>BOT_LOCKED=1</b> កំពុងបើកក្នុង Render Environment Variables!\n"
                "សូមចូល Render ទៅប្តូរ <code>BOT_LOCKED=0</code> ទើបអាចបើក Bot វិញបាន។",
                parse_mode="HTML",
            )
        return

    db.set_setting("bot_locked", "0")
    _ADMIN_UNLOCKED_UNTIL[user.id] = now + get_admin_autolock_minutes() * 60
    if update.effective_chat:
        await update.effective_chat.send_message(
            "✅ <b>បានដោះសោ Bot វិញរួចរាល់!</b>\n🟢 ប្រព័ន្ធដំណើរការធម្មតាឡើងវិញហើយ។",
            parse_mode="HTML",
        )
    await send_security_alert(
        context.bot,
        "Bot ត្រូវបានដោះសោវិញ (/unlock)",
        f"👤 ដោះសោដោយ៖ {user.first_name} (ID: <code>{user.id}</code>)",
    )


async def setpin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    await _safe_delete(update.message)
    if not user or not is_admin(user.id):
        return
    if ADMIN_PIN_ENV:
        if update.effective_chat:
            await update.effective_chat.send_message(
                "ℹ️ លេខកូដ <code>ADMIN_PIN</code> កំពុងកំណត់តាម Render Environment Variables។",
                parse_mode="HTML",
            )
        return
    pin = " ".join(context.args).strip() if context.args else ""
    if len(pin) < 4:
        if update.effective_chat:
            await update.effective_chat.send_message(
                "⚠️ សូមវាយលេខកូដយ៉ាងតិច ៤ ខ្ទង់!\nឧទាហរណ៍៖ <code>/setpin 246810</code>",
                parse_mode="HTML",
            )
        return
    db.set_setting("admin_pin_hash", _hash_pin(pin))
    _ADMIN_UNLOCKED_UNTIL[user.id] = time.time() + get_admin_autolock_minutes() * 60
    if update.effective_chat:
        await update.effective_chat.send_message(
            "🔐 <b>បានកំណត់លេខកូដសម្ងាត់ Admin (2FA PIN) រួចរាល់!</b>\n\n"
            "• ការចូល Admin Panel លើកក្រោយត្រូវវាយ៖ <code>/pin លេខកូដ</code>\n"
            "• ប្រើ <code>/lock</code> ឬ <code>/panic</code> ដើម្បីចាក់សោ Bot ទាំងមូលភ្លាមៗ\n"
            "• ប្រើ <code>/lockadmin</code> ដើម្បីចាក់សោ Admin Panel ភ្លាមៗ",
            parse_mode="HTML",
        )
    await send_security_alert(
        context.bot,
        "បានប្តូរលេខកូដសម្ងាត់ Admin PIN",
        f"👤 ដោយ៖ {user.first_name} (ID: <code>{user.id}</code>)",
    )


async def pin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    await _safe_delete(update.message)
    if not user or not is_admin(user.id):
        return
    if not has_admin_pin():
        if update.effective_chat:
            await update.effective_chat.send_message(
                "ℹ️ មិនទាន់បានកំណត់ Admin PIN ទេ។ វាយ <code>/setpin លេខកូដ</code> ដើម្បីបើកការការពារ។",
                parse_mode="HTML",
            )
        return
    now = time.time()
    if now < _PIN_LOCKOUT_UNTIL.get(user.id, 0):
        rem = int((_PIN_LOCKOUT_UNTIL[user.id] - now) // 60) + 1
        if update.effective_chat:
            await update.effective_chat.send_message(
                f"⛔ វាយ PIN ខុសច្រើនដងពេក! សូមរង់ចាំ {rem} នាទីទៀត។"
            )
        return

    pin = " ".join(context.args).strip() if context.args else ""
    if not verify_admin_pin(pin):
        fails = _PIN_FAIL_COUNT.get(user.id, 0) + 1
        _PIN_FAIL_COUNT[user.id] = fails
        if fails >= 3:
            _PIN_LOCKOUT_UNTIL[user.id] = now + 900
            _PIN_FAIL_COUNT[user.id] = 0
            db.set_setting("bot_locked", "1")
            await send_security_alert(
                context.bot,
                "ប្រកាសអាសន្ន៖ វាយ Admin PIN ខុស ៣ ដង! Bot ត្រូវបានចាក់សោស្វ័យប្រវត្តិ!",
                f"👤 {user.first_name} (ID: <code>{user.id}</code>)",
            )
        else:
            await send_security_alert(
                context.bot,
                "ការព្រមាន៖ វាយ Admin PIN ខុស!",
                f"👤 {user.first_name} (ID: <code>{user.id}</code>)\n❌ ចំនួនខុស៖ {fails}/3",
            )
        if update.effective_chat:
            await update.effective_chat.send_message(
                f"❌ <b>លេខកូដ PIN មិនត្រឹមត្រូវ ({fails}/3)!</b>",
                parse_mode="HTML",
            )
        return

    _PIN_FAIL_COUNT[user.id] = 0
    mins = get_admin_autolock_minutes()
    _ADMIN_UNLOCKED_UNTIL[user.id] = now + mins * 60
    if update.effective_chat:
        await update.effective_chat.send_message(
            f"🔓 <b>បានដោះសោ Admin Panel រួចរាល់ (សុពលភាព {mins} នាទី)!</b>\nសូមវាយ <code>/admin</code> ដើម្បីចូលគ្រប់គ្រង។",
            parse_mode="HTML",
        )


async def lockadmin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    await _safe_delete(update.message)
    if not user or not is_admin(user.id):
        return
    if not has_admin_pin():
        if update.effective_chat:
            await update.effective_chat.send_message(
                "⚠️ <b>មិនទាន់អាចចាក់សោ Admin Panel បានទេ ព្រោះអ្នកមិនទាន់កំណត់ Admin PIN!</b>\n\n"
                "សូមវាយ៖ <code>/setpin លេខកូដរបស់អ្នក</code> (យ៉ាងតិច ៤ ខ្ទង់) ជាមុនសិន។",
                parse_mode="HTML",
            )
        return
    _ADMIN_UNLOCKED_UNTIL.pop(user.id, None)
    if update.effective_chat:
        await update.effective_chat.send_message(
            "🔐 <b>បានចាក់សោ Admin Panel ភ្លាមៗរួចរាល់!</b>\n"
            "ដើម្បីបើកវិញ សូមវាយ <code>/pin លេខកូដរបស់អ្នក</code>។",
            parse_mode="HTML",
        )


async def migratelocal_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not is_admin(user.id):
        return
    if not os.getenv("DATABASE_URL", "").strip():
        await update.message.reply_text(
            "ℹ️ បច្ចុប្បន្ន Bot កំពុងប្រើ <code>shop.db</code> ក្នុង Server ផ្ទាល់រួចហើយ!",
            parse_mode="HTML",
        )
        return
    status_msg = await update.message.reply_text("⏳ កំពុងផ្ទេរទិន្នន័យទាំងអស់ពី Neon មកក្នុង <code>shop.db</code>...", parse_mode="HTML")
    try:
        counts = await asyncio.to_thread(db.migrate_pg_to_sqlite)
        summary = "\n".join(f"• {k}: <b>{v}</b>" for k, v in counts.items())
        await status_msg.edit_text(
            "✅ <b>បានផ្ទេរទិន្នន័យពី Neon មក <code>shop.db</code> ជោគជ័យ!</b>\n\n"
            f"{summary}\n\n"
            "👉 <b>ជំហានបន្ទាប់</b>៖ ចូល <b>Anajak Cloud → Files → .env</b> → លុបបន្ទាត់ <code>DATABASE_URL=...</code> ចោល → <b>Save</b> → ចុច <b>Restart Server</b>!",
            parse_mode="HTML",
        )
    except Exception as exc:
        await status_msg.edit_text(f"❌ ផ្ទេរទិន្នន័យបរាជ័យ៖ <code>{exc}</code>", parse_mode="HTML")


async def setbakong_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    await _safe_delete(update.message)
    if not user or not is_admin(user.id):
        return
    if not context.args or len(context.args) < 2:
        if update.effective_chat:
            await update.effective_chat.send_message(
                "⚠️ សូមវាយ៖\n<code>/setbakong TOKEN_របស់អ្នក Kimchandara@bkrt</code>\n\n"
                "<i>(Bot នឹងលុបសារ Token របស់អ្នកចេញពីឆាតភ្លាមៗដើម្បីសុវត្ថិភាព!)</i>",
                parse_mode="HTML",
            )
        return
    token = context.args[0].strip()
    account = context.args[1].strip()
    if "@" not in account or " " in account or len(account) < 5:
        if update.effective_chat:
            await update.effective_chat.send_message(
                "⚠️ <b>Account Bakong មិនត្រឹមត្រូវទេ!</b>\n"
                "ត្រូវមានសញ្ញា <code>@</code> (ឧ. <code>Kimchandara@bkrt</code>)\n"
                "សូមវាយលើបន្ទាត់តែមួយ៖\n<code>/setbakong TOKEN_របស់អ្នក Kimchandara@bkrt</code>",
                parse_mode="HTML",
            )
        return
    db.set_setting("bakong_token", token)
    db.set_setting("bakong_account", account)
    if update.effective_chat:
        await update.effective_chat.send_message(
            f"✅ <b>បានរក្សាទុក Bakong KHQR រួចរាល់!</b>\n\n"
            f"🏦 Account: <code>{account}</code>\n"
            "👉 ឥឡូវសាកចុច <b>💰 Credit (+) → $1</b> មើល!",
            parse_mode="HTML",
        )


async def testkhqr_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not is_admin(user.id) or not update.effective_chat:
        return
    db_acc = (db.get_setting("bakong_account", "") or "").strip()
    env_acc = BAKONG_ACCOUNT
    active_acc = _get_bakong_account()
    has_tok = bool(_get_bakong_token())
    ver = "unknown"
    try:
        import importlib.metadata
        ver = importlib.metadata.version("bakong-khqr")
    except Exception:
        pass
    res = _create_bakong_qr(1.0, f"TST{int(time.time()) % 100000}")
    if not res:
        await update.effective_chat.send_message(
            f"❌ <b>KHQR Test Failed</b>\n"
            f"• Active Account: <code>{html.escape(active_acc or '(empty)')}</code>\n"
            f"• DB Account: <code>{html.escape(db_acc or '(empty)')}</code>\n"
            f"• ENV Account: <code>{html.escape(env_acc or '(empty)')}</code>\n"
            f"• Token set: <b>{has_tok}</b>\n"
            f"• bakong-khqr: <code>{html.escape(ver)}</code>\n"
            f"• Error: <code>{html.escape(_LAST_BAKONG_ERR or 'unknown')}</code>",
            parse_mode="HTML",
        )
        return
    png_bytes, md5 = res
    await update.effective_chat.send_photo(
        photo=io.BytesIO(png_bytes),
        caption=(
            f"🔍 <b>KHQR Diagnostic ($1.00)</b>\n"
            f"• Active Account: <code>{html.escape(active_acc)}</code>\n"
            f"• DB Account: <code>{html.escape(db_acc or '(none)')}</code>\n"
            f"• ENV Account: <code>{html.escape(env_acc or '(none)')}</code>\n"
            f"• bakong-khqr: <code>{html.escape(ver)}</code>\n"
            f"• MD5: <code>{html.escape(md5)}</code>"
        ),
        parse_mode="HTML",
    )


async def testnotif_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin-only production notification test without any real payment or order."""
    user = update.effective_user
    if not user or not is_admin(user.id) or not update.effective_chat:
        return
    import order_notifier
    test_id = f"TEST-{int(time.time()) % 100000}"
    ok = order_notifier.notify_customer_order_sync(
        user_id=user.id,
        order_id=test_id,
        item_name="Production Notification Test (No Charge)",
        amount=0.0,
        order_type="TOOL_BUY",
        delivery_mode="INSTANT",
        status="COMPLETED",
        delivery_info="Telegram Production API OK",
        currency=CURRENCY,
        bot_token=BOT_TOKEN,
    )
    await update.effective_chat.send_message(
        f"🔔 <b>Production Notification Test</b>\n"
        f"• REAL_TG_SEND: <b>{ok}</b>\n"
        f"• BOT_TOKEN configured: <b>{bool(BOT_TOKEN)}</b>\n"
        f"• Test ID: <code>{test_id}</code>",
        parse_mode="HTML",
    )


async def setmacrosecret_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    await _safe_delete(update.message)
    if not user or not is_admin(user.id):
        return
    secret = " ".join(context.args).strip() if context.args else ""
    if len(secret) < 8:
        if update.effective_chat:
            await update.effective_chat.send_message(
                "⚠️ សូមវាយ Secret យ៉ាងតិច ៨ តួអក្សរ!\n"
                "ឧទាហរណ៍៖ <code>/setmacrosecret MySecretKey2026</code>\n\n"
                "<i>(Bot នឹងលុបសារ Secret របស់អ្នកចេញពីឆាតភ្លាមៗ!)</i>",
                parse_mode="HTML",
            )
        return
    db.set_setting("macrodroid_secret", secret)
    if update.effective_chat:
        await update.effective_chat.send_message(
            "🔐 <b>បានរក្សាទុក MacroDroid Secret រួចរាល់!</b>\n"
            "📱 ប្រើ Endpoint៖ <code>POST /api/macrodroid/notify</code> ជាមួយ Header <code>X-MacroDroid-Secret</code>។",
            parse_mode="HTML",
        )


async def backup_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not is_admin(user.id):
        return
    if not db.DB_PATH.exists():
        await update.message.reply_text("⚠️ មិនទាន់មានឯកសារ <code>shop.db</code> នៅលើ Server នេះទេ។", parse_mode="HTML")
        return
    with open(db.DB_PATH, "rb") as f:
        await update.message.reply_document(
            document=f,
            filename=f"shop_backup_{time.strftime('%Y%m%d_%H%M')}.db",
            caption="💾 <b>Backup Database (shop.db)</b>",
            parse_mode="HTML",
        )


async def autolock_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    await _safe_delete(update.message)
    if not user or not is_admin(user.id):
        return
    raw = " ".join(context.args).strip() if context.args else ""
    try:
        mins = int(raw)
        if not (1 <= mins <= 1440):
            raise ValueError
    except ValueError:
        if update.effective_chat:
            await update.effective_chat.send_message(
                "⚠️ សូមវាយចំនួននាទីពី <b>1 ដល់ 1440</b>!\n"
                "ឧទាហរណ៍៖ <code>/autolock 5</code> (ចាក់សោស្វ័យប្រវត្តិក្រោយ ៥ នាទី)",
                parse_mode="HTML",
            )
        return
    db.set_setting("admin_autolock_mins", str(mins))
    if user.id in _ADMIN_UNLOCKED_UNTIL:
        _ADMIN_UNLOCKED_UNTIL[user.id] = time.time() + mins * 60
    if update.effective_chat:
        await update.effective_chat.send_message(
            f"⏱️ <b>បានកំណត់ Auto-Lock Admin រៀងរាល់ {mins} នាទី រួចរាល់!</b>",
            parse_mode="HTML",
        )


async def show_security_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    locked_txt = "🔒 <b>កំពុងចាក់សោ (LOCKED)</b>" if is_bot_locked() else "🟢 <b>ដំណើរការធម្មតា</b>"
    pin_txt = "✅ <b>បានបើកការការពារ 2FA PIN</b>" if has_admin_pin() else "⚠️ <b>មិនទាន់កំណត់ PIN</b>"
    al_mins = get_admin_autolock_minutes()
    alert_txt = "✅ <b>បានភ្ជាប់</b>" if SECURITY_ALERT_CHAT_ID else "មិនទាន់ដាក់ (ផ្ញើទៅ Admin ID)"
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🚨 ចាក់សោ Bot បន្ទាន់ (Lockdown)", callback_data="admin:sec_lock", style="danger")],
            [InlineKeyboardButton("🔐 ចាក់សោ Admin Panel ឥឡូវនេះ", callback_data="admin:sec_lockadmin", style="primary")],
            [InlineKeyboardButton(f"⏱️ កំណត់ម៉ោង Auto-Lock ({al_mins} នាទី)", callback_data="admin:sec_autolock", style="primary")],
            [InlineKeyboardButton("🔑 របៀបដាក់ / ប្តូរ Admin PIN", callback_data="admin:sec_pin_help", style="success")],
            [InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:menu")],
        ]
    )
    await send_or_edit(
        update,
        "🛡️ <b>មជ្ឈមណ្ឌលសុវត្ថិភាព (Security Center)</b>\n\n"
        f"• ស្ថានភាព Bot៖ {locked_txt}\n"
        f"• លេខកូដ Admin PIN៖ {pin_txt}\n"
        f"• Auto-Lock Admin៖ <b>{al_mins} នាទី</b>\n"
        f"• ឆាតទទួលសារព្រមានបម្រុង៖ {alert_txt}\n\n"
        "<b>ពាក្យបញ្ជារហ័ស៖</b>\n"
        "• <code>/lockboot</code> ឬ <code>/lock boot</code> — ចាក់សោ Bot ទាំងមូលភ្លាមៗ\n"
        "• <code>/unlock លេខកូដ</code> — បើកសោ Bot វិញ\n"
        "• <code>/setpin លេខកូដ</code> — កំណត់លេខកូដការពារ Admin\n"
        f"• <code>/pin លេខកូដ</code> — ដោះសោ Admin ({al_mins} នាទី)\n"
        "• <code>/autolock នាទី</code> — កំណត់ម៉ោង Auto-Lock ដោយខ្លួនឯង\n"
        "• <code>/lockadmin</code> — ចាក់សោ Admin ភ្លាមៗ",
        reply_markup=kb,
    )


def fmt_price(amount: float) -> str:
    if amount == int(amount):
        return f"{CURRENCY}{int(amount):,}"
    return f"{CURRENCY}{amount:,.2f}".rstrip("0").rstrip(".")


def get_payment_info() -> str:
    return db.get_setting("payment_info", PAYMENT_INFO) or PAYMENT_INFO


def get_qr_file_id() -> str | None:
    return db.get_setting("payment_qr_file_id")


def get_stock_limit_msg(product: dict) -> str:
    tpl = db.get_setting("stock_limit_msg", DEFAULT_STOCK_LIMIT_MSG) or DEFAULT_STOCK_LIMIT_MSG
    return (
        tpl.replace("{name}", str(product.get("name", "")))
        .replace("{stock}", str(product.get("stock", 0)))
    )


def _get_cart_qty(user_id: int, prod_id: int) -> int:
    for item in db.get_cart(user_id):
        if item["product_id"] == prod_id:
            return int(item["quantity"])
    return 0


def start_reply_keyboard() -> ReplyKeyboardMarkup:
    """Modern 2x2 colored persistent reply keyboard below the input box."""
    return ReplyKeyboardMarkup(
        [
            [
                KeyboardButton(BTN_SHOP, style="success"),
                KeyboardButton(BTN_CART, style="success"),
            ],
            [
                KeyboardButton(BTN_ORDERS, style="primary"),
                KeyboardButton(BTN_HOME, style="danger"),
            ],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def _get_webapp_url() -> str:
    url = os.getenv("WEBAPP_URL", "").strip()
    if not url:
        ext = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
        if ext.startswith("https://"):
            url = f"{ext}/webapp"
    return url


def main_menu_keyboard(user_id: int) -> InlineKeyboardMarkup:
    cart = db.get_cart(user_id)
    cart_count = sum(item["quantity"] for item in cart)
    cart_label = f"🛒 កន្ត្រកទំនិញ ({cart_count})" if cart_count else "🛒 កន្ត្រកទំនិញ"
    credit = db.get_user_credit(user_id) if hasattr(db, "get_user_credit") else 0.0

    rows = []
    webapp_url = _get_webapp_url()
    if webapp_url.startswith("https://"):
        rows.append(
            [InlineKeyboardButton("🚀 បើកហាង Mini App", web_app=WebAppInfo(url=webapp_url), style="success")]
        )
    rows.extend(
        [
            [
                InlineKeyboardButton("📱 Mobile Phones", callback_data="aio:phones:ALL:0", style="primary"),
                InlineKeyboardButton("🌐 Digital Tools", callback_data="shop:categories", style="success"),
            ],
            [
                InlineKeyboardButton("🛒 Buy Tool", callback_data="br:buy_list:0", style="primary"),
                InlineKeyboardButton("⏳ Rent Tool", callback_data="br:rent_list:0", style="primary"),
            ],
            [
                InlineKeyboardButton("📚 Free Resources", callback_data="free:list", style="primary"),
                InlineKeyboardButton("🎁 Promotions", callback_data="aio:promos", style="primary"),
            ],
            [
                InlineKeyboardButton("📦 My Orders", callback_data="aio:my_orders", style="primary"),
                InlineKeyboardButton(f"💰 My Wallet ({fmt_price(credit)})", callback_data="credit:topup", style="success"),
            ],
            [
                InlineKeyboardButton("🎧 Customer Support", callback_data="support:menu", style="primary"),
                InlineKeyboardButton("👤 My Account", callback_data="aio:account", style="primary"),
            ],
            [
                InlineKeyboardButton("🔑 Reseller API", callback_data="reseller:menu", style="primary"),
                InlineKeyboardButton("⚡ Instant Source", callback_data="yl:menu", style="success"),
            ],
        ]
    )
    if is_admin(user_id):
        rows.append(
            [InlineKeyboardButton("🔧 គ្រប់គ្រងហាង (Admin)", callback_data="admin:menu", style="danger")]
        )
    return InlineKeyboardMarkup(rows)


_LAST_BOT_MSG: dict[int, int] = {}
_EXTRA_BOT_MSGS: dict[int, list[int]] = {}


async def _safe_delete(msg: object) -> None:
    if msg is None:
        return
    try:
        await msg.delete()  # type: ignore[attr-defined]
    except Exception:
        pass


async def _delete_extra_bot_msgs(bot: object, chat_id: int, keep_id: int | None = None) -> None:
    extra_ids = _EXTRA_BOT_MSGS.pop(chat_id, [])
    for mid in extra_ids:
        if keep_id is not None and mid == keep_id:
            continue
        try:
            await bot.delete_message(chat_id=chat_id, message_id=mid)  # type: ignore[attr-defined]
        except Exception:
            pass


async def _delete_prev_bot_msg(bot: object, chat_id: int) -> None:
    await _delete_extra_bot_msgs(bot, chat_id)
    prev_id = _LAST_BOT_MSG.pop(chat_id, None)
    if prev_id:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=prev_id)  # type: ignore[attr-defined]
        except Exception:
            pass


async def send_or_edit(
    update: Update,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    parse_mode: str = "HTML",
) -> None:
    """Edit the current callback message or send a new text message (deleting old bot message)."""
    query = update.callback_query
    chat = update.effective_chat
    if query:
        if query.message:
            asyncio.create_task(
                _delete_extra_bot_msgs(
                    update.get_bot(), query.message.chat.id, keep_id=query.message.message_id
                )
            )
        if query.message and (
            query.message.photo
            or query.message.video
            or query.message.animation
            or query.message.document
        ):
            asyncio.create_task(_safe_delete(query.message))
            sent = await query.message.chat.send_message(
                text=text, reply_markup=reply_markup, parse_mode=parse_mode
            )
            _LAST_BOT_MSG[query.message.chat.id] = sent.message_id
        else:
            try:
                await query.edit_message_text(
                    text=text, reply_markup=reply_markup, parse_mode=parse_mode
                )
                if query.message:
                    _LAST_BOT_MSG[query.message.chat.id] = query.message.message_id
            except BadRequest as exc:
                if "Message is not modified" not in str(exc):
                    raise
    elif chat:
        asyncio.create_task(_delete_prev_bot_msg(update.get_bot(), chat.id))
        sent = await chat.send_message(
            text=text, reply_markup=reply_markup, parse_mode=parse_mode
        )
        _LAST_BOT_MSG[chat.id] = sent.message_id


# ---------------------------------------------------------------------------
# Basic Commands
# ---------------------------------------------------------------------------


_SEEN_USERS_TS: dict[int, float] = {}


def _record_user_safe(user: object) -> None:
    if not user:
        return
    try:
        uid = int(getattr(user, "id", 0) or 0)
        now = time.time()
        if uid and (now - _SEEN_USERS_TS.get(uid, 0.0) < 3600.0):
            return
        if hasattr(db, "record_user"):
            db.record_user(uid, getattr(user, "first_name", "") or "")  # type: ignore[attr-defined]
            if uid:
                _SEEN_USERS_TS[uid] = now
    except Exception:
        pass


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    _record_user_safe(user)
    credit = db.get_user_credit(user.id) if hasattr(db, "get_user_credit") else 0.0
    banner_id = db.get_setting("welcome_banner_file_id")
    shop_notice = (db.get_setting("shop_notice", "") or "").strip()
    notice_block = f"📢 <b>ដំណឹង៖</b> {shop_notice}\n━━━━━━━━━━━━━━━━━━━━\n" if shop_notice else ""
    welcome_caption = (
        f"✨ <b>សូមស្វាគមន៍, {user.first_name}!</b> 👋\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"{notice_block}"
        f"💰 <b>ទឹកប្រាក់ Credit របស់អ្នក៖</b> <b>{fmt_price(credit)}</b>\n"
        "📱 ទិញទំនិញងាយស្រួល រហ័ស និងទំនុកចិត្តខ្ពស់\n"
        "👇 សូមជ្រើសរើសមុខងារខាងក្រោម៖"
    )
    if not update.callback_query and update.message:
        chat = update.effective_chat
        asyncio.create_task(_safe_delete(update.message))
        if chat:
            asyncio.create_task(_delete_prev_bot_msg(update.get_bot(), chat.id))
            banner_type = db.get_setting("welcome_banner_type", "photo")
            if banner_id:
                if banner_type == "video":
                    sent = await chat.send_video(
                        video=banner_id,
                        caption=welcome_caption,
                        reply_markup=main_menu_keyboard(user.id),
                        parse_mode="HTML",
                    )
                elif banner_type == "animation":
                    sent = await chat.send_animation(
                        animation=banner_id,
                        caption=welcome_caption,
                        reply_markup=main_menu_keyboard(user.id),
                        parse_mode="HTML",
                    )
                else:
                    sent = await chat.send_photo(
                        photo=banner_id,
                        caption=welcome_caption,
                        reply_markup=main_menu_keyboard(user.id),
                        parse_mode="HTML",
                    )
            else:
                sent = await chat.send_message(
                    welcome_caption,
                    reply_markup=main_menu_keyboard(user.id),
                    parse_mode="HTML",
                )
            _LAST_BOT_MSG[chat.id] = sent.message_id
        return

    await send_or_edit(update, welcome_caption, reply_markup=main_menu_keyboard(user.id))


async def myid_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    await update.message.reply_text(
        f"Telegram User ID របស់អ្នកគឺ៖ <code>{user.id}</code>\n"
        "អ្នកអាចយកលេខនេះទៅដាក់ក្នុង <code>ADMIN_IDS</code> នៅក្នុងឯកសារ <code>.env</code>។",
        parse_mode="HTML",
    )


async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    await _safe_delete(update.message)
    if not is_admin(user.id):
        if update.effective_chat:
            await update.effective_chat.send_message("⛔ អ្នកមិនមានសិទ្ធិប្រើមុខងារ Admin ទេ។")
        return
    await show_admin_menu(update, context)


async def contact_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _safe_delete(update.message)
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("💬 ទាក់ទង Admin", url=ADMIN_CONTACT_URL, style="primary")],
            [InlineKeyboardButton("🏠 ទំព័រដើម", callback_data="menu:home", style="danger")],
        ]
    )
    if update.effective_chat:
        await _delete_prev_bot_msg(update.get_bot(), update.effective_chat.id)
        sent = await update.effective_chat.send_message(
            "សូមចុចប៊ូតុងខាងក្រោមដើម្បីទាក់ទង Admin ផ្ទាល់៖",
            reply_markup=kb,
        )
        _LAST_BOT_MSG[update.effective_chat.id] = sent.message_id


# ---------------------------------------------------------------------------
# Customer Browsing & Cart
# ---------------------------------------------------------------------------


async def show_categories(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    categories = db.get_brands()
    context.user_data["shop_cats"] = categories
    if not categories:
        kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="menu:home", style="danger")]]
        )
        await send_or_edit(update, "😔 ហាងមិនទាន់មានទំនិញនៅឡើយទេ។", reply_markup=kb)
        return

    rows = []
    for i in range(0, len(categories), 2):
        pair = categories[i : i + 2]
        rows.append(
            [
                InlineKeyboardButton(
                    cat,
                    callback_data=f"shop:cat_idx:{categories.index(cat)}",
                    style="primary",
                )
                for cat in pair
            ]
        )
    rows.append(
        [
            InlineKeyboardButton("🔄 Refresh", callback_data="shop:refresh_cats", style="success"),
            InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="menu:home"),
        ]
    )
    await send_or_edit(
        update,
        "📱 <b>សូមជ្រើសរើសម៉ាក / ប្រភេទទំនិញ៖</b>",
        reply_markup=InlineKeyboardMarkup(rows),
    )


async def show_products_in_category(
    update: Update, context: ContextTypes.DEFAULT_TYPE, category: str
) -> None:
    products = db.get_products_by_category(category)
    if products:
        try:
            await asyncio.wait_for(_sync_camstore_stock_for_products(products), timeout=2.5)
        except Exception:
            pass
    if not products:
        kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 ទៅប្រភេទទំនិញ", callback_data="shop:categories", style="danger")]]
        )
        await send_or_edit(update, "មិនមានទំនិញក្នុងប្រភេទនេះទេ។", reply_markup=kb)
        return

    use_two_cols = all(len(str(p["name"]).strip()) <= 12 for p in products)
    per_row = 2 if use_two_cols else 1
    max_name = 11 if use_two_cols else 24

    def _btn_label(p: dict) -> str:
        nm = str(p["name"]).strip()
        if len(nm) > max_name:
            nm = nm[: max_name - 1].rstrip() + "…"
        lbl = f"{nm} • {fmt_price(p['price'])}"
        if p["stock"] <= 0:
            lbl += " (អស់)"
        return lbl

    labels = [_btn_label(p) for p in products]
    rows = []
    for i in range(0, len(products), per_row):
        chunk = products[i : i + per_row]
        row = []
        for j, p in enumerate(chunk):
            btn_style = "success" if p["stock"] > 0 else "danger"
            row.append(
                InlineKeyboardButton(
                    labels[i + j],
                    callback_data=f"shop:prod:{p['id']}",
                    style=btn_style,
                )
            )
        rows.append(row)
    brands = db.get_brands()
    context.user_data["shop_cats"] = brands
    cat_idx = brands.index(category) if category in brands else -1
    refresh_cb = f"shop:refresh_cat:{cat_idx}" if cat_idx >= 0 else "shop:refresh_cats"
    rows.append(
        [
            InlineKeyboardButton("🔄 Refresh", callback_data=refresh_cb, style="success"),
            InlineKeyboardButton("🔙 ទៅប្រភេទទំនិញ", callback_data="shop:categories", style="primary"),
        ]
    )
    await send_or_edit(
        update,
        f"📁 ប្រភេទ៖ <b>{html.escape(str(category))}</b>\nសូមចុចលើទំនិញដើម្បីមើលព័ត៌មានលម្អិត៖",
        reply_markup=InlineKeyboardMarkup(rows),
    )


async def show_product_detail(
    update: Update, context: ContextTypes.DEFAULT_TYPE, product_id: int
) -> None:
    p = db.get_product(product_id)
    if not p or not p["is_active"]:
        await send_or_edit(update, "រកមិនឃើញទំនិញនេះទេ។")
        return
    try:
        await asyncio.wait_for(_sync_camstore_stock_for_products([p]), timeout=2.5)
    except Exception:
        pass

    is_digital = (p.get("category", "").strip().lower() == "digital tools") or bool(
        db.get_setting(f"camstore_map:{p['id']}")
    )
    qty = 1
    if is_digital and p["stock"] > 0:
        qty = max(1, min(int(context.user_data.get(f"buy_qty:{p['id']}", 1)), int(p["stock"])))
        context.user_data[f"buy_qty:{p['id']}"] = qty

    text = (
        f"🏷️ <b>{html.escape(str(p['name']))}</b>\n"
        f"📁 ប្រភេទ៖ {html.escape(str(p['category']))}\n"
        f"💵 តម្លៃ៖ <b>{fmt_price(p['price'])}</b>\n"
        f"📦 នៅសល់ក្នុងស្តុក៖ {p['stock']}\n"
    )
    if p["description"]:
        text += f"\n📝 {html.escape(str(p['description']))}\n"

    rows = []
    if p["stock"] > 0:
        if is_digital:
            total_p = float(p["price"]) * qty
            rows.append(
                [
                    InlineKeyboardButton("➖", callback_data=f"shop:dq:{p['id']}:dec", style="primary"),
                    InlineKeyboardButton(f"ចំនួន៖ {qty}", callback_data="noop"),
                    InlineKeyboardButton("➕", callback_data=f"shop:dq:{p['id']}:inc", style="primary"),
                ]
            )
            presets = [
                InlineKeyboardButton(str(n), callback_data=f"shop:dq:{p['id']}:{n}", style="primary")
                for n in (1, 2, 3, 4, 5)
                if n <= int(p["stock"])
            ]
            if presets:
                rows.append(presets)
            rows.append(
                [
                    InlineKeyboardButton(
                        f"⚡ ទិញភ្លាមៗ (x{qty} • {fmt_price(total_p)})",
                        callback_data=f"shop:buy_now:{p['id']}",
                        style="success",
                    )
                ]
            )
        else:
            rows.append(
                [InlineKeyboardButton("➕ ដាក់ចូលកន្ត្រក", callback_data=f"cart:add:{p['id']}", style="success")]
            )
    ask_text = quote(f"សួស្តី Admin! ខ្ញុំចង់សួរអំពី {p['name']} ({fmt_price(p['price'])})")
    sep = "&" if "?" in ADMIN_CONTACT_URL else "?"
    ask_url = f"{ADMIN_CONTACT_URL}{sep}text={ask_text}"
    rows.append(
        [
            InlineKeyboardButton("🛒 មើលកន្ត្រក", callback_data="cart:view", style="primary"),
            InlineKeyboardButton("💬 ឆាតសួរ Admin", url=ask_url, style="primary"),
        ]
    )
    brands = db.get_brands()
    if p["category"] in brands:
        context.user_data["shop_cats"] = brands
        back_cb = f"shop:cat_idx:{brands.index(p['category'])}"
    else:
        back_cb = "shop:categories"
    rows.append([InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data=back_cb)])
    kb = InlineKeyboardMarkup(rows)

    query = update.callback_query
    if p["image_file_id"] and query and query.message:
        if query.message.photo and (query.data or "").startswith("shop:dq:"):
            try:
                await query.edit_message_caption(
                    caption=text, reply_markup=kb, parse_mode="HTML"
                )
                return
            except BadRequest as exc:
                if "Message is not modified" in str(exc):
                    return
        await _safe_delete(query.message)
        sent = await query.message.chat.send_photo(
            photo=p["image_file_id"], caption=text, reply_markup=kb, parse_mode="HTML"
        )
        _LAST_BOT_MSG[query.message.chat.id] = sent.message_id
    else:
        await send_or_edit(update, text, reply_markup=kb)


async def buy_now_digital(
    update: Update, context: ContextTypes.DEFAULT_TYPE, product_id: int
) -> None:
    query = update.callback_query
    user = update.effective_user
    user_id = user.id
    if await _is_frozen_alert(query, user_id):
        return
    p = db.get_product(product_id)
    if not p or not p["is_active"]:
        await query.answer("❌ រកមិនឃើញទំនិញនេះទេ!", show_alert=True)
        return
    await _sync_camstore_stock_for_products([p], force=True)
    p = db.get_product(product_id) or p
    qty = max(1, int(context.user_data.pop(f"buy_qty:{product_id}", 1)))
    if int(p.get("stock", 0)) <= 0 or qty > int(p.get("stock", 0)):
        await query.answer(get_stock_limit_msg(p), show_alert=True)
        return

    safe_name = html.escape(str(p["name"]))
    price = float(p["price"]) * qty
    if not db.deduct_user_credit(user_id, price):
        bal = db.get_user_credit(user_id)
        await query.answer(
            f"⚠️ Credit មិនគ្រប់គ្រាន់!\n🪙 អ្នកមាន៖ {fmt_price(bal)}\n💵 ត្រូវការ៖ {fmt_price(price)}",
            show_alert=True,
        )
        await send_or_edit(
            update,
            f"⚠️ <b>ទឹកប្រាក់ Credit របស់អ្នកមិនគ្រប់គ្រាន់ទេ!</b>\n\n"
            f"📦 ទំនិញ៖ <b>{safe_name}</b> x{qty}\n"
            f"💵 តម្លៃសរុប៖ <b>{fmt_price(price)}</b>\n"
            f"🪙 Credit បច្ចុប្បន្ន៖ <b>{fmt_price(bal)}</b>\n\n"
            "សូមចុចប៊ូតុងខាងក្រោមដើម្បីដាក់ប្រាក់ Credit បន្ថែម៖",
            reply_markup=InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("💰 ដាក់ប្រាក់ (Buy Credit)", callback_data="credit:topup", style="success")],
                    [InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data=f"shop:prod:{product_id}")],
                ]
            ),
        )
        return

    order_id, total, order_items = db.create_direct_order(
        user_id=user_id,
        username=user.username,
        customer_name=user.first_name or "Customer",
        product_id=product_id,
        quantity=qty,
    )
    new_bal = db.get_user_credit(user_id)
    await query.answer("⚡ ទូទាត់ជោគជ័យ! កំពុងបញ្ជូនទំនិញ...")
    await send_or_edit(
        update,
        f"✅ <b>ការទិញជោគជ័យ!</b>\n\n"
        f"🧾 លេខកូដកម្ម៉ង់៖ <code>#{order_id}</code>\n"
        f"📦 ទំនិញ៖ <b>{safe_name}</b> x{qty}\n"
        f"💵 បានកាត់ Credit៖ <b>{fmt_price(total)}</b>\n"
        f"🪙 Credit នៅសល់៖ <b>{fmt_price(new_bal)}</b>\n\n"
        "⚡ <i>ប្រព័ន្ធកំពុងបញ្ជូនទិន្នន័យជូនអ្នកភ្លាមៗ...</i>",
        reply_markup=main_menu_keyboard(user_id),
    )

    uname = f"@{user.username}" if user.username else f"ID: {user_id}"
    safe_user = html.escape(str(user.first_name or "Customer"))
    for admin_id in ADMIN_IDS:
        try:
            await context.bot.send_message(
                chat_id=admin_id,
                text=(
                    f"⚡ <b>ការទិញ Digital Direct ថ្មី #{order_id}</b>\n\n"
                    f"👤 ភ្ញៀវ៖ {safe_user} ({html.escape(uname)})\n"
                    f"📦 ទំនិញ៖ {safe_name} x{qty}\n"
                    f"💰 តម្លៃ៖ <b>{fmt_price(total)}</b> (កាត់ Credit រួចរាល់)"
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass

    await _deliver_camstore_items(
        context.bot, user_id, order_id, order_items, refund_on_fail=True
    )


async def show_cart(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    _record_user_safe(update.effective_user)
    items = db.get_cart(user_id)
    if not items:
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🛍️ ទៅមើលទំនិញ", callback_data="shop:categories", style="success"),
                    InlineKeyboardButton("🏠 ទំព័រដើម", callback_data="menu:home", style="danger"),
                ]
            ]
        )
        await send_or_edit(update, "🛒 កន្ត្រកទំនិញរបស់អ្នកនៅទទេ។", reply_markup=kb)
        return

    lines = ["🛒 <b>កន្ត្រកទំនិញរបស់អ្នក៖</b>\n"]
    total = 0.0
    rows = []
    for idx, item in enumerate(items, start=1):
        sub = item["subtotal"]
        total += sub
        lines.append(
            f"{idx}. <b>{item['name']}</b> x{item['quantity']} = {fmt_price(sub)}"
        )
        rows.append(
            [
                InlineKeyboardButton("➖", callback_data=f"cart:dec:{item['product_id']}"),
                InlineKeyboardButton(
                    f"{item['name']} ({item['quantity']})",
                    callback_data=f"shop:prod:{item['product_id']}",
                ),
                InlineKeyboardButton("➕", callback_data=f"cart:inc:{item['product_id']}"),
            ]
        )

    lines.append(f"\n💰 <b>សរុបទាំងអស់៖ {fmt_price(total)}</b>")
    rows.append(
        [InlineKeyboardButton("✅ បញ្ជាទិញឥឡូវ (Checkout)", callback_data="checkout:start", style="success")]
    )
    rows.append(
        [
            InlineKeyboardButton("🗑️ សម្អាតកន្ត្រក", callback_data="cart:clear", style="danger"),
            InlineKeyboardButton("🛍️ ទិញបន្ថែម", callback_data="shop:categories", style="primary"),
        ]
    )
    rows.append([InlineKeyboardButton("🏠 ទំព័រដើម", callback_data="menu:home")])

    await send_or_edit(update, "\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))


async def show_my_orders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    _record_user_safe(update.effective_user)
    orders = db.get_user_orders(user_id)
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("🏠 ទំព័រដើម", callback_data="menu:home")]])
    if not orders:
        await send_or_edit(update, "📦 អ្នកមិនទាន់មានការកម្ម៉ង់នៅឡើយទេ។", reply_markup=kb)
        return

    lines = ["📦 <b>ប្រវត្តិការកម្ម៉ង់របស់អ្នក៖</b>\n"]
    for o in orders:
        status_txt = STATUS_LABELS.get(o["status"], o["status"])
        lines.append(
            f"• ការកម្ម៉ង់ <b>#{o['id']}</b> — {fmt_price(o['total_amount'])} — {status_txt}\n"
            f"  📅 {o['created_at']}"
        )
    await send_or_edit(update, "\n".join(lines), reply_markup=kb)


async def show_shop_info(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    pay_info = get_payment_info()
    qr_id = get_qr_file_id()
    text = (
        f"🏪 <b>{SHOP_NAME}</b>\n\n"
        f"💳 <b>ព័ត៌មានទូទាត់ប្រាក់៖</b>\n{pay_info}\n\n"
        ""
    )
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("🏠 ទំព័រដើម", callback_data="menu:home")]])
    query = update.callback_query
    if qr_id and query and query.message:
        await query.message.delete()
        await query.message.chat.send_photo(
            photo=qr_id, caption=text, reply_markup=kb, parse_mode="HTML"
        )
    else:
        await send_or_edit(update, text, reply_markup=kb)


# ---------------------------------------------------------------------------
# Checkout Conversation
# ---------------------------------------------------------------------------


async def _is_frozen_alert(query: object, user_id: int) -> bool:
    if hasattr(db, "is_user_frozen") and db.is_user_frozen(user_id):
        await query.answer(  # type: ignore[attr-defined]
            "🧊 គណនីរបស់អ្នកត្រូវបានបង្កកបណ្តោះអាសន្ន! សូមទាក់ទង Admin។",
            show_alert=True,
        )
        return True
    return False


async def checkout_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if await _is_frozen_alert(query, update.effective_user.id):
        return ConversationHandler.END
    cart = db.get_cart(update.effective_user.id)
    if not cart:
        await query.answer()
        await show_cart(update, context)
        return ConversationHandler.END


    for item in cart:
        if item["stock"] <= 0 or item["quantity"] > item["stock"]:
            await query.answer(
                get_stock_limit_msg({"name": item["name"], "stock": item["stock"]}),
                show_alert=True,
            )
            await show_cart(update, context)
            return ConversationHandler.END


    await query.answer()

    await send_or_edit(
        update,
        "📝 <b>បំពេញព័ត៌មានដឹកជញ្ជូន (ជំហាន ១/២)</b>\n\n"
        "សូមវាយបញ្ចូល <b>ឈ្មោះ, លេខទូរស័ព្ទ, ទីតាំង</b> ក្នុងសារតែមួយ៖\n"
        "ឧទាហរណ៍៖ <code>ហ៊ន 09712345678 កោះកុង</code>",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("❌ បោះបង់", callback_data="checkout:cancel", style="danger")]]
        ),
    )
    return CHK_NAME


def _parse_checkout_info(raw: str) -> tuple[str, str, str]:
    m = re.search(r"\+?\d[\d\s\-]{6,14}\d", raw)
    if m:
        phone = re.sub(r"\s+", "", m.group(0))
        before = raw[: m.start()].strip(" ,-\n\t")
        after = raw[m.end() :].strip(" ,-\n\t")
        name = before or after or raw
        address = after if before and after else "-"
        return name, phone, address
    parts = [p.strip() for p in re.split(r"[\n,]+", raw) if p.strip()]
    if len(parts) >= 2:
        return parts[0], "-", ", ".join(parts[1:])
    return raw, "-", "-"


async def checkout_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    raw = (update.message.text or "").strip()
    if not raw:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូល ឈ្មោះ, លេខទូរស័ព្ទ, ទីតាំង៖")
        return CHK_NAME
    name, phone, address = _parse_checkout_info(raw)
    context.user_data["chk_name"] = name
    context.user_data["chk_phone"] = phone
    context.user_data["chk_address"] = address

    user_id = update.effective_user.id
    cart = db.get_cart(user_id)
    total = sum(i["subtotal"] for i in cart)
    credit = db.get_user_credit(user_id) if hasattr(db, "get_user_credit") else 0.0
    btn_rows = []
    if credit + 1e-9 >= total:
        btn_rows.append(
            [
                InlineKeyboardButton(
                    f"💰 បង់ដោយ Credit ({fmt_price(credit)})",
                    callback_data="checkout:credit",
                    style="success",
                )
            ]
        )
    else:
        btn_rows.append(
            [
                InlineKeyboardButton(
                    f"⚠️ បង់ដោយ Credit ({fmt_price(credit)} / មិនគ្រប់)",
                    callback_data="checkout:credit",
                    style="danger",
                )
            ]
        )
        btn_rows.append(
            [InlineKeyboardButton("💰 ដាក់ប្រាក់ Credit បន្ថែម", callback_data="credit:topup", style="primary")]
        )
    btn_rows.append([InlineKeyboardButton("❌ បោះបង់", callback_data="checkout:cancel", style="danger")])
    kb = InlineKeyboardMarkup(btn_rows)
    pay_text = (
        f"💳 <b>(ជំហាន ២/២) ការទូទាត់ប្រាក់ដោយ Credit</b>\n\n"
        f"👤 {name} | 📞 {phone} | 📍 {address}\n"
        f"💰 ទឹកប្រាក់ត្រូវបង់៖ <b>{fmt_price(total)}</b>\n"
        f"🪙 Credit របស់អ្នក៖ <b>{fmt_price(credit)}</b>\n\n"
        "👇 សូមចុចប៊ូតុងខាងក្រោមដើម្បីបញ្ជាក់ការទូទាត់៖"
    )
    chat = update.effective_chat
    await _safe_delete(update.message)
    if chat:
        await _delete_prev_bot_msg(update.get_bot(), chat.id)
        sent = await chat.send_message(pay_text, reply_markup=kb, parse_mode="HTML")
        _LAST_BOT_MSG[chat.id] = sent.message_id
    return CHK_PAYMENT


_CS_STOCK_CACHE: dict[str, object] = {"ts": 0.0, "fail_ts": 0.0, "ok": False, "map": {}}


def _apply_camstore_stock_map(mapped: list[tuple[dict, int, str, int]]) -> None:
    if not _CS_STOCK_CACHE.get("ok"):
        return
    stock_map: dict[str, int] = _CS_STOCK_CACHE.get("map", {})  # type: ignore[assignment]
    for p, local_pid, cs_pid, cur_stock in mapped:
        new_st = int(stock_map[cs_pid]) if cs_pid in stock_map else 0
        p["stock"] = new_st
        if new_st != cur_stock:
            db.update_product_stock(local_pid, new_st)


async def _sync_camstore_stock_for_products(products: list[dict], force: bool = False) -> None:
    if not CAMSTORE_API_KEY or not products:
        return
    mapped = []
    for p in products:
        pid = p.get("id") or p.get("product_id")
        if pid is None:
            continue
        cs_pid = db.get_setting(f"camstore_map:{pid}")
        if cs_pid:
            mapped.append((p, int(pid), str(cs_pid), int(p.get("stock", 0))))
    if not mapped:
        return

    now = time.time()
    cache_ts = float(_CS_STOCK_CACHE.get("ts", 0.0))
    fail_ts = float(_CS_STOCK_CACHE.get("fail_ts", 0.0))
    should_fetch = force or ((now - cache_ts > 60.0) and (now - fail_ts > 15.0))
    if should_fetch:
        res = await asyncio.to_thread(_camstore_get, "/api/v1/products")
        if res and res.get("ok") and isinstance(res.get("products"), list):
            stock_map = {
                str(cp.get("product_id")): max(0, int(cp.get("stock", 0)))
                for cp in res.get("products", [])
                if cp.get("product_id") is not None
            }
            _CS_STOCK_CACHE["map"] = stock_map
            _CS_STOCK_CACHE["ts"] = now
            _CS_STOCK_CACHE["fail_ts"] = 0.0
            _CS_STOCK_CACHE["ok"] = True
        else:
            _CS_STOCK_CACHE["fail_ts"] = now

    _apply_camstore_stock_map(mapped)


def _sync_camstore_stock_sync(products: list[dict], force: bool = False) -> None:
    """Synchronous CamStore live stock sync for Mini App HTTP worker threads."""
    if not CAMSTORE_API_KEY or not products:
        return
    mapped = []
    for p in products:
        pid = p.get("id") or p.get("product_id")
        if pid is None:
            continue
        cs_pid = db.get_setting(f"camstore_map:{pid}")
        if cs_pid:
            mapped.append((p, int(pid), str(cs_pid), int(p.get("stock", 0))))
    if not mapped:
        return
    now = time.time()
    cache_ts = float(_CS_STOCK_CACHE.get("ts", 0.0))
    fail_ts = float(_CS_STOCK_CACHE.get("fail_ts", 0.0))
    should_fetch = force or ((now - cache_ts > 60.0) and (now - fail_ts > 15.0))
    if should_fetch:
        res = _camstore_get("/api/v1/products")
        if res and res.get("ok") and isinstance(res.get("products"), list):
            stock_map = {
                str(cp.get("product_id")): max(0, int(cp.get("stock", 0)))
                for cp in res.get("products", [])
                if cp.get("product_id") is not None
            }
            _CS_STOCK_CACHE["map"] = stock_map
            _CS_STOCK_CACHE["ts"] = now
            _CS_STOCK_CACHE["fail_ts"] = 0.0
            _CS_STOCK_CACHE["ok"] = True
        else:
            _CS_STOCK_CACHE["fail_ts"] = now
    _apply_camstore_stock_map(mapped)


async def _deliver_camstore_items(
    bot: object,
    user_id: int,
    order_id: int,
    items: list[dict],
    refund_on_fail: bool = False,
) -> None:
    mapped_items: list[tuple[dict, int, str]] = []
    for it in items:
        prod_id = it.get("product_id")
        if prod_id is None:
            continue
        cs_pid = db.get_setting(f"camstore_map:{prod_id}")
        if cs_pid:
            mapped_items.append((it, int(prod_id), str(cs_pid)))
    if not mapped_items:
        return

    delivered_entries: list[tuple[str, str, float]] = []
    errors: list[str] = []
    refund_total = 0.0
    has_stock_err = False

    for it, prod_id, cs_pid in mapped_items:
        bought_key = f"cs_bought:{order_id}:{prod_id}"
        if db.get_setting(bought_key):
            logger.info("CamStore buy already processed for order #%s pid=%s; skipping duplicate", order_id, prod_id)
            continue
        qty = max(1, int(it.get("quantity", 1)))
        item_name = str(it.get("name") or it.get("product_name") or f"Product #{prod_id}")
        unit_p = float(it.get("price") or it.get("unit_price") or 0.0)
        cs_res = await asyncio.to_thread(_camstore_buy, cs_pid, qty)
        logger.info("CamStore buy order #%s pid=%s cs_pid=%s -> %s", order_id, prod_id, cs_pid, cs_res)
        delivered_txt = _format_camstore_delivered_data((cs_res or {}).get("delivered_data"))
        if cs_res and cs_res.get("ok") and delivered_txt:
            db.set_setting(bought_key, "1")
            delivered_entries.append((item_name, delivered_txt, round(unit_p * qty, 2)))
        else:
            err_kind, err_detail = _camstore_error_kind(cs_res)
            errors.append(f"{item_name} (CS:{cs_pid}): {err_detail}")
            if err_kind == "out_of_stock":
                has_stock_err = True
                db.update_product_stock(prod_id, 0)
                _CS_STOCK_CACHE["ts"] = 0.0
            else:
                cur_p = db.get_product(prod_id)
                if cur_p:
                    db.update_product_stock(prod_id, int(cur_p.get("stock", 0)) + qty)
            if refund_on_fail:
                refund_total += round(unit_p * qty, 2)

    if delivered_entries:
        if not errors:
            db.update_order_status(order_id, "completed")
        import order_notifier

        raw_items = [nm for nm, _, _ in delivered_entries]
        total_amt = round(sum(amt for _, _, amt in delivered_entries), 2)
        if len(delivered_entries) == 1:
            plain_delivery = delivered_entries[0][1]
        else:
            plain_delivery = "\n\n".join(f"📦 {nm}:\n{txt}" for nm, txt, _ in delivered_entries)
        await order_notifier.notify_customer_order_async(
            bot,
            user_id,
            order_id,
            ", ".join(raw_items)[:120],
            total_amt,
            "DIGITAL_BUY",
            "INSTANT",
            "COMPLETED",
            delivery_info=plain_delivery,
            currency=CURRENCY,
        )

    if refund_total > 0:
        refund_total = round(refund_total, 2)
        new_bal = db.add_user_credit(user_id, refund_total)
        if not delivered_entries:
            db.update_order_status(order_id, "cancelled")
        reason_hdr = (
            f"⚠️ <b>សូមអភ័យទោស! ទំនិញ #{order_id} អស់ស្តុកនៅប្រព័ន្ធមេហើយ</b>"
            if has_stock_err
            else f"⚠️ <b>សូមអភ័យទោស! ប្រព័ន្ធផ្គត់ផ្គង់ទំនិញ #{order_id} មានបញ្ហាបណ្ដោះអាសន្ន</b>"
        )
        try:
            await bot.send_message(  # type: ignore[attr-defined]
                chat_id=user_id,
                text=(
                    f"{reason_hdr}\n\n"
                    f"💰 ប្រព័ន្ធបានបង្វិលទឹកប្រាក់ <b>{fmt_price(refund_total)}</b> ចូល Credit របស់អ្នកវិញហើយ!\n"
                    f"🪙 Credit បច្ចុប្បន្ន៖ <b>{fmt_price(new_bal)}</b>"
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass

    if errors:
        err_lines = "\n".join(f"• {html.escape(str(e)[:280])}" for e in errors)
        for admin_id in ADMIN_IDS:
            try:
                await bot.send_message(  # type: ignore[attr-defined]
                    chat_id=admin_id,
                    text=(
                        f"⚠️ <b>CamStore KH មិនអាចទិញស្វ័យប្រវត្តិសម្រាប់ #{order_id}</b>\n"
                        f"{err_lines}"
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass


async def finalize_order(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    payment_proof_file_id: str | None = None,
    paid_by_credit: bool = False,
) -> int:
    user = update.effective_user
    name = context.user_data.pop("chk_name", user.first_name)
    phone = context.user_data.pop("chk_phone", "-")
    address = context.user_data.pop("chk_address", "-")

    try:
        order_id, total, items = db.create_order(
            user_id=user.id,
            username=user.username,
            customer_name=name,
            phone=phone,
            address=address,
            payment_proof_file_id=payment_proof_file_id,
        )
    except ValueError:
        await send_or_edit(
            update,
            "កន្ត្រកទំនិញទទេ។",
            reply_markup=main_menu_keyboard(user.id),
        )
        return ConversationHandler.END

    if paid_by_credit:
        db.update_order_status(order_id, "confirmed")

    item_lines = "\n".join(
        f"  • {i['name']} x{i['quantity']} = {fmt_price(i['price'] * i['quantity'])}"
        for i in items
    )
    if paid_by_credit:
        pay_method = "បង់ដោយ Credit ក្នុង Bot រួចរាល់ 💰✅"
    elif payment_proof_file_id:
        pay_method = "ផ្ញើវិក្កយបត្ររួចរាល់ 📸"
    else:
        pay_method = "បង់ពេលទទួលទំនិញ (COD) 💵"

    customer_msg = (
        f"🎉 <b>ការកម្ម៉ង់ #{order_id} បានជោគជ័យ!</b>\n\n"
        f"{item_lines}\n\n"
        f"💰 សរុប៖ <b>{fmt_price(total)}</b>\n"
        f"👤 ឈ្មោះ៖ {name}\n"
        f"📞 ទូរស័ព្ទ៖ {phone}\n"
        f"📍 ទីតាំង៖ {address}\n"
        f"💳 ការទូទាត់៖ {pay_method}\n\n"
        "សូមអរគុណ! ហាងនឹងទាក់ទងទៅអ្នកក្នុងពេលឆាប់ៗនេះ។"
    )
    await send_or_edit(update, customer_msg, reply_markup=main_menu_keyboard(user.id))

    if paid_by_credit:
        await _deliver_camstore_items(
            context.bot, user.id, order_id, items, refund_on_fail=True
        )

    # Notify all admins
    username_str = f"@{user.username}" if user.username else f"ID: {user.id}"
    admin_msg = (
        f"🔔 <b>មានការកម្ម៉ង់ថ្មី #{order_id}!</b>\n\n"
        f"👤 ភ្ញៀវ៖ {name} ({username_str})\n"
        f"📞 ទូរស័ព្ទ៖ <code>{phone}</code>\n"
        f"📍 ទីតាំង៖ {address}\n"
        f"💳 ការទូទាត់៖ {pay_method}\n\n"
        f"<b>មុខទំនិញ៖</b>\n{item_lines}\n\n"
        f"💰 <b>សរុប៖ {fmt_price(total)}</b>"
    )
    admin_kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ បញ្ជាក់", callback_data=f"admin:ord_status:{order_id}:confirmed"),
                InlineKeyboardButton("🎉 រួចរាល់", callback_data=f"admin:ord_status:{order_id}:completed"),
                InlineKeyboardButton("❌ បដិសេធ", callback_data=f"admin:ord_status:{order_id}:cancelled"),
            ]
        ]
    )
    for admin_id in ADMIN_IDS:
        try:
            if payment_proof_file_id:
                await context.bot.send_photo(
                    chat_id=admin_id,
                    photo=payment_proof_file_id,
                    caption=admin_msg,
                    reply_markup=admin_kb,
                    parse_mode="HTML",
                )
            else:
                await context.bot.send_message(
                    chat_id=admin_id,
                    text=admin_msg,
                    reply_markup=admin_kb,
                    parse_mode="HTML",
                )
        except Exception as exc:
            logger.warning("Failed to notify admin %s: %s", admin_id, exc)

    return ConversationHandler.END



async def checkout_payment_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    file_id = update.message.photo[-1].file_id
    return await finalize_order(update, context, payment_proof_file_id=file_id)


async def checkout_cod(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    return await finalize_order(update, context, payment_proof_file_id=None)


async def checkout_credit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    user_id = update.effective_user.id
    if await _is_frozen_alert(query, user_id):
        return ConversationHandler.END
    cart = db.get_cart(user_id)
    if not cart:
        await query.answer()
        await show_cart(update, context)
        return ConversationHandler.END
    await _sync_camstore_stock_for_products(cart, force=True)
    cart = db.get_cart(user_id)
    for item in cart:
        if item["stock"] <= 0 or item["quantity"] > item["stock"]:
            await query.answer(
                get_stock_limit_msg({"name": item["name"], "stock": item["stock"]}),
                show_alert=True,
            )
            await show_cart(update, context)
            return ConversationHandler.END
    total = sum(i["subtotal"] for i in cart)
    if not db.deduct_user_credit(user_id, total):
        bal = db.get_user_credit(user_id)
        await query.answer(
            f"⚠️ ទឹកប្រាក់ Credit របស់អ្នកមិនគ្រប់គ្រាន់ទេ!\n"
            f"🪙 Credit របស់អ្នក៖ {fmt_price(bal)}\n"
            f"💵 ត្រូវការ៖ {fmt_price(total)}\n"
            "សូមដាក់ប្រាក់ Credit ឬស្កេន QR ខាងក្រោម!",
            show_alert=True,
        )
        return CHK_PAYMENT
    await query.answer("💰 បានទូទាត់ដោយ Credit ជោគជ័យ!")
    return await finalize_order(update, context, payment_proof_file_id=None, paid_by_credit=True)


# ---------------------------------------------------------------------------
# Buy Credit / Top-up Conversation
# ---------------------------------------------------------------------------


async def credit_topup_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    user = update.effective_user
    _record_user_safe(user)
    bal = db.get_user_credit(user.id)
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("$1", callback_data="credit:amt:1", style="primary"),
                InlineKeyboardButton("$2", callback_data="credit:amt:2", style="primary"),
                InlineKeyboardButton("$10", callback_data="credit:amt:10", style="primary"),
            ],
            [
                InlineKeyboardButton("$20", callback_data="credit:amt:20", style="primary"),
                InlineKeyboardButton("$50", callback_data="credit:amt:50", style="primary"),
                InlineKeyboardButton("$100", callback_data="credit:amt:100", style="primary"),
            ],
            [
                InlineKeyboardButton("$200", callback_data="credit:amt:200", style="primary"),
                InlineKeyboardButton("✏️ Enter Custom Amount", callback_data="credit:custom", style="success"),
            ],
            [InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="menu:home")],
        ]
    )
    await send_or_edit(
        update,
        f"💰 <b>ដាក់ប្រាក់ចូលគណនី (Buy Credit)</b>\n\n"
        f"🪙 ទឹកប្រាក់បច្ចុប្បន្នរបស់អ្នក៖ <b>{fmt_price(bal)}</b>\n\n"
        "សូមជ្រើសរើសចំនួនទឹកប្រាក់ខាងក្រោម ឬចុច <b>Enter Custom Amount</b>：",
        reply_markup=kb,
    )
    return TOPUP_AMOUNT


async def credit_topup_custom_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    await send_or_edit(
        update,
        "✏️ <b>បញ្ចូលចំនួនទឹកប្រាក់ដោយខ្លួនឯង (Custom Amount)</b>\n\n"
        "សូមវាយបញ្ចូលចំនួនទឹកប្រាក់ជាលេខ (ឧ. <code>5</code>, <code>15</code> ឬ <code>25.5</code>)៖",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="credit:topup")]]
        ),
    )
    return TOPUP_AMOUNT


_LAST_BAKONG_ERR = ""
_BAKONG_CHECK_COOLDOWN: dict[str, float] = {}


def _is_bakong_paused_today() -> bool:
    today = time.strftime("%Y-%m-%d")
    return (db.get_setting("bakong_paused_date", "") or "").strip() == today


def _pause_bakong_today() -> None:
    db.set_setting("bakong_paused_date", time.strftime("%Y-%m-%d"))


def _get_bakong_token() -> str:
    return (db.get_setting("bakong_token", "") or "").strip() or BAKONG_TOKEN


def _get_bakong_account() -> str:
    db_acc = (db.get_setting("bakong_account", "") or "").strip()
    if "@" in db_acc and " " not in db_acc:
        return db_acc
    return BAKONG_ACCOUNT


def _create_bakong_qr(amount: float, bill_number: str) -> tuple[bytes, str] | None:
    global _LAST_BAKONG_ERR
    _LAST_BAKONG_ERR = ""
    token = _get_bakong_token()
    account = _get_bakong_account()
    if not token or not account:
        _LAST_BAKONG_ERR = f"TOKEN={bool(token)}, ACCOUNT={bool(account)}"
        logger.warning(
            "Bakong KHQR skipped: BAKONG_TOKEN=%s BAKONG_ACCOUNT=%s",
            bool(token),
            bool(account),
        )
        return None
    try:
        from bakong_khqr import KHQR

        def _ascii(s: str, fallback: str, limit: int) -> str:
            cleaned = re.sub(r"[^A-Za-z0-9 ._-]", "", s or "").strip()
            return (cleaned or fallback)[:limit]

        khqr = KHQR(token)
        qr_kwargs = dict(
            merchant_name=_ascii(BAKONG_MERCHANT_NAME, "Shop", 25),
            merchant_city=_ascii(BAKONG_MERCHANT_CITY, "Phnom Penh", 15),
            amount=round(amount, 2),
            currency="USD",
            store_label=_ascii(SHOP_NAME, "Shop", 25),
            phone_number=_ascii(os.getenv("BAKONG_PHONE", "85512345678"), "85512345678", 15),
            bill_number=_ascii(bill_number, "INV", 25),
            terminal_label="TelegramBot",
            static=False,
        )
        try:
            qr_res = khqr.create_qr(bank_account=account, **qr_kwargs)
        except TypeError:
            try:
                qr_res = khqr.create_qr(account_id=account, **qr_kwargs)
            except TypeError:
                qr_kwargs.pop("phone_number", None)
                qr_kwargs.pop("terminal_label", None)
                qr_kwargs.pop("static", None)
                try:
                    qr_res = khqr.create_qr(bank_account=account, **qr_kwargs)
                except TypeError:
                    qr_res = khqr.create_qr(account_id=account, **qr_kwargs)
        if isinstance(qr_res, dict):
            qr_str = qr_res.get("data", {}).get("qr", "")
            md5 = qr_res.get("data", {}).get("md5", "") or khqr.generate_md5(qr_str)
        else:
            qr_str = str(qr_res)
            md5 = khqr.generate_md5(qr_str)
        if not qr_str or not md5:
            _LAST_BAKONG_ERR = f"Empty qr/md5: {qr_res}"
            logger.warning("Bakong create_qr returned empty qr/md5: %s", qr_res)
            return None

        img_out = khqr.qr_image(qr_str, format="bytes") if hasattr(khqr, "qr_image") else None
        if isinstance(img_out, (bytes, bytearray)):
            return bytes(img_out), md5
        if hasattr(img_out, "getvalue"):
            return img_out.getvalue(), md5
        if hasattr(img_out, "save"):
            buf = io.BytesIO()
            img_out.save(buf, format="PNG")
            return buf.getvalue(), md5
        if isinstance(img_out, str) and os.path.exists(img_out):
            with open(img_out, "rb") as f:
                data = f.read()
            try:
                os.remove(img_out)
            except Exception:
                pass
            return data, md5
        try:
            import qrcode

            buf = io.BytesIO()
            qrcode.make(qr_str).save(buf, format="PNG")
            return buf.getvalue(), md5
        except Exception as qexc:
            _LAST_BAKONG_ERR = f"QR image err: {qexc}"
            logger.warning("Bakong QR image fallback failed (img_out=%r): %s", type(img_out), qexc)
    except Exception as exc:
        _LAST_BAKONG_ERR = f"{type(exc).__name__}: {exc}"
        logger.warning("Bakong KHQR generation failed: %s", exc)
    return None


def _check_bakong_paid(
    md5: str,
    expected_amount: float,
    expected_currency: str = "USD",
    expected_account: str = "",
) -> tuple[bool, str | None, str]:
    """Verify payment via official Bakong Open API checking MD5, amount, currency, and recipient."""
    if _is_bakong_paused_today():
        return False, None, "paused_daily_limit_ec17"

    token = _get_bakong_token()
    if not token or not md5:
        return False, None, "missing_token_or_md5"

    api_url = (
        os.getenv("BAKONG_API_URL", "https://api-bakong.nbc.gov.kh/v1/check_transaction_by_md5").strip()
        or "https://api-bakong.nbc.gov.kh/v1/check_transaction_by_md5"
    )
    try:
        import urllib.error
        import urllib.request

        payload = json.dumps({"md5": md5}).encode("utf-8")
        req = urllib.request.Request(
            api_url,
            data=payload,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            http_status = getattr(resp, "status", 200)
            raw = resp.read().decode("utf-8", errors="replace")
        res = json.loads(raw)
    except urllib.error.HTTPError as exc:
        body_str = ""
        try:
            body_str = exc.read().decode("utf-8", errors="replace")
            err_json = json.loads(body_str)
            rc = err_json.get("responseCode")
            ec = err_json.get("errorCode")
            rm = str(err_json.get("responseMessage") or "")[:120]
            reason = f"HTTP {exc.code} (rc={rc}, ec={ec}): {rm}"
        except Exception:
            reason = f"HTTP {exc.code}"
        if exc.code == 429 or "ec=17" in reason or "ec=19" in reason or "daily request limit" in reason.lower():
            _pause_bakong_today()
        logger.warning("Bakong API HTTPError for md5=%s -> %s", md5, reason)
        return False, None, reason
    except Exception as exc:
        reason = f"Network/Parse {type(exc).__name__}"
        logger.warning("Bakong API check error for md5=%s -> %s", md5, reason)
        return False, None, reason

    if not isinstance(res, dict):
        return False, None, "invalid_json_response"

    if res.get("responseCode") != 0:
        ec = res.get("errorCode")
        rm = str(res.get("responseMessage") or "UNPAID")[:120]
        reason = f"HTTP {http_status} (rc={res.get('responseCode')}, ec={ec}): {rm}"
        if str(ec) in ("17", "19") or http_status == 429 or "daily request limit" in rm.lower():
            _pause_bakong_today()
            logger.warning("Bakong daily API limit reached (ec=%s) -> pausing auto-verify for today", ec)
        else:
            logger.info("Bakong check_payment md5=%s -> %s", md5, reason)
        return False, None, reason

    data = res.get("data")
    if not isinstance(data, dict):
        return False, None, "missing_data"

    # Verify MD5 if echoed by API
    resp_md5 = str(data.get("md5") or "").strip().lower()
    if resp_md5 and resp_md5 != md5.strip().lower():
        logger.warning("Bakong MD5 mismatch: expected=%s got=%s", md5, resp_md5)
        return False, None, "md5_mismatch"

    # Verify Amount
    try:
        paid_amt = float(data.get("amount", 0))
    except (TypeError, ValueError):
        return False, None, "invalid_amount"
    if paid_amt <= 0 or abs(round(paid_amt, 2) - round(float(expected_amount), 2)) > 0.001:
        logger.warning("Bakong amount mismatch for %s: expected=%s got=%s", md5, expected_amount, paid_amt)
        return False, None, "amount_mismatch"

    # Verify Currency
    paid_cur = str(data.get("currency") or "").strip().upper()
    if paid_cur != expected_currency.strip().upper():
        logger.warning("Bakong currency mismatch for %s: expected=%s got=%s", md5, expected_currency, paid_cur)
        return False, None, "currency_mismatch"

    # Verify Recipient Account
    to_acc = str(data.get("toAccountId") or "").strip().lower()
    exp_acc = (expected_account or _get_bakong_account()).strip().lower()
    if exp_acc and to_acc and to_acc != exp_acc:
        logger.warning("Bakong account mismatch for %s: expected=%s got=%s", md5, exp_acc, to_acc)
        return False, None, "account_mismatch"

    tx_id = str(
        data.get("hash") or data.get("transactionId") or data.get("externalRef") or md5
    ).strip()
    logger.info("Bakong VERIFIED md5=%s tx_id=%s amt=%s %s", md5, tx_id, paid_amt, paid_cur)
    return True, tx_id, "ok"


async def _finalize_khqr_topup(app: Application, md5: str, tx_id: str | None = None) -> bool:
    pending = app.bot_data.get("khqr_pending", {})
    info = pending.get(md5)
    if not info and hasattr(db, "get_khqr_tx"):
        row = db.get_khqr_tx(md5)
        if row:
            info = {
                "user_id": row["user_id"],
                "username": row.get("username"),
                "name": row.get("customer_name", ""),
                "amount": row["amount"],
                "chat_id": row.get("chat_id", 0),
                "msg_id": row.get("msg_id", 0),
                "done": str(row.get("status", "")).upper() == "PAID",
            }
    if not info or info.get("done"):
        return False

    user_id = int(info["user_id"])
    amount = float(info["amount"])
    ok, new_bal, reason = db.claim_and_credit_khqr(
        md5=md5,
        tx_id=tx_id or md5,
        user_id=user_id,
        amount=amount,
        username=info.get("username"),
        customer_name=info.get("name", ""),
    )
    info["done"] = True
    if not ok:
        logger.info("Bakong duplicate/already claimed skipped for md5=%s (%s)", md5, reason)
        return False

    try:
        if info.get("chat_id") and info.get("msg_id"):
            await app.bot.edit_message_caption(
                chat_id=info["chat_id"],
                message_id=info["msg_id"],
                caption=(
                    f"✅ <b>បានទទួលប្រាក់ {fmt_price(amount)} ដោយស្វ័យប្រវត្តិ!</b>\n\n"
                    f"🧾 Transaction ID: <code>{(tx_id or md5)[:24]}</code>\n"
                    f"💰 ទឹកប្រាក់ Credit បច្ចុប្បន្នរបស់អ្នក៖ <b>{fmt_price(new_bal)}</b>"
                ),
                reply_markup=main_menu_keyboard(user_id),
                parse_mode="HTML",
            )
    except Exception:
        try:
            await app.bot.send_message(
                chat_id=user_id,
                text=(
                    f"🎉 <b>បានទទួលប្រាក់ {fmt_price(amount)} ដោយស្វ័យប្រវត្តិ!</b>\n\n"
                    f"💰 Credit បច្ចុប្បន្ន៖ <b>{fmt_price(new_bal)}</b>"
                ),
                reply_markup=main_menu_keyboard(user_id),
                parse_mode="HTML",
            )
        except Exception:
            pass
    for admin_id in ADMIN_IDS:
        try:
            await app.bot.send_message(
                chat_id=admin_id,
                text=(
                    f"💰 <b>Auto-KHQR:</b> {info.get('name', user_id)} បានដាក់ប្រាក់ <b>{fmt_price(amount)}</b> (ចូលស្វ័យប្រវត្តិ)\n"
                    f"🧾 TX: <code>{(tx_id or md5)[:24]}</code>"
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass
    return True


async def _poll_bakong_topup(app: Application, md5: str) -> None:
    pending = app.bot_data.get("khqr_pending", {})
    # Conservatively check only 4 times (at 15s, 35s, 65s, 110s) to protect the 100/day Bakong API limit
    for delay in (15, 20, 30, 45):
        await asyncio.sleep(delay)
        if _is_bakong_paused_today():
            return
        info = pending.get(md5)
        if not info or info.get("done"):
            return
        if hasattr(db, "get_khqr_tx"):
            row = db.get_khqr_tx(md5)
            if row and str(row.get("status", "")).upper() != "PENDING":
                info["done"] = True
                return
        paid, tx_id, reason = await asyncio.to_thread(
            _check_bakong_paid,
            md5,
            float(info["amount"]),
            str(info.get("currency", "USD")),
            str(info.get("to_account", "")),
        )
        if paid:
            await _finalize_khqr_topup(app, md5, tx_id)
            return
        if _is_bakong_paused_today() or "ec=17" in reason or "ec=19" in reason:
            return


async def credit_check_khqr_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int | None:
    query = update.callback_query
    if not query or not query.data:
        return None
    user_id = update.effective_user.id
    md5 = query.data.split("credit:check_khqr:", 1)[1]
    info = context.application.bot_data.get("khqr_pending", {}).get(md5)
    if not info and hasattr(db, "get_khqr_tx"):
        row = db.get_khqr_tx(md5)
        if row:
            info = {
                "user_id": row["user_id"],
                "amount": row["amount"],
                "currency": row.get("currency", "USD"),
                "to_account": row.get("to_account", ""),
                "done": str(row.get("status", "")).upper() == "PAID",
            }
    if not info:
        try:
            await query.answer("⚠️ វិក្កយបត្រ KHQR នេះផុតកំណត់ហើយ។", show_alert=True)
        except Exception:
            pass
        return ConversationHandler.END
    if info.get("done"):
        try:
            await query.answer("✅ បានបញ្ចូល Credit រួចរាល់ហើយ!", show_alert=True)
        except Exception:
            pass
        return ConversationHandler.END
    if _is_bakong_paused_today():
        try:
            await query.answer(
                "⏳ ស្ថានភាព៖ PENDING\nប្រព័ន្ធពិនិត្យស្វ័យប្រវត្តិដល់កំណត់ប្រចាំថ្ងៃហើយ។ សូមផ្ញើ Screenshot មក Admin ដើម្បីអនុម័ត!",
                show_alert=True,
            )
        except Exception:
            pass
        return None
    now = time.time()
    if now - _BAKONG_CHECK_COOLDOWN.get(md5, 0.0) < 10.0:
        try:
            await query.answer("⏳ សូមរង់ចាំ ១០ វិនាទី មុនពេលចុចពិនិត្យម្តងទៀត!", show_alert=True)
        except Exception:
            pass
        return None
    _BAKONG_CHECK_COOLDOWN[md5] = now
    paid, tx_id, reason = await asyncio.to_thread(
        _check_bakong_paid,
        md5,
        float(info["amount"]),
        str(info.get("currency", "USD")),
        str(info.get("to_account", "")),
    )
    if paid:
        try:
            await query.answer("✅ ស្ថានភាព៖ PAID\nបានទទួលប្រាក់! កំពុងបញ្ចូល Credit...", show_alert=True)
        except Exception:
            pass
        await _finalize_khqr_topup(context.application, md5, tx_id)
        return ConversationHandler.END

    is_api_err = reason.startswith(("HTTP ", "Network/", "missing_", "invalid_"))
    if is_api_err:
        msg = "⚠️ ស្ថានភាព៖ PENDING (Bakong API មានបញ្ហា)"
        if is_admin(user_id):
            msg += f"\n🔍 {reason[:140]}"
        else:
            msg += "\nសូមព្យាយាមម្តងទៀត ឬផ្ញើ Screenshot មក Admin។"
    else:
        msg = "⏳ ស្ថានភាព៖ PENDING\nមិនទាន់ឃើញការទូទាត់នៅឡើយទេ។ សូមបង់ប្រាក់រួចចុចពិនិត្យម្តងទៀត (ឬផ្ញើ Screenshot)។"
        if is_admin(user_id) and reason:
            msg += f"\n\n🔍 {reason[:120]}"
    try:
        await query.answer(msg[:200], show_alert=True)
    except Exception:
        if query.message:
            await query.message.reply_text(msg)
    return None


async def credit_topup_amount(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.callback_query:
        await update.callback_query.answer()
        raw = update.callback_query.data.split("credit:amt:", 1)[1]
    else:
        raw = (update.message.text or "").strip().replace("$", "")

    try:
        amount = float(raw)
        if amount <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូលចំនួនទឹកប្រាក់ជាលេខវិជ្ជមាន (ឧ. 10)៖")
        return TOPUP_AMOUNT

    user = update.effective_user
    chat = update.effective_chat
    khqr_res = await asyncio.to_thread(
        _create_bakong_qr, amount, f"CR{user.id}{int(time.time()) % 100000}"
    )
    if khqr_res and chat:
        png_bytes, md5 = khqr_res
        if update.callback_query and update.callback_query.message:
            await _safe_delete(update.callback_query.message)
        auto_check = (os.getenv("BAKONG_AUTO_CHECK", "1").strip() != "0") and (not _is_bakong_paused_today())
        if auto_check:
            kb = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("🔄 ពិនិត្យការទូទាត់ (Check Paid)", callback_data=f"credit:check_khqr:{md5}", style="success")],
                    [InlineKeyboardButton("❌ បោះបង់", callback_data="menu:home", style="danger")],
                ]
            )
            cap = (
                f"💳 <b>ស្កេន Bakong KHQR ដើម្បីដាក់ប្រាក់ {fmt_price(amount)}</b>\n\n"
                "⏳ បន្ទាប់ពីស្កេនបង់ប្រាក់រួច Credit នឹងចូលគណនីដោយស្វ័យប្រវត្តិក្នុង ~១៥ វិនាទី "
                "<i>(ឬចុច 🔄 ពិនិត្យការទូទាត់ ខាងក្រោម ឬផ្ញើ Screenshot មកទីនេះ)</i>"
            )
        else:
            kb = InlineKeyboardMarkup(
                [[InlineKeyboardButton("❌ បោះបង់", callback_data="menu:home", style="danger")]]
            )
            cap = (
                f"💳 <b>ស្កេន Bakong KHQR ដើម្បីដាក់ប្រាក់ {fmt_price(amount)}</b>\n\n"
                "📸 បន្ទាប់ពីស្កេនបង់ប្រាក់រួច សូមផ្ញើ <b>រូបភាពវិក្កយបត្រ (Screenshot)</b> មកទីនេះ ដើម្បី Admin បញ្ចូល Credit ជូនភ្លាមៗ!"
            )
        sent = await chat.send_photo(
            photo=io.BytesIO(png_bytes),
            caption=cap,
            reply_markup=kb,
            parse_mode="HTML",
        )
        _LAST_BOT_MSG[chat.id] = sent.message_id
        context.user_data["topup_amount"] = amount
        context.user_data["topup_khqr_md5"] = md5
        to_acc = _get_bakong_account()
        if hasattr(db, "create_khqr_tx"):
            db.create_khqr_tx(
                md5=md5,
                user_id=user.id,
                username=user.username,
                customer_name=user.first_name or "",
                amount=amount,
                currency="USD",
                to_account=to_acc,
                chat_id=chat.id,
                msg_id=sent.message_id,
            )
        context.application.bot_data.setdefault("khqr_pending", {})[md5] = {
            "user_id": user.id,
            "username": user.username,
            "name": user.first_name,
            "amount": amount,
            "currency": "USD",
            "to_account": to_acc,
            "chat_id": chat.id,
            "msg_id": sent.message_id,
            "done": False,
        }
        if auto_check:
            context.application.create_task(_poll_bakong_topup(context.application, md5))
        return TOPUP_PROOF

    context.user_data["topup_amount"] = amount
    pay_info = get_payment_info()
    qr_id = get_qr_file_id()
    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("❌ បោះបង់", callback_data="menu:home", style="danger")]]
    )
    msg_text = (
        f"💳 <b>ដាក់ប្រាក់ចំនួន {fmt_price(amount)}</b>\n\n"
        f"🏦 {pay_info}\n\n"
        "សូមស្កេន QR ឬវេរប្រាក់តាមលេខគណនីខាងលើ រួចផ្ញើ <b>រូបភាពវិក្កយបត្រ (Screenshot)</b> មកទីនេះ៖"
    )
    if is_admin(user.id) and _LAST_BAKONG_ERR:
        msg_text += f"\n\n⚠️ <i>Bakong Debug: {_LAST_BAKONG_ERR}</i>"
    if qr_id:
        if update.callback_query and update.callback_query.message:
            await _safe_delete(update.callback_query.message)
            sent = await update.callback_query.message.chat.send_photo(
                photo=qr_id, caption=msg_text, reply_markup=kb, parse_mode="HTML"
            )
            _LAST_BOT_MSG[update.callback_query.message.chat.id] = sent.message_id
        elif update.effective_chat:
            sent = await update.effective_chat.send_photo(
                photo=qr_id, caption=msg_text, reply_markup=kb, parse_mode="HTML"
            )
            _LAST_BOT_MSG[update.effective_chat.id] = sent.message_id
    else:
        await send_or_edit(update, msg_text, reply_markup=kb)
    return TOPUP_PROOF


# ---------------------------------------------------------------------------
# Tool / Dongle / Box Sale & Rental Room
# ---------------------------------------------------------------------------


async def show_tools_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    items = db.get_tool_rentals(active_only=True) if hasattr(db, "get_tool_rentals") else []
    rows = []
    for it in items:
        dur = f" ({it['duration']})" if it.get("duration") else ""
        stock = int(it.get("stock", 1))
        st_txt = "" if stock > 0 else " (អស់)"
        btn_style = "primary" if stock > 0 else "danger"
        icon = "⏳" if it.get("deal_type") == "rent" else ("🏷️" if it.get("deal_type") == "sale" else "🔄")
        rows.append(
            [
                InlineKeyboardButton(
                    f"{icon} {it['name']} • {fmt_price(it['price'])}{dur}{st_txt}",
                    callback_data=f"tools:view:{it['id']}",
                    style=btn_style,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton("🔄 Refresh", callback_data="shop:refresh_cats", style="success"),
            InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="menu:home"),
        ]
    )
    msg = (
        "🛠️ <b>បន្ទប់លក់ / ជួល Tool, Dongle & Box</b>\n"
        "សូមចុចលើមុខទំនិញណាមួយដើម្បីមើលព័ត៌មានលម្អិត ឬទិញ/ជួល៖"
        if items
        else "🛠️ <b>បន្ទប់លក់ / ជួល Tool, Dongle & Box</b>\n\nមិនទាន់មាន Tool / Dongle / Box នៅឡើយទេ។"
    )
    await send_or_edit(update, msg, reply_markup=InlineKeyboardMarkup(rows))


async def show_tool_detail(
    update: Update, context: ContextTypes.DEFAULT_TYPE, item_id: int
) -> None:
    it = db.get_tool_rental(item_id) if hasattr(db, "get_tool_rental") else None
    if not it or not it.get("is_active", 1):
        await show_tools_list(update, context)
        return

    deal_lbl = DEAL_TYPE_LABELS.get(it.get("deal_type", "rent"), it.get("deal_type", ""))
    stock = int(it.get("stock", 1))
    dur_line = f"⏱️ រយៈពេល / ប្រភេទ៖ <b>{it['duration']}</b>\n" if it.get("duration") else ""
    desc_line = f"\n📝 {it['description']}\n" if it.get("description") else ""
    text = (
        f"🛠️ <b>{it['name']}</b>\n"
        f"📂 សេវាកម្ម៖ <b>{deal_lbl}</b>\n"
        f"💵 តម្លៃ៖ <b>{fmt_price(it['price'])}</b>\n"
        f"📦 នៅសល់ក្នុងស្តុក៖ <b>{stock}</b>\n"
        f"{dur_line}"
        f"{desc_line}"
    )
    ask_text = quote(f"សួស្តី Admin! ខ្ញុំចង់សួរអំពី {it['name']} ({fmt_price(it['price'])})")
    sep = "&" if "?" in ADMIN_CONTACT_URL else "?"
    ask_url = f"{ADMIN_CONTACT_URL}{sep}text={ask_text}"
    btn_rows = []
    if stock > 0:
        btn_rows.append(
            [InlineKeyboardButton("💳 ទិញ / ជួលឥឡូវ", callback_data=f"tools:order:{item_id}", style="success")]
        )
    btn_rows.append([InlineKeyboardButton("💬 ឆាតសួរ Admin", url=ask_url, style="primary")])
    btn_rows.append([InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="tools:list")])
    kb = InlineKeyboardMarkup(btn_rows)
    query = update.callback_query
    if it.get("image_file_id") and query and query.message:
        await _safe_delete(query.message)
        sent = await query.message.chat.send_photo(
            photo=it["image_file_id"], caption=text, reply_markup=kb, parse_mode="HTML"
        )
        _LAST_BOT_MSG[query.message.chat.id] = sent.message_id
    else:
        await send_or_edit(update, text, reply_markup=kb)


async def _render_tool_qty_prompt(
    update: Update, context: ContextTypes.DEFAULT_TYPE, it: dict, qty: int
) -> None:
    stock = int(it.get("stock", 1))
    remaining = max(0, stock - qty)
    total = float(it["price"]) * qty
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("➖", callback_data="tools:qty_dec"),
                InlineKeyboardButton(f"ចំនួន៖ {qty}", callback_data="tools:qty_noop"),
                InlineKeyboardButton("➕", callback_data="tools:qty_inc"),
            ],
            [InlineKeyboardButton(f"✅ បន្ត ({fmt_price(total)})", callback_data="tools:qty_ok", style="success")],
            [InlineKeyboardButton("❌ បោះបង់", callback_data=f"tools:view:{it['id']}", style="danger")],
        ]
    )
    await send_or_edit(
        update,
        f"🛠️ <b>បញ្ជាទិញ / ជួល៖ {it['name']}</b>\n\n"
        f"📦 នៅសល់ក្នុងស្តុក៖ <b>{remaining}</b>\n"
        f"🔢 ចំនួនដែលរើស៖ <b>{qty}</b>\n"
        f"💰 សរុបត្រូវបង់៖ <b>{fmt_price(total)}</b>\n\n"
        "សូមចុច <b>➖ / ➕</b> ដើម្បីរើសចំនួន រួចចុច <b>✅ បន្ត</b>៖",
        reply_markup=kb,
    )


async def tool_order_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if await _is_frozen_alert(query, update.effective_user.id):
        return ConversationHandler.END
    item_id = int(query.data.split("tools:order:", 1)[1])
    it = db.get_tool_rental(item_id)
    if not it or int(it.get("stock", 1)) <= 0:
        await query.answer("😔 សូមអភ័យទោស! មុខទំនិញនេះអស់ស្តុកហើយ។", show_alert=True)
        await show_tools_list(update, context)
        return ConversationHandler.END
    await query.answer()
    context.user_data["tool_order_id"] = item_id
    context.user_data["tool_order_qty"] = 1
    await _render_tool_qty_prompt(update, context, it, 1)
    return TOOL_ORDER_QTY


async def tool_order_qty_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    data = query.data
    item_id = context.user_data.get("tool_order_id")
    it = db.get_tool_rental(item_id) if item_id else None
    if not it:
        await query.answer()
        await show_tools_list(update, context)
        return ConversationHandler.END

    stock = int(it.get("stock", 1))
    qty = int(context.user_data.get("tool_order_qty", 1))

    if data == "tools:qty_inc":
        if qty >= stock:
            await query.answer(f"⚠️ នៅសល់ក្នុងស្តុកតែ {stock} ប៉ុណ្ណោះ!", show_alert=True)
            return TOOL_ORDER_QTY
        qty += 1
        context.user_data["tool_order_qty"] = qty
        await query.answer()
        await _render_tool_qty_prompt(update, context, it, qty)
        return TOOL_ORDER_QTY
    if data == "tools:qty_dec":
        if qty <= 1:
            await query.answer()
            return TOOL_ORDER_QTY
        qty -= 1
        context.user_data["tool_order_qty"] = qty
        await query.answer()
        await _render_tool_qty_prompt(update, context, it, qty)
        return TOOL_ORDER_QTY
    if data == "tools:qty_noop":
        await query.answer()
        return TOOL_ORDER_QTY

    await query.answer()
    total = float(it["price"]) * qty
    await send_or_edit(
        update,
        f"🛠️ <b>បញ្ជាទិញ / ជួល៖ {it['name']}</b> x{qty} ({fmt_price(total)})\n\n"
        "សូមវាយបញ្ចូល <b>Email / Username Tool / លេខទូរស័ព្ទ ឬ ទីតាំង</b> សម្រាប់ Admin ដំណើរការជូន៖",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("❌ បោះបង់", callback_data=f"tools:view:{item_id}", style="danger")]]
        ),
    )
    return TOOL_ORDER_NOTE


async def tool_order_note(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    item_id = context.user_data.get("tool_order_id")
    it = db.get_tool_rental(item_id) if item_id else None
    if not it:
        return ConversationHandler.END
    note = (update.message.text or "").strip()
    if not note:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូលព័ត៌មានទំនាក់ទំនង ឬ Email Tool៖")
        return TOOL_ORDER_NOTE
    context.user_data["tool_order_note"] = note

    user_id = update.effective_user.id
    qty = int(context.user_data.get("tool_order_qty", 1))
    total = float(it["price"]) * qty
    credit = db.get_user_credit(user_id)
    rows = []
    if credit + 1e-9 >= total:
        rows.append(
            [
                InlineKeyboardButton(
                    f"💰 បង់ដោយ Credit ({fmt_price(credit)})",
                    callback_data="tools:pay_credit",
                    style="success",
                )
            ]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    f"⚠️ បង់ដោយ Credit ({fmt_price(credit)} / មិនគ្រប់)",
                    callback_data="tools:pay_credit",
                    style="danger",
                )
            ]
        )
        rows.append(
            [InlineKeyboardButton("💰 ដាក់ប្រាក់ Credit បន្ថែម", callback_data="credit:topup", style="primary")]
        )
    rows.append([InlineKeyboardButton("❌ បោះបង់", callback_data=f"tools:view:{item_id}", style="danger")])
    kb = InlineKeyboardMarkup(rows)
    pay_text = (
        f"💳 <b>ទូទាត់ដោយ Credit សម្រាប់៖ {it['name']} x{qty}</b>\n\n"
        f"📝 ព័ត៌មានភ្ញៀវ៖ {note}\n"
        f"💵 សរុបត្រូវបង់៖ <b>{fmt_price(total)}</b>\n"
        f"🪙 Credit របស់អ្នក៖ <b>{fmt_price(credit)}</b>\n\n"
        "👇 សូមចុចប៊ូតុងខាងក្រោមដើម្បីបញ្ជាក់ការទូទាត់៖"
    )
    chat = update.effective_chat
    await _safe_delete(update.message)
    if chat:
        await _delete_prev_bot_msg(update.get_bot(), chat.id)
        sent = await chat.send_message(pay_text, reply_markup=kb, parse_mode="HTML")
        _LAST_BOT_MSG[chat.id] = sent.message_id
    return TOOL_ORDER_PROOF


async def _finish_tool_order(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    proof_id: str | None = None,
    paid_by_credit: bool = False,
) -> int:
    user = update.effective_user
    item_id = context.user_data.pop("tool_order_id", None)
    qty = int(context.user_data.pop("tool_order_qty", 1))
    note = context.user_data.pop("tool_order_note", "-")
    it = db.get_tool_rental(item_id) if item_id else None
    if not it:
        return ConversationHandler.END
    if hasattr(db, "deduct_tool_stock") and not db.deduct_tool_stock(item_id, qty):
        await send_or_edit(
            update,
            "😔 សូមអភ័យទោស! ចំនួនស្តុកមិនគ្រប់គ្រាន់ទេ។",
            reply_markup=main_menu_keyboard(user.id),
        )
        return ConversationHandler.END

    total = float(it["price"]) * qty
    order_id = (
        db.create_tool_order(
            user_id=user.id,
            username=user.username,
            customer_name=user.first_name or "Customer",
            tool_id=int(item_id),
            tool_name=str(it["name"]),
            unit_price=float(it["price"]),
            quantity=qty,
            note=note,
            deal_type=str(it.get("deal_type", "rent")),
            duration=str(it.get("duration", "")),
            proof_file_id=proof_id,
        )
        if hasattr(db, "create_tool_order")
        else 0
    )
    pay_txt = "បង់ដោយ Credit រួចរាល់ 💰✅" if paid_by_credit else "ផ្ញើវិក្កយបត្ររួចរាល់ 📸"
    await send_or_edit(
        update,
        f"✅ <b>ការបញ្ជាទិញ/ជួល Tool បានជោគជ័យ!</b>\n\n"
        f"🆔 Order ID៖ <b>#{order_id}</b>\n"
        f"🛠️ Tool៖ <b>{html.escape(str(it['name']))} x{qty}</b>\n"
        f"💵 ទឹកប្រាក់៖ <b>{fmt_price(total)}</b>\n"
        f"📝 ព័ត៌មាន៖ <code>{html.escape(str(note))}</code>\n"
        f"💳 ការទូទាត់៖ {pay_txt}\n"
        f"📌 ស្ថានភាព៖ <b>⏳ PENDING</b>\n\n"
        "⏳ កំពុងរង់ចាំ Admin រៀបចំ Tool ជូនអ្នក។ <i>(ថ្ងៃជួលនឹងចាប់ផ្តើមរាប់នៅពេល Admin ប្រគល់ Tool ជាក់ស្តែង)</i>",
        reply_markup=main_menu_keyboard(user.id),
    )

    uname = f"@{user.username}" if user.username else f"ID: {user.id}"
    admin_msg = (
        f"🛠️ <b>មានការជួល / ទិញ Tool ថ្មី! (Order #{order_id})</b>\n\n"
        f"📦 ឈ្មោះ៖ <b>{html.escape(str(it['name']))} x{qty}</b> ({DEAL_TYPE_LABELS.get(it['deal_type'], it['deal_type'])})\n"
        f"💵 សរុប៖ <b>{fmt_price(total)}</b>\n"
        f"👤 ភ្ញៀវ៖ {html.escape(str(user.first_name or user.id))} ({html.escape(uname)})\n"
        f"📝 ព័ត៌មានភ្ញៀវ៖ <code>{html.escape(str(note))}</code>\n"
        f"💳 ការទូទាត់៖ {pay_txt}\n"
        f"📌 ស្ថានភាព៖ <b>PENDING</b>"
    )
    admin_kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("✅ Complete & Send", callback_data=f"admin:rent_done:{order_id}", style="success")]]
    )
    for admin_id in ADMIN_IDS:
        try:
            if proof_id:
                await context.bot.send_photo(
                    chat_id=admin_id, photo=proof_id, caption=admin_msg, reply_markup=admin_kb, parse_mode="HTML"
                )
            else:
                await context.bot.send_message(
                    chat_id=admin_id, text=admin_msg, reply_markup=admin_kb, parse_mode="HTML"
                )
        except Exception:
            pass
    return ConversationHandler.END


async def admin_rent_complete_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not is_admin(update.effective_user.id):
        await query.answer("⛔ មានតែ Admin ប៉ុណ្ណោះ!", show_alert=True)
        return ConversationHandler.END
    order_id = int(query.data.split("admin:rent_done:", 1)[1])
    o = db.get_order(order_id)
    if not o:
        await query.answer("⚠️ រកមិនឃើញ Order នេះទេ!", show_alert=True)
        return ConversationHandler.END
    if str(o.get("status", "")).lower() == "completed":
        await query.answer("✅ Order នេះត្រូវបាន Complete រួចហើយ!", show_alert=True)
        return ConversationHandler.END
    await query.answer()
    context.user_data["rent_done_oid"] = order_id
    items = o.get("items") or []
    tname = items[0]["product_name"] if items else f"Order #{order_id}"
    await send_or_edit(
        update,
        f"🛠️ <b>រៀបចំប្រគល់ Tool (Order #{order_id})</b>\n"
        f"📦 Tool៖ <b>{html.escape(str(tname))}</b>\n"
        f"👤 ភ្ញៀវ៖ {html.escape(str(o.get('customer_name') or o['user_id']))}\n\n"
        "ជំហាន ១/២៖ សូមផ្ញើ <b>Tool Link និងព័ត៌មានប្រើប្រាស់</b> (Username / Password / ការណែនាំ)៖",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ បោះបង់", callback_data="admin:menu", style="danger")]]),
    )
    return RENT_DELIVER_INFO


async def admin_rent_complete_info(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    info_txt = (update.message.text or "").strip()[:1500]
    if not info_txt:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូល Tool Link និងព័ត៌មានប្រើប្រាស់៖")
        return RENT_DELIVER_INFO
    context.user_data["rent_done_info"] = info_txt
    oid = context.user_data.get("rent_done_oid")
    await update.message.reply_text(
        f"📅 <b>ជំហាន ២/២៖ កំណត់ថ្ងៃចាប់ផ្តើម និងថ្ងៃផុតកំណត់ (Order #{oid})</b>\n\n"
        "• ចុចប៊ូតុងខាងក្រោមដើម្បីចាប់ផ្តើមរាប់ពីពេលនេះ (ស្វ័យប្រវត្តិ) ឬ\n"
        "• វាយបញ្ចូលដោយដៃ (ឧ. <code>2026-12-23 ដល់ 2026-12-24</code>)៖",
        reply_markup=InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("✅ Confirm Complete (ចាប់ផ្តើមពីពេលនេះ)", callback_data="admin:rent_confirm_now", style="success")],
                [InlineKeyboardButton("❌ បោះបង់", callback_data="admin:menu", style="danger")],
            ]
        ),
        parse_mode="HTML",
    )
    return RENT_DELIVER_DATES


async def _finalize_rent_delivery(
    update: Update, context: ContextTypes.DEFAULT_TYPE, custom_dates: str | None = None
) -> int:
    oid = int(context.user_data.pop("rent_done_oid", 0) or 0)
    info_txt = str(context.user_data.pop("rent_done_info", "") or "")
    o = db.get_order(oid) if oid else None
    if not o or str(o.get("status", "")).lower() == "completed":
        return ConversationHandler.END

    from datetime import datetime, timedelta
    now_dt = datetime.now()
    start_str = now_dt.strftime("%Y-%m-%d %H:%M")
    end_str = ""
    addr = str(o.get("address", ""))
    dur_str = addr.split(":", 3)[3] if addr.startswith("tool:") and len(addr.split(":")) >= 4 else ""
    if custom_dates:
        start_str = custom_dates
        end_str = custom_dates
    else:
        m_h = re.search(r"(\d+)\s*(?:h|hr|hour|ម៉ោង)", dur_str, re.I)
        m_d = re.search(r"(\d+)\s*(?:d|day|ថ្ងៃ)", dur_str, re.I)
        m_m = re.search(r"(\d+)\s*(?:m|mon|month|ខែ)", dur_str, re.I)
        if m_h:
            end_str = (now_dt + timedelta(hours=int(m_h.group(1)))).strftime("%Y-%m-%d %H:%M")
        elif m_d:
            end_str = (now_dt + timedelta(days=int(m_d.group(1)))).strftime("%Y-%m-%d %H:%M")
        elif m_m:
            end_str = (now_dt + timedelta(days=30 * int(m_m.group(1)))).strftime("%Y-%m-%d %H:%M")
        else:
            end_str = dur_str or "តាមកំណត់"

    db.update_order_status(oid, "completed")
    db.set_setting(
        f"rent_delivery:{oid}",
        json.dumps({"info": info_txt, "start": start_str, "end": end_str}, ensure_ascii=False),
    )

    items = o.get("items") or []
    tname = items[0]["product_name"] if items else f"Order #{oid}"
    uid = int(o["user_id"])
    date_block = (
        f"📅 កាលបរិច្ឆេទ៖ <b>{html.escape(custom_dates)}</b>"
        if custom_dates
        else f"📅 ថ្ងៃចាប់ផ្តើម៖ <b>{html.escape(start_str)}</b>\n⏰ ថ្ងៃផុតកំណត់៖ <b>{html.escape(end_str)}</b>"
    )
    cust_msg = (
        f"🎉 <b>Tool របស់អ្នករួចរាល់ហើយ! (Order #{oid} • COMPLETED)</b>\n\n"
        f"🛠️ Tool៖ <b>{html.escape(str(tname))}</b>\n"
        f"{date_block}\n\n"
        f"🔗 <b>Link & ព័ត៌មានប្រើប្រាស់៖</b>\n<code>{html.escape(info_txt)}</code>\n\n"
        "សូមរីករាយក្នុងការប្រើប្រាស់!"
    )
    try:
        await context.bot.send_message(chat_id=uid, text=cust_msg, parse_mode="HTML")
    except Exception:
        pass
    await send_or_edit(
        update,
        f"✅ <b>បានបញ្ចប់ Order #{oid} (COMPLETED) និងផ្ញើជូនភ្ញៀវរួចរាល់!</b>\n\n"
        f"{date_block}",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔧 ត្រឡប់ទៅផ្ទាំង Admin", callback_data="admin:menu", style="primary")]]),
    )
    return ConversationHandler.END


async def admin_rent_complete_confirm_now(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    return await _finalize_rent_delivery(update, context, None)


async def admin_rent_complete_dates_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    txt = (update.message.text or "").strip()[:120]
    if not txt:
        await update.message.reply_text("⚠️ សូមវាយកាលបរិច្ឆេទ ឬចុច Confirm Complete៖")
        return RENT_DELIVER_DATES
    return await _finalize_rent_delivery(update, context, txt)


async def tool_order_pay_credit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    user_id = update.effective_user.id
    if await _is_frozen_alert(query, user_id):
        return ConversationHandler.END
    item_id = context.user_data.get("tool_order_id")
    qty = int(context.user_data.get("tool_order_qty", 1))
    it = db.get_tool_rental(item_id) if item_id else None
    if not it:
        await query.answer()
        return ConversationHandler.END
    total = float(it["price"]) * qty
    if not db.deduct_user_credit(user_id, total):
        bal = db.get_user_credit(user_id)
        await query.answer(
            f"⚠️ ទឹកប្រាក់ Credit របស់អ្នកមិនគ្រប់គ្រាន់ទេ!\n"
            f"🪙 Credit របស់អ្នក៖ {fmt_price(bal)}\n"
            f"💵 ត្រូវការ៖ {fmt_price(total)}\n"
            "សូមដាក់ប្រាក់ Credit ឬស្កេន QR ខាងក្រោម!",
            show_alert=True,
        )
        return TOOL_ORDER_PROOF
    await query.answer("💰 បានទូទាត់ដោយ Credit ជោគជ័យ!")
    return await _finish_tool_order(update, context, proof_id=None, paid_by_credit=True)


async def tool_order_proof(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user = update.effective_user
    photo = update.message.photo[-1]
    proof_id = photo.file_id
    proof_uid = photo.file_unique_id
    if hasattr(db, "is_proof_used") and db.is_proof_used(proof_uid):
        await update.message.reply_text(
            "🚫 <b>រូបភាពវិក្កយបត្រនេះត្រូវបានប្រើប្រាស់រួចហើយ!</b>\n"
            "សូមកុំផ្ញើរូបភាពដដែលៗ ឬទាក់ទង Admin។",
            reply_markup=main_menu_keyboard(user.id),
            parse_mode="HTML",
        )
        uname = f"@{user.username}" if user.username else f"ID: {user.id}"
        for admin_id in ADMIN_IDS:
            try:
                await context.bot.send_message(
                    chat_id=admin_id,
                    text=(
                        f"🚨 <b>ការព្រមានរូបវិក្កយបត្រដដែលៗ!</b>\n\n"
                        f"👤 {user.first_name} ({uname}) បានព្យាយាមផ្ញើរូបវិក្កយបត្រចាស់ដែលធ្លាប់ប្រើរួច។"
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass
        return ConversationHandler.END
    if hasattr(db, "mark_proof_used"):
        db.mark_proof_used(proof_uid, user.id)
    return await _finish_tool_order(update, context, proof_id=proof_id, paid_by_credit=False)


async def show_admin_tools_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    items = db.get_tool_rentals(active_only=True) if hasattr(db, "get_tool_rentals") else []
    rows = [
        [
            InlineKeyboardButton(
                "➕ បន្ថែម Tool / Dongle / Box ថ្មី",
                callback_data="admin:tool_add",
                style="success",
            )
        ]
    ]
    for it in items:
        stock = int(it.get("stock", 1))
        btn_style = "success" if stock > 0 else "danger"
        icon = "⏳" if it.get("deal_type") == "rent" else ("🏷️" if it.get("deal_type") == "sale" else "🔄")
        rows.append(
            [
                InlineKeyboardButton(
                    f"{icon} {it['name']} • {fmt_price(it['price'])} (ស្តុក: {stock})",
                    callback_data=f"admin:tool_detail:{it['id']}",
                    style=btn_style,
                )
            ]
        )
    rows.append([InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:menu")])
    await send_or_edit(
        update,
        "🛠️ <b>គ្រប់គ្រងបន្ទប់លក់ / ជួល Tool & Box</b>\n"
        "ចុច <b>➕ បន្ថែម</b> ឬចុចលើឈ្មោះណាមួយដើម្បី <b>កែ ឬ លុប</b>៖",
        reply_markup=InlineKeyboardMarkup(rows),
    )


async def show_admin_tool_detail(
    update: Update, context: ContextTypes.DEFAULT_TYPE, item_id: int, notice: str = ""
) -> None:
    it = db.get_tool_rental(item_id)
    if not it:
        await show_admin_tools_menu(update, context)
        return
    photo_st = "មានរូបភាព ✅" if it.get("image_file_id") else "មិនទាន់មាន ❌"
    stock = int(it.get("stock", 1))
    text = (
        f"{notice}"
        f"🛠️ <b>កែសម្រួល៖ {it['name']}</b>\n"
        f"📂 សេវាកម្ម៖ <b>{DEAL_TYPE_LABELS.get(it['deal_type'], it['deal_type'])}</b>\n"
        f"💵 តម្លៃ៖ <b>{fmt_price(it['price'])}</b>\n"
        f"📦 ស្តុក៖ <b>{stock}</b>\n"
        f"⏱️ រយៈពេល៖ <b>{it.get('duration') or '-'}</b>\n"
        f"🖼️ រូបភាព៖ <b>{photo_st}</b>\n"
        f"📝 ការពិពណ៌នា៖ {it.get('description') or '<i>(ទទេ)</i>'}"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✏️ កែឈ្មោះ", callback_data=f"admin:tool_ef:{item_id}:name", style="primary"),
                InlineKeyboardButton("💵 កែតម្លៃ", callback_data=f"admin:tool_ef:{item_id}:price", style="primary"),
            ],
            [
                InlineKeyboardButton("📦 កែស្តុក", callback_data=f"admin:tool_ef:{item_id}:stock", style="primary"),
                InlineKeyboardButton("⏱️ កែរយៈពេល", callback_data=f"admin:tool_ef:{item_id}:duration", style="primary"),
            ],
            [
                InlineKeyboardButton("🖼️ កែរូបភាព", callback_data=f"admin:tool_ef:{item_id}:image_file_id", style="primary"),
                InlineKeyboardButton("📝 កែការពិពណ៌នា", callback_data=f"admin:tool_ef:{item_id}:description", style="primary"),
            ],
            [InlineKeyboardButton("🗑️ លុបចេញ", callback_data=f"admin:tool_del:{item_id}", style="danger")],
            [InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:tools_menu")],
        ]
    )
    if update.callback_query:
        await send_or_edit(update, text, reply_markup=kb)
    elif update.effective_chat:
        await _delete_prev_bot_msg(update.get_bot(), update.effective_chat.id)
        sent = await update.effective_chat.send_message(text, reply_markup=kb, parse_mode="HTML")
        _LAST_BOT_MSG[update.effective_chat.id] = sent.message_id


async def admin_tool_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("⏳ ជួល (Rent)", callback_data="admin:tool_type:rent", style="primary"),
                InlineKeyboardButton("🏷️ លក់ (Sale)", callback_data="admin:tool_type:sale", style="success"),
            ],
            [InlineKeyboardButton("🔄 លក់ & ជួល", callback_data="admin:tool_type:both", style="primary")],
            [InlineKeyboardButton("❌ បោះបង់", callback_data="admin:tools_menu", style="danger")],
        ]
    )
    await send_or_edit(
        update,
        "➕ <b>បន្ថែម Tool / Dongle / Box ថ្មី</b>\n\nសូមជ្រើសរើសប្រភេទសេវាកម្ម៖",
        reply_markup=kb,
    )
    return TOOL_ADD_TYPE


async def admin_tool_add_type(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    context.user_data["tool_type"] = query.data.split("admin:tool_type:", 1)[1]
    await send_or_edit(
        update,
        "<b>(ជំហាន ១/៥)</b> សូមវាយបញ្ចូល <b>ឈ្មោះ Tool / Dongle / Box</b> (ឧ. <code>Unlocktool 6h</code> ឬ <code>Pandora Box</code>)៖",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ បោះបង់", callback_data="admin:tools_menu", style="danger")]]),
    )
    return TOOL_ADD_NAME


async def admin_tool_add_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["tool_name"] = update.message.text.strip()
    await update.message.reply_text("💵 <b>(ជំហាន ២/៥)</b> សូមវាយបញ្ចូល <b>តម្លៃ</b> (ជាលេខ ឧ. <code>3</code> ឬ <code>45</code>)៖", parse_mode="HTML")
    return TOOL_ADD_PRICE


async def admin_tool_add_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        price = float(update.message.text.strip().replace("$", ""))
        if price < 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូលតម្លៃជាលេខ (ឧ. 3 ឬ 45)៖")
        return TOOL_ADD_PRICE
    context.user_data["tool_price"] = price
    await update.message.reply_text(
        "📦 <b>(ជំហាន ៣/៦)</b> សូមវាយបញ្ចូល <b>ចំនួនស្តុក</b> (ជាលេខគត់ ឧ. <code>5</code> ឬ <code>10</code>)៖",
        parse_mode="HTML",
    )
    return TOOL_ADD_STOCK


async def admin_tool_add_stock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        stock = int(update.message.text.strip())
        if stock < 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូលចំនួនស្តុកជាលេខគត់ (ឧ. 5)៖")
        return TOOL_ADD_STOCK
    context.user_data["tool_stock"] = stock
    await update.message.reply_text(
        "⏱️ <b>(ជំហាន ៤/៦)</b> សូមវាយបញ្ចូល <b>រយៈពេល</b> (ឧ. <code>៦ ម៉ោង</code>, <code>១ ឆ្នាំ</code>) ឬ /skip ដើម្បីរំលង៖",
        parse_mode="HTML",
    )
    return TOOL_ADD_DUR


async def admin_tool_add_dur(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    txt = update.message.text.strip()
    context.user_data["tool_dur"] = "" if txt == "/skip" else txt
    await update.message.reply_text(
        "📝 <b>(ជំហាន ៥/៦)</b> សូមវាយបញ្ចូល <b>ការពិពណ៌នា / ព័ត៌មានបន្ថែម</b> (ឬ /skip)៖",
        parse_mode="HTML",
    )
    return TOOL_ADD_DESC


async def admin_tool_add_desc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    txt = update.message.text.strip()
    context.user_data["tool_desc"] = "" if txt == "/skip" else txt
    await update.message.reply_text(
        "🖼️ <b>(ជំហាន ៦/៦)</b> សូមផ្ញើ <b>រូបភាព</b> មកទីនេះ ឬវាយ /skip ដើម្បីរក្សាទុក៖",
        parse_mode="HTML",
    )
    return TOOL_ADD_PHOTO


async def admin_tool_add_save(update: Update, context: ContextTypes.DEFAULT_TYPE, photo_id: str | None) -> int:
    name = context.user_data.pop("tool_name", "Tool")
    deal_type = context.user_data.pop("tool_type", "rent")
    price = float(context.user_data.pop("tool_price", 0.0))
    stock = int(context.user_data.pop("tool_stock", 1))
    dur = context.user_data.pop("tool_dur", "")
    desc = context.user_data.pop("tool_desc", "")
    db.add_tool_rental(name, deal_type, price, dur, desc, photo_id, stock=stock)
    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("🛠️ ត្រឡប់ទៅគ្រប់គ្រង Tool & Box", callback_data="admin:tools_menu", style="success")]]
    )
    if update.message:
        await update.message.reply_text(f"✅ បានបន្ថែម <b>{name}</b> រួចរាល់!", reply_markup=kb, parse_mode="HTML")
    return ConversationHandler.END


async def admin_tool_add_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    return await admin_tool_add_save(update, context, update.message.photo[-1].file_id)


async def admin_tool_skip_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    return await admin_tool_add_save(update, context, None)


async def admin_tool_ef_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    _, _, item_id_s, field = query.data.split(":", 3)
    item_id = int(item_id_s)
    context.user_data["tool_ef"] = (item_id, field)
    back_kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data=f"admin:tool_detail:{item_id}")]])
    if field == "image_file_id":
        await send_or_edit(update, "🖼️ សូមផ្ញើ <b>រូបភាពថ្មី</b> មកទីនេះ៖", reply_markup=back_kb)
        return TOOL_EDIT_PHOTO
    await send_or_edit(update, "✏️ សូមវាយបញ្ចូល <b>តម្លៃ/អក្សរថ្មី</b>៖", reply_markup=back_kb)
    return TOOL_EDIT_TEXT


async def admin_tool_ef_save_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    pair = context.user_data.get("tool_ef")
    if not pair:
        return ConversationHandler.END
    item_id, field = pair
    raw = (update.message.text or "").strip()
    if field == "price":
        try:
            val: object = float(raw.replace("$", ""))
            if val < 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ សូមវាយបញ្ចូលតម្លៃជាលេខ៖")
            return TOOL_EDIT_TEXT
    elif field == "stock":
        try:
            val = int(raw)
            if val < 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ សូមវាយបញ្ចូលចំនួនស្តុកជាលេខគត់៖")
            return TOOL_EDIT_TEXT
    else:
        if not raw:
            await update.message.reply_text("⚠️ សូមវាយបញ្ចូលអក្សរ៖")
            return TOOL_EDIT_TEXT
        val = raw
    db.update_tool_rental_field(item_id, field, val)
    context.user_data.pop("tool_ef", None)
    await show_admin_tool_detail(update, context, item_id, notice="✅ បានរក្សាទុកការកែប្រែ!\n\n")
    return ConversationHandler.END


async def admin_tool_ef_save_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    pair = context.user_data.pop("tool_ef", None)
    if not pair:
        return ConversationHandler.END
    item_id, _ = pair
    db.update_tool_rental_field(item_id, "image_file_id", update.message.photo[-1].file_id)
    await show_admin_tool_detail(update, context, item_id, notice="✅ បានប្តូររូបភាពរួចរាល់!\n\n")
    return ConversationHandler.END


# ---------------------------------------------------------------------------
# Reseller API Panel (Customer & Admin)
# ---------------------------------------------------------------------------


def _api_base_url() -> str:
    return (
        os.getenv("RENDER_EXTERNAL_URL", "").strip()
        or os.getenv("PUBLIC_URL", "").strip()
        or "https://your-service.onrender.com"
    ).rstrip("/")


async def show_reseller_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    res = db.get_reseller(user.id) if hasattr(db, "get_reseller") else None
    bal = db.get_user_credit(user.id)
    if res and res.get("is_active"):
        base = _api_base_url()
        text = (
            "🔑 <b>Reseller API របស់អ្នក</b>\n\n"
            f"🪙 Credit បច្ចុប្បន្ន៖ <b>{fmt_price(bal)}</b>\n"
            f"🏷️ បញ្ចុះតម្លៃពិសេស៖ <b>{res['discount_pct']:g}%</b>\n"
            f"🔐 API Key៖\n<code>{res['api_key']}</code>\n\n"
            f"🌐 <b>Base URL:</b> <code>{base}</code>\n"
            "📌 <b>Endpoints (Header: <code>X-API-Key</code>):</b>\n"
            "• <code>GET /api/balance</code> — មើលសមតុល្យ\n"
            "• <code>GET /api/products</code> — បញ្ជីទំនិញ & តម្លៃ Reseller\n"
            '• <code>POST /api/order</code> — <code>{"item_type":"tool","item_id":1,"qty":1,"note":"..."}</code>'
        )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("📖 មើលឯកសារ API (Web)", url=f"{base}/api/docs", style="primary")],
                [InlineKeyboardButton("🔄 ប្តូរ API Key ថ្មី", callback_data="reseller:rotate", style="primary")],
                [InlineKeyboardButton("💰 ដាក់ប្រាក់ Credit", callback_data="credit:topup", style="success")],
                [InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="menu:home")],
            ]
        )
    else:
        text = (
            "🔑 <b>Reseller API</b>\n\n"
            "សេវាកម្មសម្រាប់ដៃគូលក់បន្ត (Reseller) ដើម្បីភ្ជាប់ API ទិញទំនិញ ឬ Tool ដោយស្វ័យប្រវត្តិជាមួយតម្លៃពិសេស។\n\n"
            "👇 ចុចប៊ូតុងខាងក្រោមដើម្បីស្នើសុំបើកគណនី Reseller API៖"
        )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("📩 ស្នើសុំបើក Reseller API", callback_data="reseller:apply", style="success")],
                [InlineKeyboardButton("💬 ឆាតសួរ Admin", url=ADMIN_CONTACT_URL, style="primary")],
                [InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="menu:home")],
            ]
        )
    await send_or_edit(update, text, reply_markup=kb)


async def show_admin_resellers(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    items = db.list_resellers() if hasattr(db, "list_resellers") else []
    rows = []
    for r in items:
        st = "✅" if r["is_active"] else "⛔"
        nm = r.get("first_name") or str(r["user_id"])
        rows.append(
            [
                InlineKeyboardButton(
                    f"{st} {nm} • -{r['discount_pct']:g}% ({fmt_price(r['credit_balance'])})",
                    callback_data=f"admin:reseller_detail:{r['user_id']}",
                    style="primary" if r["is_active"] else "danger",
                )
            ]
        )
    rows.append([InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:menu")])
    msg = (
        "🔑 <b>គ្រប់គ្រង Reseller API</b>\n"
        "ចុចលើឈ្មោះ Reseller ដើម្បីកំណត់ភាគរយបញ្ចុះតម្លៃ ឬបិទ/បើកសិទ្ធិ៖"
        if items
        else "🔑 <b>គ្រប់គ្រង Reseller API</b>\n\nមិនទាន់មាន Reseller នៅឡើយទេ (ភ្ញៀវអាចចុច 🔑 Reseller API លើម៉ឺនុយដើមដើម្បីស្នើសុំ)។"
    )
    await send_or_edit(update, msg, reply_markup=InlineKeyboardMarkup(rows))


async def show_admin_reseller_detail(
    update: Update, context: ContextTypes.DEFAULT_TYPE, target_uid: int, notice: str = ""
) -> None:
    res = db.get_reseller(target_uid)
    if not res:
        await show_admin_resellers(update, context)
        return
    bal = db.get_user_credit(target_uid)
    st = "ដំណើរការ ✅" if res["is_active"] else "បានបិទ ⛔"
    toggle_lbl = "⛔ បិទសិទ្ធិ" if res["is_active"] else "✅ បើកសិទ្ធិ"
    toggle_val = 0 if res["is_active"] else 1
    text = (
        f"{notice}"
        f"🔑 <b>Reseller ID:</b> <code>{target_uid}</code>\n"
        f"📊 ស្ថានភាព៖ <b>{st}</b>\n"
        f"🏷️ បញ្ចុះតម្លៃ៖ <b>{res['discount_pct']:g}%</b>\n"
        f"💰 Credit៖ <b>{fmt_price(bal)}</b>\n"
        f"🔐 Key: <code>{res['api_key']}</code>"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🏷️ កែ % បញ្ចុះតម្លៃ", callback_data=f"admin:reseller_disc:{target_uid}", style="primary"),
                InlineKeyboardButton(toggle_lbl, callback_data=f"admin:reseller_toggle:{target_uid}:{toggle_val}", style="danger" if res["is_active"] else "success"),
            ],
            [InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:resellers")],
        ]
    )
    if update.callback_query:
        await send_or_edit(update, text, reply_markup=kb)
    elif update.effective_chat:
        await _delete_prev_bot_msg(update.get_bot(), update.effective_chat.id)
        sent = await update.effective_chat.send_message(text, reply_markup=kb, parse_mode="HTML")
        _LAST_BOT_MSG[update.effective_chat.id] = sent.message_id


async def admin_reseller_disc_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    uid = int(query.data.split("admin:reseller_disc:", 1)[1])
    context.user_data["reseller_disc_uid"] = uid
    await send_or_edit(
        update,
        f"🏷️ <b>កំណត់ភាគរយបញ្ចុះតម្លៃសម្រាប់ ID {uid}</b>\n\n"
        "សូមវាយបញ្ចូលភាគរយ (%) (ឧ. <code>5</code> ឬ <code>10</code>)៖",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data=f"admin:reseller_detail:{uid}")]]
        ),
    )
    return RESELLER_SET_DISC


async def admin_reseller_disc_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    uid = context.user_data.get("reseller_disc_uid")
    if not uid:
        return ConversationHandler.END
    try:
        pct = float((update.message.text or "").strip().replace("%", ""))
        if pct < 0 or pct > 90:
            raise ValueError
    except ValueError:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូលលេខពី 0 ដល់ 90 (ឧ. 5 ឬ 10)៖")
        return RESELLER_SET_DISC
    db.set_reseller_discount(uid, pct)
    context.user_data.pop("reseller_disc_uid", None)
    await show_admin_reseller_detail(update, context, uid, notice=f"✅ បានកំណត់បញ្ចុះតម្លៃ {pct:g}%!\n\n")
    return ConversationHandler.END


# ---------------------------------------------------------------------------
# CamStore KH Supplier Integration
# ---------------------------------------------------------------------------


def _camstore_headers(json_body: bool = False) -> dict[str, str]:
    headers = {
        "X-API-Key": CAMSTORE_API_KEY,
        "Accept": "application/json",
        "User-Agent": "HomeUnlockStore/1.0",
    }
    if json_body:
        headers["Content-Type"] = "application/json"
    return headers


def _parse_camstore_response(r: object) -> dict:
    status_code = int(getattr(r, "status_code", 0) or 0)
    try:
        data = r.json()  # type: ignore[attr-defined]
        if isinstance(data, dict):
            if status_code and "status_code" not in data:
                data["status_code"] = status_code
            if status_code >= 400 and data.get("ok") is not False:
                data["ok"] = False
            if not data.get("ok") and not data.get("error"):
                data["error"] = data.get("message") or data.get("detail") or f"HTTP {status_code}"
            return data
        return {"ok": False, "status_code": status_code, "error": f"Invalid JSON response (HTTP {status_code})"}
    except Exception:
        body_preview = str(getattr(r, "text", "") or "").strip()[:180]
        return {
            "ok": False,
            "status_code": status_code,
            "error": f"HTTP {status_code}: {body_preview or 'Non-JSON response'}",
        }


def _camstore_get(path: str) -> dict:
    if not CAMSTORE_API_KEY:
        return {"ok": False, "status_code": 0, "error": "CAMSTORE_API_KEY not configured"}
    try:
        import httpx

        r = httpx.get(
            f"{CAMSTORE_BASE_URL}{path}",
            headers=_camstore_headers(),
            follow_redirects=True,
            timeout=15.0,
        )
        return _parse_camstore_response(r)
    except Exception as exc:
        logger.warning("CamStore GET %s failed: %s", path, exc)
        return {"ok": False, "status_code": 0, "error": f"{type(exc).__name__}: {exc}"}


def _camstore_buy(product_id: str, quantity: int = 1) -> dict:
    if not CAMSTORE_API_KEY:
        return {"ok": False, "status_code": 0, "error": "CAMSTORE_API_KEY not configured"}
    try:
        import httpx

        r = httpx.post(
            f"{CAMSTORE_BASE_URL}/api/v1/buy",
            headers=_camstore_headers(json_body=True),
            json={"product_id": str(product_id), "quantity": int(quantity)},
            follow_redirects=True,
            timeout=25.0,
        )
        return _parse_camstore_response(r)
    except Exception as exc:
        logger.warning("CamStore POST buy failed: %s", exc)
        return {"ok": False, "status_code": 0, "error": f"{type(exc).__name__}: {exc}"}


def _format_camstore_delivered_data(raw: object) -> str:
    """Normalize CamStore delivered_data (string, list, or dict) into clean plain text."""
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, list):
        parts = []
        for item in raw:
            if isinstance(item, (dict, list)):
                parts.append(json.dumps(item, ensure_ascii=False))
            else:
                s = str(item).strip()
                if s:
                    parts.append(s)
        return "\n".join(parts)
    if isinstance(raw, dict):
        return json.dumps(raw, ensure_ascii=False, indent=2)
    return str(raw).strip()


def _camstore_error_kind(cs_res: dict | None) -> tuple[str, str]:
    """Classify a failed CamStore response as ('out_of_stock' | 'supplier_error', detail)."""
    res = cs_res if isinstance(cs_res, dict) else {}
    status_code = int(res.get("status_code") or 0)
    err = str(res.get("error") or res.get("message") or res.get("detail") or "Unknown error").strip()
    low = err.lower()
    is_stock_err = (
        status_code == 404
        or ("stock" in low)
        or ("out of stock" in low)
        or ("sold out" in low)
        or ("not enough" in low and "balance" not in low)
        or ("unavailable" in low and status_code == 400)
    )
    detail = f"[HTTP {status_code}] {err}" if status_code else err
    return ("out_of_stock" if is_stock_err else "supplier_error"), detail


def _get_camstore_imported_map() -> dict[str, int]:
    """Return {camstore_product_id: local_product_id} for active imported products."""
    mapping: dict[str, int] = {}
    for lp in db.get_all_products(active_only=True):
        cs_pid = db.get_setting(f"camstore_map:{lp['id']}")
        if cs_pid:
            mapping[str(cs_pid)] = int(lp["id"])
    return mapping


async def show_admin_camstore_menu(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    page: int = 0,
    query_str: str | None = None,
) -> None:
    if not CAMSTORE_API_KEY:
        await send_or_edit(
            update,
            "🌐 <b>នាំចូលទំនិញពី CamStore KH</b>\n\n"
            "⚠️ មិនទាន់បានកំណត់ <code>CAMSTORE_API_KEY</code> នៅក្នុង Render Environment Variables ទេ។\n\n"
            "សូមយក API Key ពី <code>@CamStoreKHbot</code> → ដាក់ក្នុង Render Environment Variable ឈ្មោះ <code>CAMSTORE_API_KEY</code>។",
            reply_markup=InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("📖 មើល CamStore API Docs", url="https://camstorekh.com/api/v1/docs", style="primary")],
                    [InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:menu")],
                ]
            ),
        )
        return

    if query_str is not None:
        context.user_data["cs_search"] = query_str
    active_search = (context.user_data.get("cs_search") or "").strip()

    cached_prods = context.user_data.get("camstore_products")
    products = cached_prods if ((page > 0 or active_search) and cached_prods) else None
    bal_txt = context.user_data.get("cs_bal_txt", "N/A")
    api_err = ""
    if products is None:
        prof = await asyncio.to_thread(_camstore_get, "/api/v1/profile")
        prod_res = await asyncio.to_thread(_camstore_get, "/api/v1/products")
        if prof and prof.get("ok") and prof.get("balance") is not None:
            bal_txt = fmt_price(float(prof["balance"]))
        else:
            bal_txt = "N/A"
        if prod_res and prod_res.get("ok"):
            products = prod_res.get("products", []) or []
            context.user_data["camstore_products"] = products
            context.user_data["cs_bal_txt"] = bal_txt
        else:
            products = []
            context.user_data.pop("camstore_products", None)
            _, api_err = _camstore_error_kind(prod_res)

    imported_map = _get_camstore_imported_map()
    filtered = [
        (idx, p)
        for idx, p in enumerate(products)
        if not active_search or active_search.lower() in str(p.get("name", "")).lower()
    ]

    per_page = 10
    total_pages = max(1, (len(filtered) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = filtered[page * per_page : (page + 1) * per_page]

    rows = [
        [
            InlineKeyboardButton("🔍 ស្វែងរកទំនិញ", callback_data="admin:cs_search", style="primary"),
            InlineKeyboardButton("🔄 Refresh", callback_data="admin:cs_refresh", style="primary"),
        ]
    ]
    if active_search:
        rows.append(
            [InlineKeyboardButton(f"✖️ លុបពាក្យស្វែងរក ({active_search})", callback_data="admin:cs_clear_search", style="danger")]
        )

    for idx, p in chunk:
        cs_id = str(p.get("product_id", ""))
        is_imp = cs_id in imported_map
        icon = "✅" if is_imp else "📥"
        style = "success" if is_imp else "primary"
        pname = str(p.get("name") or f"Product #{cs_id}")
        pprice = p.get("price", 0)
        pstock = p.get("stock", 0)
        rows.append(
            [
                InlineKeyboardButton(
                    f"{icon} {pname} • ${pprice} (ស្តុក: {pstock})",
                    callback_data=f"admin:cs_imp:{idx}",
                    style=style,
                )
            ]
        )

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("⬅️ មុន", callback_data=f"admin:cs_page:{page - 1}"))
    if page + 1 < total_pages:
        nav_row.append(InlineKeyboardButton("➡️ បន្ទាប់", callback_data=f"admin:cs_page:{page + 1}"))
    if nav_row:
        rows.append(nav_row)

    rows.append([InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:menu")])
    err_block = (
        f"\n⚠️ <b>មិនអាចទាញទំនិញពី CamStore KH បានទេ៖</b>\n<code>{html.escape(api_err[:300])}</code>\n"
        if api_err
        else ""
    )
    await send_or_edit(
        update,
        f"🌐 <b>CamStore KH Supplier</b> (ទំព័រ {page + 1}/{total_pages})\n"
        f"💰 សមតុល្យ CamStore៖ <b>{bal_txt}</b> | ✅ = កំពុងលក់ក្នុងហាង"
        f"{err_block}\n\n"
        "សូមជ្រើសរើស <b>តែទំនិញណាដែលអ្នកចង់យកមកលក់</b> ប៉ុណ្ណោះ៖",
        reply_markup=InlineKeyboardMarkup(rows),
    )


async def admin_camstore_search_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    await send_or_edit(
        update,
        "🔍 <b>ស្វែងរកទំនិញក្នុង CamStore KH</b>\n\n"
        "សូមវាយបញ្ចូលឈ្មោះទំនិញដែលអ្នកចង់រក (ឧ. <code>ChatGPT</code>, <code>Canva</code>, <code>CapCut</code>)៖",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:camstore_menu")]]
        ),
    )
    return CAMSTORE_SEARCH


async def admin_camstore_search_run(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = (update.message.text or "").strip()
    await show_admin_camstore_menu(update, context, page=0, query_str=q)
    return ConversationHandler.END


async def admin_camstore_import_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    idx = int(query.data.split("admin:cs_imp:", 1)[1])
    prods = context.user_data.get("camstore_products", [])
    if idx < 0 or idx >= len(prods):
        await show_admin_camstore_menu(update, context)
        return ConversationHandler.END
    p = prods[idx]
    context.user_data["cs_import_prod"] = p
    imported_map = _get_camstore_imported_map()
    local_pid = imported_map.get(str(p.get("product_id", "")))
    btn_rows = []
    if local_pid:
        btn_rows.append(
            [InlineKeyboardButton("🗑️ ដកទំនិញនេះចេញពីហាង", callback_data=f"admin:cs_del:{local_pid}", style="danger")]
        )
    btn_rows.append([InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:camstore_menu")])
    pname = html.escape(str(p.get("name") or "Product"))
    pprice = html.escape(str(p.get("price", 0)))
    pstock = html.escape(str(p.get("stock", 0)))
    await send_or_edit(
        update,
        f"📥 <b>នាំចូល៖ {pname}</b>\n"
        f"💵 តម្លៃដើម CamStore៖ <b>${pprice}</b>\n"
        f"📦 ស្តុក CamStore៖ <b>{pstock}</b>\n\n"
        "សូមវាយបញ្ចូល <b>តម្លៃលក់ក្នុងហាងរបស់អ្នក</b> (ឧ. <code>5</code>)៖",
        reply_markup=InlineKeyboardMarkup(btn_rows),
    )
    return CAMSTORE_IMPORT_PRICE


async def admin_camstore_delete_in_conv(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not is_admin(update.effective_user.id):
        await query.answer("⛔ មិនមានសិទ្ធិ!", show_alert=True)
        return ConversationHandler.END
    lpid = int(query.data.split("admin:cs_del:", 1)[1])
    db.delete_product(lpid)
    context.user_data.pop("cs_import_prod", None)
    await query.answer("🗑️ បានដកទំនិញចេញពីហាង!", show_alert=False)
    await show_admin_camstore_menu(update, context, page=0)
    return ConversationHandler.END


async def admin_camstore_import_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    p = context.user_data.get("cs_import_prod")
    if not p:
        return ConversationHandler.END
    try:
        sell_price = float((update.message.text or "").strip().replace("$", ""))
        if sell_price <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូលតម្លៃលក់ជាលេខ (ឧ. 5)៖")
        return CAMSTORE_IMPORT_PRICE

    db.add_brand("Digital Tools")
    cs_pid = str(p["product_id"])
    existing_pid = None
    for prod in db.get_all_products(active_only=True):
        if (db.get_setting(f"camstore_map:{prod['id']}") == cs_pid) or (
            str(prod.get("name", "")).strip().lower() == str(p.get("name", "")).strip().lower()
            and str(prod.get("category", "")).strip().lower() == "digital tools"
        ):
            existing_pid = int(prod["id"])
            break
    if existing_pid:
        db.update_product_field(existing_pid, "price", sell_price)
        db.update_product_field(existing_pid, "stock", int(p.get("stock", 0)))
        if p.get("description"):
            db.update_product_field(existing_pid, "description", str(p.get("description") or ""))
        db.set_setting(f"camstore_map:{existing_pid}", cs_pid)
        action_lbl = "បានធ្វើបច្ចុប្បន្នភាព"
    else:
        new_pid = db.add_product(
            name=str(p["name"]),
            category="Digital Tools",
            price=sell_price,
            description=str(p.get("description") or ""),
            stock=int(p.get("stock", 0)),
            image_file_id=None,
        )
        db.set_setting(f"camstore_map:{new_pid}", cs_pid)
        action_lbl = "បាននាំចូល"
    _CS_STOCK_CACHE["ts"] = 0.0
    context.user_data.pop("cs_import_prod", None)
    await update.message.reply_text(
        f"✅ {action_lbl} <b>{html.escape(str(p['name']))}</b> ក្នុងតម្លៃ <b>{fmt_price(sell_price)}</b> រួចរាល់!\n"
        "<i>(ពេលភ្ញៀវទិញដោយ Credit, Bot នឹងបញ្ជាទិញពី CamStore KH ដោយស្វ័យប្រវត្តិ)</i>",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🌐 ត្រឡប់ទៅ CamStore KH", callback_data="admin:camstore_menu", style="success")]]
        ),
        parse_mode="HTML",
    )
    return ConversationHandler.END


async def admin_add_credit_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    users = db.get_recent_users(12) if hasattr(db, "get_recent_users") else []
    rows = []
    for u in users:
        nm = u.get("first_name") or str(u["user_id"])
        bal = float(u.get("credit_balance", 0))
        frz = "🧊 " if u.get("is_frozen") else "👤 "
        rows.append(
            [
                InlineKeyboardButton(
                    f"{frz}{nm} ({u['user_id']}) • {fmt_price(bal)}",
                    callback_data=f"admin:ac_uid:{u['user_id']}",
                    style="danger" if u.get("is_frozen") else "primary",
                )
            ]
        )
    rows.append([InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:menu")])
    await send_or_edit(
        update,
        "💰 <b>គ្រប់គ្រង Credit / បង្កកគណនីភ្ញៀវ</b>\n\n"
        "សូមចុចលើឈ្មោះភ្ញៀវខាងក្រោម ឬ <b>វាយបញ្ចូល Telegram User ID</b> របស់ភ្ញៀវ៖",
        reply_markup=InlineKeyboardMarkup(rows),
    )
    return ADMIN_CREDIT_UID


async def show_admin_user_credit_panel(
    update: Update, context: ContextTypes.DEFAULT_TYPE, uid: int, notice: str = ""
) -> int:
    bal = db.get_user_credit(uid)
    frozen = db.is_user_frozen(uid) if hasattr(db, "is_user_frozen") else False
    st = "បានបង្កក 🧊" if frozen else "សកម្ម ✅"
    frz_btn = (
        InlineKeyboardButton("🔓 ដោះបង្កកគណនី", callback_data=f"admin:freeze_toggle:{uid}:0", style="success")
        if frozen
        else InlineKeyboardButton("🧊 បង្កកគណនី", callback_data=f"admin:freeze_toggle:{uid}:1", style="danger")
    )
    msg = (
        f"{notice}"
        f"👤 <b>គណនី User ID:</b> <code>{uid}</code>\n"
        f"📊 ស្ថានភាព៖ <b>{st}</b>\n"
        f"🪙 Credit បច្ចុប្បន្ន៖ <b>{fmt_price(bal)}</b>\n\n"
        "សូមជ្រើសរើសមុខងារខាងក្រោម៖"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("➕ បន្ថែម Credit", callback_data=f"admin:ac_mode:add:{uid}", style="success"),
                InlineKeyboardButton("➖ ដក Credit វិញ", callback_data=f"admin:ac_mode:sub:{uid}", style="danger"),
            ],
            [frz_btn],
            [InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:add_credit")],
        ]
    )
    if update.callback_query:
        await send_or_edit(update, msg, reply_markup=kb)
    elif update.effective_chat:
        await _delete_prev_bot_msg(update.get_bot(), update.effective_chat.id)
        sent = await update.effective_chat.send_message(msg, reply_markup=kb, parse_mode="HTML")
        _LAST_BOT_MSG[update.effective_chat.id] = sent.message_id
    return ConversationHandler.END


async def admin_add_credit_uid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.callback_query:
        await update.callback_query.answer()
        uid = int(update.callback_query.data.split("admin:ac_uid:", 1)[1])
    else:
        raw = (update.message.text or "").strip()
        if not raw.isdigit():
            await update.message.reply_text("⚠️ សូមវាយបញ្ចូល Telegram User ID ជាលេខ៖")
            return ADMIN_CREDIT_UID
        uid = int(raw)
    return await show_admin_user_credit_panel(update, context, uid)


async def admin_credit_mode_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    _, _, mode, uid_s = query.data.split(":", 3)
    uid = int(uid_s)
    context.user_data["admin_credit_uid"] = uid
    context.user_data["admin_credit_mode"] = mode
    action_txt = "បន្ថែម" if mode == "add" else "ដកវិញ"
    bal = db.get_user_credit(uid)
    await send_or_edit(
        update,
        f"👤 User ID៖ <code>{uid}</code> | 🪙 Credit: <b>{fmt_price(bal)}</b>\n\n"
        f"សូមវាយបញ្ចូល <b>ចំនួនទឹកប្រាក់ដែលចង់{action_txt}</b> (ឧ. <code>10</code> ឬ <code>25.5</code>)៖",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("❌ បោះបង់", callback_data=f"admin:ac_uid:{uid}", style="danger")]]
        ),
    )
    return ADMIN_CREDIT_AMT


async def admin_add_credit_amt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    uid = context.user_data.get("admin_credit_uid")
    mode = context.user_data.get("admin_credit_mode", "add")
    if not uid:
        return ConversationHandler.END
    try:
        amt = float((update.message.text or "").strip().replace("$", ""))
        if amt <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូលចំនួនទឹកប្រាក់ជាលេខវិជ្ជមាន (ឧ. 10)៖")
        return ADMIN_CREDIT_AMT

    context.user_data.pop("admin_credit_uid", None)
    context.user_data.pop("admin_credit_mode", None)
    if mode == "sub":
        new_bal = db.force_deduct_user_credit(uid, amt)
        notice = f"➖ បានដក Credit <b>{fmt_price(amt)}</b> វិញរួចរាល់!\n\n"
        user_msg = f"⚠️ <b>Admin បានដកទឹកប្រាក់ {fmt_price(amt)} ចេញពីគណនីរបស់អ្នក!</b>\n\n🪙 Credit បច្ចុប្បន្ន៖ <b>{fmt_price(new_bal)}</b>"
    else:
        new_bal = db.add_user_credit(uid, amt)
        notice = f"✅ បានបន្ថែម Credit <b>{fmt_price(amt)}</b> រួចរាល់!\n\n"
        user_msg = f"🎉 <b>Admin បានបន្ថែមទឹកប្រាក់ {fmt_price(amt)} ចូលគណនីរបស់អ្នក!</b>\n\n🪙 Credit បច្ចុប្បន្ន៖ <b>{fmt_price(new_bal)}</b>"

    await show_admin_user_credit_panel(update, context, uid, notice=notice)
    try:
        await context.bot.send_message(chat_id=uid, text=user_msg, parse_mode="HTML")
    except Exception:
        pass
    return ConversationHandler.END


async def credit_topup_proof(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user = update.effective_user
    amount = float(context.user_data.pop("topup_amount", 0.0))
    khqr_md5 = context.user_data.pop("topup_khqr_md5", None)
    if amount <= 0 or not update.message:
        return ConversationHandler.END

    is_doc = False
    if update.message.photo:
        photo = update.message.photo[-1]
        proof_id = photo.file_id
        proof_uid = photo.file_unique_id
    elif update.message.document and (update.message.document.mime_type or "").startswith("image/"):
        is_doc = True
        doc = update.message.document
        proof_id = doc.file_id
        proof_uid = doc.file_unique_id
    else:
        return ConversationHandler.END

    if hasattr(db, "is_proof_used") and db.is_proof_used(proof_uid):
        await update.message.reply_text(
            "🚫 <b>រូបភាពវិក្កយបត្រនេះត្រូវបានប្រើប្រាស់រួចហើយ!</b>\n"
            "សូមកុំផ្ញើរូបភាពដដែលៗ ឬទាក់ទង Admin។",
            reply_markup=main_menu_keyboard(user.id),
            parse_mode="HTML",
        )
        uname = f"@{user.username}" if user.username else f"ID: {user.id}"
        for admin_id in ADMIN_IDS:
            try:
                await context.bot.send_message(
                    chat_id=admin_id,
                    text=(
                        f"🚨 <b>ការព្រមានរូបវិក្កយបត្រដដែលៗ!</b>\n\n"
                        f"👤 {user.first_name} ({uname}) បានព្យាយាមផ្ញើរូបវិក្កយបត្រចាស់ដែលធ្លាប់ប្រើរួច។"
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass
        return ConversationHandler.END
    if hasattr(db, "mark_proof_used"):
        db.mark_proof_used(proof_uid, user.id)
    if khqr_md5:
        pending = context.application.bot_data.get("khqr_pending", {})
        if khqr_md5 in pending:
            pending[khqr_md5]["done"] = True
        if hasattr(db, "mark_khqr_manual"):
            db.mark_khqr_manual(khqr_md5)
    topup_id = db.create_topup(
        user_id=user.id,
        username=user.username,
        customer_name=user.first_name,
        amount=amount,
        proof_file_id=proof_id,
    )
    await update.message.reply_text(
        f"✅ បានផ្ញើសំណើដាក់ប្រាក់ <b>{fmt_price(amount)}</b> (#{topup_id}) ទៅកាន់ Admin រួចរាល់!\n"
        "សូមរង់ចាំ Admin ពិនិត្យ និងអនុម័តក្នុងពេលឆាប់ៗនេះ។",
        reply_markup=main_menu_keyboard(user.id),
        parse_mode="HTML",
    )

    uname = f"@{user.username}" if user.username else f"ID: {user.id}"
    admin_caption = (
        f"💰 <b>សំណើដាក់ប្រាក់ថ្មី #{topup_id}</b>\n\n"
        f"👤 ភ្ញៀវ៖ {user.first_name} ({uname})\n"
        f"💵 ចំនួន៖ <b>{fmt_price(amount)}</b>"
    )
    admin_kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    f"✅ អនុម័ត (+{fmt_price(amount)})",
                    callback_data=f"admin:topup_ok:{topup_id}",
                    style="success",
                ),
                InlineKeyboardButton(
                    "❌ បដិសេធ",
                    callback_data=f"admin:topup_no:{topup_id}",
                    style="danger",
                ),
            ]
        ]
    )
    for admin_id in ADMIN_IDS:
        try:
            if is_doc:
                await context.bot.send_document(
                    chat_id=admin_id,
                    document=proof_id,
                    caption=admin_caption,
                    reply_markup=admin_kb,
                    parse_mode="HTML",
                )
            else:
                await context.bot.send_photo(
                    chat_id=admin_id,
                    photo=proof_id,
                    caption=admin_caption,
                    reply_markup=admin_kb,
                    parse_mode="HTML",
                )
        except Exception as exc:
            logger.warning("Failed to notify admin %s for topup: %s", admin_id, exc)
    return ConversationHandler.END


async def checkout_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.callback_query:
        await update.callback_query.answer()
    user_id = update.effective_user.id
    _record_user_safe(update.effective_user)
    await send_or_edit(
        update,
        "❌ បានបោះបង់ការកម្ម៉ង់។",
        reply_markup=main_menu_keyboard(user_id),
    )
    return ConversationHandler.END



# ---------------------------------------------------------------------------
# Admin Panel & Add Product Conversation
# ---------------------------------------------------------------------------


async def show_admin_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("➕ បន្ថែមទំនិញថ្មី", callback_data="admin:add_prod", style="success")],
            [
                InlineKeyboardButton("📋 គ្រប់គ្រងទំនិញ", callback_data="admin:list_prod", style="primary"),
                InlineKeyboardButton("🧾 មើលការកម្ម៉ង់ថ្មីៗ", callback_data="admin:orders", style="primary"),
            ],
            [
                InlineKeyboardButton("🖼️ ដាក់រូប QR ធនាគារ", callback_data="admin:set_qr", style="primary"),
                InlineKeyboardButton("🏦 កែលេខគណនី", callback_data="admin:set_pay", style="primary"),
            ],
            [
                InlineKeyboardButton("🌟 ដាក់រូប Banner ស្វាគមន៍", callback_data="admin:set_banner", style="primary"),
                InlineKeyboardButton("🔔 សារជូនដំណឹងស្តុក", callback_data="admin:set_stock_msg", style="primary"),
            ],
            [
                InlineKeyboardButton("📌 ដាក់សារលើទំព័រដើម", callback_data="admin:set_notice", style="primary"),
                InlineKeyboardButton("📢 ផ្ញើដំណឹងទៅភ្ញៀវ", callback_data="admin:broadcast", style="success"),
            ],
            [InlineKeyboardButton("🔔 ប្រកាសស្តុកថ្មី (Stock Broadcast)", callback_data="admin:stock_bc:menu:0", style="success")],
            [InlineKeyboardButton("🛟 គ្រប់គ្រង Refund Requests", callback_data="admin:refunds", style="primary")],
            [InlineKeyboardButton("📊 Executive Dashboard (All-in-One)", callback_data="aio_adm:dashboard", style="success")],
            [InlineKeyboardButton("📂 គ្រប់គ្រងឯកសារ & Link", callback_data="admin:free_menu", style="success")],
            [
                InlineKeyboardButton("🛠️ Buy & Rent Tools (Admin)", callback_data="br_adm:menu", style="primary"),
                InlineKeyboardButton("🔑 គ្រប់គ្រង Reseller API", callback_data="admin:resellers", style="primary"),
            ],
            [InlineKeyboardButton("🌐 នាំចូលទំនិញ CamStore KH", callback_data="admin:camstore_menu", style="success")],
            [InlineKeyboardButton("🌐 YounLocker Management", callback_data="yl_adm:menu", style="success")],
            [InlineKeyboardButton("🔍 SICKW Check IMEI", callback_data="sickw_adm:menu", style="success")],
            [InlineKeyboardButton("💰 គ្រប់គ្រង Credit / បង្កកគណនី", callback_data="admin:add_credit", style="success")],
            [InlineKeyboardButton("🤖 Auto-Reply (តបឆាតស្វ័យប្រវត្តិ)", callback_data="admin:ar_menu", style="primary")],
            [InlineKeyboardButton("🎧 Customer Support (Free Rules)", callback_data="admin:cs_menu", style="primary")],
            [InlineKeyboardButton("🛡️ សុវត្ថិភាព & ចាក់សោ Bot (Security)", callback_data="admin:security", style="danger")],
            [InlineKeyboardButton("🏠 ទំព័រដើម", callback_data="menu:home", style="danger")],
        ]
    )
    await send_or_edit(update, "🔧 <b>ផ្ទាំងគ្រប់គ្រងហាង (Admin Panel)</b>", reply_markup=kb)


async def admin_set_stock_msg_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    current = db.get_setting("stock_limit_msg", DEFAULT_STOCK_LIMIT_MSG) or DEFAULT_STOCK_LIMIT_MSG
    await send_or_edit(
        update,
        "🔔 <b>កែសារជូនដំណឹង (ពេលភ្ញៀវចុចលើសស្តុក)</b>\n\n"
        f"សារបច្ចុប្បន្ន៖\n<code>{current}</code>\n\n"
        "សូមវាយបញ្ចូល <b>សារជូនដំណឹងថ្មី</b> មកទីនេះ៖\n"
        "<i>(អាចប្រើ <code>{name}</code> សម្រាប់ឈ្មោះទំនិញ និង <code>{stock}</code> សម្រាប់ចំនួនស្តុក ឬវាយអក្សរធម្មតាក៏បាន)</i>",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:menu")]]
        ),
    )
    return SET_STOCK_MSG


async def admin_set_notice_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    current = (db.get_setting("shop_notice", "") or "").strip() or "(មិនទាន់មាន)"
    await send_or_edit(
        update,
        "📌 <b>ដាក់សារជូនដំណឹងលើទំព័រដើម (/start)</b>\n\n"
        f"បច្ចុប្បន្ន៖ <code>{current}</code>\n\n"
        "សូមវាយបញ្ចូល <b>សារជូនដំណឹង</b> (ឧ. <code>🔴 ហាងបិទសម្រាកថ្ងៃនេះ</code> ឬ <code>🆕 ទើបចូលស្តុក iPhone ថ្មី!</code>)៖",
        reply_markup=InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("🗑️ លុបសារលើទំព័រដើម", callback_data="admin:clear_notice", style="danger")],
                [InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:menu")],
            ]
        ),
    )
    return SET_SHOP_NOTICE


async def admin_set_notice_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.callback_query:
        await update.callback_query.answer()
        db.set_setting("shop_notice", "")
        await send_or_edit(
            update,
            "🗑️ បានលុបសារជូនដំណឹងលើទំព័រដើមរួចរាល់!",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🔧 ត្រឡប់ទៅផ្ទាំង Admin", callback_data="admin:menu", style="primary")]]
            ),
        )
        return ConversationHandler.END


    notice = (update.message.text or "").strip()
    db.set_setting("shop_notice", notice)
    await update.message.reply_text(
        f"✅ បានដាក់សារជូនដំណឹងលើទំព័រដើមរួចរាល់!\n\n📢 {notice}",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔧 ត្រឡប់ទៅផ្ទាំង Admin", callback_data="admin:menu", style="primary")]]
        ),
        parse_mode="HTML",
    )
    return ConversationHandler.END



async def admin_broadcast_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    user_ids = db.get_all_user_ids() if hasattr(db, "get_all_user_ids") else []
    await send_or_edit(
        update,
        "📢 <b>ផ្ញើសារជូនដំណឹងទៅភ្ញៀវទាំងអស់ (Broadcast)</b>\n"
        f"👥 ចំនួនភ្ញៀវក្នុងប្រព័ន្ធ៖ <b>{len(user_ids)}</b> នាក់\n\n"
        "សូមផ្ញើ <b>អក្សរ</b>, <b>រូបភាព</b>, ឬ <b>វីដេអូ</b> (អាចដាក់អក្សរ Caption ភ្ជាប់មកជាមួយ) ដែលអ្នកចង់ផ្ញើជូនភ្ញៀវ៖",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("❌ បោះបង់", callback_data="admin:menu", style="danger")]]
        ),
    )
    return BROADCAST_MSG


async def admin_broadcast_send(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    msg = update.message
    user_ids = db.get_all_user_ids() if hasattr(db, "get_all_user_ids") else []
    sent_ok = 0
    for uid in user_ids:
        try:
            if msg.photo:
                await context.bot.send_photo(
                    chat_id=uid,
                    photo=msg.photo[-1].file_id,
                    caption=msg.caption or "",
                    parse_mode="HTML",
                )
            elif msg.video:
                await context.bot.send_video(
                    chat_id=uid,
                    video=msg.video.file_id,
                    caption=msg.caption or "",
                    parse_mode="HTML",
                )
            elif msg.text:
                await context.bot.send_message(
                    chat_id=uid,
                    text=f"📢 <b>ដំណឹងពី {SHOP_NAME}</b>\n\n{msg.text}",
                    parse_mode="HTML",
                )
            else:
                continue
            sent_ok += 1
        except Exception:
            pass

    await msg.reply_text(
        f"✅ បានផ្ញើសារជូនដំណឹងទៅកាន់ភ្ញៀវចំនួន <b>{sent_ok}/{len(user_ids)}</b> នាក់រួចរាល់!",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔧 ត្រឡប់ទៅផ្ទាំង Admin", callback_data="admin:menu", style="primary")]]
        ),
        parse_mode="HTML",
    )


def _build_stock_bc_payload(kind: str, item_id: str | int) -> tuple[str, InlineKeyboardMarkup | None, str | None]:
    """Build auto-generated restock broadcast message and single Mini App deep-link button."""
    import all_in_one_db as aiodb
    import buy_rent_db as brdb
    import sickw_db
    import younlocker_db as yldb

    sid = str(item_id).strip()
    if kind == "tool":
        it = brdb.get_tool(int(sid))
        if not it or not it.get("is_available", 1):
            return "", None, "រកមិនឃើញ Tool នេះទេ។"
        name = str(it["name"])
        cat = str(it.get("category") or "Tool & Box")
        prices = [float(p) for p in (it.get("buy_price"), it.get("rent_hourly_price"), it.get("rent_daily_price"), it.get("rent_monthly_price"), it.get("rent_yearly_price")) if float(p or 0) > 0]
        price = min(prices) if prices else 0.0
        stock_line = ""
        param = f"tid={sid}"
    elif kind == "phone":
        ph = aiodb.get_mobile_phone(int(sid))
        if not ph:
            return "", None, "រកមិនឃើញទូរស័ព្ទនេះទេ។"
        name = f"{ph.get('brand', '')} {ph.get('model_name', '')}".strip()
        cat = f"📱 ទូរស័ព្ទ ({ph.get('condition', 'NEW')})"
        price = float(ph.get("price") or 0)
        stock = int(ph.get("stock") or 0)
        stock_line = f"✅ ស្តុកនៅសល់៖ <b>{stock}</b>\n"
        param = f"phid={sid}"
    elif kind == "yl":
        ys = yldb.get_service(sid)
        if not ys:
            return "", None, "រកមិនឃើញសេវាកម្ម Instant នេះទេ។"
        name = str(ys.get("service_name") or sid)
        cat = f"⚡ Instant Source ({ys.get('group_name') or 'General'})"
        price = float(ys.get("selling_price") or 0)
        dt = str(ys.get("delivery_time") or "").strip()
        stock_line = f"⏱️ រយៈពេល៖ <b>{html.escape(dt)}</b>\n" if dt else ""
        param = f"ylid={quote(sid)}"
    elif kind == "imei":
        ss = sickw_db.get_service(sid)
        if not ss:
            return "", None, "រកមិនឃើញសេវាកម្ម Check IMEI នេះទេ។"
        name = str(ss.get("service_name") or sid)
        cat = "🔍 Check IMEI / Serial"
        price = float(ss.get("selling_price") or 0)
        stock_line = "⚡ លទ្ធផលរហ័ស ២៤/៧\n"
        param = f"imeiid={quote(sid)}"
    else:
        p = db.get_product(int(sid))
        if not p:
            return "", None, "រកមិនឃើញផលិតផលនេះទេ។"
        name = str(p["name"])
        cat = str(p.get("category", "Product"))
        price = float(p["price"])
        stock = int(p.get("stock", 0))
        stock_line = f"✅ ស្តុកនៅសល់៖ <b>{stock}</b>\n"
        param = f"pid={sid}"

    webapp_url = _get_webapp_url()
    if not webapp_url.startswith("https://"):
        return "", None, "មិនទាន់បានកំណត់ WEBAPP_URL (https://...) ក្នុង Environment ទេ។"
    sep = "&" if "?" in webapp_url else "?"
    target_url = f"{webapp_url}{sep}{param}"

    text = (
        f"📦 ផលិតផល៖ <b>{html.escape(name)}</b>\n"
        f"📂 ប្រភេទ៖ <b>{html.escape(cat)}</b>\n"
        f"💵 តម្លៃ៖ <b>{fmt_price(price)}</b>\n"
        f"{stock_line}\n"
        "⚡ ប្រញាប់ឡើង មកមុនបានមុន! ចុចប៊ូតុងខាងក្រោមដើម្បីមើល ឬទិញភ្លាមៗ៖"
    )
    markup = InlineKeyboardMarkup(
        [[InlineKeyboardButton("🛍️ មើល / ទិញក្នុង Mini App", web_app=WebAppInfo(url=target_url), style="success")]]
    )
    return text, markup, None


async def _render_stock_bc_preview(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    kind: str,
    item_id: str | int,
) -> None:
    preview_text, _, err = _build_stock_bc_payload(kind, item_id)
    if err:
        if update.callback_query:
            await update.callback_query.answer("⚠️ " + err, show_alert=True)
        else:
            await update.message.reply_text("⚠️ " + err)
        return
    custom = context.user_data.get("stock_bc_custom_text")
    is_custom = isinstance(custom, dict) and custom.get("kind") == kind and str(custom.get("item_id", "")) == str(item_id) and custom.get("text")
    shown_text = html.escape(str(custom["text"])) if is_custom else preview_text
    user_ids = db.get_all_user_ids() if hasattr(db, "get_all_user_ids") else []
    edit_row = [
        InlineKeyboardButton("✏️ កែសារ (Edit Text)", callback_data=f"admin:stock_bc:edit:{kind}:{item_id}", style="primary")
    ]
    if is_custom:
        edit_row.append(
            InlineKeyboardButton("🔄 សារដើម", callback_data=f"admin:stock_bc:reset:{kind}:{item_id}")
        )
    confirm_kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    f"✅ បញ្ជាក់ផ្ញើ Broadcast ({len(user_ids)} នាក់)",
                    callback_data=f"admin:stock_bc:send:{kind}:{item_id}",
                    style="success",
                )
            ],
            [
                InlineKeyboardButton(
                    "👤 ផ្ញើទៅភ្ញៀវម្នាក់ (រើសភ្ញៀវ / User ID)",
                    callback_data=f"admin:stock_bc:one:{kind}:{item_id}",
                    style="primary",
                )
            ],
            edit_row,
            [
                InlineKeyboardButton("🔄 រើសផលិតផលផ្សេង", callback_data="admin:stock_bc:menu:0", style="primary"),
                InlineKeyboardButton("❌ បោះបង់", callback_data="admin:menu", style="danger"),
            ],
        ]
    )
    body = (
        f"👀 <b>ពិនិត្យសារមុនផ្ញើ Broadcast (Preview)</b>\n"
        f"👥 អតិថិជនគោលដៅ៖ <b>{len(user_ids)}</b> នាក់\n"
        f"🔘 ប៊ូតុងភ្ជាប់៖ <b>🛍️ មើល / ទិញក្នុង Mini App</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"{shown_text}"
    )
    if update.callback_query:
        await send_or_edit(update, body, reply_markup=confirm_kb)
    elif update.message:
        await update.message.reply_text(body, reply_markup=confirm_kb, parse_mode="HTML")


async def admin_stock_bc_edit_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    q = update.callback_query
    parts = (q.data or "").split(":")
    if len(parts) < 5:
        await q.answer("⚠️ Invalid request", show_alert=True)
        return ConversationHandler.END
    kind, item_id = parts[3], parts[4]
    context.user_data["stock_bc_editing"] = {"kind": kind, "item_id": item_id}
    await q.answer()
    await send_or_edit(
        update,
        "✏️ <b>សូមវាយបញ្ចូលសារ Broadcast ថ្មីរបស់អ្នក៖</b>\n\n"
        "<i>(ប៊ូតុង 🛍️ មើល / ទិញក្នុង Mini App នឹងត្រូវភ្ជាប់នៅខាងក្រោមដោយស្វ័យប្រវត្តិ)</i>",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 បោះបង់", callback_data=f"admin:stock_bc:pick:{kind}:{item_id}", style="danger")]]
        ),
    )
    return STOCK_BC_EDIT


async def admin_stock_bc_edit_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    context.user_data.pop("stock_bc_editing", None)
    await _handle_stock_broadcast_cb(update, context, update.callback_query.data or "")
    return ConversationHandler.END


async def admin_stock_bc_edit_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    meta = context.user_data.pop("stock_bc_editing", None) or {}
    kind = str(meta.get("kind") or "")
    item_id = str(meta.get("item_id") or "")
    txt = (update.message.text or "").strip()
    if not txt:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូលសារដែលមិនទទេ៖")
        context.user_data["stock_bc_editing"] = {"kind": kind, "item_id": item_id}
        return STOCK_BC_EDIT
    context.user_data["stock_bc_custom_text"] = {"kind": kind, "item_id": item_id, "text": txt}
    await _render_stock_bc_preview(update, context, kind, item_id)
    return ConversationHandler.END


async def _send_stock_bc_to_users(
    context: ContextTypes.DEFAULT_TYPE,
    kind: str,
    item_id: str | int,
    user_ids: list[int],
    consume_custom: bool = True,
) -> tuple[int, int, str | None]:
    msg_text, msg_markup, err = _build_stock_bc_payload(kind, item_id)
    if err or not msg_markup:
        return 0, 0, err or "Error"
    custom = (
        context.user_data.pop("stock_bc_custom_text", None)
        if consume_custom
        else context.user_data.get("stock_bc_custom_text")
    )
    if isinstance(custom, dict) and custom.get("kind") == kind and str(custom.get("item_id", "")) == str(item_id) and custom.get("text"):
        msg_text = html.escape(str(custom["text"]))
    sent_ok = 0
    blocked_cnt = 0
    for uid in user_ids:
        try:
            await context.bot.send_message(
                chat_id=uid,
                text=msg_text,
                reply_markup=msg_markup,
                parse_mode="HTML",
            )
            sent_ok += 1
        except RetryAfter as ra:
            await asyncio.sleep(float(getattr(ra, "retry_after", 2)) + 0.5)
            try:
                await context.bot.send_message(
                    chat_id=uid,
                    text=msg_text,
                    reply_markup=msg_markup,
                    parse_mode="HTML",
                )
                sent_ok += 1
            except Exception:
                pass
        except Forbidden:
            blocked_cnt += 1
        except Exception:
            pass
        if len(user_ids) > 1:
            await asyncio.sleep(0.05)
    return sent_ok, blocked_cnt, None


async def admin_stock_bc_one_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    q = update.callback_query
    parts = (q.data or "").split(":")
    if len(parts) < 5:
        await q.answer("⚠️ Invalid request", show_alert=True)
        return ConversationHandler.END
    kind, item_id = parts[3], parts[4]
    context.user_data["stock_bc_target"] = {"kind": kind, "item_id": item_id}
    await q.answer()
    users = db.get_recent_users(12) if hasattr(db, "get_recent_users") else []
    rows = []
    for u in users:
        nm = str(u.get("first_name") or u["user_id"])[:22]
        rows.append(
            [
                InlineKeyboardButton(
                    f"👤 {nm} ({u['user_id']})",
                    callback_data=f"admin:stock_bc:one_send:{kind}:{item_id}:{u['user_id']}",
                    style="primary",
                )
            ]
        )
    rows.append([InlineKeyboardButton("🔙 ត្រឡប់ទៅ Preview", callback_data=f"admin:stock_bc:pick:{kind}:{item_id}", style="danger")])
    await send_or_edit(
        update,
        "👤 <b>ផ្ញើសារទំនិញទៅកាន់ភ្ញៀវម្នាក់ៗ</b>\n\n"
        "សូមចុចជ្រើសរើសភ្ញៀវខាងក្រោម ឬ <b>វាយបញ្ចូល Telegram User ID</b> របស់ភ្ញៀវ\n"
        "<i>(អាចវាយ ID ច្រើនដកឃ្លា ឬផ្តាច់ដោយសញ្ញា <code>,</code> ក៏បាន)</i>៖",
        reply_markup=InlineKeyboardMarkup(rows),
    )
    return STOCK_BC_TARGET_UID


async def admin_stock_bc_one_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    context.user_data.pop("stock_bc_target", None)
    await _handle_stock_broadcast_cb(update, context, update.callback_query.data or "")
    return ConversationHandler.END


async def _finish_stock_bc_one(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    kind: str,
    item_id: str,
    target_uids: list[int],
) -> int:
    sent_ok, blocked_cnt, err = await _send_stock_bc_to_users(
        context, kind, item_id, target_uids, consume_custom=False
    )
    if err:
        if update.callback_query:
            await update.callback_query.answer("⚠️ " + err, show_alert=True)
        else:
            await update.message.reply_text("⚠️ " + err)
        return ConversationHandler.END

    uid_label = ", ".join(f"<code>{u}</code>" for u in target_uids[:5])
    if len(target_uids) > 5:
        uid_label += f" ... (+{len(target_uids) - 5})"
    status_line = (
        f"✅ <b>បានផ្ញើសារទំនិញទៅកាន់ភ្ញៀវរួចរាល់!</b>\n\n"
        f"👤 គោលដៅ៖ {uid_label}\n"
        f"📨 ជោគជ័យ៖ <b>{sent_ok}/{len(target_uids)}</b> នាក់"
    )
    if blocked_cnt:
        status_line += f"\n🚫 ភ្ញៀវបានប្លុក Bot៖ <b>{blocked_cnt}</b> នាក់"
    elif sent_ok == 0:
        status_line += "\n⚠️ មិនអាចផ្ញើបានទេ (ភ្ញៀវប្រហែលជាមិនទាន់ធ្លាប់ចុច /start Bot ឬ ID មិនត្រឹមត្រូវ)។"

    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("👤 ផ្ញើទៅភ្ញៀវម្នាក់ទៀត", callback_data=f"admin:stock_bc:one:{kind}:{item_id}", style="primary")],
            [InlineKeyboardButton("🔔 រើសផលិតផលផ្សេងទៀត", callback_data="admin:stock_bc:menu:0", style="success")],
            [InlineKeyboardButton("🔧 ត្រឡប់ទៅផ្ទាំង Admin", callback_data="admin:menu")],
        ]
    )
    if update.callback_query:
        await send_or_edit(update, status_line, reply_markup=kb)
    elif update.message:
        await update.message.reply_text(status_line, reply_markup=kb, parse_mode="HTML")
    return ConversationHandler.END


async def admin_stock_bc_one_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    q = update.callback_query
    parts = (q.data or "").split(":")
    if len(parts) < 6 or not parts[5].lstrip("-").isdigit():
        await q.answer("⚠️ Invalid user ID", show_alert=True)
        return ConversationHandler.END
    kind, item_id, uid = parts[3], parts[4], int(parts[5])
    context.user_data.pop("stock_bc_target", None)
    await q.answer()
    return await _finish_stock_bc_one(update, context, kind, item_id, [uid])


async def admin_stock_bc_one_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    meta = context.user_data.get("stock_bc_target") or {}
    kind = str(meta.get("kind") or "")
    item_id = str(meta.get("item_id") or "")
    raw = (update.message.text or "").strip()
    tokens = [t.strip() for t in re.split(r"[\s,;]+", raw) if t.strip()]
    target_uids: list[int] = []
    for t in tokens:
        if t.lstrip("-").isdigit():
            uid = int(t)
            if uid not in target_uids:
                target_uids.append(uid)
    if not target_uids or not kind or not item_id:
        await update.message.reply_text(
            "⚠️ សូមវាយបញ្ចូល Telegram User ID ជាលេខឱ្យបានត្រឹមត្រូវ (ឧ. <code>123456789</code>)៖",
            parse_mode="HTML",
        )
        return STOCK_BC_TARGET_UID
    context.user_data.pop("stock_bc_target", None)
    return await _finish_stock_bc_one(update, context, kind, item_id, target_uids)


async def _handle_stock_broadcast_cb(
    update: Update, context: ContextTypes.DEFAULT_TYPE, data: str
) -> None:
    parts = data.split(":")
    action = parts[2] if len(parts) > 2 else "menu"
    per_page = 8

    if action in ("menu", "tools", "phones", "yl", "imei"):
        import all_in_one_db as aiodb
        import buy_rent_db as brdb
        import sickw_db
        import younlocker_db as yldb

        page = max(0, int(parts[3])) if len(parts) > 3 and parts[3].isdigit() else 0
        if action == "tools":
            items = brdb.list_tools(available_only=True)
            kind = "tool"
        elif action == "phones":
            items = aiodb.list_mobile_phones(available_only=True)
            kind = "phone"
        elif action == "yl":
            items = yldb.list_services(enabled_only=True)
            kind = "yl"
        elif action == "imei":
            items = sickw_db.list_services(enabled_only=True)
            kind = "imei"
        else:
            items = db.get_all_products(active_only=True)
            kind = "prod"

        total = len(items)
        max_page = max(0, (total - 1) // per_page)
        page = min(page, max_page)
        slice_items = items[page * per_page : (page + 1) * per_page]

        rows = [
            [
                InlineKeyboardButton(
                    ("• " if action == "menu" else "") + "📦 ទំនិញហាង",
                    callback_data="admin:stock_bc:menu:0",
                    style="primary" if action == "menu" else None,
                ),
                InlineKeyboardButton(
                    ("• " if action == "tools" else "") + "🛠️ Tool/Box",
                    callback_data="admin:stock_bc:tools:0",
                    style="primary" if action == "tools" else None,
                ),
                InlineKeyboardButton(
                    ("• " if action == "phones" else "") + "📱 ទូរស័ព្ទ",
                    callback_data="admin:stock_bc:phones:0",
                    style="primary" if action == "phones" else None,
                ),
            ],
            [
                InlineKeyboardButton(
                    ("• " if action == "yl" else "") + "⚡ Instant",
                    callback_data="admin:stock_bc:yl:0",
                    style="primary" if action == "yl" else None,
                ),
                InlineKeyboardButton(
                    ("• " if action == "imei" else "") + "🔍 Check IMEI",
                    callback_data="admin:stock_bc:imei:0",
                    style="primary" if action == "imei" else None,
                ),
            ],
        ]
        for it in slice_items:
            if kind == "tool":
                nm = str(it["name"])[:28]
                prices = [float(p) for p in (it.get("buy_price"), it.get("rent_hourly_price"), it.get("rent_daily_price"), it.get("rent_monthly_price"), it.get("rent_yearly_price")) if float(p or 0) > 0]
                pr = fmt_price(min(prices)) if prices else "$0"
                lbl = f"🛠️ {nm} • {pr}"
                cb_id = str(it["id"])
            elif kind == "phone":
                nm = f"{it.get('brand', '')} {it.get('model_name', '')}".strip()[:26]
                pr = fmt_price(float(it.get("price") or 0))
                st = int(it.get("stock") or 0)
                lbl = f"📱 {nm} • {pr} (ស្តុក {st})"
                cb_id = str(it["id"])
            elif kind == "yl":
                nm = str(it.get("service_name") or "")[:28]
                pr = fmt_price(float(it.get("selling_price") or 0))
                lbl = f"⚡ {nm} • {pr}"
                cb_id = str(it["service_id"])
            elif kind == "imei":
                nm = str(it.get("service_name") or "")[:28]
                pr = fmt_price(float(it.get("selling_price") or 0))
                lbl = f"🔍 {nm} • {pr}"
                cb_id = str(it["service_id"])
            else:
                nm = str(it["name"])[:28]
                st = int(it.get("stock", 0))
                pr = fmt_price(float(it.get("price", 0)))
                lbl = f"📦 {nm} • {pr} (ស្តុក {st})"
                cb_id = str(it["id"])
            rows.append(
                [
                    InlineKeyboardButton(
                        lbl,
                        callback_data=f"admin:stock_bc:pick:{kind}:{cb_id}",
                    )
                ]
            )
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️ មុន", callback_data=f"admin:stock_bc:{action}:{page - 1}"))
        if page < max_page:
            nav.append(InlineKeyboardButton("បន្ទាប់ ➡️", callback_data=f"admin:stock_bc:{action}:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([InlineKeyboardButton("🔙 ត្រឡប់ទៅផ្ទាំង Admin", callback_data="admin:menu", style="danger")])
        await send_or_edit(
            update,
            f"🔔 <b>ប្រកាសស្តុកថ្មីទៅកាន់ភ្ញៀវទាំងអស់</b>\n"
            f"ជ្រើសរើសផលិតផលខាងក្រោម (ទំព័រ {page + 1}/{max_page + 1} • សរុប {total})៖",
            reply_markup=InlineKeyboardMarkup(rows),
        )
        return

    if action == "pick" and len(parts) >= 5:
        kind, item_id = parts[3], parts[4]
        context.user_data.pop("stock_bc_custom_text", None)
        await update.callback_query.answer()
        await _render_stock_bc_preview(update, context, kind, item_id)
        return

    if action == "reset" and len(parts) >= 5:
        kind, item_id = parts[3], parts[4]
        context.user_data.pop("stock_bc_custom_text", None)
        await update.callback_query.answer("🔄 បានត្រឡប់ទៅសារដើម!")
        await _render_stock_bc_preview(update, context, kind, item_id)
        return

    if action == "send" and len(parts) >= 5:
        kind, item_id = parts[3], parts[4]
        await update.callback_query.answer()
        user_ids = db.get_all_user_ids() if hasattr(db, "get_all_user_ids") else []
        await send_or_edit(
            update,
            f"⏳ កំពុងផ្ញើប្រកាសស្តុកថ្មីទៅកាន់ភ្ញៀវ <b>{len(user_ids)}</b> នាក់...",
        )
        sent_ok, blocked_cnt, err = await _send_stock_bc_to_users(
            context, kind, item_id, user_ids, consume_custom=True
        )
        if err:
            await send_or_edit(update, f"⚠️ {err}")
            return
        await send_or_edit(
            update,
            f"✅ <b>បានផ្ញើប្រកាសស្តុកថ្មីរួចរាល់!</b>\n\n"
            f"📨 ជោគជ័យ៖ <b>{sent_ok}/{len(user_ids)}</b> នាក់"
            + (f"\n🚫 អ្នកប្លុក Bot (រំលង)៖ <b>{blocked_cnt}</b> នាក់" if blocked_cnt else ""),
            reply_markup=InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("🔔 ប្រកាសផលិតផលផ្សេងទៀត", callback_data="admin:stock_bc:menu:0", style="success")],
                    [InlineKeyboardButton("🔧 ត្រឡប់ទៅផ្ទាំង Admin", callback_data="admin:menu", style="primary")],
                ]
            ),
        )
    return ConversationHandler.END

async def show_admin_ar_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    items = db.get_auto_replies() if hasattr(db, "get_auto_replies") else []
    rows = [
        [InlineKeyboardButton("➕ បន្ថែម Auto-Reply ថ្មី", callback_data="admin:ar_add", style="success")]
    ]
    for it in items:
        kw = it["keywords"]
        if len(kw) > 28:
            kw = kw[:28] + "..."
        rows.append(
            [InlineKeyboardButton(f"🗑️ លុប៖ {kw}", callback_data=f"admin:ar_del:{it['id']}", style="danger")]
        )
    rows.append([InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:menu")])
    msg = (
        "🤖 <b>គ្រប់គ្រង Auto-Reply (តបឆាតស្វ័យប្រវត្តិ)</b>\n\n"
        "• Bot នឹងស្វែងរកឈ្មោះទំនិញ/ម៉ាកក្នុងហាងដោយស្វ័យប្រវត្តិជូនភ្ញៀវ។\n"
        "• អ្នកអាចបន្ថែមពាក្យគន្លឹះ (ឧ. <code>ទីតាំង,អាសយដ្ឋាន</code>) និងចម្លើយខាងក្រោម៖"
    )
    await send_or_edit(update, msg, reply_markup=InlineKeyboardMarkup(rows))


async def admin_ar_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    await send_or_edit(
        update,
        "🤖 <b>បន្ថែម Auto-Reply ថ្មី (ជំហាន ១/២)</b>\n\n"
        "សូមវាយបញ្ចូល <b>ពាក្យគន្លឹះ</b> (បើមានច្រើនពាក្យ សូមខណ្ឌដោយសញ្ញាក្បៀស <code>,</code>)\n"
        "ឧទាហរណ៍៖ <code>ទីតាំង,អាសយដ្ឋាន,នៅណា</code>",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:ar_menu")]]
        ),
    )
    return AR_KEYWORDS


async def admin_ar_add_keywords(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    kw = (update.message.text or "").strip()
    if not kw:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូលពាក្យគន្លឹះ៖")
        return AR_KEYWORDS
    context.user_data["ar_keywords"] = kw
    await update.message.reply_text(
        f"🔑 ពាក្យគន្លឹះ៖ <code>{kw}</code>\n\n"
        "<b>(ជំហាន ២/២)</b> សូមវាយបញ្ចូល <b>ចម្លើយស្វ័យប្រវត្តិ</b> ដែល Bot ត្រូវតបទៅភ្ញៀវ៖",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:ar_menu")]]
        ),
        parse_mode="HTML",
    )
    return AR_REPLY


async def admin_ar_add_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    kw = context.user_data.pop("ar_keywords", "")
    reply_txt = (update.message.text or "").strip()
    if not reply_txt:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូលចម្លើយ៖")
        context.user_data["ar_keywords"] = kw
        return AR_REPLY
    if hasattr(db, "add_auto_reply"):
        db.add_auto_reply(kw, reply_txt)
    await update.message.reply_text(
        f"✅ បានរក្សាទុក Auto-Reply!\n🔑 <code>{kw}</code>\n💬 {reply_txt}",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🤖 ត្រឡប់ទៅ Auto-Reply", callback_data="admin:ar_menu", style="primary")]]
        ),
        parse_mode="HTML",
    )
    return ConversationHandler.END


async def auto_reply_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Auto-reply to customer free-text questions (Customer Support engine + legacy fallback)."""
    if not update.message or not update.message.text:
        return
    user = update.effective_user
    _record_user_safe(user)

    try:
        import support_module

        handled = await support_module.handle_customer_support(
            update,
            context,
            is_admin_fn=is_admin,
            admin_ids=list(ADMIN_IDS),
            admin_contact_url=ADMIN_CONTACT_URL,
            currency=CURRENCY,
        )
        if handled:
            return
    except Exception as exc:
        logger.warning("Customer support handler error (falling back): %s", exc)

    raw = update.message.text.strip()
    q_low = raw.lower()

    # 1) Check configured keyword auto-replies
    if hasattr(db, "get_auto_replies"):
        for ar in db.get_auto_replies():
            kws = [k.strip().lower() for k in ar["keywords"].replace("،", ",").split(",") if k.strip()]
            if any(k in q_low for k in kws):
                kb = InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton("🛍️ មើលទំនិញ", callback_data="shop:categories", style="success"),
                            InlineKeyboardButton("💬 ឆាតសួរ Admin", url=ADMIN_CONTACT_URL, style="primary"),
                        ]
                    ]
                )
                await update.message.reply_text(ar["reply"], reply_markup=kb, parse_mode="HTML")
                return

    # 2) Check matching products or categories
    products = db.get_all_products(active_only=True)
    tokens = [t for t in re.split(r"\s+", q_low) if len(t) >= 2]
    matches = [
        p
        for p in products
        if any(t in p["name"].lower() or t in p["category"].lower() for t in tokens)
    ]
    if matches:
        rows = []
        for p in matches[:6]:
            st = "" if p["stock"] > 0 else " (អស់)"
            style = "success" if p["stock"] > 0 else "danger"
            rows.append(
                [
                    InlineKeyboardButton(
                        f"{p['name']} • {fmt_price(p['price'])}{st}",
                        callback_data=f"shop:prod:{p['id']}",
                        style=style,
                    )
                ]
            )
        rows.append([InlineKeyboardButton("💬 ឆាតសួរ Admin បន្ថែម", url=ADMIN_CONTACT_URL, style="primary")])
        await update.message.reply_text(
            "🔎 <b>ទំនិញដែលត្រូវនឹងសំណួររបស់អ្នក៖</b>\nសូមចុចលើទំនិញខាងក្រោមដើម្បីមើលព័ត៌មានលម្អិត៖",
            reply_markup=InlineKeyboardMarkup(rows),
            parse_mode="HTML",
        )
        return

    # 3) Fallback: reply politely and forward question to Admin
    for admin_id in ADMIN_IDS:
        try:
            uname = f"@{user.username}" if user and user.username else (user.first_name if user else "Guest")
            await context.bot.send_message(
                chat_id=admin_id,
                text=f"📩 <b>សំណួរពីភ្ញៀវ</b> ({uname}):\n\n{raw}",
                parse_mode="HTML",
            )
        except Exception:
            pass

    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("💬 ឆាតសួរ Admin ផ្ទាល់", url=ADMIN_CONTACT_URL, style="primary"),
                InlineKeyboardButton("🛍️ មើលទំនិញ", callback_data="shop:categories", style="success"),
            ]
        ]
    )
    await update.message.reply_text(
        "🙏 សូមអរគុណសម្រាប់សាររបស់អ្នក!\n"
        "Bot បានបញ្ជូនសំណួរទៅកាន់ Admin រួចហើយ ឬអ្នកអាចចុចប៊ូតុងខាងក្រោមដើម្បីឆាតផ្ទាល់៖",
        reply_markup=kb,
    )



async def admin_set_stock_msg_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    new_msg = (update.message.text or "").strip()
    if not new_msg:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូលសារជូនដំណឹង៖")
        return SET_STOCK_MSG


async def admin_set_notice_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    current = (db.get_setting("shop_notice", "") or "").strip() or "(មិនទាន់មាន)"
    await send_or_edit(
        update,
        "📌 <b>ដាក់សារជូនដំណឹងលើទំព័រដើម (/start)</b>\n\n"
        f"បច្ចុប្បន្ន៖ <code>{current}</code>\n\n"
        "សូមវាយបញ្ចូល <b>សារជូនដំណឹង</b> (ឧ. <code>🔴 ហាងបិទសម្រាកថ្ងៃនេះ</code> ឬ <code>🆕 ទើបចូលស្តុក iPhone ថ្មី!</code>)៖",
        reply_markup=InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("🗑️ លុបសារលើទំព័រដើម", callback_data="admin:clear_notice", style="danger")],
                [InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:menu")],
            ]
        ),
    )
    return SET_SHOP_NOTICE


async def admin_set_notice_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.callback_query:
        await update.callback_query.answer()
        db.set_setting("shop_notice", "")
        await send_or_edit(
            update,
            "🗑️ បានលុបសារជូនដំណឹងលើទំព័រដើមរួចរាល់!",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🔧 ត្រឡប់ទៅផ្ទាំង Admin", callback_data="admin:menu", style="primary")]]
            ),
        )
        return ConversationHandler.END


    notice = (update.message.text or "").strip()
    db.set_setting("shop_notice", notice)
    await update.message.reply_text(
        f"✅ បានដាក់សារជូនដំណឹងលើទំព័រដើមរួចរាល់!\n\n📢 {notice}",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔧 ត្រឡប់ទៅផ្ទាំង Admin", callback_data="admin:menu", style="primary")]]
        ),
        parse_mode="HTML",
    )
    return ConversationHandler.END



async def admin_broadcast_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    user_ids = db.get_all_user_ids() if hasattr(db, "get_all_user_ids") else []
    await send_or_edit(
        update,
        "📢 <b>ផ្ញើសារជូនដំណឹងទៅភ្ញៀវទាំងអស់ (Broadcast)</b>\n"
        f"👥 ចំនួនភ្ញៀវក្នុងប្រព័ន្ធ៖ <b>{len(user_ids)}</b> នាក់\n\n"
        "សូមផ្ញើ <b>អក្សរ</b>, <b>រូបភាព</b>, ឬ <b>វីដេអូ</b> (អាចដាក់អក្សរ Caption ភ្ជាប់មកជាមួយ) ដែលអ្នកចង់ផ្ញើជូនភ្ញៀវ៖",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("❌ បោះបង់", callback_data="admin:menu", style="danger")]]
        ),
    )
    return BROADCAST_MSG


async def admin_broadcast_send(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    msg = update.message
    user_ids = db.get_all_user_ids() if hasattr(db, "get_all_user_ids") else []
    sent_ok = 0
    for uid in user_ids:
        try:
            if msg.photo:
                await context.bot.send_photo(
                    chat_id=uid,
                    photo=msg.photo[-1].file_id,
                    caption=msg.caption or "",
                    parse_mode="HTML",
                )
            elif msg.video:
                await context.bot.send_video(
                    chat_id=uid,
                    video=msg.video.file_id,
                    caption=msg.caption or "",
                    parse_mode="HTML",
                )
            elif msg.text:
                await context.bot.send_message(
                    chat_id=uid,
                    text=f"📢 <b>ដំណឹងពី {SHOP_NAME}</b>\n\n{msg.text}",
                    parse_mode="HTML",
                )
            else:
                continue
            sent_ok += 1
        except Exception:
            pass

    await msg.reply_text(
        f"✅ បានផ្ញើសារជូនដំណឹងទៅកាន់ភ្ញៀវចំនួន <b>{sent_ok}/{len(user_ids)}</b> នាក់រួចរាល់!",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔧 ត្រឡប់ទៅផ្ទាំង Admin", callback_data="admin:menu", style="primary")]]
        ),
        parse_mode="HTML",
    )
    return ConversationHandler.END

    db.set_setting("stock_limit_msg", new_msg)
    await update.message.reply_text(
        f"✅ បានរក្សាទុកសារជូនដំណឹងថ្មីរួចរាល់!\n\n<code>{new_msg}</code>",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔧 ត្រឡប់ទៅផ្ទាំង Admin", callback_data="admin:menu", style="primary")]]
        ),
        parse_mode="HTML",
    )
    return ConversationHandler.END



async def admin_set_banner_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    await send_or_edit(
        update,
        "🌟 <b>កំណត់ Banner ស្វាគមន៍ (/start)</b>\n\n"
        "សូមផ្ញើ <b>រូបភាព ឬ វីដេអូខ្លី (Video / GIF)</b> របស់ហាងអ្នកមកទីនេះ៖\n"
        "<i>(ឬវាយ /cancel ដើម្បីបោះបង់)</i>",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:menu")]]
        ),
    )
    return SET_BANNER


async def admin_set_banner_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    msg = update.message
    if msg.photo:
        file_id = msg.photo[-1].file_id
        banner_type = "photo"
    elif msg.video:
        file_id = msg.video.file_id
        banner_type = "video"
    elif msg.animation:
        file_id = msg.animation.file_id
        banner_type = "animation"
    else:
        await msg.reply_text("⚠️ សូមផ្ញើរូបភាព វីដេអូខ្លី ឬ GIF៖")
        return SET_BANNER
    db.set_setting("welcome_banner_file_id", file_id)
    db.set_setting("welcome_banner_type", banner_type)
    await msg.reply_text(
        "✅ បានរក្សាទុក Banner ស្វាគមន៍ដោយជោគជ័យ!",
        reply_markup=main_menu_keyboard(update.effective_user.id),
    )
    return ConversationHandler.END



# ---------------------------------------------------------------------------
# Free Resources Room (Links, Videos, Files, Photos)
# ---------------------------------------------------------------------------

_FREE_ICONS = {
    "link": "🔗",
    "video": "🎬",
    "document": "📄",
    "photo": "🖼️",
    "text": "📝",
    "bundle": "📦",
}


async def show_free_resources(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    items = db.get_free_resources()
    rows = [
        [
            InlineKeyboardButton(
                f"{_FREE_ICONS.get(r['res_type'], '📦')} {r['title']}",
                callback_data=f"free:view:{r['id']}",
                style="primary",
            )
        ]
        for r in items
    ]
    rows.append(
        [
            InlineKeyboardButton("🔄 Refresh", callback_data="shop:refresh_cats", style="success"),
            InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="menu:home"),
        ]
    )
    msg = (
        "📂 <b>ឯកសារ វីដេអូ និងតំណភ្ជាប់</b>\n"
        "សូមចុចលើមុខងារណាមួយខាងក្រោមដើម្បីមើល ឬទាញយក៖"
        if items
        else "📂 <b>ឯកសារ វីដេអូ និងតំណភ្ជាប់</b>\n\nមិនទាន់មានឯកសារ ឬ Link នៅឡើយទេ។"
    )
    await send_or_edit(update, msg, reply_markup=InlineKeyboardMarkup(rows))


async def show_free_resource_detail(
    update: Update, context: ContextTypes.DEFAULT_TYPE, res_id: int
) -> None:
    r = db.get_free_resource(res_id)
    back_kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="free:list")]]
    )
    if not r:
        await send_or_edit(update, "រកមិនឃើញទិន្នន័យនេះទេ។", reply_markup=back_kb)
        return

    caption = (r.get("description") or "").strip()

    query = update.callback_query
    chat = update.effective_chat
    if r["res_type"] in ("video", "document", "photo") and r.get("file_id") and chat:
        if query and query.message:
            await _safe_delete(query.message)
        if r["res_type"] == "video":
            sent = await chat.send_video(
                video=r["file_id"], caption=caption or None, reply_markup=back_kb, parse_mode="HTML"
            )
        elif r["res_type"] == "document":
            sent = await chat.send_document(
                document=r["file_id"], caption=caption or None, reply_markup=back_kb, parse_mode="HTML"
            )
        else:
            sent = await chat.send_photo(
                photo=r["file_id"], caption=caption or None, reply_markup=back_kb, parse_mode="HTML"
            )
        _LAST_BOT_MSG[chat.id] = sent.message_id
        return

    if r["res_type"] == "bundle" and r.get("url"):
        try:
            attachments = json.loads(r["url"])
        except Exception:
            attachments = []
        valid_items = [
            a
            for a in attachments
            if (a.get("type") == "link" and a.get("url"))
            or (a.get("type") in ("video", "document", "photo") and a.get("file_id"))
        ]
        if not valid_items:
            await send_or_edit(update, caption or "📭", reply_markup=back_kb)
            return

        if not chat:
            return
        if query and query.message:
            await _safe_delete(query.message)
        await _delete_extra_bot_msgs(update.get_bot(), chat.id)

        sent_ids: list[int] = []
        if caption:
            intro_sent = await chat.send_message(caption, parse_mode="HTML")
            sent_ids.append(intro_sent.message_id)
        total = len(valid_items)
        for idx, item in enumerate(valid_items):
            is_first = idx == 0
            is_last = idx == total - 1
            note = (item.get("note") or "").strip()

            if item["type"] == "link":
                msg_text = note or "👇"
                btn_lbl = "🔗 បើក Link / Download" if total == 1 else f"🔗 Link {idx + 1}"
                btn_rows = [[InlineKeyboardButton(btn_lbl, url=item["url"], style="success")]]
                if is_last:
                    btn_rows.append([InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="free:list")])
                sent = await chat.send_message(
                    msg_text,
                    reply_markup=InlineKeyboardMarkup(btn_rows),
                    parse_mode="HTML",
                )
            else:
                m_cap = note or None
                m_kb = back_kb if is_last else None
                if item["type"] == "video":
                    sent = await chat.send_video(
                        video=item["file_id"], caption=m_cap, reply_markup=m_kb, parse_mode="HTML"
                    )
                elif item["type"] == "document":
                    sent = await chat.send_document(
                        document=item["file_id"], caption=m_cap, reply_markup=m_kb, parse_mode="HTML"
                    )
                else:
                    sent = await chat.send_photo(
                        photo=item["file_id"], caption=m_cap, reply_markup=m_kb, parse_mode="HTML"
                    )
            sent_ids.append(sent.message_id)

        if sent_ids:
            _LAST_BOT_MSG[chat.id] = sent_ids[-1]
            _EXTRA_BOT_MSGS[chat.id] = sent_ids[:-1]
        return

    if r["res_type"] == "link" and r.get("url"):
        urls = [u.strip() for u in r["url"].splitlines() if u.strip()]
        btn_rows = []
        if len(urls) == 1:
            btn_rows.append(
                [InlineKeyboardButton("🔗 បើក Link / Download", url=urls[0], style="success")]
            )
        else:
            for i in range(0, len(urls), 2):
                pair = urls[i : i + 2]
                btn_rows.append(
                    [
                        InlineKeyboardButton(
                            f"🔗 Link {i + j + 1}", url=u, style="success"
                        )
                        for j, u in enumerate(pair)
                    ]
                )
        btn_rows.append([InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="free:list")])
        await send_or_edit(update, caption or "🔗", reply_markup=InlineKeyboardMarkup(btn_rows))
        return

    await send_or_edit(update, caption or "📝", reply_markup=back_kb)


async def show_admin_free_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    items = db.get_free_resources()
    rows = [
        [
            InlineKeyboardButton(
                "➕ បន្ថែម Link / Video / File / Photo",
                callback_data="admin:free_add",
                style="success",
            )
        ]
    ]
    for r in items:
        icon = _FREE_ICONS.get(r["res_type"], "📦")
        rows.append(
            [
                InlineKeyboardButton(
                    f"{icon} {r['title']}",
                    callback_data=f"admin:free_detail:{r['id']}",
                    style="primary",
                )
            ]
        )
    rows.append([InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:menu")])
    msg = (
        "📂 <b>គ្រប់គ្រងឯកសារ & Link</b>\n"
        "ចុច <b>➕ បន្ថែម</b> ដើម្បីដាក់ឯកសារថ្មី ឬចុចលើឈ្មោះណាមួយដើម្បី <b>កែ ឬ លុប</b>៖"
    )
    await send_or_edit(update, msg, reply_markup=InlineKeyboardMarkup(rows))


async def show_admin_free_detail(
    update: Update, context: ContextTypes.DEFAULT_TYPE, res_id: int, notice: str = ""
) -> None:
    r = db.get_free_resource(res_id)
    if not r:
        await show_admin_free_menu(update, context)
        return
    icon = _FREE_ICONS.get(r["res_type"], "📦")
    extra = r.get("url") or "<i>(ឯកសារ / វីដេអូ)</i>"
    desc_txt = r.get("description") or "<i>(មិនទាន់មាន)</i>"
    text = (
        f"{notice}"
        f"🎁 <b>កែសម្រួលបន្ទប់ Free</b>\n"
        f"📌 ចំណងជើង៖ <b>{r['title']}</b>\n"
        f"📂 ប្រភេទ៖ {icon} <b>{r['res_type']}</b>\n"
        f"🔗 ទិន្នន័យ៖ {extra}\n"
        f"📝 ខ្លឹមសារ៖ {desc_txt}\n\n"
        "សូមជ្រើសរើសមុខងារខាងក្រោម៖"
    )
    rows = [
        [
            InlineKeyboardButton(
                "✏️ កែចំណងជើង", callback_data=f"admin:free_edit_title:{res_id}", style="primary"
            ),
            InlineKeyboardButton(
                "📦 កែ Link / File / វីដេអូ",
                callback_data=f"admin:free_edit_content:{res_id}",
                style="primary",
            ),
        ],
        [
            InlineKeyboardButton(
                "📝 កែ / សរសេរខ្លឹមសារ",
                callback_data=f"admin:free_edit_desc:{res_id}",
                style="primary",
            )
        ],
    ]
    if r["res_type"] == "bundle":
        rows.append(
            [
                InlineKeyboardButton(
                    "🗂️ កែ Link / ខ្លឹមសារ ទី ១, ២, ៣...",
                    callback_data=f"admin:free_items:{res_id}",
                    style="primary",
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    "➕ បន្ថែម Link / File / Video ទៀត",
                    callback_data=f"admin:free_badd:{res_id}",
                    style="success",
                )
            ]
        )
    if r["res_type"] == "link":
        rows.append(
            [
                InlineKeyboardButton(
                    "➕ បន្ថែម Link ទៀត",
                    callback_data=f"admin:free_add_link:{res_id}",
                    style="success",
                )
            ]
        )
    rows.append([InlineKeyboardButton("🗑️ លុបចេញ", callback_data=f"admin:free_del:{res_id}", style="danger")])
    rows.append([InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:free_menu")])
    kb = InlineKeyboardMarkup(rows)
    if update.callback_query:
        await send_or_edit(update, text, reply_markup=kb)
    elif update.effective_chat:
        await _delete_prev_bot_msg(update.get_bot(), update.effective_chat.id)
        sent = await update.effective_chat.send_message(text, reply_markup=kb, parse_mode="HTML")
        _LAST_BOT_MSG[update.effective_chat.id] = sent.message_id


async def show_admin_free_items(
    update: Update, context: ContextTypes.DEFAULT_TYPE, res_id: int
) -> None:
    r = db.get_free_resource(res_id)
    if not r or r.get("res_type") != "bundle":
        await show_admin_free_detail(update, context, res_id)
        return
    try:
        items = json.loads(r.get("url") or "[]")
    except Exception:
        items = []
    rows = []
    for idx, it in enumerate(items):
        icon = _FREE_ICONS.get(it.get("type", ""), "📦")
        note = (it.get("note") or "").strip()
        preview = f" — {note[:18]}..." if len(note) > 18 else (f" — {note}" if note else "")
        rows.append(
            [
                InlineKeyboardButton(
                    f"{idx + 1}. {icon} {it.get('type', 'item').title()}{preview}",
                    callback_data=f"admin:free_item:{res_id}:{idx}",
                    style="primary",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                "➕ បន្ថែម Link / File / Video ទៀត",
                callback_data=f"admin:free_badd:{res_id}",
                style="success",
            )
        ]
    )
    rows.append([InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data=f"admin:free_detail:{res_id}")])
    msg = (
        f"🗂️ <b>បញ្ជីធាតុក្នុង {r['title']}</b>\n"
        "ចុចលើធាតុទី ១, ២, ៣... ដើម្បី <b>កែ Link / កែខ្លឹមសារ / លុប</b>៖"
        if items
        else f"🗂️ <b>{r['title']}</b>\n\nមិនមានធាតុនៅឡើយទេ។"
    )
    await send_or_edit(update, msg, reply_markup=InlineKeyboardMarkup(rows))


async def show_admin_free_item_detail(
    update: Update, context: ContextTypes.DEFAULT_TYPE, res_id: int, idx: int, notice: str = ""
) -> None:
    r = db.get_free_resource(res_id)
    if not r:
        await show_admin_free_menu(update, context)
        return
    try:
        items = json.loads(r.get("url") or "[]")
    except Exception:
        items = []
    if idx < 0 or idx >= len(items):
        await show_admin_free_items(update, context, res_id)
        return
    it = items[idx]
    icon = _FREE_ICONS.get(it.get("type", ""), "📦")
    val_txt = it.get("url") or "<i>(ឯកសារ / វីដេអូ)</i>"
    note_txt = it.get("note") or "<i>(មិនទាន់មាន)</i>"
    text = (
        f"{notice}"
        f"🗂️ <b>កែសម្រួលធាតុទី {idx + 1} ({r['title']})</b>\n"
        f"📂 ប្រភេទ៖ {icon} <b>{it.get('type')}</b>\n"
        f"🔗 ទិន្នន័យ៖ {val_txt}\n"
        f"📝 ខ្លឹមសារ៖ {note_txt}\n\n"
        "សូមជ្រើសរើសមុខងារខាងក្រោម៖"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    f"✏️ កែ Link/File ទី {idx + 1}",
                    callback_data=f"admin:free_iedit_val:{res_id}:{idx}",
                    style="primary",
                ),
                InlineKeyboardButton(
                    f"📝 កែខ្លឹមសារទី {idx + 1}",
                    callback_data=f"admin:free_iedit_note:{res_id}:{idx}",
                    style="primary",
                ),
            ],
            [
                InlineKeyboardButton(
                    f"🗑️ លុបធាតុទី {idx + 1}",
                    callback_data=f"admin:free_idel:{res_id}:{idx}",
                    style="danger",
                )
            ],
            [InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data=f"admin:free_items:{res_id}")],
        ]
    )
    if update.callback_query:
        await send_or_edit(update, text, reply_markup=kb)
    elif update.effective_chat:
        await _delete_prev_bot_msg(update.get_bot(), update.effective_chat.id)
        sent = await update.effective_chat.send_message(text, reply_markup=kb, parse_mode="HTML")
        _LAST_BOT_MSG[update.effective_chat.id] = sent.message_id


async def admin_free_badd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    res_id = int(query.data.split("admin:free_badd:", 1)[1])
    r = db.get_free_resource(res_id)
    if not r:
        await show_admin_free_menu(update, context)
        return ConversationHandler.END

    context.user_data["free_badd_id"] = res_id
    context.user_data.pop("free_badd_items", None)
    await send_or_edit(
        update,
        f"➕ <b>បន្ថែម Link / វីដេអូ / File ទៀតក្នុង៖ {r['title']}</b>\n\n"
        "សូមផ្ញើ <b>Link (https://...)</b>, <b>វីដេអូ</b>, <b>File</b>, ឬ <b>រូបភាព</b> មកទីនេះ៖",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data=f"admin:free_items:{res_id}")]]
        ),
    )
    return FREE_BADD_VAL


async def admin_free_badd_val(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    res_id = context.user_data.get("free_badd_id")
    if not res_id:
        return ConversationHandler.END

    msg = update.message
    new_items: list[dict] = []
    if msg.video:
        new_items.append({"type": "video", "file_id": msg.video.file_id, "note": ""})
        label = "🎬 វីដេអូ"
    elif msg.document:
        new_items.append({"type": "document", "file_id": msg.document.file_id, "note": ""})
        label = "📄 File"
    elif msg.photo:
        new_items.append({"type": "photo", "file_id": msg.photo[-1].file_id, "note": ""})
        label = "🖼️ រូបភាព"
    elif msg.animation:
        new_items.append({"type": "video", "file_id": msg.animation.file_id, "note": ""})
        label = "🎬 GIF/វីដេអូ"
    elif msg.text:
        urls = _extract_urls(msg.text.strip())
        if not urls:
            await msg.reply_text("⚠️ សូមផ្ញើ Link, វីដេអូ, File, ឬរូបភាព៖")
            return FREE_BADD_VAL
        for u in urls:
            new_items.append({"type": "link", "url": u, "note": ""})
        label = f"🔗 {len(urls)} Link"
    else:
        await msg.reply_text("⚠️ សូមផ្ញើ Link, វីដេអូ, File, ឬរូបភាព៖")
        return FREE_BADD_VAL

    context.user_data["free_badd_items"] = new_items
    await msg.reply_text(
        f"✅ បានទទួល {label}!\n\n"
        f"សូមសរសេរ <b>ព័ត៌មានសម្រាប់ {label} នេះ</b> (ឬចុច Skip)៖",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("⏭️ Skip (គ្មានព័ត៌មាន)", callback_data="admin:free_badd_skip", style="primary")]]
        ),
        parse_mode="HTML",
    )
    return FREE_BADD_NOTE


async def admin_free_badd_note(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    res_id = context.user_data.pop("free_badd_id", None)
    new_items = context.user_data.pop("free_badd_items", [])
    if update.callback_query:
        await update.callback_query.answer()
        note = ""
    else:
        note = (update.message.text or "").strip()

    if not res_id or not new_items:
        return ConversationHandler.END

    for it in new_items:
        it["note"] = note

    r = db.get_free_resource(res_id)
    if not r:
        return ConversationHandler.END

    try:
        existing = json.loads(r.get("url") or "[]")
    except Exception:
        existing = []
    combined = json.dumps(existing + new_items, ensure_ascii=False)
    if hasattr(db, "update_free_resource_content"):
        db.update_free_resource_content(res_id, "bundle", file_id=None, url=combined, description=r.get("description", ""))
    else:
        with db.get_conn() as conn:
            conn.execute("UPDATE free_resources SET url = ? WHERE id = ?", (combined, res_id))

    if update.callback_query:
        await show_admin_free_items(update, context, res_id)
    elif update.effective_chat:
        await _delete_prev_bot_msg(update.get_bot(), update.effective_chat.id)
        await show_admin_free_items(update, context, res_id)
    return ConversationHandler.END



async def admin_free_iedit_val_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    _, _, res_id_s, idx_s = query.data.split(":", 3)
    res_id, idx = int(res_id_s), int(idx_s)
    context.user_data["free_iedit"] = (res_id, idx)
    await send_or_edit(
        update,
        f"✏️ <b>កែ Link / វីដេអូ / File ទី {idx + 1}</b>\n\n"
        "សូមផ្ញើ <b>Link (https://...)</b>, <b>វីដេអូ</b>, <b>File</b>, ឬ <b>រូបភាព</b> ថ្មីមកទីនេះ៖",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data=f"admin:free_item:{res_id}:{idx}")]]
        ),
    )
    return FREE_IEDIT_VAL


async def admin_free_iedit_val_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    pair = context.user_data.get("free_iedit")
    if not pair:
        return ConversationHandler.END

    res_id, idx = pair
    r = db.get_free_resource(res_id)
    if not r:
        return ConversationHandler.END

    try:
        items = json.loads(r.get("url") or "[]")
    except Exception:
        items = []
    if idx < 0 or idx >= len(items):
        return ConversationHandler.END


    msg = update.message
    old_note = items[idx].get("note", "")
    if msg.video:
        items[idx] = {"type": "video", "file_id": msg.video.file_id, "note": old_note}
    elif msg.document:
        items[idx] = {"type": "document", "file_id": msg.document.file_id, "note": old_note}
    elif msg.photo:
        items[idx] = {"type": "photo", "file_id": msg.photo[-1].file_id, "note": old_note}
    elif msg.animation:
        items[idx] = {"type": "video", "file_id": msg.animation.file_id, "note": old_note}
    elif msg.text:
        urls = _extract_urls(msg.text.strip())
        if not urls:
            await msg.reply_text("⚠️ សូមផ្ញើ Link, វីដេអូ, File, ឬរូបភាព៖")
            return FREE_IEDIT_VAL
        items[idx] = {"type": "link", "url": urls[0], "note": old_note}
    else:
        await msg.reply_text("⚠️ សូមផ្ញើ Link, វីដេអូ, File, ឬរូបភាព៖")
        return FREE_IEDIT_VAL

    new_url = json.dumps(items, ensure_ascii=False)
    if hasattr(db, "update_free_resource_content"):
        db.update_free_resource_content(res_id, "bundle", file_id=None, url=new_url, description=r.get("description", ""))
    else:
        with db.get_conn() as conn:
            conn.execute("UPDATE free_resources SET url = ? WHERE id = ?", (new_url, res_id))
    context.user_data.pop("free_iedit", None)
    await show_admin_free_item_detail(update, context, res_id, idx, notice="✅ បានកែទិន្នន័យរួចរាល់!\n\n")
    return ConversationHandler.END



async def admin_free_iedit_note_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    _, _, res_id_s, idx_s = query.data.split(":", 3)
    res_id, idx = int(res_id_s), int(idx_s)
    context.user_data["free_iedit"] = (res_id, idx)
    await send_or_edit(
        update,
        f"📝 <b>កែខ្លឹមសារទី {idx + 1}</b>\n\nសូមវាយបញ្ចូល <b>ខ្លឹមសារថ្មី</b>៖",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data=f"admin:free_item:{res_id}:{idx}")]]
        ),
    )
    return FREE_IEDIT_NOTE


async def admin_free_iedit_note_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    pair = context.user_data.get("free_iedit")
    if not pair:
        return ConversationHandler.END

    res_id, idx = pair
    r = db.get_free_resource(res_id)
    if not r:
        return ConversationHandler.END

    try:
        items = json.loads(r.get("url") or "[]")
    except Exception:
        items = []
    if idx < 0 or idx >= len(items):
        return ConversationHandler.END


    items[idx]["note"] = (update.message.text or "").strip()
    new_url = json.dumps(items, ensure_ascii=False)
    if hasattr(db, "update_free_resource_content"):
        db.update_free_resource_content(res_id, "bundle", file_id=None, url=new_url, description=r.get("description", ""))
    else:
        with db.get_conn() as conn:
            conn.execute("UPDATE free_resources SET url = ? WHERE id = ?", (new_url, res_id))
    context.user_data.pop("free_iedit", None)
    await show_admin_free_item_detail(update, context, res_id, idx, notice="✅ បានកែខ្លឹមសាររួចរាល់!\n\n")
    return ConversationHandler.END



async def admin_free_edit_title_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    res_id = int(query.data.split("admin:free_edit_title:", 1)[1])
    r = db.get_free_resource(res_id)
    if not r:
        await show_admin_free_menu(update, context)
        return ConversationHandler.END

    context.user_data["free_edit_id"] = res_id
    await send_or_edit(
        update,
        f"✏️ <b>កែចំណងជើង៖ {r['title']}</b>\n\nសូមវាយបញ្ចូល <b>ចំណងជើងថ្មី</b>៖",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data=f"admin:free_detail:{res_id}")]]
        ),
    )
    return FREE_EDIT_TITLE


async def admin_free_edit_title_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    res_id = context.user_data.get("free_edit_id")
    if not res_id:
        return ConversationHandler.END

    new_title = update.message.text.strip()
    if not new_title:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូលចំណងជើងថ្មី៖")
        return FREE_EDIT_TITLE
    if hasattr(db, "update_free_resource_title"):
        db.update_free_resource_title(res_id, new_title)
    else:
        with db.get_conn() as conn:
            conn.execute("UPDATE free_resources SET title = ? WHERE id = ?", (new_title, res_id))
    context.user_data.pop("free_edit_id", None)
    await show_admin_free_detail(update, context, res_id, notice="✅ បានកែចំណងជើងរួចរាល់!\n\n")
    return ConversationHandler.END



async def admin_free_edit_content_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    res_id = int(query.data.split("admin:free_edit_content:", 1)[1])
    r = db.get_free_resource(res_id)
    if not r:
        await show_admin_free_menu(update, context)
        return ConversationHandler.END

    context.user_data["free_edit_id"] = res_id
    await send_or_edit(
        update,
        f"📦 <b>កែទិន្នន័យ៖ {r['title']}</b>\n\n"
        "សូមផ្ញើ <b>Link (https://...)</b>, <b>វីដេអូ</b>, <b>File</b>, <b>រូបភាព</b>, ឬ <b>អក្សរ</b> ថ្មីមកទីនេះ៖",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data=f"admin:free_detail:{res_id}")]]
        ),
    )
    return FREE_EDIT_CONTENT


_URL_PATTERN = re.compile(
    r"(?:https?://|www\.|(?:t\.me|mega\.nz|drive\.google\.com|mediafire\.com|youtu\.be|youtube\.com|bit\.ly)/)\S+",
    re.IGNORECASE,
)


def _extract_urls(txt: str) -> list[str]:
    found: list[str] = []
    for raw in _URL_PATTERN.findall(txt):
        u = raw.rstrip(".,;)>]}")
        if not u.lower().startswith(("http://", "https://")):
            u = f"https://{u}"
        found.append(u)
    return found


def _parse_free_text(txt: str) -> tuple[str, str | None, str]:
    urls = _extract_urls(txt)
    if urls:
        desc_text = _URL_PATTERN.sub("", txt).strip()
        desc_lines = [line.strip() for line in desc_text.splitlines() if line.strip()]
        return "link", "\n".join(urls), "\n".join(desc_lines)
    return "text", None, txt


async def admin_free_edit_desc_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    res_id = int(query.data.split("admin:free_edit_desc:", 1)[1])
    r = db.get_free_resource(res_id)
    if not r:
        await show_admin_free_menu(update, context)
        return ConversationHandler.END

    context.user_data["free_edit_id"] = res_id
    await send_or_edit(
        update,
        f"📝 <b>សរសេរ / កែខ្លឹមសារ៖ {r['title']}</b>\n\n"
        "សូមវាយបញ្ចូល <b>ព័ត៌មាន ឬការណែនាំ</b> ដែលអ្នកចង់បង្ហាញដល់ភ្ញៀវ (ឧទាហរណ៍៖ Password, របៀបប្រើ...)៖",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data=f"admin:free_detail:{res_id}")]]
        ),
    )
    return FREE_EDIT_DESC


async def admin_free_edit_desc_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    res_id = context.user_data.get("free_edit_id")
    if not res_id:
        return ConversationHandler.END

    desc = (update.message.text or "").strip()
    with db.get_conn() as conn:
        conn.execute("UPDATE free_resources SET description = ? WHERE id = ?", (desc, res_id))
    context.user_data.pop("free_edit_id", None)
    await show_admin_free_detail(update, context, res_id, notice="✅ បានរក្សាទុកខ្លឹមសាររួចរាល់!\n\n")
    return ConversationHandler.END



async def admin_free_add_link_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    res_id = int(query.data.split("admin:free_add_link:", 1)[1])
    r = db.get_free_resource(res_id)
    if not r:
        await show_admin_free_menu(update, context)
        return ConversationHandler.END

    context.user_data["free_edit_id"] = res_id
    await send_or_edit(
        update,
        f"🔗 <b>បន្ថែម Link ទៀតក្នុង៖ {r['title']}</b>\n\n"
        "សូមផ្ញើ Link ថ្មី (https://...) មកទីនេះ (អាចផ្ញើច្រើន Link ក្នុងសារតែមួយក៏បាន)៖",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data=f"admin:free_detail:{res_id}")]]
        ),
    )
    return FREE_ADD_LINK


async def admin_free_add_link_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    res_id = context.user_data.get("free_edit_id")
    if not res_id:
        return ConversationHandler.END

    txt = (update.message.text or "").strip()
    new_urls = _extract_urls(txt)
    if not new_urls:
        await update.message.reply_text("⚠️ សូមផ្ញើ Link (ឧ. https://..., t.me/..., drive.google.com/...) ៖")
        return FREE_ADD_LINK
    r = db.get_free_resource(res_id)
    existing = [u.strip() for u in (r.get("url") or "").splitlines() if u.strip()] if r else []
    combined = "\n".join(existing + new_urls)
    if hasattr(db, "update_free_resource_content"):
        db.update_free_resource_content(res_id, "link", file_id=None, url=combined, description="")
    else:
        with db.get_conn() as conn:
            conn.execute(
                "UPDATE free_resources SET res_type = ?, file_id = ?, url = ?, description = ? WHERE id = ?",
                ("link", None, combined, "", res_id),
            )
    context.user_data.pop("free_edit_id", None)
    await show_admin_free_detail(update, context, res_id, notice="✅ បានបន្ថែម Link ថ្មីរួចរាល់!\n\n")
    return ConversationHandler.END



async def admin_free_edit_content_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    res_id = context.user_data.get("free_edit_id")
    if not res_id:
        return ConversationHandler.END

    msg = update.message
    caption = (msg.caption or "").strip()
    file_id = None
    url = None
    description = caption

    if msg.video:
        res_type, file_id = "video", msg.video.file_id
    elif msg.document:
        res_type, file_id = "document", msg.document.file_id
    elif msg.photo:
        res_type, file_id = "photo", msg.photo[-1].file_id
    elif msg.animation:
        res_type, file_id = "video", msg.animation.file_id
    elif msg.text:
        res_type, url, description = _parse_free_text(msg.text.strip())
    else:
        await msg.reply_text("⚠️ សូមផ្ញើ Link, វីដេអូ, File, រូបភាព, ឬអក្សរ៖")
        return FREE_EDIT_CONTENT

    if hasattr(db, "update_free_resource_content"):
        db.update_free_resource_content(res_id, res_type, file_id=file_id, url=url, description=description)
    else:
        with db.get_conn() as conn:
            conn.execute(
                "UPDATE free_resources SET res_type = ?, file_id = ?, url = ?, description = ? WHERE id = ?",
                (res_type, file_id, url, description, res_id),
            )
    context.user_data.pop("free_edit_id", None)
    await show_admin_free_detail(update, context, res_id, notice="✅ បានកែទិន្នន័យរួចរាល់!\n\n")
    return ConversationHandler.END



async def admin_free_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    context.user_data.pop("free_title", None)
    context.user_data.pop("free_desc", None)
    context.user_data.pop("free_pending_count", None)
    context.user_data["free_attachments"] = []
    await send_or_edit(
        update,
        "🎁 <b>បន្ថែមទិន្នន័យចូលបន្ទប់ Free</b>\n\n"
        "សូមវាយបញ្ចូល <b>ចំណងជើង</b> (ឧទាហរណ៍៖ <code>Silver Pro</code> ឬ <code>Unlocktool</code>)៖",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:free_menu")]]
        ),
    )
    return FREE_TITLE


async def admin_free_add_title(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    title = update.message.text.strip()
    if not title:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូលចំណងជើង៖")
        return FREE_TITLE
    context.user_data["free_title"] = title
    await update.message.reply_text(
        f"📌 ចំណងជើង៖ <b>{title}</b>\n\n"
        "📝 សូមសរសេរ <b>ខ្លឹមសារ / ព័ត៌មានណែនាំ</b> (ឧ. របៀបប្រើ, Password...)\n"
        "<i>(ឬចុច Skip បើមិនចង់ដាក់)</i>",
        reply_markup=InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("⏭️ Skip (រំលង)", callback_data="admin:free_skip_desc", style="primary")],
                [InlineKeyboardButton("❌ បោះបង់", callback_data="admin:free_menu", style="danger")],
            ]
        ),
        parse_mode="HTML",
    )
    return FREE_DESC


async def admin_free_add_desc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.callback_query:
        await update.callback_query.answer()
        context.user_data["free_desc"] = ""
    else:
        context.user_data["free_desc"] = (update.message.text or "").strip()

    title = context.user_data.get("free_title", "")
    prompt = (
        f"📌 ចំណងជើង៖ <b>{title}</b>\n\n"
        "<b>(ជំហាន ១)</b> សូមផ្ញើ <b>Link</b>, <b>វីដេអូ</b>, <b>File</b>, ឬ <b>រូបភាព</b> ទី ១ មកទីនេះ៖"
    )
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("⏭️ Skip (រំលង & រក្សាទុក)", callback_data="admin:free_save", style="primary")],
            [InlineKeyboardButton("❌ បោះបង់", callback_data="admin:free_menu", style="danger")],
        ]
    )
    if update.callback_query:
        await send_or_edit(update, prompt, reply_markup=kb)
    else:
        await update.message.reply_text(prompt, reply_markup=kb, parse_mode="HTML")
    return FREE_CONTENT


def _free_after_info_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("➕ Continue (បន្ថែម Link / File / Video ទៀត)", callback_data="admin:free_more", style="primary")],
            [InlineKeyboardButton("✅ Save (រក្សាទុក)", callback_data="admin:free_save", style="success")],
            [InlineKeyboardButton("❌ បោះបង់", callback_data="admin:free_menu", style="danger")],
        ]
    )


async def admin_free_add_content(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    msg = update.message
    attachments = context.user_data.setdefault("free_attachments", [])
    added_count = 0

    if msg.video:
        attachments.append({"type": "video", "file_id": msg.video.file_id, "note": ""})
        added_count = 1
        label = "🎬 វីដេអូ"
    elif msg.document:
        attachments.append({"type": "document", "file_id": msg.document.file_id, "note": ""})
        added_count = 1
        label = "📄 File"
    elif msg.photo:
        attachments.append({"type": "photo", "file_id": msg.photo[-1].file_id, "note": ""})
        added_count = 1
        label = "🖼️ រូបភាព"
    elif msg.animation:
        attachments.append({"type": "video", "file_id": msg.animation.file_id, "note": ""})
        added_count = 1
        label = "🎬 GIF/វីដេអូ"
    elif msg.text:
        urls = _extract_urls(msg.text.strip())
        if urls:
            for u in urls:
                attachments.append({"type": "link", "url": u, "note": ""})
            added_count = len(urls)
            label = f"🔗 {len(urls)} Link"
        else:
            existing_desc = context.user_data.get("free_desc", "")
            context.user_data["free_desc"] = (
                f"{existing_desc}\n{msg.text.strip()}".strip() if existing_desc else msg.text.strip()
            )
            await msg.reply_text(
                "✅ បានរក្សាទុកខ្លឹមសារ! តើអ្នកចង់បន្ត ឬ Save?",
                reply_markup=_free_after_info_kb(),
            )
            return FREE_CONTENT
    else:
        await msg.reply_text(
            "⚠️ សូមផ្ញើ Link, វីដេអូ, File, ឬរូបភាព៖",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("❌ បោះបង់", callback_data="admin:free_menu", style="danger")]]
            ),
        )
        return FREE_CONTENT

    context.user_data["free_pending_count"] = added_count
    idx = len(attachments)
    await msg.reply_text(
        f"✅ បានទទួល {label} (ធាតុទី {idx})!\n\n"
        f"<b>(ជំហាន ២)</b> សូមសរសេរ <b>ព័ត៌មានសម្រាប់ {label} នេះ</b> (ឧ. Password, របៀបប្រើ...)\n"
        "<i>(ឬចុច Skip បើមិនចង់សរសេរ)</i>",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("⏭️ Skip (គ្មានព័ត៌មាន)", callback_data="admin:free_skip_item_info", style="primary")]]
        ),
        parse_mode="HTML",
    )
    return FREE_ITEM_INFO


async def admin_free_item_info_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    attachments = context.user_data.get("free_attachments", [])
    count = context.user_data.pop("free_pending_count", 1)
    if update.callback_query:
        await update.callback_query.answer()
        note = ""
    else:
        note = (update.message.text or "").strip()

    if note and attachments:
        for i in range(max(0, len(attachments) - count), len(attachments)):
            attachments[i]["note"] = note

    summary_text = (
        f"✅ បានរៀបចំធាតុទី <b>{len(attachments)}</b> រួចរាល់!\n\n"
        "តើអ្នកចង់ <b>Continue</b> បន្ថែម Link/File/Video ទៀត ឬចុច <b>Save</b>?"
    )
    if update.callback_query:
        await send_or_edit(update, summary_text, reply_markup=_free_after_info_kb())
    else:
        await update.message.reply_text(
            summary_text, reply_markup=_free_after_info_kb(), parse_mode="HTML"
        )
    return FREE_CONTENT


async def admin_free_more_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    attachments = context.user_data.get("free_attachments", [])
    next_num = len(attachments) + 1
    await send_or_edit(
        update,
        f"➕ <b>បន្ថែមធាតុទី {next_num}</b>\n\n"
        f"សូមផ្ញើ <b>Link {next_num}</b>, <b>វីដេអូ</b>, <b>File</b>, ឬ <b>រូបភាព</b> មកទីនេះ៖",
        reply_markup=InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("⏭️ Skip (រំលង & រក្សាទុក)", callback_data="admin:free_save", style="primary")],
                [InlineKeyboardButton("✅ Save (រក្សាទុក)", callback_data="admin:free_save", style="success")],
                [InlineKeyboardButton("❌ បោះបង់", callback_data="admin:free_menu", style="danger")],
            ]
        ),
    )
    return FREE_CONTENT


async def admin_free_save_bundle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    title = context.user_data.pop("free_title", "ឯកសារ")
    desc = context.user_data.pop("free_desc", "")
    attachments = context.user_data.pop("free_attachments", [])
    context.user_data.pop("free_pending_count", None)

    if not attachments:
        db.add_free_resource(title, "text", description=desc)
    else:
        db.add_free_resource(
            title,
            "bundle",
            url=json.dumps(attachments, ensure_ascii=False),
            description=desc,
        )

    await send_or_edit(
        update,
        f"✅ បានរក្សាទុក <b>{title}</b> ({len(attachments)} ធាតុ) ចូលបន្ទប់ Free រួចរាល់!",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🎁 ត្រឡប់ទៅបន្ទប់ Free", callback_data="admin:free_menu", style="success")]]
        ),
    )
    return ConversationHandler.END



async def admin_free_back(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    context.user_data.pop("free_title", None)
    await show_admin_free_menu(update, context)
    return ConversationHandler.END



async def admin_set_qr_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    await send_or_edit(
        update,
        "🖼️ <b>កំណត់រូបភាព QR ធនាគារ / KHQR</b>\n\n"
        "សូមផ្ញើ <b>រូបភាព QR Code</b> របស់អ្នកមកទីនេះ៖\n"
        "<i>(ឬវាយ /cancel ដើម្បីបោះបង់)</i>",
    )
    return SET_QR


async def admin_set_qr_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    file_id = update.message.photo[-1].file_id
    db.set_setting("payment_qr_file_id", file_id)
    await update.message.reply_text(
        "✅ បានរក្សាទុករូបភាព QR ធនាគារដោយជោគជ័យ!",
        reply_markup=main_menu_keyboard(update.effective_user.id),
    )
    return ConversationHandler.END



async def admin_set_pay_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    current = get_payment_info()
    await send_or_edit(
        update,
        "🏦 <b>កែព័ត៌មានលេខគណនីធនាគារ</b>\n\n"
        f"បច្ចុប្បន្ន៖ <code>{current}</code>\n\n"
        "សូមវាយបញ្ចូលលេខគណនីថ្មី (ឧទាហរណ៍៖ <code>ABA: 012 345 678 (Sok Dara)</code>)៖\n"
        "<i>(ឬវាយ /cancel ដើម្បីបោះបង់)</i>",
    )
    return SET_PAY_INFO


async def admin_set_pay_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    new_info = update.message.text.strip()
    db.set_setting("payment_info", new_info)
    await update.message.reply_text(
        f"✅ បានប្តូរព័ត៌មានទូទាត់ប្រាក់ទៅជា៖\n{new_info}",
        reply_markup=main_menu_keyboard(update.effective_user.id),
    )
    return ConversationHandler.END



async def show_admin_products(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    categories = db.get_brands()
    context.user_data["admin_list_cats"] = categories
    rows = []
    for i in range(0, len(categories), 2):
        pair = categories[i : i + 2]
        rows.append(
            [
                InlineKeyboardButton(
                    cat,
                    callback_data=f"admin:list_cat:{categories.index(cat)}",
                    style="primary",
                )
                for cat in pair
            ]
        )
    if categories:
        rows.append(
            [
                InlineKeyboardButton("✏️ កែ / 🗑️ លុបម៉ាក", callback_data="admin:manage_brands", style="primary"),
                InlineKeyboardButton("🧹 លុបទំនិញស្ទួន", callback_data="admin:dedup_prods", style="danger"),
            ]
        )
    rows.append([InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:menu")])
    msg = (
        "📋 <b>គ្រប់គ្រងទំនិញ</b>\nសូមជ្រើសរើស <b>ម៉ាក / ប្រភេទទំនិញ</b> ដើម្បីចូលកែឬលុបម៉ូដែល៖"
        if categories
        else "មិនមានម៉ាក ឬទំនិញទេ។"
    )
    await send_or_edit(update, msg, reply_markup=InlineKeyboardMarkup(rows))


async def show_admin_category_products(
    update: Update, context: ContextTypes.DEFAULT_TYPE, category: str
) -> None:
    context.user_data["admin_last_cat"] = category
    products = db.get_products_by_category(category)
    rows = []
    for p in products:
        btn_style = "success" if p["stock"] > 0 else "danger"
        rows.append(
            [
                InlineKeyboardButton(
                    f"{p['name']} • {fmt_price(p['price'])} (ស្តុក: {p['stock']})",
                    callback_data=f"admin:prod_detail:{p['id']}",
                    style=btn_style,
                )
            ]
        )
    rows.append(
        [InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ (ជ្រើសម៉ាក)", callback_data="admin:list_prod", style="primary")]
    )
    msg = (
        f"📁 <b>ម៉ាក៖ {category}</b>\n"
        "ចុចលើឈ្មោះម៉ូដែលណាមួយ ដើម្បី <b>កែតម្លៃ / ស្តុក / រូបភាព / ឈ្មោះ / លុប</b>៖"
        if products
        else f"📁 <b>ម៉ាក៖ {category}</b>\n\nមិនទាន់មានម៉ូដែលនៅក្នុងម៉ាកនេះទេ។"
    )
    await send_or_edit(update, msg, reply_markup=InlineKeyboardMarkup(rows))


def _update_product_field(prod_id: int, field: str, value: object) -> None:
    if hasattr(db, "update_product_field"):
        db.update_product_field(prod_id, field, value)
        return
    with db.get_conn() as conn:
        conn.execute(f"UPDATE products SET {field} = ? WHERE id = ?", (value, prod_id))


async def show_admin_product_detail(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    prod_id: int,
    notice: str = "",
) -> None:
    p = db.get_product(prod_id)
    if not p:
        await send_or_edit(
            update,
            "រកមិនឃើញទំនិញនេះទេ។",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:list_prod")]]
            ),
        )
        return

    context.user_data["admin_last_cat"] = p["category"]
    photo_status = "មានរូបភាព ✅" if p.get("image_file_id") else "មិនទាន់មាន ❌"
    desc = html.escape(str(p.get("description"))) if p.get("description") else "<i>(ទទេ)</i>"
    text = (
        f"{notice}"
        f"📱 <b>កែសម្រួលទំនិញ៖ {html.escape(str(p['name']))}</b>\n"
        f"🏷️ ម៉ាក៖ <b>{html.escape(str(p['category']))}</b>\n"
        f"💵 តម្លៃ៖ <b>{fmt_price(p['price'])}</b>\n"
        f"📦 ស្តុក៖ <b>{p['stock']}</b>\n"
        f"🖼️ រូបភាព៖ <b>{photo_status}</b>\n"
        f"📝 ការពិពណ៌នា៖ {desc}\n\n"
        "សូមជ្រើសរើសផ្នែកដែលអ្នកចង់កែខាងក្រោម៖"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✏️ កែឈ្មោះ", callback_data=f"admin:edit_field:{prod_id}:name", style="primary"),
                InlineKeyboardButton("💵 កែតម្លៃ", callback_data=f"admin:edit_field:{prod_id}:price", style="primary"),
            ],
            [
                InlineKeyboardButton("📦 កែស្តុក", callback_data=f"admin:edit_field:{prod_id}:stock", style="primary"),
                InlineKeyboardButton(
                    "🖼️ កែរូបភាព", callback_data=f"admin:edit_field:{prod_id}:image_file_id", style="primary"
                ),
            ],
            [
                InlineKeyboardButton(
                    "📝 កែការពិពណ៌នា", callback_data=f"admin:edit_field:{prod_id}:description", style="primary"
                ),
                InlineKeyboardButton("🗑️ លុបទំនិញ", callback_data=f"admin:del_prod:{prod_id}", style="danger"),
            ],
            [InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:list_cat_back")],
        ]
    )
    if update.callback_query:
        await send_or_edit(update, text, reply_markup=kb)
    elif update.message:
        await update.message.reply_text(text, reply_markup=kb, parse_mode="HTML")


async def admin_edit_field_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END


    data = query.data
    if data.startswith("admin:edit_stock:"):
        prod_id = int(data.split("admin:edit_stock:", 1)[1])
        field = "stock"
    else:
        _, _, prod_id_str, field = data.split(":", 3)
        prod_id = int(prod_id_str)

    p = db.get_product(prod_id)
    if not p:
        await send_or_edit(update, "រកមិនឃើញទំនិញនេះទេ។")
        return ConversationHandler.END


    context.user_data["edit_prod_id"] = prod_id
    context.user_data["edit_prod_field"] = field
    back_kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data=f"admin:prod_detail:{prod_id}")]]
    )

    if field == "image_file_id":
        await send_or_edit(
            update,
            f"🖼️ <b>កែរូបភាព៖ {p['name']}</b>\n\n"
            "សូមផ្ញើ <b>រូបភាពថ្មី</b> មកទីនេះ៖",
            reply_markup=back_kb,
        )
        return EDIT_PROD_PHOTO

    prompts = {
        "name": (
            f"✏️ <b>កែឈ្មោះទំនិញ៖ {p['name']}</b>\n\n"
            "សូមវាយបញ្ចូល <b>ឈ្មោះថ្មី</b>៖"
        ),
        "price": (
            f"💵 <b>កែតម្លៃ៖ {p['name']}</b>\n"
            f"តម្លៃបច្ចុប្បន្ន៖ <b>{fmt_price(p['price'])}</b>\n\n"
            "សូមវាយបញ្ចូល <b>តម្លៃថ្មី</b> (ជាលេខ ឧទាហរណ៍៖ <code>150</code> ឬ <code>99.5</code>)៖"
        ),
        "stock": (
            f"📦 <b>កែចំនួនស្តុក៖ {p['name']}</b>\n"
            f"ស្តុកបច្ចុប្បន្ន៖ <b>{p['stock']}</b>\n\n"
            "សូមវាយបញ្ចូល <b>ចំនួនស្តុកថ្មី</b> (ជាលេខគត់ ឧទាហរណ៍៖ <code>10</code>)៖"
        ),
        "description": (
            f"📝 <b>កែការពិពណ៌នា៖ {p['name']}</b>\n"
            f"បច្ចុប្បន្ន៖ {p.get('description') or '(ទទេ)'}\n\n"
            "សូមវាយបញ្ចូល <b>ការពិពណ៌នាថ្មី</b>៖"
        ),
    }
    await send_or_edit(update, prompts.get(field, "សូមវាយបញ្ចូលតម្លៃថ្មី៖"), reply_markup=back_kb)
    return EDIT_PROD_TEXT


async def admin_edit_field_save_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    prod_id = context.user_data.get("edit_prod_id")
    field = context.user_data.get("edit_prod_field")
    if not prod_id or not field:
        return ConversationHandler.END


    raw = update.message.text.strip()
    back_kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data=f"admin:prod_detail:{prod_id}")]]
    )

    if field == "stock":
        try:
            value: object = int(raw)
            if value < 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text(
                "⚠️ សូមវាយបញ្ចូលចំនួនស្តុកជាលេខគត់ (ឧទាហរណ៍៖ 10)៖",
                reply_markup=back_kb,
            )
            return EDIT_PROD_TEXT
    elif field == "price":
        try:
            value = float(raw)
            if value < 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text(
                "⚠️ សូមវាយបញ្ចូលតម្លៃជាលេខ (ឧទាហរណ៍៖ 150 ឬ 99.5)៖",
                reply_markup=back_kb,
            )
            return EDIT_PROD_TEXT
    else:
        if not raw:
            await update.message.reply_text("⚠️ សូមវាយបញ្ចូលអក្សរ៖", reply_markup=back_kb)
            return EDIT_PROD_TEXT
        value = raw

    _update_product_field(prod_id, field, value)
    context.user_data.pop("edit_prod_id", None)
    context.user_data.pop("edit_prod_field", None)
    await show_admin_product_detail(
        update, context, prod_id, notice="✅ បានរក្សាទុកការកែប្រែរួចរាល់!\n\n"
    )
    return ConversationHandler.END



async def admin_edit_field_save_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    prod_id = context.user_data.pop("edit_prod_id", None)
    context.user_data.pop("edit_prod_field", None)
    if not prod_id:
        return ConversationHandler.END


    file_id = update.message.photo[-1].file_id
    _update_product_field(prod_id, "image_file_id", file_id)
    await show_admin_product_detail(
        update, context, prod_id, notice="✅ បានប្តូររូបភាពរួចរាល់!\n\n"
    )
    return ConversationHandler.END



async def admin_edit_back_to_prod(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    prod_id = int(query.data.split("admin:prod_detail:", 1)[1])
    context.user_data.pop("edit_prod_id", None)
    context.user_data.pop("edit_prod_field", None)
    await show_admin_product_detail(update, context, prod_id)
    return ConversationHandler.END



def _fmt_admin_order_status(status: str) -> str:
    st = str(status or "").strip().lower()
    mapping = {
        "pending": "⏳ Pending",
        "processing": "⚙️ Processing",
        "confirmed": "✅ Approved",
        "approved": "✅ Approved",
        "completed": "🎉 Completed",
        "cancelled": "❌ Rejected",
        "rejected": "❌ Rejected",
        "refunded": "💸 Refunded",
        "delivery_failed": "⚠️ Delivery Failed",
    }
    return mapping.get(st, status)


async def show_admin_orders(
    update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0
) -> None:
    if not is_admin(update.effective_user.id):
        return
    if hasattr(db, "_READ_CACHE"):
        db._READ_CACHE.clear()
    import buy_rent_db as brdb

    unified: list[dict] = []
    for bo in brdb.list_br_orders(None, limit=40):
        dur = f" ({bo['rental_duration']})" if bo.get("rental_duration") else ""
        unified.append(
            {
                "kind": "br",
                "id": int(bo["id"]),
                "code": str(bo["order_code"]),
                "user_id": int(bo["user_id"]),
                "name": str(bo["tool_name"]),
                "type_lbl": f"{bo['order_type']}{dur}",
                "amount": float(bo["amount_paid"]),
                "date": str(bo["created_at"]),
                "status": str(bo["status"]),
            }
        )
    for o in db.get_recent_orders(40):
        full_o = db.get_order(o["id"]) if hasattr(db, "get_order") else None
        items = (full_o or {}).get("items", [])
        pname = ", ".join(f"{it.get('product_name', 'Item')} x{it.get('quantity', 1)}" for it in items) or "Shop Order"
        addr = str(o.get("address", ""))
        otype = "RENT" if addr.startswith("tool:") else "BUY (Auto/Shop)"
        unified.append(
            {
                "kind": "shop",
                "id": int(o["id"]),
                "code": str(o["id"]),
                "user_id": int(o["user_id"]),
                "name": pname,
                "type_lbl": otype,
                "amount": float(o["total_amount"]),
                "date": str(o["created_at"]),
                "status": str(o["status"]),
            }
        )

    unified.sort(key=lambda x: x["date"], reverse=True)
    per_page = 10
    total = len(unified)
    max_page = max(0, (total - 1) // per_page)
    page = max(0, min(int(page), max_page))
    latest = unified[page * per_page : (page + 1) * per_page]

    context.user_data["admin_orders_page"] = page
    context.user_data["br_ord_back_cb"] = f"admin:orders:{page}"

    rows = [[InlineKeyboardButton("🔄 Refresh Orders", callback_data=f"admin:orders:{page}", style="success")]]
    lines = [f"🧾 <b>ការកម្ម៉ង់ថ្មីៗទាំងអស់ ({len(latest)}/{total} • ទំព័រ {page + 1}/{max_page + 1})</b>\n"]
    start_num = page * per_page + 1
    for idx, item in enumerate(latest, start_num):
        st_lbl = _fmt_admin_order_status(item["status"])
        lines.append(
            f"{idx}. <b>#{html.escape(item['code'])}</b> | User: <code>{item['user_id']}</code>\n"
            f"   🛠️ {html.escape(item['name'][:45])} • <b>{html.escape(item['type_lbl'])}</b>\n"
            f"   💵 <b>{fmt_price(item['amount'])}</b> • {st_lbl} • <code>{html.escape(item['date'])}</code>"
        )
        cb = (
            f"br_adm:ord_view:{item['id']}:adm:{page}"
            if item["kind"] == "br"
            else f"admin:ord_detail:{item['id']}:{page}"
        )
        rows.append(
            [
                InlineKeyboardButton(
                    f"👁️ View Order #{item['code']} ({st_lbl})",
                    callback_data=cb,
                    style="primary",
                )
            ]
        )
    if not latest:
        lines.append("មិនទាន់មានការកម្ម៉ង់នៅឡើយទេ។")
    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("⬅️ មុន", callback_data=f"admin:orders:{page - 1}"))
    if page < max_page:
        nav_row.append(InlineKeyboardButton("➡️ បន្ទាប់", callback_data=f"admin:orders:{page + 1}"))
    if nav_row:
        rows.append(nav_row)
    rows.append([InlineKeyboardButton("🗑️ លុបការកម្ម៉ង់ចាស់ (Clear Orders)", callback_data="admin:clear_orders_menu", style="danger")])
    rows.append([InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:menu", style="danger")])
    await send_or_edit(update, "\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))


async def show_admin_legacy_order_detail(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    order_id: int,
    page: int | None = None,
) -> None:
    if not is_admin(update.effective_user.id):
        return
    pg = int(page if page is not None else context.user_data.get("admin_orders_page", 0))
    context.user_data["admin_orders_page"] = pg
    back_cb = f"admin:orders:{pg}"
    o = db.get_order(order_id)
    if not o:
        await send_or_edit(
            update,
            "⚠️ រកមិនឃើញ Order នេះទេ។",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data=back_cb)]]),
        )
        return
    items = o.get("items") or []
    items_txt = "\n".join(
        f"• {html.escape(str(it.get('product_name', 'Item')))} x{it.get('quantity', 1)} ({fmt_price(float(it.get('unit_price', 0)))})"
        for it in items
    ) or "• Shop Order"
    st_lbl = _fmt_admin_order_status(o["status"])
    txt = (
        f"📦 <b>Order #{o['id']}</b>\n"
        f"👤 Customer: {html.escape(str(o.get('customer_name') or o['user_id']))} (User ID: <code>{o['user_id']}</code>)\n"
        f"💵 Total: <b>{fmt_price(float(o['total_amount']))}</b>\n"
        f"📊 Status: <b>{st_lbl}</b>\n"
        f"🕒 Date: <code>{html.escape(str(o['created_at']))}</code>\n\n"
        f"🛒 <b>Items:</b>\n{items_txt}"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Approved", callback_data=f"admin:ord_status:{order_id}:confirmed", style="success"),
                InlineKeyboardButton("🎉 Completed", callback_data=f"admin:ord_status:{order_id}:completed", style="primary"),
                InlineKeyboardButton("❌ Rejected", callback_data=f"admin:ord_status:{order_id}:cancelled", style="danger"),
            ],
            [InlineKeyboardButton("🔄 Refresh", callback_data=f"admin:ord_detail:{order_id}:{pg}")],
            [InlineKeyboardButton("🔙 ត្រឡប់ Orders", callback_data=back_cb, style="danger")],
        ]
    )
    await send_or_edit(update, txt, reply_markup=kb)


def build_brands_keyboard() -> InlineKeyboardMarkup:
    brands = db.get_brands()
    rows = []
    for i in range(0, len(brands), 2):
        pair = brands[i : i + 2]
        rows.append(
            [
                InlineKeyboardButton(
                    b, callback_data=f"admin:brand_idx:{brands.index(b)}", style="primary"
                )
                for b in pair
            ]
        )
    rows.append(
        [InlineKeyboardButton("➕ បន្ថែមម៉ាកថ្មី (Save ម៉ាកទុក)", callback_data="admin:new_brand", style="success")]
    )
    if brands:
        rows.append(
            [InlineKeyboardButton("✏️ កែ / 🗑️ លុបម៉ាក", callback_data="admin:manage_brands", style="primary")]
        )
    rows.append([InlineKeyboardButton("❌ បោះបង់", callback_data="checkout:cancel", style="danger")])
    return InlineKeyboardMarkup(rows)


def build_manage_brands_keyboard(context: ContextTypes.DEFAULT_TYPE) -> InlineKeyboardMarkup:
    brands = db.get_brands()
    context.user_data["manage_brands"] = brands
    rows = []
    for idx, b in enumerate(brands):
        rows.append(
            [
                InlineKeyboardButton(f"✏️ {b}", callback_data=f"admin:brand_edit:{idx}", style="primary"),
                InlineKeyboardButton("🗑️ លុប", callback_data=f"admin:brand_del:{idx}", style="danger"),
            ]
        )
    rows.append([InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:add_prod", style="danger")])
    return InlineKeyboardMarkup(rows)


async def admin_add_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END


    await send_or_edit(
        update,
        "➕ <b>បន្ថែមទំនិញថ្មី</b>\n\nសូមជ្រើសរើស <b>ម៉ាក / ប្រភេទទំនិញ</b> ខាងក្រោម ដើម្បីបន្ថែម Model៖",
        reply_markup=build_brands_keyboard(),
    )
    return ADD_BRAND_CHOICE


async def admin_brand_selected(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END


    data = query.data
    if data.startswith("admin:brand_idx:"):
        idx = int(data.split("admin:brand_idx:", 1)[1])
        brands = db.get_brands()
        if idx < 0 or idx >= len(brands):
            return await admin_add_start(update, context)
        brand = brands[idx]
    elif data.startswith("admin:brand:"):
        brand = data.split("admin:brand:", 1)[1]
    elif data == "admin:add_again_last":
        brand = context.user_data.get("new_cat", "")
        if not brand:
            return await admin_add_start(update, context)
    else:
        brand = data.split("admin:add_again:", 1)[1]

    context.user_data["new_cat"] = brand
    await send_or_edit(
        update,
        f"📱 ម៉ាក៖ <b>{brand}</b>\n\n"
        f"<b>(ជំហាន ១/៥)</b> សូមវាយបញ្ចូល <b>ឈ្មោះ Model / ទំនិញ</b> (ឧទាហរណ៍៖ <code>{brand} Reno 12</code>)៖\n"
        "<i>(ឬវាយ /cancel ដើម្បីបោះបង់)</i>",
    )
    return ADD_NAME


async def admin_new_brand_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    await send_or_edit(
        update,
        "➕ <b>បន្ថែមម៉ាកថ្មី</b>\n\n"
        "សូមវាយបញ្ចូល <b>ឈ្មោះម៉ាក</b> ដែលអ្នកចង់រក្សាទុក (ឧទាហរណ៍៖ <code>IPHONE</code>, <code>SAMSUNG</code>)៖\n"
        "<i>(ឬវាយ /cancel ដើម្បីបោះបង់)</i>",
    )
    return ADD_NEW_BRAND


async def admin_new_brand_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    brand = update.message.text.strip()
    if not brand:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូលឈ្មោះម៉ាក៖")
        return ADD_NEW_BRAND
    db.add_brand(brand)
    await update.message.reply_text(
        f"✅ បានរក្សាទុកម៉ាក <b>{brand}</b> រួចរាល់!\n\n"
        "អ្នកអាចចុចលើម៉ាកណាមួយខាងក្រោមដើម្បីបន្ថែម Model ឬចុចបន្ថែមម៉ាកទៀត៖",
        reply_markup=build_brands_keyboard(),
        parse_mode="HTML",
    )
    return ADD_BRAND_CHOICE


async def admin_manage_brands(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    await send_or_edit(
        update,
        "✏️ <b>កែ ឬ លុប ម៉ាក / ប្រភេទទំនិញ</b>\n\n"
        "សូមចុចលើ <b>✏️ ឈ្មោះម៉ាក</b> ដើម្បីកែឈ្មោះ ឬចុច <b>🗑️ លុប</b> ដើម្បីលុបចេញ៖",
        reply_markup=build_manage_brands_keyboard(context),
    )
    return ADD_BRAND_CHOICE


async def admin_brand_edit_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    idx = int(query.data.split("admin:brand_edit:", 1)[1])
    brands = context.user_data.get("manage_brands") or db.get_brands()
    if idx < 0 or idx >= len(brands):
        return await admin_manage_brands(update, context)
    brand = brands[idx]
    context.user_data["edit_brand_old"] = brand
    await send_or_edit(
        update,
        f"✏️ <b>កែឈ្មោះម៉ាក</b>\n\n"
        f"ឈ្មោះបច្ចុប្បន្ន៖ <b>{brand}</b>\n"
        "សូមវាយបញ្ចូល <b>ឈ្មោះម៉ាកថ្មី</b>៖\n"
        "<i>(ឬវាយ /cancel ដើម្បីបោះបង់)</i>",
    )
    return EDIT_BRAND_NAME


def _rename_brand(old_name: str, new_name: str) -> None:
    if hasattr(db, "rename_brand"):
        db.rename_brand(old_name, new_name)
        return
    new_name = new_name.strip()
    if not new_name or new_name == old_name:
        return
    with db.get_conn() as conn:
        existing = conn.execute("SELECT 1 FROM brands WHERE name = ?", (new_name,)).fetchone()
        if existing:
            conn.execute("DELETE FROM brands WHERE name = ?", (old_name,))
        else:
            conn.execute("UPDATE brands SET name = ? WHERE name = ?", (new_name, old_name))
        conn.execute("UPDATE products SET category = ? WHERE category = ?", (new_name, old_name))


def _delete_brand(name: str) -> None:
    if hasattr(db, "delete_brand"):
        db.delete_brand(name)
        return
    with db.get_conn() as conn:
        conn.execute("DELETE FROM brands WHERE name = ?", (name,))
        conn.execute(
            "DELETE FROM cart_items WHERE product_id IN (SELECT id FROM products WHERE category = ?)",
            (name,),
        )
        conn.execute("UPDATE products SET is_active = 0 WHERE category = ?", (name,))


async def admin_brand_edit_save(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    new_name = update.message.text.strip()
    old_name = context.user_data.get("edit_brand_old", "")
    if not new_name:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូលឈ្មោះម៉ាកថ្មី៖")
        return EDIT_BRAND_NAME
    if old_name:
        _rename_brand(old_name, new_name)
    await update.message.reply_text(
        f"✅ បានកែឈ្មោះម៉ាកពី <b>{old_name}</b> ទៅ <b>{new_name}</b> រួចរាល់!\n\n"
        "សូមជ្រើសរើស <b>ម៉ាក / ប្រភេទទំនិញ</b> ខាងក្រោម៖",
        reply_markup=build_brands_keyboard(),
        parse_mode="HTML",
    )
    return ADD_BRAND_CHOICE


async def admin_brand_delete_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    idx = int(query.data.split("admin:brand_del:", 1)[1])
    brands = context.user_data.get("manage_brands") or db.get_brands()
    if idx < 0 or idx >= len(brands):
        return await admin_manage_brands(update, context)
    brand = brands[idx]
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ បញ្ជាក់លុប", callback_data=f"admin:brand_del_ok:{idx}"),
                InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:manage_brands"),
            ]
        ]
    )
    await send_or_edit(
        update,
        f"⚠️ តើអ្នកពិតជាចង់លុបម៉ាក <b>{brand}</b> មែនទេ?\n"
        "<i>(ទំនិញដែលស្ថិតក្នុងម៉ាកនេះក៏នឹងត្រូវលាក់ផងដែរ)</i>",
        reply_markup=kb,
    )
    return ADD_BRAND_CHOICE


async def admin_brand_delete_exec(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END

    idx = int(query.data.split("admin:brand_del_ok:", 1)[1])
    brands = context.user_data.get("manage_brands") or db.get_brands()
    if 0 <= idx < len(brands):
        brand = brands[idx]
        _delete_brand(brand)
        msg = f"🗑️ បានលុបម៉ាក <b>{brand}</b> រួចរាល់!\n\nសូមជ្រើសរើស <b>ម៉ាក / ប្រភេទទំនិញ</b> ខាងក្រោម៖"
    else:
        msg = "សូមជ្រើសរើស <b>ម៉ាក / ប្រភេទទំនិញ</b> ខាងក្រោម៖"
    await send_or_edit(update, msg, reply_markup=build_brands_keyboard())
    return ADD_BRAND_CHOICE


async def admin_add_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["new_name"] = update.message.text.strip()
    await update.message.reply_text(
        "💵 <b>(ជំហាន ២/៥)</b> សូមវាយបញ្ចូល <b>តម្លៃ</b> (ជាលេខ ឧទាហរណ៍៖ <code>250</code> ឬ <code>199.5</code>)៖",
        parse_mode="HTML",
    )
    return ADD_PRICE


async def admin_add_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        price = float(update.message.text.strip())
        if price < 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូលតម្លៃជាលេខត្រឹមត្រូវ (ឧទាហរណ៍៖ 250)៖")
        return ADD_PRICE
    context.user_data["new_price"] = price
    await update.message.reply_text(
        "📦 <b>(ជំហាន ៣/៥)</b> សូមវាយបញ្ចូល <b>ចំនួនស្តុក</b> (ឧទាហរណ៍៖ <code>10</code>)៖",
        parse_mode="HTML",
    )
    return ADD_STOCK


async def admin_add_stock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        stock = int(update.message.text.strip())
        if stock < 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("⚠️ សូមវាយបញ្ចូលចំនួនស្តុកជាលេខគត់ (ឧទាហរណ៍៖ 10)៖")
        return ADD_STOCK
    context.user_data["new_stock"] = stock
    await update.message.reply_text(
        "📝 <b>(ជំហាន ៤/៥)</b> សូមវាយបញ្ចូល <b>ការពិពណ៌នាខ្លី</b> (ឧ. RAM/Storage, ពណ៌) ឬវាយ /skip ដើម្បីរំលង៖",
        parse_mode="HTML",
    )
    return ADD_DESC


async def admin_add_desc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    context.user_data["new_desc"] = "" if text == "/skip" else text
    await update.message.reply_text(
        "📸 <b>(ជំហាន ៥/៥)</b> សូមផ្ញើ <b>រូបភាពទំនិញ</b> (ឬវាយ /skip ប្រសិនបើមិនដាក់រូប)៖",
        parse_mode="HTML",
    )
    return ADD_PHOTO


async def admin_save_product(
    update: Update, context: ContextTypes.DEFAULT_TYPE, photo_id: str | None = None
) -> int:
    name = context.user_data.pop("new_name")
    cat = context.user_data.pop("new_cat")
    price = context.user_data.pop("new_price")
    stock = context.user_data.pop("new_stock")
    desc = context.user_data.pop("new_desc")

    prod_id = db.add_product(name, cat, price, desc, stock, photo_id)
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(f"➕ បន្ថែម Model ក្នុង {cat} ទៀត", callback_data="admin:add_again_last", style="success")],
            [InlineKeyboardButton("📁 រើសម៉ាកផ្សេងទៀត", callback_data="admin:add_prod", style="primary")],
            [InlineKeyboardButton("🔧 ផ្ទាំង Admin", callback_data="admin:menu"), InlineKeyboardButton("🏠 ទំព័រដើម", callback_data="menu:home")],
        ]
    )
    await update.message.reply_text(
        f"✅ បានបន្ថែម <b>{name}</b> ({cat}) (#{prod_id}) ដោយជោគជ័យ!",
        reply_markup=kb,
        parse_mode="HTML",
    )
    return ConversationHandler.END



async def admin_add_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    photo_id = update.message.photo[-1].file_id
    return await admin_save_product(update, context, photo_id=photo_id)


async def admin_skip_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    return await admin_save_product(update, context, photo_id=None)


# ---------------------------------------------------------------------------
# General Callback Router
# ---------------------------------------------------------------------------


async def _answer_cb_bg(query) -> None:
    try:
        await query.answer()
    except Exception:
        pass


async def show_support_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("💰 Request Refund", callback_data="support:refund_start", style="primary")],
            [InlineKeyboardButton("💳 Payment Problem", callback_data="support:pay_help", style="primary")],
            [InlineKeyboardButton("🛠️ Tool Problem", callback_data="support:tool_help", style="primary")],
            [InlineKeyboardButton("👨‍💻 Contact Admin", url=ADMIN_CONTACT_URL, style="success")],
            [InlineKeyboardButton("🔙 ម៉ឺនុយដើម", callback_data="menu:home", style="danger")],
        ]
    )
    await send_or_edit(
        update,
        "🛟 <b>មជ្ឈមណ្ឌលជំនួយអតិថិជន (Customer Support)</b>\n\n"
        "សូមជ្រើសរើសប្រធានបទជំនួយខាងក្រោម៖",
        reply_markup=kb,
    )


async def refund_request_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if await _is_frozen_alert(query, update.effective_user.id):
        return ConversationHandler.END
    await query.answer()
    uid = update.effective_user.id
    recent = db.get_user_orders(uid, limit=5)
    rows = [
        [
            InlineKeyboardButton(
                f"📦 #{o['id']} • {fmt_price(float(o['total_amount']))} ({o['status']})",
                callback_data=f"support:rf_ord:{o['id']}",
            )
        ]
        for o in recent
    ]
    rows.append([InlineKeyboardButton("❌ បោះបង់", callback_data="support:menu", style="danger")])
    await send_or_edit(
        update,
        "💰 <b>ស្នើសុំសងប្រាក់វិញ (Request Refund)</b>\n\n"
        "ជំហាន ១/៣៖ សូមជ្រើសរើស <b>Order ID</b> ខាងក្រោម ឬវាយលេខ Order ID ផ្ញើមក (ឧ. <code>12</code>)៖",
        reply_markup=InlineKeyboardMarkup(rows),
    )
    return REFUND_ORDER_ID


async def _validate_refund_order(uid: int, order_id: int) -> tuple[dict | None, str | None]:
    o = db.get_order(order_id)
    if not o or int(o["user_id"]) != int(uid):
        return None, "⚠️ រកមិនឃើញ Order ID នេះក្នុងគណនីរបស់អ្នកទេ។"
    st = str(o.get("status", "")).lower()
    if st in ("cancelled", "refunded"):
        return None, f"⚠️ Order #{order_id} ស្ថិតក្នុងស្ថានភាព <b>{st}</b> មិនអាចស្នើ Refund បានទេ។"
    if hasattr(db, "get_active_refund_for_order"):
        dup = db.get_active_refund_for_order(order_id)
        if dup:
            return None, f"⚠️ Order #{order_id} មានសំណើ Refund ({dup['request_code']} • {dup['status']}) រួចហើយ!"
    return o, None


async def refund_order_picked(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    oid = int(query.data.split("support:rf_ord:", 1)[1])
    o, err = await _validate_refund_order(update.effective_user.id, oid)
    if err or not o:
        await query.answer(err.replace("<b>", "").replace("</b>", "") if err else "Error", show_alert=True)
        return REFUND_ORDER_ID
    await query.answer()
    context.user_data["rf_order_id"] = oid
    context.user_data["rf_amount"] = float(o["total_amount"])
    await send_or_edit(
        update,
        f"💰 <b>Order #{oid}</b> • ទឹកប្រាក់៖ <b>{fmt_price(float(o['total_amount']))}</b>\n\n"
        "ជំហាន ២/៣៖ សូមវាយបញ្ចូល <b>មូលហេតុ Refund</b> ឱ្យបានច្បាស់លាស់៖",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ បោះបង់", callback_data="support:menu", style="danger")]]),
    )
    return REFUND_REASON


async def refund_order_typed(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    raw = (update.message.text or "").strip().lstrip("#")
    if not raw.isdigit():
        await update.message.reply_text("⚠️ សូមវាយលេខ Order ID ជាលេខ (ឧ. <code>12</code>)៖", parse_mode="HTML")
        return REFUND_ORDER_ID
    oid = int(raw)
    o, err = await _validate_refund_order(update.effective_user.id, oid)
    if err or not o:
        await update.message.reply_text(err or "Error", parse_mode="HTML")
        return REFUND_ORDER_ID
    context.user_data["rf_order_id"] = oid
    context.user_data["rf_amount"] = float(o["total_amount"])
    await update.message.reply_text(
        f"💰 <b>Order #{oid}</b> • ទឹកប្រាក់៖ <b>{fmt_price(float(o['total_amount']))}</b>\n\n"
        "ជំហាន ២/៣៖ សូមវាយបញ្ចូល <b>មូលហេតុ Refund</b> ឱ្យបានច្បាស់លាស់៖",
        parse_mode="HTML",
    )
    return REFUND_REASON


async def refund_reason_entered(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    reason = (update.message.text or "").strip()[:400]
    if len(reason) < 3:
        await update.message.reply_text("⚠️ សូមវាយមូលហេតុឱ្យបានច្បាស់លាស់បន្តិច៖")
        return REFUND_REASON
    context.user_data["rf_reason"] = reason
    await update.message.reply_text(
        "ជំហាន ៣/៣៖ សូមផ្ញើ <b>រូបភាព ឬ Screenshot</b> ជាភស្តុតាង (ឬចុចរំលងខាងក្រោម)៖",
        reply_markup=InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("⏭️ រំលង (គ្មានរូបភាព)", callback_data="support:rf_skip_proof", style="primary")],
                [InlineKeyboardButton("❌ បោះបង់", callback_data="support:menu", style="danger")],
            ]
        ),
        parse_mode="HTML",
    )
    return REFUND_PROOF


async def _finalize_refund_submission(
    update: Update, context: ContextTypes.DEFAULT_TYPE, proof_file_id: str | None
) -> int:
    user = update.effective_user
    oid = int(context.user_data.pop("rf_order_id", 0) or 0)
    amt = float(context.user_data.pop("rf_amount", 0) or 0)
    reason = str(context.user_data.pop("rf_reason", "-") or "-")
    if not oid:
        return ConversationHandler.END

    ok, rf, err = db.create_refund_request(
        order_id=oid,
        user_id=user.id,
        username=user.username,
        customer_name=user.first_name or "Customer",
        amount=amt,
        reason=reason,
        proof_file_id=proof_file_id,
    )
    if not ok or not rf:
        await send_or_edit(
            update,
            f"⚠️ មិនអាចបង្កើតសំណើ Refund បានទេ ({err})។",
            reply_markup=main_menu_keyboard(user.id),
        )
        return ConversationHandler.END

    rid = int(rf["id"])
    req_code = str(rf["request_code"])
    await send_or_edit(
        update,
        f"✅ <b>បានទទួលសំណើ Refund រួចរាល់!</b>\n\n"
        f"🆔 Request ID៖ <code>{html.escape(req_code)}</code>\n"
        f"📦 Order ID៖ <b>#{oid}</b>\n"
        f"💵 ទឹកប្រាក់៖ <b>{fmt_price(amt)}</b>\n"
        f"📝 មូលហេតុ៖ {html.escape(reason)}\n\n"
        "⏳ សូមរង់ចាំ Admin ពិនិត្យ និងអនុម័តជូនអ្នក។",
        reply_markup=main_menu_keyboard(user.id),
    )

    uname = f"@{user.username}" if user.username else f"ID: {user.id}"
    admin_txt = (
        f"🛟 <b>មានសំណើ Refund ថ្មី! ({html.escape(req_code)})</b>\n\n"
        f"👤 ភ្ញៀវ៖ {html.escape(user.first_name or 'Customer')} ({html.escape(uname)})\n"
        f"🆔 User ID៖ <code>{user.id}</code>\n"
        f"📦 Order ID៖ <b>#{oid}</b>\n"
        f"💵 ទឹកប្រាក់៖ <b>{fmt_price(amt)}</b>\n"
        f"📝 មូលហេតុ៖ {html.escape(reason)}"
    )
    admin_kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Approve (Credit)", callback_data=f"admin:rf_ok_credit:{rid}", style="success"),
                InlineKeyboardButton("🏦 Approve (ABA/Bakong)", callback_data=f"admin:rf_ok_bank:{rid}", style="primary"),
            ],
            [InlineKeyboardButton("❌ Reject Refund", callback_data=f"admin:rf_no:{rid}", style="danger")],
        ]
    )
    for aid in ADMIN_IDS:
        try:
            if proof_file_id:
                await context.bot.send_photo(chat_id=aid, photo=proof_file_id, caption=admin_txt, reply_markup=admin_kb, parse_mode="HTML")
            else:
                await context.bot.send_message(chat_id=aid, text=admin_txt, reply_markup=admin_kb, parse_mode="HTML")
        except Exception:
            pass
    return ConversationHandler.END


async def refund_skip_proof(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.callback_query.answer()
    return await _finalize_refund_submission(update, context, None)


async def refund_proof_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    fid = update.message.photo[-1].file_id if update.message and update.message.photo else None
    return await _finalize_refund_submission(update, context, fid)


async def show_admin_refunds(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    rows_db = db.get_refund_requests(limit=15) if hasattr(db, "get_refund_requests") else []
    kb_rows = []
    for r in rows_db:
        st_ico = {"PENDING": "⏳", "APPROVED": "✅", "REJECTED": "❌"}.get(r["status"], "•")
        kb_rows.append(
            [
                InlineKeyboardButton(
                    f"{st_ico} {r['request_code']} • #{r['order_id']} • {fmt_price(float(r['amount']))}",
                    callback_data=f"admin:rf_view:{r['id']}",
                )
            ]
        )
    kb_rows.append([InlineKeyboardButton("🔙 ត្រឡប់ទៅផ្ទាំង Admin", callback_data="admin:menu", style="danger")])
    await send_or_edit(
        update,
        f"🛟 <b>បញ្ជីសំណើ Refund ({len(rows_db)})</b>\n"
        "ចុចលើសំណើខាងក្រោមដើម្បីមើលព័ត៌មានលម្អិត ឬ Approve / Reject៖",
        reply_markup=InlineKeyboardMarkup(kb_rows),
    )


async def show_admin_refund_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, rid: int) -> None:
    if not is_admin(update.effective_user.id):
        return
    r = db.get_refund_request(rid) if hasattr(db, "get_refund_request") else None
    if not r:
        await send_or_edit(update, "⚠️ រកមិនឃើញសំណើ Refund នេះទេ។", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់", callback_data="admin:refunds")]]))
        return
    uname = f"@{r['username']}" if r.get("username") else f"ID: {r['user_id']}"
    txt = (
        f"🛟 <b>ព័ត៌មាន Refund ({html.escape(r['request_code'])})</b>\n\n"
        f"📌 ស្ថានភាព៖ <b>{html.escape(r['status'])}</b>\n"
        f"📦 Order ID៖ <b>#{r['order_id']}</b>\n"
        f"👤 ភ្ញៀវ៖ {html.escape(str(r.get('customer_name') or r['user_id']))} ({html.escape(uname)})\n"
        f"🆔 User ID៖ <code>{r['user_id']}</code>\n"
        f"💵 ទឹកប្រាក់៖ <b>{fmt_price(float(r['amount']))}</b>\n"
        f"📝 មូលហេតុ៖ {html.escape(r['reason'])}\n"
        f"🕒 ថ្ងៃស្នើ៖ {html.escape(r['created_at'])}"
    )
    if r.get("tx_id"):
        txt += f"\n🧾 TX: <code>{html.escape(r['tx_id'])}</code>"
    kb_rows = []
    if r["status"] == "PENDING":
        kb_rows.append(
            [
                InlineKeyboardButton("✅ Approve (Credit)", callback_data=f"admin:rf_ok_credit:{rid}", style="success"),
                InlineKeyboardButton("🏦 Approve (ABA/Bakong)", callback_data=f"admin:rf_ok_bank:{rid}", style="primary"),
            ]
        )
        kb_rows.append([InlineKeyboardButton("❌ Reject Refund", callback_data=f"admin:rf_no:{rid}", style="danger")])
    kb_rows.append([InlineKeyboardButton("🔙 ត្រឡប់បញ្ជី Refund", callback_data="admin:refunds")])
    await send_or_edit(update, txt, reply_markup=InlineKeyboardMarkup(kb_rows))


async def _admin_resolve_refund(
    update: Update, context: ContextTypes.DEFAULT_TYPE, rid: int, mode: str
) -> None:
    query = update.callback_query
    user = update.effective_user
    if not user or not is_admin(user.id):
        await query.answer("⛔ មានតែ Admin ប៉ុណ្ណោះដែលអាចអនុម័តបាន!", show_alert=True)
        return
    r = db.get_refund_request(rid)
    if not r or r["status"] != "PENDING":
        await query.answer("⚠️ សំណើ Refund នេះត្រូវបានដោះស្រាយរួចហើយ!", show_alert=True)
        return
    uid = int(r["user_id"])
    amt = float(r["amount"])
    oid = int(r["order_id"])
    req_code = str(r["request_code"])

    if mode == "credit":
        ok, new_bal, tx_id, reason = db.approve_refund_credit(rid, user.id)
        if not ok:
            await query.answer(f"⚠️ មិនអាចសងប្រាក់បានទេ ({reason})", show_alert=True)
            return
        await query.answer(f"✅ បានសង {fmt_price(amt)} ចូល Credit!", show_alert=True)
        admin_res = f"✅ <b>Approved (Credit)</b> • {html.escape(req_code)} • +{fmt_price(amt)}\n🧾 TX: <code>{html.escape(tx_id)}</code>"
        user_msg = (
            f"✅ <b>សំណើ Refund ({html.escape(req_code)}) ត្រូវបានអនុម័ត!</b>\n\n"
            f"📦 Order #{oid}\n"
            f"💰 បានបញ្ចូល <b>{fmt_price(amt)}</b> ចូល Credit របស់អ្នករួចរាល់!\n"
            f"🪙 Credit បច្ចុប្បន្ន៖ <b>{fmt_price(new_bal)}</b>"
        )
    elif mode == "bank":
        ok, tx_id, reason = db.approve_refund_manual(rid, user.id)
        if not ok:
            await query.answer(f"⚠️ មិនអាចកត់ត្រាបានទេ ({reason})", show_alert=True)
            return
        await query.answer("✅ បានកត់ត្រា Refund តាម ABA/Bakong រួចរាល់!", show_alert=True)
        admin_res = f"🏦 <b>Approved (ABA/Bakong Manual)</b> • {html.escape(req_code)} • {fmt_price(amt)}\n🧾 TX: <code>{html.escape(tx_id)}</code>"
        user_msg = (
            f"✅ <b>សំណើ Refund ({html.escape(req_code)}) ត្រូវបានអនុម័ត!</b>\n\n"
            f"📦 Order #{oid}\n"
            f"🏦 Admin បានដំណើរការផ្ទេរប្រាក់ <b>{fmt_price(amt)}</b> តាម ABA/Bakong ជូនអ្នករួចរាល់។"
        )
    else:
        if not db.reject_refund_request(rid, user.id):
            await query.answer("⚠️ សំណើ Refund នេះត្រូវបានដោះស្រាយរួចហើយ!", show_alert=True)
            return
        await query.answer("❌ បានបដិសេធសំណើ Refund!", show_alert=True)
        admin_res = f"❌ <b>Rejected</b> • {html.escape(req_code)} • Order #{oid}"
        user_msg = f"❌ <b>សំណើ Refund ({html.escape(req_code)}) សម្រាប់ Order #{oid} ត្រូវបានបដិសេធ។</b>"

    try:
        if query.message and getattr(query.message, "photo", None):
            await query.edit_message_caption(caption=admin_res, parse_mode="HTML")
        else:
            await query.edit_message_text(text=admin_res, parse_mode="HTML")
    except Exception:
        pass
    try:
        await context.bot.send_message(chat_id=uid, text=user_msg, parse_mode="HTML")
    except Exception:
        pass


async def callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    data = query.data
    if data.startswith((
        "menu:", "shop:", "free:", "tools:list", "tools:view:", "orders:", "cart:view",
        "admin:menu", "admin:list_", "admin:prod_detail:", "admin:orders", "admin:security",
        "admin:sec_autolock", "admin:sec_pin_help", "admin:free_menu", "admin:tools_menu",
        "admin:resellers", "admin:camstore_menu", "admin:cs_page:", "admin:cs_refresh",
        "admin:cs_clear_search", "admin:ar_menu",
    )) and not data.startswith("shop:buy_now:"):
        asyncio.create_task(_answer_cb_bg(query))
    elif not data.startswith(("cart:add:", "cart:inc:", "shop:buy_now:", "credit:check_khqr:", "admin:khqr_", "admin:stock_bc:pick:", "admin:stock_bc:send:", "admin:rf_ok_", "admin:rf_no:", "admin:cs_del:", "yl:", "yl_adm:")):
        await query.answer()
    user_id = update.effective_user.id
    _record_user_safe(update.effective_user)

    if data == "menu:home":
        await start_cmd(update, context)
    elif data == "shop:categories":
        await show_categories(update, context)
    elif data == "shop:refresh_cats":
        if hasattr(db, "_READ_CACHE"):
            db._READ_CACHE.clear()
        _CS_STOCK_CACHE["ts"] = 0.0
        await show_categories(update, context)
    elif data.startswith("shop:refresh_cat:"):
        idx = int(data.split("shop:refresh_cat:", 1)[1])
        if hasattr(db, "_READ_CACHE"):
            db._READ_CACHE.clear()
        _CS_STOCK_CACHE["ts"] = 0.0
        cats = db.get_brands()
        context.user_data["shop_cats"] = cats
        if 0 <= idx < len(cats):
            prods = db.get_products_by_category(cats[idx])
            if prods:
                await _sync_camstore_stock_for_products(prods, force=True)
            await show_products_in_category(update, context, cats[idx])
        else:
            await show_categories(update, context)
    elif data.startswith("shop:cat_idx:"):
        idx = int(data.split("shop:cat_idx:", 1)[1])
        cats = context.user_data.get("shop_cats") or db.get_brands()
        if 0 <= idx < len(cats):
            await show_products_in_category(update, context, cats[idx])
        else:
            await show_categories(update, context)
    elif data.startswith("shop:cat:"):
        cat = data.split("shop:cat:", 1)[1]
        await show_products_in_category(update, context, cat)
    elif data.startswith("shop:dq:"):
        parts = data.split(":")
        product_id = int(parts[2])
        act = parts[3]
        p = db.get_product(product_id)
        if not p or p["stock"] <= 0:
            return
        cur_q = max(1, int(context.user_data.get(f"buy_qty:{product_id}", 1)))
        if act == "inc":
            new_q = min(int(p["stock"]), cur_q + 1)
        elif act == "dec":
            new_q = max(1, cur_q - 1)
        else:
            new_q = max(1, min(int(p["stock"]), int(act)))
        context.user_data[f"buy_qty:{product_id}"] = new_q
        await show_product_detail(update, context, product_id)
    elif data.startswith("shop:buy_now:"):
        product_id = int(data.split("shop:buy_now:", 1)[1])
        await buy_now_digital(update, context, product_id)
    elif data.startswith("shop:prod:"):
        prod_id = int(data.split("shop:prod:", 1)[1])
        await show_product_detail(update, context, prod_id)
    elif data == "shop:info":
        await show_shop_info(update, context)
    elif data == "cart:view":
        await show_cart(update, context)
    elif data.startswith("cart:add:"):
        prod_id = int(data.split("cart:add:", 1)[1])
        p = db.get_product(prod_id)
        if not p or p["stock"] <= 0:
            await query.answer("😔 ទំនិញនេះអស់ស្តុកហើយ!", show_alert=True)
            return
        if _get_cart_qty(user_id, prod_id) >= p["stock"]:
            await query.answer(get_stock_limit_msg(p), show_alert=True)
            return
        db.add_to_cart(user_id, prod_id, 1)
        await query.answer("✅ បានដាក់ចូលកន្ត្រក!", show_alert=False)
        await show_cart(update, context)
    elif data.startswith("cart:inc:"):
        prod_id = int(data.split("cart:inc:", 1)[1])
        p = db.get_product(prod_id)
        if not p or p["stock"] <= 0:
            await query.answer("😔 ទំនិញនេះអស់ស្តុកហើយ!", show_alert=True)
            return
        if _get_cart_qty(user_id, prod_id) >= p["stock"]:
            await query.answer(get_stock_limit_msg(p), show_alert=True)
            return
        db.update_cart_qty(user_id, prod_id, 1)
        await query.answer()
        await show_cart(update, context)
    elif data.startswith("cart:dec:"):
        prod_id = int(data.split("cart:dec:", 1)[1])
        db.update_cart_qty(user_id, prod_id, -1)
        await show_cart(update, context)
    elif data == "cart:clear":
        db.clear_cart(user_id)
        await show_cart(update, context)
    elif data == "orders:mine":
        await show_my_orders(update, context)
    elif data == "free:list":
        await show_free_resources(update, context)
    elif data.startswith("free:view:"):
        res_id = int(data.split("free:view:", 1)[1])
        await show_free_resource_detail(update, context, res_id)
    elif data == "tools:list":
        await show_tools_list(update, context)
    elif data.startswith("tools:view:"):
        item_id = int(data.split("tools:view:", 1)[1])
        await show_tool_detail(update, context, item_id)
    elif data == "reseller:menu":
        await show_reseller_menu(update, context)
    elif data == "reseller:rotate":
        if hasattr(db, "create_or_rotate_reseller_key"):
            db.create_or_rotate_reseller_key(user_id)
        await query.answer("🔄 បានប្តូរ API Key ថ្មីរួចរាល់!")
        await show_reseller_menu(update, context)
    elif data == "reseller:apply":
        user = update.effective_user
        uname = f"@{user.username}" if user and user.username else f"ID: {user_id}"
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "✅ អនុម័ត Reseller API",
                        callback_data=f"admin:reseller_ok:{user_id}",
                        style="success",
                    )
                ]
            ]
        )
        for admin_id in ADMIN_IDS:
            try:
                await context.bot.send_message(
                    chat_id=admin_id,
                    text=f"🔑 <b>សំណើបើក Reseller API</b>\n\n👤 ភ្ញៀវ៖ {user.first_name if user else ''} ({uname})",
                    reply_markup=kb,
                    parse_mode="HTML",
                )
            except Exception:
                pass
        await send_or_edit(
            update,
            "✅ បានផ្ញើសំណើបើក <b>Reseller API</b> ទៅកាន់ Admin រួចរាល់!\nសូមរង់ចាំ Admin អនុម័ត។",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="menu:home")]]),
        )
    elif data.startswith("credit:check_khqr:"):
        await credit_check_khqr_cb(update, context)
    elif data == "support:menu":
        await show_support_menu(update, context)
    elif data == "support:pay_help":
        await send_or_edit(
            update,
            "💳 <b>ជំនួយបញ្ហាការទូទាត់ (Payment Problem)</b>\n\n"
            "• បើអ្នកស្កេន Bakong KHQR រួចហើយ Credit មិនទាន់ចូល សូមចុច <b>🔄 ពិនិត្យការទូទាត់ (Check Paid)</b> ឬផ្ញើ Screenshot វិក្កយបត្រមក Admin។\n"
            "• អ្នកក៏អាចដាក់សំណើ <b>💰 Request Refund</b> បើមានការកាត់ប្រាក់ខុស ឬបញ្ហា Order។",
            reply_markup=InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("💰 Request Refund", callback_data="support:refund_start", style="primary")],
                    [InlineKeyboardButton("👨‍💻 Contact Admin", url=ADMIN_CONTACT_URL, style="success")],
                    [InlineKeyboardButton("🔙 ត្រឡប់", callback_data="support:menu")],
                ]
            ),
        )
    elif data == "support:tool_help":
        await send_or_edit(
            update,
            "🛠️ <b>ជំនួយបញ្ហា Tool / Account (Tool Problem)</b>\n\n"
            "• បើ Tool ឬ Account ដែលទិញ/ជួលមានបញ្ហា Login មិនបាន ឬប្រើមិនកើត សូមត្រៀម <b>Order ID</b> និង <b>Screenshot</b> រួចផ្ញើមក Admin ឬដាក់សំណើ Refund។",
            reply_markup=InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("💰 Request Refund", callback_data="support:refund_start", style="primary")],
                    [InlineKeyboardButton("👨‍💻 Contact Admin", url=ADMIN_CONTACT_URL, style="success")],
                    [InlineKeyboardButton("🔙 ត្រឡប់", callback_data="support:menu")],
                ]
            ),
        )
    elif data.startswith("admin:"):
        if not is_admin(user_id):
            await query.answer("⛔ សម្រាប់តែ Admin ប៉ុណ្ណោះ!", show_alert=True)
            return
        if data == "admin:menu":
            await show_admin_menu(update, context)
        elif data in ("admin:cs_menu", "admin:cs_toggle", "admin:cs_test_toggle", "admin:cs_logs"):
            import support_module

            await support_module.handle_cs_admin_callback(update, context, is_admin)
            return
        elif data == "admin:security":
            await show_security_menu(update, context)
        elif data == "admin:sec_lock":
            db.set_setting("bot_locked", "1")
            _ADMIN_UNLOCKED_UNTIL.clear()
            await query.answer("🚨 បានចាក់សោ Bot បន្ទាន់រួចរាល់!", show_alert=True)
            await send_security_alert(
                context.bot,
                "Bot ត្រូវបានចាក់សោបន្ទាន់តាម Admin Menu!",
                f"👤 ដោយ៖ {update.effective_user.first_name} (ID: <code>{user_id}</code>)",
            )
            await show_security_menu(update, context)
        elif data == "admin:sec_lockadmin":
            if not has_admin_pin():
                await query.answer(
                    "⚠️ មិនទាន់បានកំណត់ Admin PIN ទេ! សូមវាយ /setpin លេខកូដ ជាមុនសិន។",
                    show_alert=True,
                )
                return
            _ADMIN_UNLOCKED_UNTIL.pop(user_id, None)
            await query.answer("🔐 បានចាក់សោ Admin Panel ភ្លាមៗ!", show_alert=True)
            await send_or_edit(
                update,
                "🔐 <b>Admin Panel ត្រូវបានចាក់សោរួចរាល់!</b>\n\n"
                "ដើម្បីបើកប្រើ Admin វិញ សូមវាយ៖ <code>/pin លេខកូដរបស់អ្នក</code>",
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("🏠 ទំព័រដើម", callback_data="menu:home", style="primary")]]
                ),
            )
        elif data == "admin:sec_autolock":
            await query.answer()
            cur = get_admin_autolock_minutes()
            kb = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("1 នាទី", callback_data="admin:sec_set_al:1", style="primary"),
                        InlineKeyboardButton("3 នាទី", callback_data="admin:sec_set_al:3", style="primary"),
                        InlineKeyboardButton("5 នាទី", callback_data="admin:sec_set_al:5", style="primary"),
                    ],
                    [
                        InlineKeyboardButton("10 នាទី", callback_data="admin:sec_set_al:10", style="primary"),
                        InlineKeyboardButton("15 នាទី", callback_data="admin:sec_set_al:15", style="primary"),
                        InlineKeyboardButton("30 នាទី", callback_data="admin:sec_set_al:30", style="primary"),
                    ],
                    [
                        InlineKeyboardButton("60 នាទី (1 ម៉ោង)", callback_data="admin:sec_set_al:60", style="success"),
                        InlineKeyboardButton("120 នាទី (2 ម៉ោង)", callback_data="admin:sec_set_al:120", style="success"),
                    ],
                    [InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:security")],
                ]
            )
            await send_or_edit(
                update,
                f"⏱️ <b>កំណត់ម៉ោង Auto-Lock Admin Panel</b>\n\n"
                f"បច្ចុប្បន្ន៖ <b>{cur} នាទី</b>\n\n"
                "សូមជ្រើសរើសរយៈពេលខាងក្រោម ឬវាយពាក្យបញ្ជា <code>/autolock លេខនាទី</code> (ពី 1 ដល់ 1440 នាទី)៖",
                reply_markup=kb,
            )
        elif data.startswith("admin:sec_set_al:"):
            mins = int(data.split("admin:sec_set_al:", 1)[1])
            db.set_setting("admin_autolock_mins", str(mins))
            if user_id in _ADMIN_UNLOCKED_UNTIL:
                _ADMIN_UNLOCKED_UNTIL[user_id] = time.time() + mins * 60
            await query.answer(f"✅ បានកំណត់ Auto-Lock {mins} នាទី!", show_alert=True)
            await show_security_menu(update, context)
        elif data == "admin:sec_pin_help":
            await query.answer()
            await send_or_edit(
                update,
                "🔑 <b>របៀបដាក់ ឬប្តូរលេខកូដសម្ងាត់ Admin PIN</b>\n\n"
                "សូមវាយពាក្យបញ្ជាក្នុងឆាត Bot៖\n"
                "<code>/setpin 246810</code>\n\n"
                "<i>(ប្តូរ 246810 ទៅជាលេខកូដសម្ងាត់ផ្ទាល់ខ្លួនរបស់អ្នកយ៉ាងតិច ៤ ខ្ទង់។ Bot នឹងលុបសារលេខកូដរបស់អ្នកចេញពីឆាតភ្លាមៗដើម្បីសុវត្ថិភាព!)</i>",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:security")]]),
            )
        elif data == "admin:list_prod":
            await show_admin_products(update, context)
        elif data.startswith("admin:list_cat:"):
            idx = int(data.split("admin:list_cat:", 1)[1])
            cats = context.user_data.get("admin_list_cats") or db.get_brands()
            if 0 <= idx < len(cats):
                await show_admin_category_products(update, context, cats[idx])
            else:
                await show_admin_products(update, context)
        elif data == "admin:list_cat_back":
            last_cat = context.user_data.get("admin_last_cat")
            if last_cat:
                await show_admin_category_products(update, context, last_cat)
            else:
                await show_admin_products(update, context)
        elif data.startswith("admin:prod_detail:"):
            prod_id = int(data.split("admin:prod_detail:", 1)[1])
            await show_admin_product_detail(update, context, prod_id)
        elif data.startswith("admin:del_prod:"):
            prod_id = int(data.split("admin:del_prod:", 1)[1])
            prod = db.get_product(prod_id)
            db.delete_product(prod_id)
            await query.answer("🗑️ បានលុបទំនិញ!", show_alert=False)
            last_cat = (prod["category"] if prod else None) or context.user_data.get("admin_last_cat")
            if last_cat:
                await show_admin_category_products(update, context, last_cat)
            else:
                await show_admin_products(update, context)
        elif data == "admin:orders" or data.startswith("admin:orders:"):
            pg = int(data.split("admin:orders:", 1)[1]) if data.startswith("admin:orders:") else 0
            await show_admin_orders(update, context, page=pg)
        elif data == "admin:dedup_prods":
            seen = set()
            removed = 0
            for prod in db.get_all_products(active_only=True):
                key = (str(prod.get("category", "")).strip().lower(), str(prod.get("name", "")).strip().lower())
                if key in seen:
                    db.delete_product(int(prod["id"]))
                    removed += 1
                else:
                    seen.add(key)
            await query.answer(f"🧹 បានលុបទំនិញស្ទួនចំនួន {removed} មុខ!", show_alert=True)
            await show_admin_products(update, context)
        elif data == "admin:refunds":
            await show_admin_refunds(update, context)
        elif data.startswith("admin:rf_view:"):
            rid = int(data.split("admin:rf_view:", 1)[1])
            await show_admin_refund_detail(update, context, rid)
        elif data.startswith("admin:rf_ok_credit:"):
            rid = int(data.split("admin:rf_ok_credit:", 1)[1])
            await _admin_resolve_refund(update, context, rid, "credit")
        elif data.startswith("admin:rf_ok_bank:"):
            rid = int(data.split("admin:rf_ok_bank:", 1)[1])
            await _admin_resolve_refund(update, context, rid, "bank")
        elif data.startswith("admin:rf_no:"):
            rid = int(data.split("admin:rf_no:", 1)[1])
            await _admin_resolve_refund(update, context, rid, "reject")
        elif data.startswith("admin:stock_bc:"):
            await _handle_stock_broadcast_cb(update, context, data)
        elif data == "admin:free_menu":
            await show_admin_free_menu(update, context)
        elif data == "admin:tools_menu":
            await show_admin_tools_menu(update, context)
        elif data.startswith("admin:tool_detail:"):
            item_id = int(data.split("admin:tool_detail:", 1)[1])
            await show_admin_tool_detail(update, context, item_id)
        elif data.startswith("admin:tool_del:"):
            item_id = int(data.split("admin:tool_del:", 1)[1])
            db.delete_tool_rental(item_id)
            await query.answer("🗑️ បានលុបរួចរាល់!", show_alert=False)
            await show_admin_tools_menu(update, context)
        elif data == "admin:resellers":
            await show_admin_resellers(update, context)
        elif data == "admin:camstore_menu":
            await show_admin_camstore_menu(update, context)
        elif data == "admin:cs_refresh":
            context.user_data.pop("camstore_products", None)
            await show_admin_camstore_menu(update, context, page=0)
        elif data == "admin:cs_clear_search":
            context.user_data.pop("cs_search", None)
            await show_admin_camstore_menu(update, context, page=0)
        elif data.startswith("admin:cs_page:"):
            pg = int(data.split("admin:cs_page:", 1)[1])
            await show_admin_camstore_menu(update, context, page=pg)
        elif data.startswith("admin:cs_del:"):
            lpid = int(data.split("admin:cs_del:", 1)[1])
            db.delete_product(lpid)
            await query.answer("🗑️ បានដកទំនិញចេញពីហាង!", show_alert=False)
            await show_admin_camstore_menu(update, context, page=0)
        elif data.startswith("admin:reseller_detail:"):
            uid = int(data.split("admin:reseller_detail:", 1)[1])
            await show_admin_reseller_detail(update, context, uid)
        elif data.startswith("admin:reseller_ok:"):
            uid = int(data.split("admin:reseller_ok:", 1)[1])
            key = db.create_or_rotate_reseller_key(uid, discount_pct=5.0)
            await query.answer("✅ បានបើក Reseller API!")
            try:
                await query.edit_message_text(f"✅ បានអនុម័ត Reseller ID: <code>{uid}</code> (5% off)", parse_mode="HTML")
            except Exception:
                pass
            try:
                await context.bot.send_message(
                    chat_id=uid,
                    text=(
                        "🎉 <b>គណនី Reseller API របស់អ្នកត្រូវបានអនុម័ត!</b>\n\n"
                        f"🔐 API Key: <code>{key}</code>\n"
                        "ចុច <b>🔑 Reseller API</b> លើម៉ឺនុយដើមដើម្បីមើលព័ត៌មាន API។"
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass
        elif data.startswith("admin:reseller_toggle:"):
            _, _, uid_s, st_s = data.split(":", 3)
            uid, st = int(uid_s), int(st_s)
            db.set_reseller_active(uid, st)
            await query.answer("✅ បានកែប្រែស្ថានភាព!")
            await show_admin_reseller_detail(update, context, uid)
        elif data == "admin:ar_menu":
            await show_admin_ar_menu(update, context)
        elif data.startswith("admin:ar_del:"):
            ar_id = int(data.split("admin:ar_del:", 1)[1])
            if hasattr(db, "delete_auto_reply"):
                db.delete_auto_reply(ar_id)
            await query.answer("🗑️ បានលុប Auto-Reply!", show_alert=False)
            await show_admin_ar_menu(update, context)
        elif data.startswith("admin:khqr_ok:"):
            md5 = data.split("admin:khqr_ok:", 1)[1]
            row = db.get_khqr_tx(md5) if hasattr(db, "get_khqr_tx") else None
            if not row or str(row.get("status", "")).upper() != "PENDING":
                await query.answer("⚠️ ប្រតិបត្តិការនេះត្រូវបានដោះស្រាយរួចហើយ!", show_alert=True)
                return
            uid = int(row["user_id"])
            amt = float(row["amount"])
            cname = row.get("customer_name") or str(uid)
            ok, new_bal, reason = db.claim_and_credit_khqr(
                md5=md5,
                tx_id=f"macro_admin:{md5}",
                user_id=uid,
                amount=amt,
                username=row.get("username"),
                customer_name=cname,
            )
            if not ok:
                await query.answer(f"⚠️ មិនអាចបញ្ចូលស្ទួនបានទេ ({reason})!", show_alert=True)
                return
            await query.answer(f"✅ បានអនុម័ត +{fmt_price(amt)} ជូន {cname}!", show_alert=True)
            await _update_khqr_alert_after_action(
                query,
                md5,
                f"✅ <b>បានអនុម័ត (+{fmt_price(amt)})</b> → {html.escape(cname)} (Credit: <b>{fmt_price(new_bal)}</b>)",
            )
            cap = (
                f"✅ <b>ការដាក់ប្រាក់ {fmt_price(amt)} ត្រូវបានអនុម័ត!</b>\n\n"
                f"💰 ទឹកប្រាក់ Credit បច្ចុប្បន្នរបស់អ្នក៖ <b>{fmt_price(new_bal)}</b>"
            )
            try:
                if row.get("chat_id") and row.get("msg_id"):
                    await context.bot.edit_message_caption(
                        chat_id=int(row["chat_id"]),
                        message_id=int(row["msg_id"]),
                        caption=cap,
                        reply_markup=main_menu_keyboard(uid),
                        parse_mode="HTML",
                    )
                else:
                    await context.bot.send_message(
                        chat_id=uid, text=cap, reply_markup=main_menu_keyboard(uid), parse_mode="HTML"
                    )
            except Exception:
                try:
                    await context.bot.send_message(
                        chat_id=uid, text=cap, reply_markup=main_menu_keyboard(uid), parse_mode="HTML"
                    )
                except Exception:
                    pass
        elif data.startswith("admin:khqr_no:"):
            md5 = data.split("admin:khqr_no:", 1)[1]
            row = db.get_khqr_tx(md5) if hasattr(db, "get_khqr_tx") else None
            if not row or not db.reject_khqr_tx(md5):
                await query.answer("⚠️ ប្រតិបត្តិការនេះត្រូវបានដោះស្រាយរួចហើយ!", show_alert=True)
                return
            uid = int(row["user_id"])
            amt = float(row["amount"])
            cname = row.get("customer_name") or str(uid)
            await query.answer("❌ បានបដិសេធប្រតិបត្តិការ!", show_alert=True)
            await _update_khqr_alert_after_action(
                query,
                md5,
                f"❌ <b>បានបដិសេធ ({fmt_price(amt)})</b> → {html.escape(cname)}",
            )
            try:
                await context.bot.send_message(
                    chat_id=uid,
                    text=f"❌ សំណើដាក់ប្រាក់ <b>{fmt_price(amt)}</b> ត្រូវបានបដិសេធ។ សូមទាក់ទង Admin បើមានចម្ងល់។",
                    parse_mode="HTML",
                )
            except Exception:
                pass
        elif data.startswith("admin:topup_ok:"):
            topup_id = int(data.split("admin:topup_ok:", 1)[1])
            tp = db.get_topup(topup_id)
            if not tp or tp["status"] != "pending":
                await query.answer("សំណើនេះត្រូវបានដោះស្រាយរួចហើយ។", show_alert=True)
                return
            new_bal = db.add_user_credit(tp["user_id"], tp["amount"])
            db.set_topup_status(topup_id, "approved")
            await query.answer(f"✅ បានបន្ថែម {fmt_price(tp['amount'])}!")
            try:
                await query.edit_message_caption(
                    caption=f"✅ <b>បានអនុម័ត #{topup_id}</b> (+{fmt_price(tp['amount'])}) ជូន {tp['customer_name']}",
                    reply_markup=InlineKeyboardMarkup(
                        [
                            [
                                InlineKeyboardButton(
                                    f"↩️ ដកលុយវិញ (-{fmt_price(tp['amount'])})",
                                    callback_data=f"admin:topup_rev:{topup_id}",
                                    style="danger",
                                ),
                                InlineKeyboardButton(
                                    "🧊 បង្កកគណនី",
                                    callback_data=f"admin:freeze_toggle:{tp['user_id']}:1",
                                    style="danger",
                                ),
                            ]
                        ]
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass
            try:
                await context.bot.send_message(
                    chat_id=tp["user_id"],
                    text=(
                        f"🎉 <b>ការដាក់ប្រាក់ {fmt_price(tp['amount'])} (#{topup_id}) ត្រូវបានអនុម័ត!</b>\n\n"
                        f"💰 ទឹកប្រាក់ Credit បច្ចុប្បន្នរបស់អ្នក៖ <b>{fmt_price(new_bal)}</b>"
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass
        elif data.startswith("admin:topup_rev:"):
            topup_id = int(data.split("admin:topup_rev:", 1)[1])
            tp = db.get_topup(topup_id)
            if not tp or tp["status"] != "approved":
                await query.answer("សំណើនេះមិនអាចដកវិញបានទេ ឬបានដករួចហើយ។", show_alert=True)
                return
            new_bal = db.force_deduct_user_credit(tp["user_id"], float(tp["amount"]))
            db.set_topup_status(topup_id, "reversed")
            await query.answer(f"↩️ បានដក {fmt_price(tp['amount'])} វិញហើយ!")
            try:
                await query.edit_message_caption(
                    caption=f"↩️ <b>បានដកលុយវិញ #{topup_id}</b> (-{fmt_price(tp['amount'])}) ពី {tp['customer_name']}",
                    parse_mode="HTML",
                )
            except Exception:
                pass
            try:
                await context.bot.send_message(
                    chat_id=tp["user_id"],
                    text=(
                        f"⚠️ <b>Admin បានដកទឹកប្រាក់ {fmt_price(tp['amount'])} (#{topup_id}) វិញហើយ!</b>\n\n"
                        f"🪙 Credit បច្ចុប្បន្ន៖ <b>{fmt_price(new_bal)}</b>"
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass
        elif data.startswith("admin:freeze_toggle:"):
            _, _, uid_s, f_s = data.split(":", 3)
            t_uid, f_val = int(uid_s), int(f_s)
            db.set_user_frozen(t_uid, f_val)
            await query.answer("🧊 បានបង្កកគណនី!" if f_val else "🔓 បានដោះបង្កកគណនី!")
            try:
                await context.bot.send_message(
                    chat_id=t_uid,
                    text=(
                        "🧊 <b>គណនីរបស់អ្នកត្រូវបានបង្កកបណ្តោះអាសន្ន!</b> សូមទាក់ទង Admin។"
                        if f_val
                        else "🔓 <b>គណនីរបស់អ្នកត្រូវបានដោះបង្កកវិញហើយ!</b>"
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass
            if query.message and not query.message.photo:
                await show_admin_user_credit_panel(update, context, t_uid)
        elif data.startswith("admin:ac_uid:"):
            t_uid = int(data.split("admin:ac_uid:", 1)[1])
            await show_admin_user_credit_panel(update, context, t_uid)
        elif data.startswith("admin:topup_no:"):
            topup_id = int(data.split("admin:topup_no:", 1)[1])
            tp = db.get_topup(topup_id)
            if not tp or tp["status"] != "pending":
                await query.answer("សំណើនេះត្រូវបានដោះស្រាយរួចហើយ។", show_alert=True)
                return
            db.set_topup_status(topup_id, "rejected")
            await query.answer("❌ បានបដិសេធសំណើដាក់ប្រាក់!")
            try:
                await query.edit_message_caption(
                    caption=f"❌ <b>បានបដិសេធ #{topup_id}</b> ({fmt_price(tp['amount'])}) របស់ {tp['customer_name']}",
                    parse_mode="HTML",
                )
            except Exception:
                pass
            try:
                await context.bot.send_message(
                    chat_id=tp["user_id"],
                    text=f"❌ សំណើដាក់ប្រាក់ {fmt_price(tp['amount'])} (#{topup_id}) ត្រូវបានបដិសេធ។ សូមទាក់ទង Admin។",
                )
            except Exception:
                pass
        elif data.startswith("admin:free_detail:"):
            res_id = int(data.split("admin:free_detail:", 1)[1])
            await show_admin_free_detail(update, context, res_id)
        elif data.startswith("admin:free_items:"):
            res_id = int(data.split("admin:free_items:", 1)[1])
            await show_admin_free_items(update, context, res_id)
        elif data.startswith("admin:free_item:"):
            _, _, res_id_s, idx_s = data.split(":", 3)
            await show_admin_free_item_detail(update, context, int(res_id_s), int(idx_s))
        elif data.startswith("admin:free_idel:"):
            _, _, res_id_s, idx_s = data.split(":", 3)
            res_id, idx = int(res_id_s), int(idx_s)
            r = db.get_free_resource(res_id)
            if r and r.get("res_type") == "bundle":
                try:
                    items = json.loads(r.get("url") or "[]")
                except Exception:
                    items = []
                if 0 <= idx < len(items):
                    items.pop(idx)
                    new_url = json.dumps(items, ensure_ascii=False)
                    if hasattr(db, "update_free_resource_content"):
                        db.update_free_resource_content(res_id, "bundle", file_id=None, url=new_url, description=r.get("description", ""))
                    else:
                        with db.get_conn() as conn:
                            conn.execute("UPDATE free_resources SET url = ? WHERE id = ?", (new_url, res_id))
            await query.answer("🗑️ បានលុបធាតុរួចរាល់!", show_alert=False)
            await show_admin_free_items(update, context, res_id)
        elif data.startswith("admin:free_del:"):
            res_id = int(data.split("admin:free_del:", 1)[1])
            db.delete_free_resource(res_id)
            await query.answer("🗑️ បានលុបរួចរាល់!", show_alert=False)
            await show_admin_free_menu(update, context)
        elif data.startswith("admin:ord_detail:"):
            parts = data.split(":")
            oid = int(parts[2])
            pg = int(parts[3]) if len(parts) >= 4 and parts[3].isdigit() else None
            await show_admin_legacy_order_detail(update, context, oid, page=pg)
        elif data == "admin:clear_orders_menu":
            await send_or_edit(
                update,
                "🗑️ <b>ជ្រើសរើសប្រភេទលុបការកម្ម៉ង់</b>\n\n"
                "• <b>Credit Wallet</b>, <b>Bakong</b> និង <b>ទំនិញ</b> មិនត្រូវបានប៉ះពាល់ទេ។\n"
                "• សូមប្រាកដថាអ្នកបានចុច <code>/backup</code> រួចហើយមុនលុប៖",
                reply_markup=InlineKeyboardMarkup(
                    [
                        [InlineKeyboardButton("🗑️ លុបតែ Orders ចាស់ៗ (Shop/Legacy)", callback_data="admin:clear_ord_ask:old", style="primary")],
                        [InlineKeyboardButton("💣 លុបការកម្ម៉ង់ទាំងអស់ (All Orders)", callback_data="admin:clear_ord_ask:all", style="danger")],
                        [InlineKeyboardButton("🔙 ត្រឡប់ក្រោយ", callback_data="admin:orders")],
                    ]
                ),
            )
        elif data.startswith("admin:clear_ord_ask:"):
            scope = data.rsplit(":", 1)[1]
            lbl = "Orders ចាស់ៗ (Shop/Legacy)" if scope == "old" else "ការកម្ម៉ង់ទាំងអស់ (Old + Buy/Rent + Mobile)"
            await send_or_edit(
                update,
                f"⚠️ <b>បញ្ជាក់លើកទី ២ (Confirm Delete)</b>\n\n"
                f"តើអ្នកពិតជាចង់លុប <b>{lbl}</b> ចោលទាំងអស់មែនទេ? <i>(មិនអាចទាញមកវិញបានទេ!)</i>",
                reply_markup=InlineKeyboardMarkup(
                    [
                        [InlineKeyboardButton("✅ បញ្ជាក់លុបពិតប្រាកដ", callback_data=f"admin:clear_ord_exec:{scope}", style="danger")],
                        [InlineKeyboardButton("❌ បោះបង់", callback_data="admin:orders", style="primary")],
                    ]
                ),
            )
        elif data.startswith("admin:clear_ord_exec:"):
            scope = data.rsplit(":", 1)[1]
            with db.get_conn() as conn:
                conn.execute("DELETE FROM order_items")
                conn.execute("DELETE FROM orders")
                if scope == "all":
                    for tbl in ("order_delivery", "order_status_history", "br_orders", "mobile_orders"):
                        try:
                            conn.execute(f"DELETE FROM {tbl}")
                        except Exception:
                            pass
            if hasattr(db, "_READ_CACHE"):
                db._READ_CACHE.clear()
            try:
                import all_in_one_db as aiodb
                aiodb.log_audit(user_id, "CLEAR_ORDERS", scope, "Admin cleared orders")
            except Exception:
                pass
            await query.answer("✅ បានលុបការកម្ម៉ង់រួចរាល់!", show_alert=True)
            await show_admin_orders(update, context, page=0)
        elif data.startswith("admin:ord_status:"):
            _, _, ord_id_str, new_status = data.split(":")
            ord_id = int(ord_id_str)
            db.update_order_status(ord_id, new_status)
            order = db.get_order(ord_id)
            status_txt = STATUS_LABELS.get(new_status, new_status)
            await query.answer(f"បានប្តូរស្ថានភាព #{ord_id} -> {status_txt}")
            if order:
                try:
                    await context.bot.send_message(
                        chat_id=order["user_id"],
                        text=f"📢 ការកម្ម៉ង់ <b>#{ord_id}</b> របស់អ្នកត្រូវបានប្តូរស្ថានភាពទៅជា៖ <b>{status_txt}</b>",
                        parse_mode="HTML",
                    )
                except Exception as exc:
                    logger.warning("Failed to notify customer %s: %s", order["user_id"], exc)
                if new_status == "confirmed" and order.get("payment_proof_file_id"):
                    await _deliver_camstore_items(
                        context.bot, int(order["user_id"]), ord_id, order.get("items", [])
                    )
            if query.message and not query.message.photo:
                await show_admin_orders(
                    update, context, page=int(context.user_data.get("admin_orders_page", 0))
                )
    if data.startswith(("br:", "br_adm:")):
        br_router = context.bot_data.get("_br_callback_router")
        if br_router:
            await br_router(update, context)
        return
    if data.startswith(("yl:", "yl_adm:")):
        yl_router = context.bot_data.get("_yl_callback_router")
        if yl_router:
            await yl_router(update, context)
        return


async def quick_reply_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle taps on the persistent 2x2 colored reply keyboard and auto-delete the user message."""
    text = (update.message.text or "").strip() if update.message else ""
    await _safe_delete(update.message)
    if text == BTN_SHOP:
        await show_categories(update, context)
    elif text == BTN_CART:
        await show_cart(update, context)
    elif text == BTN_ORDERS:
        await show_my_orders(update, context)
    else:
        await start_cmd(update, context)
    return ConversationHandler.END



async def start_cmd_end_conv(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await start_cmd(update, context)
    return ConversationHandler.END



async def end_conv_and_route(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await callback_router(update, context)
    return ConversationHandler.END



async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    if isinstance(context.error, TimedOut):
        logger.warning("Telegram API timed out (slow network): %s", context.error)
    else:
        logger.error("Unhandled exception while handling update:", exc_info=context.error)


def _api_auth_reseller(handler: BaseHTTPRequestHandler, query_params: dict) -> dict | None:
    key = (handler.headers.get("X-API-Key") or "").strip()
    if not key and "api_key" in query_params:
        key = (query_params["api_key"][0] or "").strip()
    if not key or not hasattr(db, "get_reseller_by_key"):
        return None
    return db.get_reseller_by_key(key)


def _send_json(handler: BaseHTTPRequestHandler, status: int, payload: dict) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _build_api_docs_html(base_url: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{SHOP_NAME} — Reseller API Docs</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background:#0b1120; color:#e2e8f0; margin:0; padding:24px 16px 60px; line-height:1.6; }}
  .wrap {{ max-width:860px; margin:0 auto; }}
  .card {{ background:#111827; border:1px solid #334155; border-radius:12px; padding:18px 20px; margin-bottom:18px; }}
  h1,h2,h3 {{ color:#38bdf8; margin-top:0; }}
  code, pre {{ background:#020617; color:#cbd5e1; border-radius:8px; font-family:ui-monospace,monospace; }}
  code {{ padding:2px 6px; font-size:13px; }}
  pre {{ padding:14px; overflow-x:auto; border:1px solid #1e293b; font-size:13px; }}
  .row {{ display:flex; gap:8px; flex-wrap:wrap; margin-top:10px; }}
  input {{ flex:1; min-width:220px; padding:10px 12px; border-radius:8px; border:1px solid #334155; background:#020617; color:#fff; }}
  button {{ padding:10px 16px; border-radius:8px; border:0; background:#0284c7; color:#fff; font-weight:600; cursor:pointer; }}
  button:hover {{ background:#0369a1; }}
  .badge {{ display:inline-block; padding:2px 8px; border-radius:6px; font-size:12px; font-weight:700; background:#0ea5e9; color:#020617; margin-right:6px; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="card">
    <h1>🔑 {SHOP_NAME} — Reseller API v1</h1>
    <p>Base URL: <code>{base_url}</code><br>Auth Header: <code>X-API-Key: rk_YOUR_API_KEY</code></p>
  </div>
  <div class="card">
    <h2>🧪 Interactive API Tester</h2>
    <div class="row">
      <input id="key" placeholder="Paste your rk_... API Key here">
      <button onclick="testApi('/api/balance')">Test /api/balance</button>
      <button onclick="testApi('/api/products')">Test /api/products</button>
    </div>
    <pre id="out" style="margin-top:12px">Click a button above to test...</pre>
  </div>
  <div class="card">
    <h3><span class="badge">GET</span> /api/balance</h3>
    <pre>curl -H "X-API-Key: rk_YOUR_KEY" {base_url}/api/balance</pre>
    <h3><span class="badge">GET</span> /api/products</h3>
    <pre>curl -H "X-API-Key: rk_YOUR_KEY" {base_url}/api/products</pre>
    <h3><span class="badge">POST</span> /api/order</h3>
    <pre>curl -X POST {base_url}/api/order \\
  -H "X-API-Key: rk_YOUR_KEY" -H "Content-Type: application/json" \\
  -d '{{"item_type":"tool","item_id":1,"qty":1,"note":"user@email.com"}}'</pre>
  </div>
</div>
<script>
async function testApi(path) {{
  const k = document.getElementById('key').value.trim();
  const out = document.getElementById('out');
  out.textContent = 'Loading...';
  try {{
    const r = await fetch(path, {{ headers: {{ 'X-API-Key': k }} }});
    out.textContent = JSON.stringify(await r.json(), null, 2);
  }} catch (e) {{ out.textContent = String(e); }}
}}
</script>
</body>
</html>"""


def _get_macrodroid_secret() -> str:
    return (
        os.getenv("MACRODROID_SECRET", "").strip()
        or (db.get_setting("macrodroid_secret", "") or "").strip()
    )


_SENSITIVE_KW_RE = re.compile(
    r"(otp|verification\s*code|verify\s*code|passcode|pin\b|password|cvv|secret|token|លេខសម្ងាត់|កូដសម្ងាត់)",
    re.IGNORECASE,
)


def _sanitize_macrodroid_text(raw: str) -> str:
    """Redact OTPs, PINs, account/card numbers, and sensitive keywords before forwarding."""
    txt = (raw or "").strip()
    if not txt:
        return "-"
    if _SENSITIVE_KW_RE.search(txt):
        return "[សារសម្ងាត់/OTP ត្រូវបានលាក់ដើម្បីសុវត្ថិភាព]"
    txt = re.sub(r"\b[\w.-]+@(?:bkrt|abaa|aba|aclb|wing)\b", "[ACCOUNT]", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\b\d{8,19}\b", "[REDACTED]", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if len(txt) > 220:
        txt = txt[:217] + "..."
    return html.escape(txt)


def _send_telegram_sync(chat_id: int, html_text: str, reply_markup: dict | None = None) -> None:
    if not BOT_TOKEN or not chat_id:
        return
    import urllib.request

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        payload: dict = {
            "chat_id": int(chat_id),
            "text": html_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "disable_notification": False,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url, data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=8):
            pass
    except Exception as exc:
        logger.warning("Telegram sync send failed for %s: %s", chat_id, type(exc).__name__)


def _edit_caption_sync(chat_id: int, msg_id: int, caption: str) -> bool:
    if not BOT_TOKEN or not chat_id or not msg_id:
        return False
    import urllib.request

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/editMessageCaption"
    try:
        body = json.dumps(
            {
                "chat_id": int(chat_id),
                "message_id": int(msg_id),
                "caption": caption,
                "parse_mode": "HTML",
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url, data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=8):
            return True
    except Exception:
        return False


def _notify_admins_sync(html_text: str, reply_markup: dict | None = None) -> None:
    """Send a Telegram notification to ADMIN_IDS from a worker thread without logging BOT_TOKEN."""
    for admin_id in ADMIN_IDS:
        _send_telegram_sync(admin_id, html_text, reply_markup=reply_markup)


def _serialize_free_resource(r: dict) -> dict:
    """Serialize a free_resources row for Mini App with clickable links and file flags."""
    rtype = str(r.get("res_type") or "text").lower()
    raw_url = str(r.get("url") or "").strip()
    items = []
    has_file = bool(r.get("file_id"))
    if rtype == "bundle" and raw_url:
        try:
            parsed = json.loads(raw_url)
            if isinstance(parsed, list):
                for it in parsed:
                    if not isinstance(it, dict):
                        continue
                    itype = str(it.get("type") or "").lower()
                    if itype == "link" and it.get("url"):
                        items.append({"type": "link", "url": str(it["url"]).strip(), "note": str(it.get("note") or "").strip()})
                    elif itype in ("video", "document", "photo") and it.get("file_id"):
                        has_file = True
                        items.append({"type": itype, "has_file": True, "note": str(it.get("note") or "").strip()})
        except Exception:
            pass
    elif rtype == "link" and raw_url:
        for u in raw_url.splitlines():
            u = u.strip()
            if u:
                items.append({"type": "link", "url": u, "note": ""})
    elif rtype in ("video", "document", "photo") and r.get("file_id"):
        items.append({"type": rtype, "has_file": True, "note": ""})
    return {
        "id": r["id"],
        "title": r.get("title", ""),
        "res_type": rtype,
        "description": r.get("description", "") or "",
        "has_file": has_file,
        "items": items,
    }


def _send_tg_api_sync(method: str, payload: dict) -> bool:
    if not BOT_TOKEN:
        return False
    import urllib.request

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    try:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url, data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=10):
            return True
    except Exception as exc:
        logger.warning("Telegram API %s failed: %s", method, type(exc).__name__)
        return False


def _deliver_free_resource_sync(chat_id: int, r: dict) -> None:
    """Deliver a free resource (file, links, or bundle) directly to user's Telegram chat."""
    rtype = str(r.get("res_type") or "text").lower()
    title = html.escape(str(r.get("title") or "Free Resource"))
    caption = (r.get("description") or "").strip()
    if rtype in ("video", "document", "photo") and r.get("file_id"):
        method = {"video": "sendVideo", "document": "sendDocument", "photo": "sendPhoto"}[rtype]
        payload = {"chat_id": int(chat_id), rtype: r["file_id"], "parse_mode": "HTML"}
        payload["caption"] = f"📚 <b>{title}</b>" + (f"\n\n{caption}" if caption else "")
        _send_tg_api_sync(method, payload)
        return
    if rtype == "bundle" and r.get("url"):
        try:
            attachments = json.loads(r["url"])
        except Exception:
            attachments = []
        if caption:
            _send_telegram_sync(chat_id, f"📚 <b>{title}</b>\n\n{caption}")
        for idx, item in enumerate(attachments):
            if not isinstance(item, dict):
                continue
            itype = str(item.get("type") or "").lower()
            note = (item.get("note") or "").strip()
            if itype == "link" and item.get("url"):
                kb = {"inline_keyboard": [[{"text": f"🔗 បើក Link {idx + 1}", "url": item["url"]}]]}
                _send_telegram_sync(chat_id, note or f"📚 <b>{title}</b>", reply_markup=kb)
            elif itype in ("video", "document", "photo") and item.get("file_id"):
                method = {"video": "sendVideo", "document": "sendDocument", "photo": "sendPhoto"}[itype]
                payload = {"chat_id": int(chat_id), itype: item["file_id"], "parse_mode": "HTML"}
                if note:
                    payload["caption"] = note
                _send_tg_api_sync(method, payload)
        return
    if rtype == "link" and r.get("url"):
        urls = [u.strip() for u in str(r["url"]).splitlines() if u.strip()]
        kb = {"inline_keyboard": [[{"text": "🔗 បើក Link / Download" if len(urls) == 1 else f"🔗 Link {i + 1}", "url": u}] for i, u in enumerate(urls)]}
        _send_telegram_sync(chat_id, f"📚 <b>{title}</b>" + (f"\n\n{caption}" if caption else "\n\n👇 ចុចប៊ូតុងខាងក្រោម៖"), reply_markup=kb)
        return
    _send_telegram_sync(chat_id, f"📚 <b>{title}</b>\n\n{caption or '📭'}")


def _extract_amount_currency(raw_text: str) -> tuple[float | None, str]:
    """Extract payment amount & currency (USD or KHR) from a Bakong notification string."""
    txt = raw_text or ""
    m_usd = re.search(r"(?i)(\d+(?:,\d{3})*(?:\.\d+)?)\s*(USD)\b", txt)
    if not m_usd:
        m_usd = re.search(r"\$\s*(\d+(?:,\d{3})*(?:\.\d+)?)", txt)
    if m_usd:
        try:
            val = float(m_usd.group(1).replace(",", ""))
            if val > 0:
                return round(val, 2), "USD"
        except ValueError:
            pass

    m_khr = re.search(r"(?i)(\d+(?:,\d{3})*(?:\.\d+)?)\s*(KHR|៛)", txt)
    if not m_khr:
        m_khr = re.search(r"(?i)\bKHR\s*(\d+(?:,\d{3})*(?:\.\d+)?)", txt)
    if m_khr:
        try:
            val = float(m_khr.group(1).replace(",", ""))
            if val > 0:
                return float(int(round(val))), "KHR"
        except ValueError:
            pass
    return None, "USD"


def _extract_tx_ref(raw_text: str) -> str:
    """Extract transaction reference when explicitly present in notification text (never invent)."""
    txt = raw_text or ""
    m = re.search(r"(?i)(?:ref(?:erence)?|tx(?:n)?|tr(?:x)?|id)\s*[:#-]?\s*([A-Z0-9_-]{6,40})", txt)
    return m.group(1).strip() if m else ""


def _verify_pending_khqr_from_macrodroid(raw_msg: str) -> bool:
    """Use MacroDroid alert as a fast trigger to verify matching PENDING KHQR via Bakong API.
    Returns True only if Bakong API confirmed PAID and claimed credit atomically.
    """
    amt, cur = _extract_amount_currency(raw_msg)
    if amt is None or not hasattr(db, "get_recent_pending_khqr_by_amount"):
        return False
    candidates = db.get_recent_pending_khqr_by_amount(amt, cur, max_age_minutes=30, limit=5)
    if not candidates:
        return False

    for row in candidates:
        md5 = str(row["md5"])
        paid, tx_id, reason = _check_bakong_paid(
            md5,
            float(row["amount"]),
            str(row.get("currency", "USD")),
            str(row.get("to_account", "")),
        )
        if paid:
            user_id = int(row["user_id"])
            amount = float(row["amount"])
            ok, new_bal, claim_reason = db.claim_and_credit_khqr(
                md5=md5,
                tx_id=tx_id or md5,
                user_id=user_id,
                amount=amount,
                username=row.get("username"),
                customer_name=row.get("customer_name", ""),
            )
            if ok:
                cap = (
                    f"✅ <b>បានទទួលប្រាក់ {fmt_price(amount)} ដោយស្វ័យប្រវត្តិ!</b>\n\n"
                    f"🧾 Transaction ID: <code>{(tx_id or md5)[:24]}</code>\n"
                    f"💰 ទឹកប្រាក់ Credit បច្ចុប្បន្នរបស់អ្នក៖ <b>{fmt_price(new_bal)}</b>"
                )
                if not _edit_caption_sync(int(row.get("chat_id", 0)), int(row.get("msg_id", 0)), cap):
                    _send_telegram_sync(user_id, cap)
                _notify_admins_sync(
                    f"💰 <b>Auto-KHQR (MacroDroid + Bakong API):</b> "
                    f"{html.escape(str(row.get('customer_name') or user_id))} បានដាក់ប្រាក់ <b>{fmt_price(amount)}</b>\n"
                    f"🧾 TX: <code>{(tx_id or md5)[:24]}</code>"
                )
                return True
            else:
                logger.info("MacroDroid-triggered claim skipped for %s (%s)", md5, claim_reason)
                return False
        if _is_bakong_paused_today() or "ec=17" in reason or "ec=19" in reason:
            return False
    return False


async def _update_khqr_alert_after_action(query, md5: str, status_line: str) -> None:
    """Keep remaining candidate buttons when multiple PENDING KHQR rows exist."""
    try:
        old_kb = query.message.reply_markup.inline_keyboard if (query.message and query.message.reply_markup) else ()
        rem_rows = [
            list(r)
            for r in old_kb
            if not any((getattr(b, "callback_data", "") or "").endswith(f":{md5}") for b in r)
        ]
        prev_txt = (
            query.message.text_html
            if (query.message and getattr(query.message, "text_html", None))
            else html.escape((query.message.text if query.message else "") or "")
        )
        if rem_rows:
            await query.edit_message_text(
                text=f"{prev_txt}\n{status_line}",
                reply_markup=InlineKeyboardMarkup(rem_rows),
                parse_mode="HTML",
            )
        else:
            await query.edit_message_text(
                text=f"{prev_txt}\n{status_line}\n\n✅ <i>បានដោះស្រាយបញ្ជីនេះរួចរាល់!</i>",
                parse_mode="HTML",
            )
    except Exception:
        pass


def _process_macrodroid_notification(raw_title: str, raw_body: str, app_name: str, ts: str) -> None:
    """Verify via Bakong API first; match YounLocker invoices or Deposit KHQR, else alert Admin."""
    raw_combined = f"{raw_title} {raw_body}"
    amt, cur = _extract_amount_currency(raw_combined)
    tx_ref = _extract_tx_ref(raw_combined)

    try:
        import younlocker_module
        yl_res = younlocker_module.handle_macrodroid_payment_sync(
            amt=amt,
            cur=cur,
            tx_ref=tx_ref,
            raw_title=_sanitize_macrodroid_text(raw_title),
            raw_body=_sanitize_macrodroid_text(raw_body),
            ts=ts,
            bot_token=BOT_TOKEN,
            admin_ids=list(ADMIN_IDS),
            check_bakong_paid_fn=_check_bakong_paid,
            get_bakong_account_fn=_get_bakong_account,
            is_bakong_paused_fn=_is_bakong_paused_today,
            currency=CURRENCY,
        )
        if yl_res.get("matched"):
            return
    except Exception as exc:
        logger.warning("YounLocker MacroDroid match error: %s", exc)

    if _verify_pending_khqr_from_macrodroid(raw_combined):
        return

    title = _sanitize_macrodroid_text(raw_title)
    body_txt = _sanitize_macrodroid_text(raw_body)
    candidates = (
        db.get_recent_pending_khqr_by_amount(amt, cur, max_age_minutes=30, limit=5)
        if (amt is not None and hasattr(db, "get_recent_pending_khqr_by_amount"))
        else []
    )

    reply_markup = None
    match_note = "ℹ️ <i>មិនទាន់ផ្គូផ្គងវិក្កយបត្រ PENDING បានទេ — រក្សា PENDING មិនបញ្ចូល Credit។</i>"
    if len(candidates) == 1:
        c = candidates[0]
        md5 = str(c["md5"])
        cname = html.escape(str(c.get("customer_name") or c["user_id"]))
        uname = f"@{html.escape(str(c['username']))}" if c.get("username") else f"ID: {c['user_id']}"
        c_amt = float(c["amount"])
        match_note = (
            f"👤 <b>ភ្ញៀវផ្គូផ្គង៖</b> {cname} ({uname})\n"
            f"💵 <b>ចំនួនទឹកប្រាក់៖</b> <b>{fmt_price(c_amt)}</b>\n"
            f"⏳ <i>រក្សា PENDING — Admin អាចចុច Approve ឬ Reject ខាងក្រោម៖</i>"
        )
        reply_markup = {
            "inline_keyboard": [
                [
                    {
                        "text": f"✅ Approve (+{fmt_price(c_amt)})",
                        "callback_data": f"admin:khqr_ok:{md5}",
                        "style": "success",
                    },
                    {
                        "text": "❌ Reject",
                        "callback_data": f"admin:khqr_no:{md5}",
                        "style": "danger",
                    },
                ]
            ]
        }
    elif len(candidates) > 1:
        lines = [
            f"⚠️ <i>មានវិក្កយបត្រ PENDING ចំនួន {len(candidates)} ដែលមានទឹកប្រាក់ដូចគ្នា — "
            "សូមជ្រើសរើស Approve ភ្ញៀវដែលត្រឹមត្រូវ ឬ Reject វិក្កយបត្រចាស់៖</i>"
        ]
        kb_rows = []
        for idx, c in enumerate(candidates, 1):
            md5 = str(c["md5"])
            cname = str(c.get("customer_name") or c["user_id"])
            uname = f"@{html.escape(str(c['username']))}" if c.get("username") else f"ID: {c['user_id']}"
            c_amt = float(c["amount"])
            ctime = str(c.get("created_at") or "")[-8:]
            lines.append(
                f"{idx}. <b>{html.escape(cname)}</b> ({uname}) • {fmt_price(c_amt)}"
                + (f" • <code>{html.escape(ctime)}</code>" if ctime else "")
            )
            short_nm = cname[:14]
            kb_rows.append(
                [
                    {
                        "text": f"✅ #{idx} {short_nm} (+{fmt_price(c_amt)})",
                        "callback_data": f"admin:khqr_ok:{md5}",
                        "style": "success",
                    },
                    {
                        "text": f"❌ Reject #{idx}",
                        "callback_data": f"admin:khqr_no:{md5}",
                        "style": "danger",
                    },
                ]
            )
        match_note = "\n".join(lines)
        reply_markup = {"inline_keyboard": kb_rows}

    alert_msg = (
        f"🚨 <b>មានប្រាក់ចូល {app_name} (MacroDroid)!</b>\n\n"
        f"🕒 ពេលវេលា៖ <code>{ts}</code>\n"
        + (f"📌 ចំណងជើង៖ {title}\n" if title and title != "-" else "")
        + f"📝 សង្ខេប៖ {body_txt}\n\n"
        + match_note
    )
    _notify_admins_sync(alert_msg, reply_markup=reply_markup)


def _verify_tg_webapp_init_data(init_data: str) -> dict | None:
    """Verify Telegram WebApp initData HMAC-SHA256 signature using BOT_TOKEN."""
    if not init_data or not BOT_TOKEN:
        return None
    try:
        parsed = parse_qs(init_data, keep_blank_values=True)
        recv_hash = (parsed.get("hash") or [""])[0]
        if not recv_hash:
            return None
        pairs = []
        for k in sorted(parsed.keys()):
            if k == "hash":
                continue
            pairs.append(f"{k}={parsed[k][0]}")
        data_check_string = "\n".join(pairs)
        secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
        calc_hash = hmac.new(
            secret_key, data_check_string.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(calc_hash, recv_hash):
            return None
        user_raw = (parsed.get("user") or [""])[0]
        return json.loads(user_raw) if user_raw else None
    except Exception:
        return None


def _deliver_camstore_sync(user_id: int, order_id: int, prod: dict, qty: int) -> tuple[bool, str]:
    """Deliver CamStore digital item synchronously from Mini App worker thread."""
    import order_notifier

    total = round(float(prod["price"]) * qty, 2)
    prod_id = int(prod["id"])
    cs_pid = db.get_setting(f"camstore_map:{prod_id}")
    if not cs_pid:
        order_notifier.notify_customer_order_sync(
            user_id=user_id,
            order_id=order_id,
            item_name=f"{prod['name']} x{qty}",
            amount=total,
            order_type="DIGITAL_BUY",
            delivery_mode="MANUAL",
            status="PENDING",
            currency=CURRENCY,
            bot_token=BOT_TOKEN,
        )
        return True, ""

    bought_key = f"cs_bought:{order_id}:{prod_id}"
    if db.get_setting(bought_key):
        logger.info("MiniApp CamStore buy already processed for order #%s pid=%s", order_id, prod_id)
        return True, ""

    cs_res = _camstore_buy(str(cs_pid), qty)
    logger.info("MiniApp CamStore buy order #%s pid=%s cs_pid=%s -> %s", order_id, prod_id, cs_pid, cs_res)
    delivered_txt = _format_camstore_delivered_data((cs_res or {}).get("delivered_data"))[:3500]
    if cs_res and cs_res.get("ok") and delivered_txt:
        db.set_setting(bought_key, "1")
        db.update_order_status(order_id, "completed")
        order_notifier.notify_customer_order_sync(
            user_id=user_id,
            order_id=order_id,
            item_name=f"{prod['name']} x{qty}",
            amount=total,
            order_type="DIGITAL_BUY",
            delivery_mode="INSTANT",
            status="COMPLETED",
            delivery_info=delivered_txt,
            currency=CURRENCY,
            bot_token=BOT_TOKEN,
        )
        return True, delivered_txt

    err_kind, err_detail = _camstore_error_kind(cs_res)
    if err_kind == "out_of_stock":
        db.update_product_stock(prod_id, 0)
        _CS_STOCK_CACHE["ts"] = 0.0
    else:
        cur_p = db.get_product(prod_id)
        if cur_p:
            db.update_product_stock(prod_id, int(cur_p.get("stock", 0)) + qty)

    refund = round(float(prod["price"]) * qty, 2)
    new_bal = db.add_user_credit(user_id, refund)
    db.update_order_status(order_id, "cancelled")

    if err_kind == "out_of_stock":
        user_hdr = f"⚠️ <b>សូមអភ័យទោស! ទំនិញ #{order_id} អស់ស្តុកនៅប្រព័ន្ធមេហើយ</b>"
        short_err = f"អស់ស្តុកនៅប្រព័ន្ធមេ! បានសង {fmt_price(refund)} ចូល Credit វិញហើយ។"
    else:
        user_hdr = f"⚠️ <b>សូមអភ័យទោស! ប្រព័ន្ធផ្គត់ផ្គង់ទំនិញ #{order_id} មានបញ្ហាបណ្ដោះអាសន្ន</b>"
        short_err = f"ប្រព័ន្ធផ្គត់ផ្គង់មានបញ្ហាបណ្ដោះអាសន្ន! បានសង {fmt_price(refund)} ចូល Credit វិញហើយ។"

    _send_telegram_sync(
        user_id,
        f"{user_hdr}\n\n"
        f"💰 ប្រព័ន្ធបានបង្វិលទឹកប្រាក់ <b>{fmt_price(refund)}</b> ចូល Credit របស់អ្នកវិញហើយ!\n"
        f"🪙 Credit បច្ចុប្បន្ន៖ <b>{fmt_price(new_bal)}</b>",
    )
    threading.Thread(
        target=_notify_admins_sync,
        args=(
            f"⚠️ <b>Mini App CamStore KH បរាជ័យសម្រាប់ #{order_id}</b>\n"
            f"📦 {html.escape(str(prod['name']))} x{qty} (CS:{html.escape(str(cs_pid))})\n"
            f"❌ <code>{html.escape(err_detail[:280])}</code>\n"
            f"💰 បានបង្វិល {fmt_price(refund)} ចូល Credit ភ្ញៀវវិញរួចរាល់។",
        ),
        daemon=True,
    ).start()
    return False, short_err


def start_health_server() -> None:
    """Start HTTP healthcheck, Reseller JSON API, and MacroDroid notification server when PORT is set."""
    port_str = os.getenv("PORT", "").strip() or os.getenv("SERVER_PORT", "").strip()
    if not port_str.isdigit():
        return
    port = int(port_str)

    class _HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path in ("/", "/health"):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"OK")
                return

            if parsed.path in ("/webapp", "/webapp/"):
                wa_path = os.path.join(os.path.dirname(__file__), "webapp.html")
                if not os.path.exists(wa_path):
                    _send_json(self, 404, {"ok": False, "error": "webapp.html not found"})
                    return
                with open(wa_path, "rb") as f:
                    content = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
                return

            if parsed.path == "/webapp/api/init":
                try:
                    tg_user = _verify_tg_webapp_init_data(self.headers.get("X-Tg-Init-Data", ""))
                    if not tg_user:
                        _send_json(self, 401, {"ok": False, "error": "Invalid Telegram initData"})
                        return
                    uid = int(tg_user["id"])
                    import all_in_one_db as aiodb
                    import buy_rent_db as brdb
                    qs_wa = parse_qs(parsed.query)
                    force_sync = (qs_wa.get("refresh", ["0"])[0] == "1")
                    if force_sync and hasattr(db, "_READ_CACHE"):
                        db._READ_CACHE.clear()
                    prods = db.get_all_products(active_only=True)
                    if force_sync:
                        try:
                            _sync_camstore_stock_sync(prods, force=True)
                        except Exception:
                            pass
                    else:
                        threading.Thread(
                            target=_sync_camstore_stock_sync,
                            args=(list(prods),),
                            kwargs={"force": False},
                            daemon=True,
                        ).start()
                    buy_tools = brdb.list_tools(buy_only=True, available_only=True)
                    tools = brdb.list_tools(rent_only=True, available_only=True)
                    orders = db.get_user_orders(uid, limit=15)
                    rich_orders = []
                    for o in orders:
                        full_o = db.get_order(o["id"]) if hasattr(db, "get_order") else None
                        items = (full_o or {}).get("items", [])
                        rich_orders.append(
                            {
                                "id": o["id"],
                                "total_amount": float(o["total_amount"]),
                                "status": o["status"],
                                "payment_method": o.get("payment_method", ""),
                                "created_at": o["created_at"],
                                "items": [
                                    {
                                        "name": it.get("product_name", "Item"),
                                        "qty": int(it.get("quantity", 1)),
                                        "price": float(it.get("price", 0)),
                                    }
                                    for it in items
                                ],
                            }
                        )
                    for bo in brdb.get_user_br_orders(uid, limit=15):
                        rich_orders.append(
                            {
                                "id": bo["order_code"],
                                "order_type": bo.get("order_type", ""),
                                "total_amount": float(bo["amount_paid"]),
                                "status": bo["status"],
                                "payment_method": "Credit",
                                "created_at": bo["created_at"],
                                "cust_username": bo.get("cust_username", "") or "",
                                "cust_gmail": bo.get("cust_gmail", "") or "",
                                "cust_phone": bo.get("cust_phone", "") or "",
                                "items": [
                                    {
                                        "name": f"[{bo['order_type']}] {bo['tool_name']}" + (f" ({bo['rental_duration']})" if bo.get("rental_duration") else ""),
                                        "qty": 1,
                                        "price": float(bo["amount_paid"]),
                                    }
                                ],
                            }
                        )
                    import younlocker_db as yldb
                    for yo in yldb.get_user_orders(uid, limit=15):
                        rich_orders.append(
                            {
                                "id": yo["order_code"],
                                "order_type": "INSTANT_SOURCE",
                                "total_amount": float(yo["amount_paid"]),
                                "status": yo["api_status"],
                                "payment_method": "Bakong KHQR",
                                "created_at": yo["created_at"],
                                "items": [
                                    {
                                        "name": f"⚡ {yo['service_name']}" + (f" (Ref: {yo['api_reference_id']})" if yo.get("api_reference_id") else ""),
                                        "qty": 1,
                                        "price": float(yo["amount_paid"]),
                                    }
                                ],
                            }
                        )
                    rich_orders.sort(key=lambda x: str(x.get("created_at", "")), reverse=True)
                    _send_json(
                        self,
                        200,
                        {
                            "ok": True,
                            "user_id": uid,
                            "shop_name": SHOP_NAME,
                            "currency": CURRENCY,
                            "shop_notice": (db.get_setting("shop_notice", "") or "").strip(),
                            "contact_url": ADMIN_CONTACT_URL,
                            "user_name": tg_user.get("first_name") or "Customer",
                            "credit": db.get_user_credit(uid),
                            "brands": db.get_brands(),
                            "products": [
                                {
                                    "id": p["id"],
                                    "name": p["name"],
                                    "category": p["category"],
                                    "price": float(p["price"]),
                                    "stock": int(p["stock"]),
                                    "description": p.get("description", ""),
                                }
                                for p in prods
                            ],
                            "buy_tools": [
                                {
                                    "id": t["id"],
                                    "name": t["name"],
                                    "category": t.get("category", "Tool"),
                                    "price": float(t.get("buy_price") or 0),
                                    "delivery_mode": t.get("buy_delivery_mode", "INSTANT"),
                                    "description": str(t.get("description") or "").replace("Instant YounLocker Service", "Instant").replace("YounLocker Service", "Instant"),
                                    "dynamic_fields": brdb.list_tool_fields(t["id"], scope="BUY", include_skip=False),
                                }
                                for t in buy_tools
                            ],
                            "tools": [
                                {
                                    "id": t["id"],
                                    "name": t["name"],
                                    "category": t.get("category", "Tool"),
                                    "deal_type": "rent",
                                    "duration": (
                                        next(
                                            (
                                                lbl
                                                for lbl, p in sorted(
                                                    [
                                                        (str(t.get("rent_hours_label") or "").strip() or "Hourly", float(t.get("rent_hourly_price") or 0)),
                                                        (str(t.get("rent_daily_label") or "").strip() or (str(t.get("rent_hours_label") or "").strip() if float(t.get("rent_hourly_price") or 0) <= 0 else "") or "Daily", float(t.get("rent_daily_price") or 0)),
                                                        (str(t.get("rent_monthly_label") or "").strip() or "Monthly", float(t.get("rent_monthly_price") or 0)),
                                                        (str(t.get("rent_yearly_label") or "").strip() or "Yearly", float(t.get("rent_yearly_price") or 0)),
                                                    ],
                                                    key=lambda x: x[1],
                                                )
                                                if p > 0
                                            ),
                                            "",
                                        )
                                    ),
                                    "rent_hours_label": str(t.get("rent_hours_label") or "").strip(),
                                    "rent_daily_label": str(t.get("rent_daily_label") or "").strip(),
                                    "rent_monthly_label": str(t.get("rent_monthly_label") or "").strip(),
                                    "rent_yearly_label": str(t.get("rent_yearly_label") or "").strip(),
                                    "rent_hourly_price": float(t.get("rent_hourly_price") or 0),
                                    "rent_daily_price": float(t.get("rent_daily_price") or 0),
                                    "rent_monthly_price": float(t.get("rent_monthly_price") or 0),
                                    "rent_yearly_price": float(t.get("rent_yearly_price") or 0),
                                    "price": min(
                                        [float(t.get(k) or 0) for k in ("rent_hourly_price", "rent_daily_price", "rent_monthly_price", "rent_yearly_price") if float(t.get(k) or 0) > 0] or [0.0]
                                    ),
                                    "stock": 1 if t.get("is_available", 1) else 0,
                                    "description": str(t.get("description") or "").replace("Instant YounLocker Service", "Instant").replace("YounLocker Service", "Instant"),
                                    "dynamic_fields": brdb.list_tool_fields(t["id"], scope="RENT", include_skip=False),
                                }
                                for t in tools
                            ],
                            "orders": rich_orders,
                            "phone_brands": aiodb.PHONE_BRANDS,
                            "phones": [
                                {
                                    "id": ph["id"],
                                    "brand": aiodb.normalize_phone_brand(ph["brand"], ph["model_name"]),
                                    "model_name": ph["model_name"],
                                    "condition": ph["condition"],
                                    "storage": ph["storage"],
                                    "color": ph["color"],
                                    "specs": ph["specs"],
                                    "condition_desc": ph["condition_desc"],
                                    "price": float(ph["price"]),
                                    "stock": int(ph["stock"]),
                                    "status": ph["status"],
                                }
                                for ph in aiodb.list_mobile_phones(available_only=False)
                            ],
                            "promotions": aiodb.list_promotions(active_only=True),
                            "yl_services": [
                                {
                                    "service_id": ys["service_id"],
                                    "group_name": ys.get("group_name", "General"),
                                    "service_name": ys["service_name"],
                                    "price": float(ys.get("selling_price") or 0),
                                    "delivery_time": ys.get("delivery_time", ""),
                                    "requires_custom": json.loads(ys.get("requires_custom_json") or "[]"),
                                }
                                for ys in yldb.list_services(enabled_only=True)
                            ],
                            "resources": [
                                _serialize_free_resource(r)
                                for r in (db.get_free_resources() if hasattr(db, "get_free_resources") else [])
                            ],
                            "loyalty": aiodb.get_loyalty(uid),
                            "sickw_services": [
                                {
                                    "service_id": ss["service_id"],
                                    "service_name": ss["service_name"],
                                    "price": float(ss.get("selling_price") or 0),
                                }
                                for ss in (__import__("sickw_db").list_services(enabled_only=True))
                            ],
                            "sickw_checks": __import__("sickw_db").list_user_checks(uid, limit=15),
                        },
                    )
                except Exception as exc:
                    logger.exception("/webapp/api/init error: %s", exc)
                    _send_json(self, 500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
                return

            if parsed.path in ("/api/docs", "/api/v1/docs"):
                host = self.headers.get("Host") or "localhost"
                base = os.getenv("RENDER_EXTERNAL_URL", "").strip() or f"https://{host}"
                html = _build_api_docs_html(base.rstrip("/")).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if parsed.path.startswith("/api/"):
                qs = parse_qs(parsed.query)
                reseller = _api_auth_reseller(self, qs)
                if not reseller:
                    _send_json(self, 401, {"ok": False, "error": "Invalid or missing X-API-Key"})
                    return
                uid = int(reseller["user_id"])
            if hasattr(db, "is_user_frozen") and db.is_user_frozen(uid):
                _send_json(self, 403, {"ok": False, "error": "Account is frozen"})
                return
                disc = float(reseller["discount_pct"])

                if parsed.path == "/api/balance":
                    _send_json(
                        self,
                        200,
                        {
                            "ok": True,
                            "user_id": uid,
                            "credit_balance": db.get_user_credit(uid),
                            "discount_pct": disc,
                        },
                    )
                    return

                if parsed.path == "/api/products":
                    mult = max(0.0, 1.0 - disc / 100.0)
                    prods = [
                        {
                            "id": p["id"],
                            "name": p["name"],
                            "category": p["category"],
                            "price": round(float(p["price"]) * mult, 2),
                            "base_price": float(p["price"]),
                            "stock": int(p["stock"]),
                        }
                        for p in db.get_all_products(active_only=True)
                    ]
                    tools = [
                        {
                            "id": t["id"],
                            "name": t["name"],
                            "deal_type": t["deal_type"],
                            "duration": t.get("duration", ""),
                            "price": round(float(t["price"]) * mult, 2),
                            "base_price": float(t["price"]),
                            "stock": int(t.get("stock", 1)),
                        }
                        for t in db.get_tool_rentals(active_only=True)
                    ]
                    _send_json(
                        self,
                        200,
                        {"ok": True, "discount_pct": disc, "products": prods, "tools": tools},
                    )
                    return

            _send_json(self, 404, {"ok": False, "error": "Not found"})

        def do_POST(self):
            try:
                self._do_POST_inner()
            except Exception as exc:
                logger.exception("HTTP do_POST error on %s", getattr(self, "path", "?"))
                try:
                    _send_json(self, 500, {"ok": False, "error": f"Server error: {str(exc)[:180]}"})
                except Exception:
                    pass

        def _do_POST_inner(self):
            parsed = urlparse(self.path)
            if parsed.path.startswith("/webapp/api/"):
                tg_user = _verify_tg_webapp_init_data(self.headers.get("X-Tg-Init-Data", ""))
                if not tg_user:
                    _send_json(self, 401, {"ok": False, "error": "Invalid Telegram initData"})
                    return
                uid = int(tg_user["id"])
                if hasattr(db, "is_user_frozen") and db.is_user_frozen(uid):
                    _send_json(self, 403, {"ok": False, "error": "គណនីរបស់អ្នកត្រូវបានបង្កក"})
                    return
                length = int(self.headers.get("Content-Length", "0") or 0)
                try:
                    data = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                except Exception:
                    _send_json(self, 400, {"ok": False, "error": "Invalid JSON"})
                    return

                if parsed.path == "/webapp/api/buy":
                    pid = int(data.get("product_id", 0) or 0)
                    qty = max(1, int(data.get("qty", 1) or 1))
                    phone_in = str(data.get("phone", "") or "").strip()[:80]
                    addr_in = str(data.get("address", "") or "").strip()[:220]
                    p = db.get_product(pid)
                    if not p or not p.get("is_active", 1):
                        _send_json(self, 404, {"ok": False, "error": "រកមិនឃើញទំនិញទេ"})
                        return
                    is_camstore = bool(db.get_setting(f"camstore_map:{pid}"))
                    if is_camstore:
                        _sync_camstore_stock_sync([p], force=True)
                        p = db.get_product(pid) or p
                    if int(p["stock"]) < qty:
                        _send_json(self, 400, {"ok": False, "error": f"ស្តុកនៅសល់តែ {p['stock']}"})
                        return
                    is_digital = is_camstore or str(p.get("category", "")).strip().lower() == "digital tools"
                    if not is_digital and (not phone_in or not addr_in):
                        _send_json(self, 400, {"ok": False, "error": "សូមបញ្ចូលលេខទូរស័ព្ទ និងទីតាំងដឹកជញ្ជូន!"})
                        return
                    total = round(float(p["price"]) * qty, 2)
                    if not db.deduct_user_credit(uid, total):
                        _send_json(self, 402, {"ok": False, "error": "Credit មិនគ្រប់គ្រាន់ទេ សូមដាក់ប្រាក់បន្ថែម!"})
                        return
                    order_id, _, _ = db.create_direct_order(
                        user_id=uid,
                        username=tg_user.get("username"),
                        customer_name=tg_user.get("first_name") or "Customer",
                        product_id=pid,
                        quantity=qty,
                    )
                    if not is_digital:
                        with db.get_conn() as conn:
                            conn.execute("UPDATE orders SET phone = ?, address = ? WHERE id = ?", (phone_in, addr_in, order_id))
                    ship_line = f"\n📞 {html.escape(phone_in)}\n📍 {html.escape(addr_in)}" if not is_digital else ""
                    threading.Thread(
                        target=_notify_admins_sync,
                        args=(
                            f"📱 <b>Mini App Order #{order_id}</b>\n\n"
                            f"👤 {html.escape(str(tg_user.get('first_name') or uid))}\n"
                            f"📦 {html.escape(str(p['name']))} x{qty}\n"
                            f"💰 <b>{fmt_price(total)}</b> (កាត់ Credit រួច){ship_line}",
                        ),
                        daemon=True,
                    ).start()
                    delivered_ok, delivered_info = _deliver_camstore_sync(uid, order_id, p, qty)
                    _send_json(
                        self,
                        200,
                        {
                            "ok": delivered_ok,
                            "order_id": order_id,
                            "delivered_data": delivered_info if delivered_ok else "",
                            "error": "" if delivered_ok else delivered_info,
                            "new_balance": db.get_user_credit(uid),
                        },
                    )
                    return

                if parsed.path == "/webapp/api/phone_buy":
                    import all_in_one_db as aiodb
                    pid = int(data.get("phone_id", 0) or 0)
                    qty = max(1, int(data.get("qty", 1) or 1))
                    chosen_color = str(data.get("color", "") or "").strip()[:60]
                    note = str(data.get("note", "") or "").strip()[:250] or "-"
                    ph = aiodb.get_mobile_phone(pid)
                    if not ph or int(ph["stock"]) < qty:
                        _send_json(self, 400, {"ok": False, "error": f"ស្តុកនៅសល់តែ {int(ph['stock']) if ph else 0} ប៉ុណ្ណោះ"})
                        return
                    price = round(float(ph["price"]) * qty, 2)
                    if not db.deduct_user_credit(uid, price):
                        _send_json(self, 402, {"ok": False, "error": "Credit មិនគ្រប់គ្រាន់ទេ!"})
                        return
                    ok, order, err = aiodb.create_mobile_order(
                        user_id=uid,
                        username=tg_user.get("username"),
                        customer_name=tg_user.get("first_name") or "Customer",
                        phone_id=pid,
                        quantity=qty,
                        delivery_note=note,
                        tx_ref=f"wa_mob:{uid}:{pid}:{int(time.time() * 1000)}",
                        selected_color=chosen_color,
                    )
                    if not ok or not order:
                        db.add_user_credit(uid, price)
                        _send_json(self, 400, {"ok": False, "error": err})
                        return
                    import order_notifier
                    aiodb.add_loyalty_points(uid, max(1, int(price)))
                    aiodb.log_audit(uid, "WA_MOBILE_ORDER", order["order_code"], order["phone_title"])
                    order_notifier.notify_customer_order_sync(
                        user_id=uid,
                        order_id=order["order_code"],
                        item_name=f"{order['phone_title']} x{qty}",
                        amount=price,
                        order_type="MOBILE_BUY",
                        delivery_mode="MANUAL",
                        status="PENDING",
                        currency=CURRENCY,
                        bot_token=BOT_TOKEN,
                    )
                    threading.Thread(
                        target=_notify_admins_sync,
                        args=(
                            f"📱 <b>Mini App Mobile Order #{order['order_code']}</b>\n👤 {html.escape(str(tg_user.get('first_name') or uid))}\n📱 {html.escape(order['phone_title'])} x{qty}\n💵 {fmt_price(price)}\n📍 <code>{html.escape(note)}</code>",
                            {
                                "inline_keyboard": [
                                    [{"text": "📦 Open Mobile Order", "callback_data": f"aio_adm:m_view:{order['id']}", "style": "primary"}],
                                    [{"text": "📱 Manage Mobile Orders", "callback_data": "aio_adm:m_orders", "style": "success"}],
                                ]
                            },
                        ),
                        daemon=True,
                    ).start()
                    _send_json(self, 200, {"ok": True, "order_id": order["order_code"], "new_balance": db.get_user_credit(uid)})
                    return

                if parsed.path == "/webapp/api/br_buy":
                    import buy_rent_db as brdb, buy_rent_module as brm
                    tid = int(data.get("tool_id", 0) or 0)
                    it = brdb.get_tool(tid)
                    if not it or not it.get("buy_enabled") or not it.get("is_available", 1):
                        _send_json(self, 404, {"ok": False, "error": "រកមិនឃើញ Tool នេះទេ"})
                        return
                    total = round(float(it.get("buy_price") or 0), 2)
                    if total <= 0:
                        _send_json(self, 400, {"ok": False, "error": "តម្លៃមិនត្រឹមត្រូវ"})
                        return
                    dyn_defs = brdb.list_tool_fields(tid, scope="BUY", include_skip=False)
                    raw_df = data.get("dynamic_fields") or {}
                    if not isinstance(raw_df, dict):
                        raw_df = {}
                    clean_df: dict[str, str] = {}
                    for fd in dyn_defs:
                        fn = str(fd.get("field_name") or "")
                        val = str(raw_df.get(fn) or "").strip()[:300]
                        err = brm.validate_dynamic_field_value(fd.get("field_type", "TEXT"), fn, fd.get("mode", "REQUIRED"), val)
                        if err:
                            _send_json(self, 400, {"ok": False, "error": err})
                            return
                        clean_df[fn] = val
                    if not db.deduct_user_credit(uid, total):
                        _send_json(self, 402, {"ok": False, "error": "Credit មិនគ្រប់គ្រាន់ទេ សូមដាក់ប្រាក់បន្ថែម!"})
                        return
                    mode = str(it.get("buy_delivery_mode") or "INSTANT").upper()
                    cname = tg_user.get("first_name") or "Customer"
                    uname = f"@{tg_user.get('username')}" if tg_user.get("username") else f"ID: {uid}"
                    cust_u = str(data.get("cust_username", "") or "").strip()[:120]
                    cust_g = str(data.get("cust_gmail", "") or "").strip()[:160]
                    cust_p = str(data.get("cust_phone", "") or "").strip()[:60]
                    order = brdb.create_br_order(
                        user_id=uid,
                        username=tg_user.get("username"),
                        customer_name=cname,
                        tool_id=tid,
                        tool_name=str(it["name"]),
                        order_type="BUY",
                        rental_duration="",
                        amount_paid=total,
                        delivery_mode=mode,
                        payment_tx_ref=f"wa_br_buy:{uid}:{tid}:{int(time.time() * 1000)}",
                        initial_status="PENDING",
                        cust_username=cust_u,
                        cust_gmail=cust_g,
                        cust_phone=cust_p,
                        dynamic_fields=clean_df,
                    )
                    df_html = brm.format_dynamic_fields_html(order, for_admin=True)
                    cust_info_block = f"\n{df_html}" if df_html else ""
                    import order_notifier, younlocker_db as yldb, younlocker_module as ylm
                    imp = yldb.get_imported_by_tool_id(tid)
                    if imp:
                        ok_yl, ref_or_err = ylm.submit_imported_br_order_sync(order, str(imp["service_id"]))
                        done_now, code_now = (False, "")
                        if ok_yl:
                            done_now, code_now = ylm.poll_single_imported_br_order_sync(order["id"], BOT_TOKEN)
                        else:
                            brdb.mark_delivery_failed(order["id"], ref_or_err)
                        deliv_msg = (code_now or "Completed") if done_now else (f"🔖 Provider Ref: {ref_or_err}\n⏳ កំពុងដំណើរការ..." if ok_yl else "")
                        if not done_now:
                            order_notifier.notify_customer_order_sync(
                                user_id=uid,
                                order_id=order["order_code"],
                                item_name=str(it["name"]),
                                amount=total,
                                order_type="TOOL_BUY",
                                delivery_mode="MANUAL",
                                status="PROCESSING" if ok_yl else "PENDING",
                                delivery_info=deliv_msg,
                                currency=CURRENCY,
                                bot_token=BOT_TOKEN,
                            )
                        threading.Thread(
                            target=_notify_admins_sync,
                            args=(
                                f"🌐 <b>Mini App Imported YL Buy #{order['order_code']}</b>\n👤 {html.escape(str(cname))} ({html.escape(uname)})\n🛠️ {html.escape(str(it['name']))}\n💵 {fmt_price(total)} • {'✅ COMPLETED' if done_now else ('Ref: ' + html.escape(ref_or_err) if ok_yl else 'FAILED: ' + html.escape(ref_or_err))}{cust_info_block}",
                                {"inline_keyboard": [[{"text": "📦 Open Order", "callback_data": f"br_adm:ord_view:{order['id']}", "style": "primary"}]]},
                            ),
                            daemon=True,
                        ).start()
                        _send_json(self, 200, {"ok": True, "order_id": order["order_code"], "delivered_data": deliv_msg, "new_balance": db.get_user_credit(uid)})
                        return
                    delivered_txt = ""
                    if mode == "INSTANT":
                        link = str(it.get("access_link") or "")
                        instr = str(it.get("login_instructions") or "")
                        delivered_txt = "\n\n".join([x for x in [f"🔗 Link: {link}" if link else "", f"📋 Instructions:\n{instr}" if instr else ""] if x])
                        brdb.save_order_delivery(order["id"], access_link=link, file_id=it.get("file_id"), login_instructions=instr, delivered_by=0)
                        brdb.update_br_order_status(order["id"], "COMPLETED", changed_by=0, note="Mini App Instant Delivery")
                        order_notifier.notify_customer_order_sync(
                            user_id=uid,
                            order_id=order["order_code"],
                            item_name=str(it["name"]),
                            amount=total,
                            order_type="TOOL_BUY",
                            delivery_mode="INSTANT",
                            status="COMPLETED",
                            delivery_info=delivered_txt,
                            currency=CURRENCY,
                            bot_token=BOT_TOKEN,
                        )
                        threading.Thread(
                            target=_notify_admins_sync,
                            args=(
                                f"🛒 <b>Mini App Instant Buy #{order['order_code']}</b>\n👤 {html.escape(str(cname))} ({html.escape(uname)})\n🛠️ {html.escape(str(it['name']))}\n💵 {fmt_price(total)} • ✅ COMPLETED{cust_info_block}",
                            ),
                            daemon=True,
                        ).start()
                    else:
                        order_notifier.notify_customer_order_sync(
                            user_id=uid,
                            order_id=order["order_code"],
                            item_name=str(it["name"]),
                            amount=total,
                            order_type="TOOL_BUY",
                            delivery_mode="MANUAL",
                            status="PENDING",
                            currency=CURRENCY,
                            bot_token=BOT_TOKEN,
                        )
                        threading.Thread(
                            target=_notify_admins_sync,
                            args=(
                                f"🛒 <b>Mini App Buy Tool #{order['order_code']}</b>\n👤 {html.escape(str(cname))} ({html.escape(uname)})\n🛠️ {html.escape(str(it['name']))}\n💵 {fmt_price(total)} • PENDING{cust_info_block}",
                                {"inline_keyboard": [[{"text": "📦 Open Order", "callback_data": f"br_adm:ord_view:{order['id']}", "style": "primary"}]]},
                            ),
                            daemon=True,
                        ).start()
                    _send_json(self, 200, {"ok": True, "order_id": order["order_code"], "delivered_data": delivered_txt, "new_balance": db.get_user_credit(uid)})
                    return

                if parsed.path == "/webapp/api/rent":
                    import buy_rent_db as brdb
                    tid = int(data.get("tool_id", 0) or 0)
                    qty = max(1, int(data.get("qty", 1) or 1))
                    req_dur = str(data.get("duration", "") or "").upper()
                    note = str(data.get("note", "") or "").strip()[:300] or "-"
                    it = brdb.get_tool(tid)
                    if not it or not it.get("rent_enabled") or not it.get("is_available", 1):
                        _send_json(self, 404, {"ok": False, "error": "រកមិនឃើញ Tool នេះទេ"})
                        return
                    dur_opts = [
                        (k, float(it.get(f) or 0))
                        for k, f in [("HOURLY", "rent_hourly_price"), ("DAILY", "rent_daily_price"), ("MONTHLY", "rent_monthly_price"), ("YEARLY", "rent_yearly_price")]
                        if float(it.get(f) or 0) > 0
                    ]
                    if not dur_opts:
                        _send_json(self, 400, {"ok": False, "error": "Tool នេះមិនមានតម្លៃជួលទេ"})
                        return
                    picked = next((x for x in dur_opts if x[0] == req_dur), dur_opts[0])
                    dur_key, unit_price = picked
                    total = round(unit_price * qty, 2)
                    import buy_rent_module as brm
                    dyn_defs = brdb.list_tool_fields(tid, scope="RENT", include_skip=False)
                    raw_df = data.get("dynamic_fields") or {}
                    if not isinstance(raw_df, dict):
                        raw_df = {}
                    clean_df: dict[str, str] = {}
                    for fd in dyn_defs:
                        fn = str(fd.get("field_name") or "")
                        val = str(raw_df.get(fn) or "").strip()[:300]
                        err = brm.validate_dynamic_field_value(fd.get("field_type", "TEXT"), fn, fd.get("mode", "REQUIRED"), val)
                        if err:
                            _send_json(self, 400, {"ok": False, "error": err})
                            return
                        clean_df[fn] = val
                    if not db.deduct_user_credit(uid, total):
                        _send_json(self, 402, {"ok": False, "error": "Credit មិនគ្រប់គ្រាន់ទេ សូមដាក់ប្រាក់បន្ថែម!"})
                        return
                    uname = f"@{tg_user.get('username')}" if tg_user.get("username") else f"ID: {uid}"
                    cname = tg_user.get("first_name") or "Customer"
                    order = brdb.create_br_order(
                        user_id=uid,
                        username=tg_user.get("username"),
                        customer_name=cname,
                        tool_id=tid,
                        tool_name=str(it["name"]),
                        order_type="RENT",
                        rental_duration=dur_key,
                        amount_paid=total,
                        delivery_mode=str(it.get("rent_delivery_mode") or "MANUAL"),
                        payment_tx_ref=f"wa_rent:{uid}:{tid}:{int(time.time() * 1000)}",
                        initial_status="PENDING",
                        dynamic_fields=clean_df,
                    )
                    df_html = brm.format_dynamic_fields_html(order, for_admin=True)
                    df_suffix = f"\n{df_html}" if df_html else ""
                    import order_notifier, younlocker_db as yldb, younlocker_module as ylm
                    imp = yldb.get_imported_by_tool_id(tid)
                    yl_note = ""
                    rent_status = "PENDING"
                    deliv_info = ""
                    done_now = False
                    if imp:
                        ok_yl, ref_or_err = ylm.submit_imported_br_order_sync(order, str(imp["service_id"]))
                        if ok_yl:
                            done_now, code_now = ylm.poll_single_imported_br_order_sync(order["id"], BOT_TOKEN)
                            if done_now:
                                rent_status = "COMPLETED"
                                deliv_info = code_now or "Completed"
                                yl_note = f"\n🌐 <b>YounLocker Ref:</b> <code>{html.escape(ref_or_err)}</code>\n✅ <b>Result:</b> <code>{html.escape(deliv_info)}</code>"
                            else:
                                rent_status = "PROCESSING"
                                deliv_info = f"🔖 Provider Ref: {ref_or_err}"
                                yl_note = f"\n🌐 <b>YounLocker Ref:</b> <code>{html.escape(ref_or_err)}</code>"
                        else:
                            brdb.mark_delivery_failed(order["id"], ref_or_err)
                            yl_note = f"\n⚠️ <b>YounLocker Error:</b> <code>{html.escape(ref_or_err)}</code>"
                    order_id = order["id"]
                    if not done_now:
                        order_notifier.notify_customer_order_sync(
                            user_id=uid,
                            order_id=order["order_code"],
                            item_name=str(it["name"]),
                            amount=total,
                            order_type="TOOL_RENT",
                            delivery_mode=str(it.get("rent_delivery_mode") or "MANUAL"),
                            status=rent_status,
                            delivery_info=deliv_info,
                            duration=dur_key,
                            currency=CURRENCY,
                            bot_token=BOT_TOKEN,
                        )
                    threading.Thread(
                        target=_notify_admins_sync,
                        args=(
                            f"🛠️ <b>Mini App Tool Order #{order['order_code']}!</b>\n\n"
                            f"📦 ឈ្មោះ៖ <b>{html.escape(str(it['name']))}</b> ({dur_key})\n"
                            f"💵 សរុប៖ <b>{fmt_price(total)}</b> (កាត់ Credit រួច)\n"
                            f"👤 ភ្ញៀវ៖ {html.escape(str(cname))} ({html.escape(uname)})\n"
                            f"📝 ព័ត៌មានភ្ញៀវ៖ <code>{html.escape(note)}</code>{df_suffix}{yl_note}",
                            {"inline_keyboard": [[{"text": "📦 Open Order", "callback_data": f"br_adm:ord_view:{order_id}", "style": "primary"}]]},
                        ),
                        daemon=True,
                    ).start()
                    _send_json(
                        self,
                        200,
                        {
                            "ok": True,
                            "order_id": order['order_code'],
                            "status": rent_status,
                            "delivered_data": deliv_info if rent_status == "COMPLETED" else "",
                            "tool_name": it["name"],
                            "qty": qty,
                            "total": total,
                            "new_balance": db.get_user_credit(uid),
                        },
                    )
                    return

                if parsed.path == "/webapp/api/topup":
                    try:
                        amt = round(float(data.get("amount", 0)), 2)
                        if amt <= 0:
                            raise ValueError
                    except ValueError:
                        _send_json(self, 400, {"ok": False, "error": "ចំនួនទឹកប្រាក់មិនត្រឹមត្រូវ"})
                        return
                    khqr_res = _create_bakong_qr(amt, f"WA{uid}{int(time.time()) % 100000}")
                    if not khqr_res:
                        _send_json(self, 503, {"ok": False, "error": "មិនអាចបង្កើត Bakong KHQR បានទេ"})
                        return
                    png_bytes, md5 = khqr_res
                    if hasattr(db, "create_khqr_tx"):
                        db.create_khqr_tx(
                            md5=md5,
                            user_id=uid,
                            username=tg_user.get("username"),
                            customer_name=tg_user.get("first_name") or "",
                            amount=amt,
                            currency="USD",
                            to_account=_get_bakong_account(),
                            chat_id=uid,
                            msg_id=0,
                        )
                    _send_json(
                        self,
                        200,
                        {"ok": True, "md5": md5, "qr_base64": base64.b64encode(png_bytes).decode("ascii")},
                    )
                    return

                if parsed.path == "/webapp/api/topup_check":
                    md5 = str(data.get("md5") or "").strip()
                    row = db.get_khqr_tx(md5) if hasattr(db, "get_khqr_tx") else None
                    if not row or int(row["user_id"]) != uid:
                        _send_json(self, 404, {"ok": False, "paid": False, "message": "រកមិនឃើញវិក្កយបត្រ"})
                        return
                    if str(row.get("status", "")).upper() == "PAID":
                        _send_json(self, 200, {"ok": True, "paid": True, "new_balance": db.get_user_credit(uid)})
                        return
                    paid, tx_id, reason = _check_bakong_paid(
                        md5, float(row["amount"]), str(row.get("currency", "USD")), str(row.get("to_account", ""))
                    )
                    if paid:
                        ok, new_bal, _ = db.claim_and_credit_khqr(
                            md5=md5,
                            tx_id=tx_id or md5,
                            user_id=uid,
                            amount=float(row["amount"]),
                            username=row.get("username"),
                            customer_name=row.get("customer_name", ""),
                        )
                        _send_json(self, 200, {"ok": True, "paid": True, "new_balance": new_bal})
                        return
                    _send_json(self, 200, {"ok": True, "paid": False, "message": f"នៅ PENDING ({reason[:60]})"})
                    return

                if parsed.path == "/webapp/api/yl_order":
                    import younlocker_db as yldb
                    sid = str(data.get("service_id") or "").strip()
                    s = yldb.get_service(sid)
                    if not s or not s.get("is_enabled") or int(s.get("is_available", 1)) != 1:
                        _send_json(self, 404, {"ok": False, "error": "សេវាកម្មនេះមិនអាចប្រើបានទេ"})
                        return
                    amount = round(float(s.get("selling_price") or 0), 2)
                    if amount <= 0:
                        _send_json(self, 400, {"ok": False, "error": "តម្លៃមិនត្រឹមត្រូវ"})
                        return
                    raw_cf = data.get("custom_fields") or {}
                    if not isinstance(raw_cf, dict):
                        raw_cf = {}
                    try:
                        req_list = json.loads(s.get("requires_custom_json") or "[]")
                    except Exception:
                        req_list = []
                    clean_cf: dict[str, str] = {}
                    for cf in req_list:
                        fn = str(cf.get("fieldname") or "").strip()
                        if not fn:
                            continue
                        val = str(raw_cf.get(fn) or "").strip()[:200]
                        if cf.get("required") and not val:
                            _send_json(self, 400, {"ok": False, "error": f"សូមបំពេញ {fn}!"})
                            return
                        if val:
                            clean_cf[fn] = val
                    khqr_res = _create_bakong_qr(amount, f"WYL{uid}{int(time.time()) % 100000}")
                    if not khqr_res:
                        _send_json(self, 503, {"ok": False, "error": "មិនអាចបង្កើត Bakong KHQR បានទេ"})
                        return
                    png_bytes, md5 = khqr_res
                    order = yldb.create_order_with_payment(
                        user_id=uid,
                        username=tg_user.get("username"),
                        customer_name=tg_user.get("first_name") or "Customer",
                        service_id=sid,
                        service_name=s["service_name"],
                        amount_paid=amount,
                        custom_fields=clean_cf,
                        md5=md5,
                        to_account=_get_bakong_account(),
                    )
                    yldb.log_audit(uid, "YL_MINIAPP_CREATED", order["order_code"], f"svc={sid} amt={amount}")
                    _send_json(
                        self,
                        200,
                        {
                            "ok": True,
                            "order_id": order["order_code"],
                            "md5": md5,
                            "amount": amount,
                            "qr_base64": base64.b64encode(png_bytes).decode("ascii"),
                        },
                    )
                    return

                if parsed.path == "/webapp/api/yl_check":
                    import younlocker_db as yldb, younlocker_module as ylm
                    md5 = str(data.get("md5") or "").strip()
                    ord_row = yldb.get_order_by_md5(md5)
                    if not ord_row or int(ord_row["user_id"]) != uid:
                        _send_json(self, 404, {"ok": False, "paid": False, "message": "រកមិនឃើញវិក្កយបត្រ"})
                        return
                    if ord_row["payment_status"] == "PAID":
                        _send_json(
                            self,
                            200,
                            {
                                "ok": True,
                                "paid": True,
                                "order_id": ord_row["order_code"],
                                "api_status": ord_row["api_status"],
                                "reference_id": ord_row.get("api_reference_id") or "",
                            },
                        )
                        return
                    paid, tx_id, reason = _check_bakong_paid(
                        md5, float(ord_row["amount_paid"]), "USD", _get_bakong_account()
                    )
                    if not paid:
                        _send_json(self, 200, {"ok": True, "paid": False, "message": f"នៅ PENDING ({reason[:60]})"})
                        return
                    claimed, claimed_ord = yldb.claim_paid_order(md5, tx_id or md5, matched_by="MINIAPP+BAKONG")
                    if claimed and claimed_ord:
                        yldb.log_audit(uid, "YL_MINIAPP_PAID", claimed_ord["order_code"], f"tx={tx_id or md5}")
                        ok_sub, ref_or_err = ylm.submit_younlocker_order_sync(
                            claimed_ord, bot_token=BOT_TOKEN, admin_ids=list(ADMIN_IDS), currency=CURRENCY
                        )
                        _send_json(
                            self,
                            200,
                            {
                                "ok": True,
                                "paid": True,
                                "order_id": claimed_ord["order_code"],
                                "api_status": "SUBMITTED" if ok_sub else "MANUAL_REVIEW",
                                "reference_id": ref_or_err if ok_sub else "",
                            },
                        )
                        return
                    _send_json(self, 200, {"ok": True, "paid": True, "order_id": ord_row["order_code"]})
                    return

                if parsed.path == "/webapp/api/sickw_check":
                    import sickw_module
                    sid = str(data.get("service_id") or "").strip()
                    imei_val = str(data.get("imei") or "").strip()
                    uname = str(tg_user.get("username") or tg_user.get("first_name") or "").strip()
                    res = sickw_module.perform_imei_check_sync(
                        user_id=uid,
                        username=uname,
                        service_id=sid,
                        imei=imei_val,
                        bot_token=BOT_TOKEN,
                        currency=CURRENCY,
                    )
                    _send_json(self, 200 if res.get("ok") else 400, res)
                    return

                if parsed.path == "/webapp/api/send_resource":
                    res_id = int(data.get("res_id", 0) or 0)
                    r = db.get_free_resource(res_id) if hasattr(db, "get_free_resource") else None
                    if not r:
                        _send_json(self, 404, {"ok": False, "error": "រកមិនឃើញឯកសារទេ"})
                        return
                    threading.Thread(
                        target=_deliver_free_resource_sync,
                        args=(uid, r),
                        daemon=True,
                    ).start()
                    _send_json(self, 200, {"ok": True})
                    return

                _send_json(self, 404, {"ok": False, "error": "Not found"})
                return

            if parsed.path == "/api/macrodroid/notify":
                expected_secret = _get_macrodroid_secret()
                if not expected_secret:
                    _send_json(self, 503, {"ok": False, "error": "MACRODROID_SECRET not configured"})
                    return
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length <= 0 or length > 8192:
                    _send_json(self, 400, {"ok": False, "error": "Invalid payload size"})
                    return
                try:
                    data = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                except Exception:
                    _send_json(self, 400, {"ok": False, "error": "Invalid JSON"})
                    return
                provided = str(
                    self.headers.get("X-MacroDroid-Secret") or data.get("secret") or ""
                ).strip()
                if not provided or not hmac.compare_digest(provided, expected_secret):
                    _send_json(self, 401, {"ok": False, "error": "Unauthorized"})
                    return

                raw_title = str(data.get("title") or "")
                raw_body = str(data.get("message") or data.get("text") or "")
                app_name = _sanitize_macrodroid_text(str(data.get("app") or "Bakong"))
                ts = _sanitize_macrodroid_text(str(data.get("time") or time.strftime("%Y-%m-%d %H:%M:%S")))
                threading.Thread(
                    target=_process_macrodroid_notification,
                    args=(raw_title, raw_body, app_name, ts),
                    daemon=True,
                ).start()
                _send_json(self, 200, {"ok": True, "forwarded": True})
                return

            if parsed.path != "/api/order":
                _send_json(self, 404, {"ok": False, "error": "Not found"})
                return

            qs = parse_qs(parsed.query)
            reseller = _api_auth_reseller(self, qs)
            if not reseller:
                _send_json(self, 401, {"ok": False, "error": "Invalid or missing X-API-Key"})
                return

            length = int(self.headers.get("Content-Length", "0") or 0)
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except Exception:
                _send_json(self, 400, {"ok": False, "error": "Invalid JSON"})
                return

            item_type = str(data.get("item_type", "tool")).lower()
            item_id = int(data.get("item_id", 0) or 0)
            qty = max(1, int(data.get("qty", 1) or 1))
            note = str(data.get("note", "") or "-")
            uid = int(reseller["user_id"])
            if hasattr(db, "is_user_frozen") and db.is_user_frozen(uid):
                _send_json(self, 403, {"ok": False, "error": "Account is frozen"})
                return
            mult = max(0.0, 1.0 - float(reseller["discount_pct"]) / 100.0)

            if item_type == "tool":
                it = db.get_tool_rental(item_id)
                if not it or not it.get("is_active", 1):
                    _send_json(self, 404, {"ok": False, "error": "Tool not found"})
                    return
                if int(it.get("stock", 1)) < qty:
                    _send_json(self, 400, {"ok": False, "error": "Insufficient stock"})
                    return
                charged = round(float(it["price"]) * mult * qty, 2)
                if not db.deduct_user_credit(uid, charged):
                    _send_json(self, 402, {"ok": False, "error": "Insufficient credit balance"})
                    return
                if not db.deduct_tool_stock(item_id, qty):
                    db.add_user_credit(uid, charged)
                    _send_json(self, 400, {"ok": False, "error": "Insufficient stock"})
                    return
                _send_json(
                    self,
                    200,
                    {
                        "ok": True,
                        "item_type": "tool",
                        "item_id": item_id,
                        "name": it["name"],
                        "qty": qty,
                        "charged": charged,
                        "new_balance": db.get_user_credit(uid),
                        "note": note,
                    },
                )
                return

            if item_type == "product":
                p = db.get_product(item_id)
                if not p or not p.get("is_active", 1):
                    _send_json(self, 404, {"ok": False, "error": "Product not found"})
                    return
                if int(p["stock"]) < qty:
                    _send_json(self, 400, {"ok": False, "error": "Insufficient stock"})
                    return
                charged = round(float(p["price"]) * mult * qty, 2)
                if not db.deduct_user_credit(uid, charged):
                    _send_json(self, 402, {"ok": False, "error": "Insufficient credit balance"})
                    return
                db.update_product_stock(item_id, int(p["stock"]) - qty)
                _send_json(
                    self,
                    200,
                    {
                        "ok": True,
                        "item_type": "product",
                        "item_id": item_id,
                        "name": p["name"],
                        "qty": qty,
                        "charged": charged,
                        "new_balance": db.get_user_credit(uid),
                        "note": note,
                    },
                )
                return

            _send_json(self, 400, {"ok": False, "error": "item_type must be 'tool' or 'product'"})

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("0.0.0.0", port), _HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logger.info("Healthcheck & Reseller API HTTP server listening on port %s", port)


async def _auto_backup_loop(application: Application) -> None:
    await asyncio.sleep(60)
    while True:
        try:
            last_ts = int(db.get_setting("last_auto_backup_ts", "0") or "0")
            now = int(time.time())
            if db.DB_PATH.exists() and (now - last_ts >= 7 * 86400):
                targets = set(ADMIN_IDS)
                if SECURITY_ALERT_CHAT_ID:
                    try:
                        targets.add(int(SECURITY_ALERT_CHAT_ID))
                    except ValueError:
                        pass
                fname = f"shop_autobackup_{time.strftime('%Y%m%d')}.db"
                caption = (
                    "💾 <b>Auto-Backup ប្រចាំសប្តាហ៍ (shop.db)</b>\n\n"
                    "⏰ កុំភ្លេចពិនិត្យថ្ងៃផុតកំណត់ Server Anajak Cloud របស់អ្នកផង!"
                )
                for cid in targets:
                    try:
                        with open(db.DB_PATH, "rb") as f:
                            await application.bot.send_document(
                                chat_id=cid,
                                document=f,
                                filename=fname,
                                caption=caption,
                                parse_mode="HTML",
                            )
                    except Exception:
                        pass
                db.set_setting("last_auto_backup_ts", str(now))
        except Exception as exc:
            logger.warning("Auto-backup loop error: %s", exc)
        await asyncio.sleep(21600)


async def post_init(application: Application) -> None:
    await application.bot.set_my_commands(
        [
            BotCommand("start", "ចាប់ផ្តើម / ម៉ឺនុយដើម"),
            BotCommand("contact", "ទាក់ទង Admin"),
        ],
        scope=BotCommandScopeDefault(),
    )
    for admin_id in ADMIN_IDS:
        try:
            await application.bot.set_my_commands(
                [
                    BotCommand("start", "ចាប់ផ្តើម / ម៉ឺនុយដើម"),
                    BotCommand("contact", "ទាក់ទង Admin"),
                    BotCommand("admin", "គ្រប់គ្រងហាង (Admin)"),
                ],
                scope=BotCommandScopeChat(chat_id=admin_id),
            )
        except Exception:
            pass
    await application.bot.set_chat_menu_button(menu_button=MenuButtonCommands())
    asyncio.create_task(_auto_backup_loop(application))


async def testsupport_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin-only command to test the Customer Support engine without affecting customers."""
    user = update.effective_user
    if not user or not is_admin(user.id):
        if update.message:
            await update.message.reply_text("⛔ Admin only!")
        return
    query_text = " ".join(context.args).strip() if context.args else ""
    if not query_text:
        if update.message:
            await update.message.reply_text(
                "🧪 <b>Customer Support Test Command</b>\n\n"
                "Usage: <code>/testsupport តើជួល UnlockTool តម្លៃប៉ុន្មាន?</code>\n"
                "Or: <code>/testsupport How to deposit via Bakong KHQR?</code>",
                parse_mode="HTML",
            )
        return
    import support_module

    await support_module.handle_customer_support(
        update,
        context,
        is_admin_fn=is_admin,
        admin_ids=list(ADMIN_IDS),
        admin_contact_url=ADMIN_CONTACT_URL,
        currency=CURRENCY,
        force_test=True,
        override_text=query_text,
    )


def main() -> None:
    if not BOT_TOKEN or BOT_TOKEN == "YOUR_TELEGRAM_BOT_TOKEN_HERE":
        raise SystemExit(
            "❌ សូមកំណត់ BOT_TOKEN នៅក្នុងឯកសារ .env ជាមុនសិន! (មើលការណែនាំក្នុង README.md)"
        )

    db.init_db()
    import support_db

    support_db.init_support_db()

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .defaults(Defaults(link_preview_options=LinkPreviewOptions(is_disabled=True)))
        .post_init(post_init)
        .connect_timeout(15.0)
        .read_timeout(20.0)
        .write_timeout(20.0)
        .pool_timeout(10.0)
        .connection_pool_size(16)
        .get_updates_connection_pool_size(4)
        .concurrent_updates(True)
        .build()
    )

    quick_btn_filter = filters.Regex(f"^({BTN_SHOP}|{BTN_CART}|{BTN_ORDERS}|{BTN_HOME})$")
    common_fallbacks = [
        CommandHandler("cancel", checkout_cancel),
        CommandHandler("start", start_cmd_end_conv),
        MessageHandler(quick_btn_filter, quick_reply_router),
        CallbackQueryHandler(checkout_cancel, pattern="^checkout:cancel$"),
        CallbackQueryHandler(
            end_conv_and_route,
            pattern="^(menu:|shop:|cart:|orders:|free:|tools:|reseller:|support:|br:|br_adm:|aio:|aio_adm:|yl:|yl_adm:|admin:menu|admin:list_prod|admin:orders|admin:stock_bc:|admin:refunds|admin:free_menu|admin:free_detail:|admin:free_items:|admin:free_item:|admin:ar_menu|admin:tools_menu|admin:tool_detail:|admin:resellers|admin:reseller_detail:|admin:camstore_menu|admin:cs_refresh|admin:cs_clear_search|admin:cs_page:|admin:cs_del:)",
        ),
    ]

    checkout_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(checkout_start, pattern="^checkout:start$")],
        states={
            CHK_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, checkout_name)],
            CHK_PAYMENT: [
                MessageHandler(filters.PHOTO, checkout_payment_photo),
                CallbackQueryHandler(checkout_cod, pattern="^checkout:cod$"),
                CallbackQueryHandler(checkout_credit, pattern="^checkout:credit$"),
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    add_prod_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(admin_add_start, pattern="^admin:add_prod$"),
            CallbackQueryHandler(admin_brand_selected, pattern="^admin:add_again"),
            CallbackQueryHandler(admin_manage_brands, pattern="^admin:manage_brands$"),
        ],
        states={
            ADD_BRAND_CHOICE: [
                CallbackQueryHandler(admin_add_start, pattern="^admin:add_prod$"),
                CallbackQueryHandler(admin_brand_selected, pattern="^admin:brand_idx:\\d+$"),
                CallbackQueryHandler(admin_brand_selected, pattern="^admin:brand:"),
                CallbackQueryHandler(admin_new_brand_prompt, pattern="^admin:new_brand$"),
                CallbackQueryHandler(admin_manage_brands, pattern="^admin:manage_brands$"),
                CallbackQueryHandler(admin_brand_edit_prompt, pattern="^admin:brand_edit:\\d+$"),
                CallbackQueryHandler(admin_brand_delete_exec, pattern="^admin:brand_del_ok:\\d+$"),
                CallbackQueryHandler(admin_brand_delete_confirm, pattern="^admin:brand_del:\\d+$"),
            ],
            ADD_NEW_BRAND: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_new_brand_save)],
            EDIT_BRAND_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_brand_edit_save)],
            ADD_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_add_name)],
            ADD_PRICE: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_add_price)],
            ADD_STOCK: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_add_stock)],
            ADD_DESC: [MessageHandler(filters.TEXT, admin_add_desc)],
            ADD_PHOTO: [
                MessageHandler(filters.PHOTO, admin_add_photo),
                CommandHandler("skip", admin_skip_photo),
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    set_qr_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(admin_set_qr_start, pattern="^admin:set_qr$")],
        states={
            SET_QR: [MessageHandler(filters.PHOTO, admin_set_qr_save)],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    set_banner_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(admin_set_banner_start, pattern="^admin:set_banner$")],
        states={
            SET_BANNER: [
                MessageHandler(filters.PHOTO | filters.VIDEO | filters.ANIMATION, admin_set_banner_save)
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    free_add_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(admin_free_add_start, pattern="^admin:free_add$"),
            CallbackQueryHandler(admin_free_edit_title_start, pattern="^admin:free_edit_title:"),
            CallbackQueryHandler(admin_free_edit_content_start, pattern="^admin:free_edit_content:"),
            CallbackQueryHandler(admin_free_add_link_start, pattern="^admin:free_add_link:"),
            CallbackQueryHandler(admin_free_edit_desc_start, pattern="^admin:free_edit_desc:"),
            CallbackQueryHandler(admin_free_iedit_val_start, pattern="^admin:free_iedit_val:"),
            CallbackQueryHandler(admin_free_iedit_note_start, pattern="^admin:free_iedit_note:"),
            CallbackQueryHandler(admin_free_badd_start, pattern="^admin:free_badd:"),
        ],
        states={
            FREE_TITLE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, admin_free_add_title),
                CallbackQueryHandler(admin_free_back, pattern="^admin:free_menu$"),
            ],
            FREE_DESC: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, admin_free_add_desc),
                CallbackQueryHandler(admin_free_add_desc, pattern="^admin:free_skip_desc$"),
                CallbackQueryHandler(admin_free_back, pattern="^admin:free_menu$"),
            ],
            FREE_CONTENT: [
                MessageHandler(
                    filters.TEXT | filters.VIDEO | filters.Document.ALL | filters.PHOTO | filters.ANIMATION,
                    admin_free_add_content,
                ),
                CallbackQueryHandler(admin_free_more_prompt, pattern="^admin:free_more$"),
                CallbackQueryHandler(admin_free_save_bundle, pattern="^admin:free_save$"),
                CallbackQueryHandler(admin_free_back, pattern="^admin:free_menu$"),
            ],
            FREE_ITEM_INFO: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, admin_free_item_info_save),
                CallbackQueryHandler(admin_free_item_info_save, pattern="^admin:free_skip_item_info$"),
                CallbackQueryHandler(admin_free_back, pattern="^admin:free_menu$"),
            ],
            FREE_EDIT_TITLE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, admin_free_edit_title_save),
            ],
            FREE_EDIT_CONTENT: [
                MessageHandler(
                    filters.TEXT | filters.VIDEO | filters.Document.ALL | filters.PHOTO | filters.ANIMATION,
                    admin_free_edit_content_save,
                ),
            ],
            FREE_ADD_LINK: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, admin_free_add_link_save),
            ],
            FREE_EDIT_DESC: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, admin_free_edit_desc_save),
            ],
            FREE_IEDIT_VAL: [
                MessageHandler(
                    filters.TEXT | filters.VIDEO | filters.Document.ALL | filters.PHOTO | filters.ANIMATION,
                    admin_free_iedit_val_save,
                ),
            ],
            FREE_IEDIT_NOTE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, admin_free_iedit_note_save),
            ],
            FREE_BADD_VAL: [
                MessageHandler(
                    filters.TEXT | filters.VIDEO | filters.Document.ALL | filters.PHOTO | filters.ANIMATION,
                    admin_free_badd_val,
                ),
            ],
            FREE_BADD_NOTE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, admin_free_badd_note),
                CallbackQueryHandler(admin_free_badd_note, pattern="^admin:free_badd_skip$"),
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    set_pay_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(admin_set_pay_start, pattern="^admin:set_pay$")],
        states={
            SET_PAY_INFO: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_set_pay_save)],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    set_stock_msg_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(admin_set_stock_msg_start, pattern="^admin:set_stock_msg$")],
        states={
            SET_STOCK_MSG: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_set_stock_msg_save)],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    set_notice_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(admin_set_notice_start, pattern="^admin:set_notice$")],
        states={
            SET_SHOP_NOTICE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, admin_set_notice_save),
                CallbackQueryHandler(admin_set_notice_save, pattern="^admin:clear_notice$"),
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    broadcast_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(admin_broadcast_start, pattern="^admin:broadcast$")],
        states={
            BROADCAST_MSG: [
                MessageHandler(filters.TEXT & ~filters.COMMAND | filters.PHOTO | filters.VIDEO, admin_broadcast_send),
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    ar_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(admin_ar_add_start, pattern="^admin:ar_add$")],
        states={
            AR_KEYWORDS: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_ar_add_keywords)],
            AR_REPLY: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_ar_add_reply)],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    credit_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(credit_topup_start, pattern="^credit:topup$")],
        states={
            TOPUP_AMOUNT: [
                CallbackQueryHandler(credit_topup_amount, pattern="^credit:amt:"),
                CallbackQueryHandler(credit_topup_custom_prompt, pattern="^credit:custom$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, credit_topup_amount),
            ],
            TOPUP_PROOF: [
                CallbackQueryHandler(credit_check_khqr_cb, pattern="^credit:check_khqr:"),
                MessageHandler(filters.PHOTO | filters.Document.IMAGE, credit_topup_proof),
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    tools_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(tool_order_start, pattern="^tools:order:"),
            CallbackQueryHandler(admin_tool_add_start, pattern="^admin:tool_add$"),
            CallbackQueryHandler(admin_tool_ef_start, pattern="^admin:tool_ef:"),
        ],
        states={
            TOOL_ORDER_QTY: [
                CallbackQueryHandler(tool_order_qty_action, pattern="^tools:qty_"),
            ],
            TOOL_ORDER_NOTE: [MessageHandler(filters.TEXT & ~filters.COMMAND, tool_order_note)],
            TOOL_ORDER_PROOF: [
                MessageHandler(filters.PHOTO, tool_order_proof),
                CallbackQueryHandler(tool_order_pay_credit, pattern="^tools:pay_credit$"),
            ],
            TOOL_ADD_TYPE: [CallbackQueryHandler(admin_tool_add_type, pattern="^admin:tool_type:")],
            TOOL_ADD_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_tool_add_name)],
            TOOL_ADD_PRICE: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_tool_add_price)],
            TOOL_ADD_STOCK: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_tool_add_stock)],
            TOOL_ADD_DUR: [MessageHandler(filters.TEXT, admin_tool_add_dur)],
            TOOL_ADD_DESC: [MessageHandler(filters.TEXT, admin_tool_add_desc)],
            TOOL_ADD_PHOTO: [
                MessageHandler(filters.PHOTO, admin_tool_add_photo),
                CommandHandler("skip", admin_tool_skip_photo),
            ],
            TOOL_EDIT_TEXT: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_tool_ef_save_text)],
            TOOL_EDIT_PHOTO: [MessageHandler(filters.PHOTO, admin_tool_ef_save_photo)],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    reseller_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(admin_reseller_disc_start, pattern="^admin:reseller_disc:"),
            CallbackQueryHandler(admin_camstore_import_start, pattern="^admin:cs_imp:"),
            CallbackQueryHandler(admin_camstore_search_start, pattern="^admin:cs_search$"),
            CallbackQueryHandler(admin_add_credit_start, pattern="^admin:add_credit$"),
            CallbackQueryHandler(admin_credit_mode_start, pattern="^admin:ac_mode:"),
        ],
        states={
            RESELLER_SET_DISC: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_reseller_disc_save)],
            CAMSTORE_IMPORT_PRICE: [
                CallbackQueryHandler(admin_camstore_delete_in_conv, pattern="^admin:cs_del:"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, admin_camstore_import_save),
            ],
            CAMSTORE_SEARCH: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_camstore_search_run)],
            ADMIN_CREDIT_UID: [
                CallbackQueryHandler(admin_add_credit_uid, pattern="^admin:ac_uid:"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, admin_add_credit_uid),
            ],
            ADMIN_CREDIT_AMT: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_add_credit_amt)],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    edit_stock_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(admin_edit_field_start, pattern="^admin:edit_field:"),
            CallbackQueryHandler(admin_edit_field_start, pattern="^admin:edit_stock:"),
        ],
        states={
            EDIT_PROD_TEXT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, admin_edit_field_save_text),
                CallbackQueryHandler(admin_edit_back_to_prod, pattern="^admin:prod_detail:\\d+$"),
            ],
            EDIT_PROD_PHOTO: [
                MessageHandler(filters.PHOTO, admin_edit_field_save_photo),
                CallbackQueryHandler(admin_edit_back_to_prod, pattern="^admin:prod_detail:\\d+$"),
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )

    app.add_handler(TypeHandler(Update, security_gate_handler), group=-1)
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("contact", contact_cmd))
    app.add_handler(CommandHandler("myid", myid_cmd))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CommandHandler("lock", lock_cmd))
    app.add_handler(CommandHandler("lockbot", lock_cmd))
    app.add_handler(CommandHandler("lockboot", lock_cmd))
    app.add_handler(CommandHandler("panic", lock_cmd))
    app.add_handler(CommandHandler("unlock", unlock_cmd))
    app.add_handler(CommandHandler("unlockbot", unlock_cmd))
    app.add_handler(CommandHandler("unlockboot", unlock_cmd))
    app.add_handler(CommandHandler("setpin", setpin_cmd))
    app.add_handler(CommandHandler("pin", pin_cmd))
    app.add_handler(CommandHandler("lockadmin", lockadmin_cmd))
    app.add_handler(CommandHandler("autolock", autolock_cmd))
    app.add_handler(CommandHandler("migratelocal", migratelocal_cmd))
    app.add_handler(CommandHandler("backup", backup_cmd))
    app.add_handler(CommandHandler("setbakong", setbakong_cmd))
    app.add_handler(CommandHandler("testkhqr", testkhqr_cmd))
    app.add_handler(CommandHandler("testnotif", testnotif_cmd))
    app.add_handler(CommandHandler("setmacrosecret", setmacrosecret_cmd))
    app.add_handler(checkout_conv)
    app.add_handler(add_prod_conv)
    app.add_handler(set_qr_conv)
    app.add_handler(set_banner_conv)
    app.add_handler(free_add_conv)
    app.add_handler(set_pay_conv)
    app.add_handler(set_stock_msg_conv)
    app.add_handler(set_notice_conv)
    app.add_handler(broadcast_conv)
    app.add_handler(ar_conv)
    app.add_handler(credit_conv)
    app.add_handler(reseller_conv)
    app.add_handler(edit_stock_conv)
    refund_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(refund_request_start, pattern="^support:refund_start$")],
        states={
            REFUND_ORDER_ID: [
                CallbackQueryHandler(refund_order_picked, pattern="^support:rf_ord:\\d+$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, refund_order_typed),
            ],
            REFUND_REASON: [MessageHandler(filters.TEXT & ~filters.COMMAND, refund_reason_entered)],
            REFUND_PROOF: [
                CallbackQueryHandler(refund_skip_proof, pattern="^support:rf_skip_proof$"),
                MessageHandler(filters.PHOTO, refund_proof_photo),
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )
    app.add_handler(refund_conv)
    rent_complete_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(admin_rent_complete_start, pattern="^admin:rent_done:\\d+$")],
        states={
            RENT_DELIVER_INFO: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_rent_complete_info)],
            RENT_DELIVER_DATES: [
                CallbackQueryHandler(admin_rent_complete_confirm_now, pattern="^admin:rent_confirm_now$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, admin_rent_complete_dates_text),
            ],
        },
        fallbacks=common_fallbacks,
        allow_reentry=True,
    )
    stock_bc_edit_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(admin_stock_bc_edit_start, pattern="^admin:stock_bc:edit:")],
        states={
            STOCK_BC_EDIT: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_stock_bc_edit_save)],
        },
        fallbacks=[CallbackQueryHandler(admin_stock_bc_edit_cancel, pattern="^admin:stock_bc:pick:")] + common_fallbacks,
        allow_reentry=True,
    )
    app.add_handler(stock_bc_edit_conv)
    stock_bc_one_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(admin_stock_bc_one_start, pattern="^admin:stock_bc:one:")],
        states={
            STOCK_BC_TARGET_UID: [
                CallbackQueryHandler(admin_stock_bc_one_cb, pattern="^admin:stock_bc:one_send:"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, admin_stock_bc_one_text),
            ],
        },
        fallbacks=[CallbackQueryHandler(admin_stock_bc_one_cancel, pattern="^admin:stock_bc:pick:")] + common_fallbacks,
        allow_reentry=True,
    )
    app.add_handler(stock_bc_one_conv)
    import buy_rent_module
    buy_rent_module.register_buy_rent_handlers(app, is_admin, list(ADMIN_IDS), CURRENCY)
    import all_in_one_module
    all_in_one_module.register_all_in_one_handlers(app, is_admin, list(ADMIN_IDS), CURRENCY, bool(CAMSTORE_API_KEY))
    import younlocker_module
    younlocker_module.register_younlocker_handlers(
        app,
        is_admin,
        list(ADMIN_IDS),
        _create_bakong_qr,
        _check_bakong_paid,
        _get_bakong_account,
        CURRENCY,
    )
    import sickw_module
    sickw_module.register_sickw_handlers(app, is_admin, CURRENCY)
    app.add_handler(CommandHandler("testsupport", testsupport_cmd))
    app.add_handler(MessageHandler(quick_btn_filter, quick_reply_router))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, auto_reply_handler))
    app.add_handler(CallbackQueryHandler(credit_check_khqr_cb, pattern="^credit:check_khqr:"))
    app.add_handler(CallbackQueryHandler(callback_router))
    app.add_error_handler(error_handler)

    start_health_server()
    if os.getenv("WEB_ONLY", "").strip() == "1":
        logger.info("🌐 %s Mini App Web-Only server running...", SHOP_NAME)
        while True:
            time.sleep(3600)
    logger.info("🤖 %s bot is running...", SHOP_NAME)
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
