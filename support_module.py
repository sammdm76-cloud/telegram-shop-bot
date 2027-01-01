"""Free, rule-based bilingual (Khmer & English) Customer Support module for HomeUnlock Store.

No paid AI APIs are used. All product prices, stock, and order statuses are read
strictly from the existing shop database layer.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from typing import Any, Callable

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

import db
import support_db

logger = logging.getLogger(__name__)

# Duplicate reply prevention caches
_PROCESSED_MSG_IDS: dict[tuple[int, int], float] = {}
_LAST_USER_TEXT: dict[int, tuple[str, float]] = {}

# Conversation state TTL (10 minutes)
_STATE_TTL_SEC = 600

# ---------------------------------------------------------------------------
# Language & Text Normalization Helpers
# ---------------------------------------------------------------------------

_KHMER_RE = re.compile(r"[\u1780-\u17FF]")


def detect_lang(text: str) -> str:
    """Return 'km' if Khmer characters are present, else 'en'."""
    return "km" if _KHMER_RE.search(text or "") else "en"


def _fmt_price(amount: float, currency: str = "$") -> str:
    if abs(amount - round(amount)) < 1e-6:
        return f"{currency}{int(round(amount)):,}"
    return f"{currency}{amount:,.2f}"


def _esc(val: Any) -> str:
    return html.escape(str(val or ""))


def _is_duplicate_message(user_id: int, message_id: int, text: str) -> bool:
    now = time.time()
    msg_key = (user_id, message_id)
    if msg_key in _PROCESSED_MSG_IDS and now - _PROCESSED_MSG_IDS[msg_key] < 60:
        return True
    _PROCESSED_MSG_IDS[msg_key] = now

    norm = " ".join(text.strip().lower().split())
    last = _LAST_USER_TEXT.get(user_id)
    if last and last[0] == norm and (now - last[1]) < 2.0:
        return True
    _LAST_USER_TEXT[user_id] = (norm, now)

    if len(_PROCESSED_MSG_IDS) > 1000:
        cutoff = now - 60
        for k in [k for k, ts in _PROCESSED_MSG_IDS.items() if ts < cutoff]:
            _PROCESSED_MSG_IDS.pop(k, None)
    return False


# ---------------------------------------------------------------------------
# Duration & Tool Name Extraction
# ---------------------------------------------------------------------------

_DURATION_PATTERNS: list[tuple[str, str, str, str]] = [
    # (regex, normalized_code, khmer_label, english_label)
    (r"\b5\s*(?:h|hr|hrs|hour|hours|ម៉ោង)\b|៥\s*ម៉ោង", "5H", "5 ម៉ោង", "5 Hours"),
    (r"\b(?:1|one)\s*(?:d|day|days|ថ្ងៃ)\b|១\s*ថ្ងៃ", "1D", "1 ថ្ងៃ", "1 Day"),
    (r"\b(?:7|seven)\s*(?:d|day|days|ថ្ងៃ)\b|៧\s*ថ្ងៃ|\b1\s*week\b", "7D", "7 ថ្ងៃ", "7 Days"),
    (r"\b(?:1|one)\s*(?:m|mo|mon|month|months|ខែ)\b|១\s*ខែ|\b30\s*days?\b", "1M", "1 ខែ", "1 Month"),
    (r"\b(?:1|one)\s*(?:y|yr|year|years|ឆ្នាំ)\b|១\s*ឆ្នាំ", "1Y", "1 ឆ្នាំ", "1 Year"),
    (r"\b(?:1|one)\s*(?:h|hr|hrs|hour|hours|ម៉ោង)\b|១\s*ម៉ោង", "1H", "1 ម៉ោង", "1 Hour"),
    (r"\b(\d+)\s*(?:h|hr|hrs|hour|hours|ម៉ោង)\b", "CUSTOM_H", "", ""),
    (r"\b(\d+)\s*(?:d|day|days|ថ្ងៃ)\b", "CUSTOM_D", "", ""),
]

_KNOWN_TOOLS = [
    "unlocktool",
    "chimera",
    "dft",
    "griffin",
    "pandora",
    "samfw",
    "cheetah",
    "octoplus",
    "z3x",
    "umt",
    "hydra",
    "tfmt",
    "amt",
    "eft",
    "mrt",
]


def _extract_duration(text: str) -> tuple[str, str, str] | None:
    """Return (code, km_label, en_label) if a rental duration is detected."""
    low = (text or "").lower().strip()
    for pat, code, km_lbl, en_lbl in _DURATION_PATTERNS:
        m = re.search(pat, low, flags=re.IGNORECASE)
        if m:
            if code == "CUSTOM_H":
                n = m.group(1)
                return (f"{n}H", f"{n} ម៉ោង", f"{n} Hours")
            if code == "CUSTOM_D":
                n = m.group(1)
                return (f"{n}D", f"{n} ថ្ងៃ", f"{n} Days")
            return (code, km_lbl, en_lbl)
    return None


def _extract_tool_name(text: str) -> str:
    low = (text or "").lower()
    for t in _KNOWN_TOOLS:
        if t in low:
            return t
    return ""


def _extract_order_ref(text: str) -> str:
    m = re.search(r"\b((?:BR|YL|MOB|IMEI)-[A-Z0-9-]+)\b", text or "", re.IGNORECASE)
    if m:
        return m.group(1).upper()
    m2 = re.search(r"(?:#|order\s*(?:id|no)?\s*[:#]?\s*)(\d{1,8})\b", text or "", re.IGNORECASE)
    if m2:
        return m2.group(1)
    return ""


# ---------------------------------------------------------------------------
# Rule-Based Intent Matching
# ---------------------------------------------------------------------------

def _contains_any(text_low: str, keywords: tuple[str, ...]) -> bool:
    return any(k in text_low for k in keywords)


def classify_intent(text: str) -> str:
    low = (text or "").lower().strip()

    # Safety: refuse/ignore administrative command injection attempts in plain text
    if low.startswith(("/admin", "/lock", "/unlock", "/panic", "/setpin", "/broadcast")):
        return "security_block"

    if _contains_any(low, ("refund", "សងប្រាក់", "ដកប្រាក់វិញ", "សុំលុយវិញ", "បង្វិលប្រាក់", "money back")):
        return "refund_request"

    if _contains_any(
        low,
        (
            "payment problem", "payment issue", "បញ្ហាបង់ប្រាក់", "បាញ់លុយហើយ", "ស្កេនហើយអត់ចូល",
            "អត់ទាន់ចូល", "មិនទាន់ចូល", "credit not added", "topup not received", "khqr not",
            "paid already", "បង់រួចហើយ", "double charge", "កាត់លុយហើយ", "វិក្កយបត្រ",
        ),
    ):
        return "payment_problem"

    if _contains_any(
        low,
        (
            "failed order", "order failed", "បញ្ជាទិញបរាជ័យ", "អត់បានទទួល", "មិនទាន់បាន",
            "login មិនបាន", "មិនអាច login", "wrong password", "ខុសលេខសម្ងាត់", "tool error",
            "not working", "ប្រើមិនកើត", "បញ្ហា tool", "បញ្ហា account",
        ),
    ):
        return "failed_order"

    if _contains_any(
        low,
        (
            "talk to admin", "contact admin", "human", "agent", "staff", "ជួប admin",
            "ទាក់ទង admin", "ឆាត admin", "សួរ admin", "អ្នកគ្រប់គ្រង", "admin ជួយ",
        ),
    ):
        return "admin_handover"

    if _contains_any(
        low,
        (
            "order status", "check order", "my order", "track order", "ស្ថានភាព order",
            "ស្ថានភាពការកម្ម៉ង់", "ការកម្ម៉ង់របស់ខ្ញុំ", "តាមដាន order", "មើល order",
        ),
    ) or _extract_order_ref(text):
        return "order_status"

    if _contains_any(
        low,
        ("wallet", "balance", "my credit", "credit balance", "សមតុល្យ", "លុយក្នុងគណនី", "កាបូបលុយ", "credit ខ្ញុំ"),
    ):
        return "wallet_balance"

    if _contains_any(
        low,
        (
            "deposit", "topup", "top up", "top-up", "khqr", "bakong", "aba", "acleda",
            "ដាក់ប្រាក់", "បញ្ចូលលុយ", "បញ្ចូល credit", "របៀបបង់", "វិធីបង់ប្រាក់", "how to pay",
        ),
    ):
        return "deposit_khqr"

    if _contains_any(
        low,
        ("imei", "serial", "sickw", "icloud check", "fmi", "carrier check", "ពិនិត្យ imei", "ឆែក imei"),
    ):
        return "imei_check"

    if _contains_any(
        low,
        ("mobile phone", "iphone", "samsung", "oppo", "vivo", "xiaomi", "ទូរស័ព្ទ", "ស្មាតហ្វូន", "ទិញទូរស័ព្ទ"),
    ):
        return "mobile_phones"

    if _contains_any(low, ("younlocker", "instant source", "unlock server")):
        return "younlocker_services"

    if _contains_any(low, ("camstore", "cam store")):
        return "camstore_services"

    if _extract_tool_name(low) or _contains_any(
        low, ("rent tool", "buy tool", "ជួល tool", "ទិញ tool", "ជួល", "unlocktool", "rental")
    ):
        return "tool_buy_rent"

    if _contains_any(
        low,
        (
            "homeunlock", "service", "services", "សេវាកម្ម", "លក់អ្វីខ្លះ", "what do you sell",
            "price list", "តម្លៃសេវាកម្ម", "ជំនួយ", "help",
        ),
    ):
        return "store_services"

    if _contains_any(low, ("សួស្តី", "ជម្រាបសួរ", "hello", "hi", "hey", "good morning", "good evening", "soursdey")):
        return "greeting"

    return "unknown"


# ---------------------------------------------------------------------------
# Catalog Formatting Helpers (Real DB Data Only)
# ---------------------------------------------------------------------------

def _match_tool_duration_price(
    items: list[dict[str, Any]],
    duration_code: str,
    currency: str,
) -> list[str]:
    """Build real price lines from DB records matching duration_code. Never invents prices."""
    lines: list[str] = []
    for item in items:
        if item["source"] == "buy_rent":
            if not item.get("rent_enabled"):
                continue
            avail_txt = "✅ Available" if item.get("available") else "❌ Unavailable"
            price = 0.0
            dur_label = ""
            if duration_code == "1H":
                price = float(item.get("rent_hourly_price") or 0)
                dur_label = "1H"
            elif duration_code == "1D":
                price = float(item.get("rent_daily_price") or 0)
                dur_label = "1 Day"
            elif duration_code == "1M":
                price = float(item.get("rent_monthly_price") or 0)
                dur_label = "1 Month"
            elif duration_code == "1Y":
                price = float(item.get("rent_yearly_price") or 0)
                dur_label = "1 Year"
            # Note: buy_rent_db.tools does not have a dedicated 5H or 7D column;
            # never invent a 5H/7D price from hourly/daily!
            if price > 0:
                lines.append(
                    f"• <b>{_esc(item['name'])}</b> ({dur_label}): <b>{_fmt_price(price, currency)}</b> — {avail_txt}"
                )
        elif item["source"] == "tool_rentals":
            dur = (item.get("duration") or "").lower().replace(" ", "")
            code_low = duration_code.lower()
            matched = (
                (code_low == "5h" and ("5h" in dur or "5ម៉ោង" in dur or "5hour" in dur))
                or (code_low == "1d" and ("1d" in dur or "1day" in dur or "24h" in dur or "1ថ្ងៃ" in dur))
                or (code_low == "7d" and ("7d" in dur or "7day" in dur or "1week" in dur or "7ថ្ងៃ" in dur))
                or (code_low == "1m" and ("1m" in dur or "1month" in dur or "30d" in dur or "1ខែ" in dur))
                or (code_low == "1y" and ("1y" in dur or "1year" in dur or "1ឆ្នាំ" in dur))
                or (code_low == "1h" and ("1h" in dur or "1hour" in dur or "1ម៉ោង" in dur))
                or (code_low in dur)
            )
            if matched and float(item.get("price") or 0) > 0:
                stk = int(item.get("stock") or 0)
                avail_txt = f"✅ In Stock ({stk})" if stk > 0 else "❌ Out of Stock"
                lines.append(
                    f"• <b>{_esc(item['name'])}</b> ({_esc(item.get('duration'))}): "
                    f"<b>{_fmt_price(float(item['price']), currency)}</b> — {avail_txt}"
                )
    return lines


def _format_general_tool_summary(items: list[dict[str, Any]], currency: str, lang: str) -> list[str]:
    lines: list[str] = []
    for item in items[:6]:
        if item["source"] == "buy_rent":
            parts = []
            if item.get("buy_enabled") and float(item.get("buy_price") or 0) > 0:
                parts.append(f"Buy: {_fmt_price(float(item['buy_price']), currency)}")
            if item.get("rent_enabled"):
                if float(item.get("rent_hourly_price") or 0) > 0:
                    parts.append(f"1H: {_fmt_price(float(item['rent_hourly_price']), currency)}")
                if float(item.get("rent_daily_price") or 0) > 0:
                    parts.append(f"1D: {_fmt_price(float(item['rent_daily_price']), currency)}")
                if float(item.get("rent_monthly_price") or 0) > 0:
                    parts.append(f"1M: {_fmt_price(float(item['rent_monthly_price']), currency)}")
                if float(item.get("rent_yearly_price") or 0) > 0:
                    parts.append(f"1Y: {_fmt_price(float(item['rent_yearly_price']), currency)}")
            if parts:
                avail = "✅" if item.get("available") else "❌"
                lines.append(f"• {avail} <b>{_esc(item['name'])}</b>: " + " | ".join(parts))
        elif item["source"] == "tool_rentals":
            avail = f"✅ ({item.get('stock', 0)})" if item.get("available") else "❌ (0)"
            dur = f" [{_esc(item['duration'])}]" if item.get("duration") else ""
            lines.append(
                f"• {avail} <b>{_esc(item['name'])}</b>{dur}: <b>{_fmt_price(float(item['price']), currency)}</b>"
            )
    return lines


# ---------------------------------------------------------------------------
# Admin Handover Helper (Deduplicated)
# ---------------------------------------------------------------------------

async def _notify_admins_handover(
    context: ContextTypes.DEFAULT_TYPE,
    admin_ids: list[int],
    user_id: int,
    username: str,
    first_name: str,
    reason: str,
    user_message: str,
    is_test: bool = False,
) -> bool:
    """Send deduplicated handover alert to Admins. Returns True if sent."""
    msg_hash = support_db.make_msg_hash(f"{reason}:{user_message}")
    if not is_test and not support_db.should_notify_admin(user_id, msg_hash, cooldown_sec=120):
        return False

    support_db.record_handover(user_id, reason, msg_hash)
    uname = f"@{username}" if username else _esc(first_name or "Guest")
    prefix = "🧪 <b>[TEST MODE]</b> " if is_test else ""
    alert_text = (
        f"{prefix}🎧 <b>Customer Support Handover</b>\n\n"
        f"👤 <b>Customer:</b> {uname}\n"
        f"🆔 <b>User ID:</b> <code>{user_id}</code>\n"
        f"📌 <b>Reason:</b> <code>{_esc(reason)}</code>\n"
        f"💬 <b>Message:</b>\n{_esc(user_message[:1000])}"
    )

    targets = [user_id] if is_test else admin_ids
    sent = False
    for aid in targets:
        try:
            await context.bot.send_message(chat_id=aid, text=alert_text, parse_mode="HTML")
            sent = True
        except Exception as exc:
            logger.warning("Failed to send CS handover to admin %s: %s", aid, exc)
    return sent


# ---------------------------------------------------------------------------
# Core Message Handler
# ---------------------------------------------------------------------------

async def handle_customer_support(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    is_admin_fn: Callable[[int], bool],
    admin_ids: list[int],
    admin_contact_url: str,
    currency: str = "$",
    force_test: bool = False,
    override_text: str | None = None,
) -> bool:
    """Process free-text customer support messages.

    Returns True if handled, False if Customer Support is disabled and caller should
    use legacy fallback.
    """
    if not update.message:
        return False
    raw = (override_text if override_text is not None else (update.message.text or "")).strip()
    if not raw:
        return False

    user = update.effective_user
    if not user or user.is_bot:
        return False

    uid = user.id
    username = user.username or ""
    first_name = user.first_name or ""

    if not force_test and _is_duplicate_message(uid, update.message.message_id, raw):
        return True

    cs_enabled = await asyncio.to_thread(support_db.is_support_enabled)
    if not cs_enabled and not force_test:
        return False

    test_mode = await asyncio.to_thread(support_db.is_test_mode)
    if test_mode and not is_admin_fn(uid) and not force_test:
        # In Test Mode, regular customers are not affected by the new engine
        return False

    is_test_run = force_test or (test_mode and is_admin_fn(uid))
    lang = detect_lang(raw)
    now = time.time()

    # Check multi-turn conversation state
    state = context.user_data.get("cs_state")
    if isinstance(state, dict) and (now - float(state.get("ts", 0))) > _STATE_TTL_SEC:
        context.user_data.pop("cs_state", None)
        state = None

    # 1) Check existing Admin-configured keyword auto-replies first (backward compatible)
    try:
        auto_replies = await asyncio.to_thread(db.get_auto_replies) if hasattr(db, "get_auto_replies") else []
        q_low = raw.lower()
        for ar in auto_replies:
            kws = [k.strip().lower() for k in ar["keywords"].replace("،", ",").split(",") if k.strip()]
            if any(k in q_low for k in kws):
                kb = InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton("🛍️ មើលទំនិញ", callback_data="shop:categories"),
                            InlineKeyboardButton("💬 ឆាតសួរ Admin", url=admin_contact_url),
                        ]
                    ]
                )
                await update.message.reply_text(ar["reply"], reply_markup=kb, parse_mode="HTML")
                await asyncio.to_thread(
                    support_db.log_support_interaction,
                    uid, username, lang, raw, "db_auto_reply", ar["reply"], False, is_test_run,
                )
                return True
    except Exception as exc:
        logger.warning("Error checking db.get_auto_replies: %s", exc)

    # 2) Handle multi-turn follow-up (e.g. awaiting_duration -> user replies "5H")
    if isinstance(state, dict) and state.get("step") == "awaiting_duration":
        dur = _extract_duration(raw)
        if dur:
            code, km_lbl, en_lbl = dur
            tool_kw = state.get("tool_query") or "unlocktool"
            tool_disp = tool_kw.title() if tool_kw.lower() != "unlocktool" else "UnlockTool"
            lang = state.get("lang") or lang
            context.user_data.pop("cs_state", None)

            if lang == "km":
                ack = (
                    f"សូមអរគុណ! លោកអ្នកចង់ជួល <b>{_esc(tool_disp)}</b> រយៈពេល <b>{_esc(km_lbl)}</b>។\n"
                    "សូមរង់ចាំបន្តិច ខ្ញុំនឹងពិនិត្យតម្លៃ និងស្ថានភាពសេវាកម្មជូន..."
                )
            else:
                ack = (
                    f"Thank you! You want to rent <b>{_esc(tool_disp)}</b> for <b>{_esc(en_lbl)}</b>.\n"
                    "Please wait a moment while I check the real price and availability..."
                )
            await update.message.reply_text(ack, parse_mode="HTML")

            items = await asyncio.to_thread(support_db.search_tools_and_rentals, tool_kw)
            matched_lines = _match_tool_duration_price(items, code, currency)
            if matched_lines:
                if lang == "km":
                    reply = (
                        f"✅ <b>តម្លៃ & ស្ថានភាព {_esc(tool_disp)} ({_esc(km_lbl)})៖</b>\n\n"
                        + "\n".join(matched_lines)
                        + "\n\nសូមចុចប៊ូតុងខាងក្រោមដើម្បីជួលឥឡូវនេះ៖"
                    )
                else:
                    reply = (
                        f"✅ <b>{_esc(tool_disp)} ({_esc(en_lbl)}) Price & Availability:</b>\n\n"
                        + "\n".join(matched_lines)
                        + "\n\nTap below to rent now:"
                    )
                kb = InlineKeyboardMarkup(
                    [
                        [InlineKeyboardButton("⏳ Rent Tool", callback_data="br:rent_list:0")],
                        [InlineKeyboardButton("👨‍💻 Contact Admin", url=admin_contact_url)],
                    ]
                )
                await update.message.reply_text(reply, reply_markup=kb, parse_mode="HTML")
                await asyncio.to_thread(
                    support_db.log_support_interaction,
                    uid, username, lang, raw, f"tool_duration_{code}", reply, False, is_test_run,
                )
                return True

            # No exact price for that duration in DB -> never invent! Show available or forward to Admin
            other_lines = _format_general_tool_summary(items, currency, lang)
            await _notify_admins_handover(
                context, admin_ids, uid, username, first_name,
                f"missing_price:{tool_disp}:{code}",
                f"Customer asked for {tool_disp} ({code}) price",
                is_test=is_test_run,
            )
            if lang == "km":
                extra = ("\n\n📋 <b>តម្លៃដែលមានក្នុងប្រព័ន្ធបច្ចុប្បន្ន៖</b>\n" + "\n".join(other_lines)) if other_lines else ""
                reply = (
                    f"⚠️ សូមអភ័យទោស! តម្លៃសម្រាប់ <b>{_esc(tool_disp)} ({_esc(km_lbl)})</b> មិនទាន់មានកំណត់ក្នុងប្រព័ន្ធនៅឡើយទេ។"
                    f"{extra}\n\n📩 ខ្ញុំបានបញ្ជូនសំណួររបស់លោកអ្នកទៅកាន់ Admin ដើម្បីពិនិត្យ និងឆ្លើយតបជូនភ្លាមៗ។"
                )
            else:
                extra = ("\n\n📋 <b>Currently listed prices in our system:</b>\n" + "\n".join(other_lines)) if other_lines else ""
                reply = (
                    f"⚠️ Sorry! The price for <b>{_esc(tool_disp)} ({_esc(en_lbl)})</b> is not currently listed in our database."
                    f"{extra}\n\n📩 I have forwarded your request to Admin so they can assist you shortly."
                )
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("👨‍💻 Contact Admin", url=admin_contact_url)]])
            await update.message.reply_text(reply, reply_markup=kb, parse_mode="HTML")
            await asyncio.to_thread(
                support_db.log_support_interaction,
                uid, username, lang, raw, f"missing_duration_price_{code}", reply, True, is_test_run,
            )
            return True

    # 3) Classify intent for fresh message
    intent = classify_intent(raw)
    reply = ""
    kb: InlineKeyboardMarkup | None = None
    escalated = False

    if intent == "security_block":
        reply = (
            "⛔ មុខងារនេះសម្រាប់តែ Admin ប៉ុណ្ណោះ។"
            if lang == "km"
            else "⛔ This action is restricted to authorized Admins only."
        )

    elif intent == "greeting":
        if lang == "km":
            reply = (
                "សួស្តី! 👋 សូមស្វាគមន៍មកកាន់ <b>HomeUnlock Store</b>។\n\n"
                "តើលោកអ្នកត្រូវការជំនួយអ្វីដែរថ្ងៃនេះ? លោកអ្នកអាចសួរអំពី៖\n"
                "• តម្លៃទិញ ឬជួល UnlockTool (5H / 1 Day / 7 Days...)\n"
                "• ការបញ្ចូលប្រាក់ (Deposit / Bakong KHQR) & Credit Wallet\n"
                "• ទូរស័ព្ទ (Mobile Phones) & ពិនិត្យ IMEI / Serial\n"
                "• ស្ថានភាព Order របស់លោកអ្នក ឬសេវាកម្ម YounLocker / CamStore KH"
            )
        else:
            reply = (
                "Hello! 👋 Welcome to <b>HomeUnlock Store</b>.\n\n"
                "How can I help you today? You can ask about:\n"
                "• UnlockTool Buy & Rent prices (5H / 1 Day / 7 Days...)\n"
                "• Deposit / Bakong KHQR & Credit Wallet balance\n"
                "• Mobile Phones & IMEI / Serial Check\n"
                "• Your Order Status, YounLocker, or CamStore KH services"
            )
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🛒 Buy Tool", callback_data="br:buy_list:0"),
                    InlineKeyboardButton("⏳ Rent Tool", callback_data="br:rent_list:0"),
                ],
                [
                    InlineKeyboardButton("💰 My Wallet", callback_data="credit:topup"),
                    InlineKeyboardButton("📦 My Orders", callback_data="aio:my_orders"),
                ],
            ]
        )

    elif intent == "store_services":
        if lang == "km":
            reply = (
                "🏪 <b>សេវាកម្មរបស់ HomeUnlock Store៖</b>\n\n"
                "1️⃣ <b>Buy & Rent Tools:</b> UnlockTool, Chimera, DFT, Pandora និង Tool ជាច្រើនទៀត\n"
                "2️⃣ <b>YounLocker & CamStore KH:</b> សេវាកម្ម Unlock Server & Digital Tools\n"
                "3️⃣ <b>IMEI + Serial Check (SICKW):</b> ពិនិត្យ iCloud/FMI/Carrier\n"
                "4️⃣ <b>Mobile Phone Store:</b> លក់ទូរស័ព្ទថ្មី និងមួយទឹកមានគុណភាព\n"
                "5️⃣ <b>Credit Wallet & Bakong KHQR:</b> បញ្ចូលប្រាក់រហ័ស ២៤/៧"
            )
        else:
            reply = (
                "🏪 <b>HomeUnlock Store Services:</b>\n\n"
                "1️⃣ <b>Buy & Rent Tools:</b> UnlockTool, Chimera, DFT, Pandora & more\n"
                "2️⃣ <b>YounLocker & CamStore KH:</b> Instant Unlock Server & Digital Tools\n"
                "3️⃣ <b>IMEI + Serial Check (SICKW):</b> Fast iCloud/FMI/Carrier checks\n"
                "4️⃣ <b>Mobile Phone Store:</b> New & used smartphones\n"
                "5️⃣ <b>Credit Wallet & Bakong KHQR:</b> Instant 24/7 top-up"
            )
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🌐 Digital Tools", callback_data="shop:categories"),
                    InlineKeyboardButton("⏳ Rent Tool", callback_data="br:rent_list:0"),
                ],
                [
                    InlineKeyboardButton("📱 Mobile Phones", callback_data="aio:phones:ALL:0"),
                    InlineKeyboardButton("⚡ Instant Source", callback_data="yl:menu"),
                ],
            ]
        )

    elif intent == "tool_buy_rent":
        tool_kw = _extract_tool_name(raw)
        dur = _extract_duration(raw)

        # Case A: User asked about renting a tool WITHOUT specifying duration (e.g. "តើជួល UnlockTool តម្លៃប៉ុន្មាន?")
        is_rent_question = _contains_any(raw.lower(), ("ជួល", "rent")) and not _contains_any(raw.lower(), ("ទិញ", "buy"))
        if is_rent_question and not dur:
            target_tool = tool_kw or "unlocktool"
            disp_name = "UnlockTool" if target_tool == "unlocktool" else target_tool.title()
            context.user_data["cs_state"] = {
                "step": "awaiting_duration",
                "tool_query": target_tool,
                "lang": lang,
                "ts": now,
            }
            if lang == "km":
                reply = (
                    "សួស្តី! សូមអរគុណដែលចាប់អារម្មណ៍លើ HomeUnlock Store។\n"
                    f"តើលោកអ្នកចង់ជួល <b>{_esc(disp_name)}</b> រយៈពេលប៉ុន្មាន? "
                    "(ឧទាហរណ៍៖ <code>5H</code>, <code>1 Day</code>, <code>7 Days</code>)"
                )
            else:
                reply = (
                    "Hello! Thank you for your interest in HomeUnlock Store.\n"
                    f"What rental duration would you like for <b>{_esc(disp_name)}</b>? "
                    "(e.g., <code>5H</code>, <code>1 Day</code>, <code>7 Days</code>)"
                )
        else:
            # Case B: Specific tool + duration, or general tool inquiry
            search_kw = tool_kw or ("unlocktool" if "unlocktool" in raw.lower() else "")
            items = await asyncio.to_thread(support_db.search_tools_and_rentals, search_kw)
            if dur and items:
                code, km_lbl, en_lbl = dur
                matched_lines = _match_tool_duration_price(items, code, currency)
                if matched_lines:
                    lbl = km_lbl if lang == "km" else en_lbl
                    reply = (
                        f"🛠️ <b>តម្លៃជួល Tool ({_esc(lbl)})៖</b>\n\n"
                        if lang == "km"
                        else f"🛠️ <b>Tool Rental Price ({_esc(lbl)}):</b>\n\n"
                    ) + "\n".join(matched_lines)
                    kb = InlineKeyboardMarkup([[InlineKeyboardButton("⏳ Rent Tool", callback_data="br:rent_list:0")]])
                else:
                    escalated = True
                    await _notify_admins_handover(
                        context, admin_ids, uid, username, first_name,
                        f"missing_price:{search_kw or 'tool'}:{code}", raw, is_test=is_test_run,
                    )
                    other_lines = _format_general_tool_summary(items, currency, lang)
                    extra = ("\n\n" + "\n".join(other_lines)) if other_lines else ""
                    if lang == "km":
                        reply = (
                            f"⚠️ តម្លៃសម្រាប់រយៈពេល <b>{_esc(km_lbl)}</b> មិនទាន់មានក្នុងប្រព័ន្ធទេ។{extra}\n\n"
                            "📩 ខ្ញុំបានបញ្ជូនសំណួរទៅកាន់ Admin រួចហើយ Admin នឹងជួយលោកអ្នកឆាប់ៗ។"
                        )
                    else:
                        reply = (
                            f"⚠️ The price for <b>{_esc(en_lbl)}</b> is not currently listed in our database.{extra}\n\n"
                            "📩 I have forwarded your question to Admin for assistance."
                        )
                    kb = InlineKeyboardMarkup([[InlineKeyboardButton("👨‍💻 Contact Admin", url=admin_contact_url)]])
            elif items:
                lines = _format_general_tool_summary(items, currency, lang)
                if lines:
                    header = "🛠️ <b>តម្លៃ & ស្ថានភាព Tool ក្នុងប្រព័ន្ធ៖</b>\n\n" if lang == "km" else "🛠️ <b>Available Tools & Prices:</b>\n\n"
                    reply = header + "\n".join(lines)
                    kb = InlineKeyboardMarkup(
                        [
                            [
                                InlineKeyboardButton("🛒 Buy Tool", callback_data="br:buy_list:0"),
                                InlineKeyboardButton("⏳ Rent Tool", callback_data="br:rent_list:0"),
                            ]
                        ]
                    )
                else:
                    escalated = True
                    await _notify_admins_handover(
                        context, admin_ids, uid, username, first_name,
                        "tool_no_price", raw, is_test=is_test_run,
                    )
                    reply = (
                        "⚠️ មិនទាន់មានតម្លៃ Tool នេះក្នុងប្រព័ន្ធនៅឡើយទេ។ ខ្ញុំបានបញ្ជូនទៅ Admin រួចហើយ។"
                        if lang == "km"
                        else "⚠️ This tool price is not currently listed. I have forwarded your inquiry to Admin."
                    )
                    kb = InlineKeyboardMarkup([[InlineKeyboardButton("👨‍💻 Contact Admin", url=admin_contact_url)]])
            else:
                escalated = True
                await _notify_admins_handover(
                    context, admin_ids, uid, username, first_name,
                    "tool_not_found", raw, is_test=is_test_run,
                )
                reply = (
                    "⚠️ មិនទាន់មានទិន្នន័យ Tool នេះក្នុងប្រព័ន្ធនៅឡើយទេ។ ខ្ញុំបានបញ្ជូនសំណួរទៅ Admin ដើម្បីជួយឆ្លើយតប។"
                    if lang == "km"
                    else "⚠️ I couldn't find that tool in our catalog. I have forwarded your question to Admin."
                )
                kb = InlineKeyboardMarkup([[InlineKeyboardButton("👨‍💻 Contact Admin", url=admin_contact_url)]])

    elif intent == "wallet_balance":
        winfo = await asyncio.to_thread(support_db.get_verified_user_wallet_info, uid)
        bal = winfo["balance"]
        if lang == "km":
            reply = (
                f"💰 <b>សមតុល្យ Credit Wallet របស់លោកអ្នក៖</b> <b>{_fmt_price(bal, currency)}</b>\n\n"
                "• Credit Wallet អាចប្រើសម្រាប់ទិញ ឬជួល Tool, ទិញទំនិញ និងពិនិត្យ IMEI ដោយស្វ័យប្រវត្តិ។\n"
                "• លោកអ្នកអាចបញ្ចូលប្រាក់បន្ថែមតាម Bakong KHQR ឬធនាគារ។"
            )
        else:
            reply = (
                f"💰 <b>Your Credit Wallet Balance:</b> <b>{_fmt_price(bal, currency)}</b>\n\n"
                "• You can use your Credit Wallet to pay for Tools, Shop items, and IMEI checks.\n"
                "• Tap below to top up via Bakong KHQR."
            )
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("💳 Top Up / Deposit", callback_data="credit:topup")]])

    elif intent == "deposit_khqr":
        pay_info = await asyncio.to_thread(db.get_setting, "payment_info", "")
        pay_note = f"\n\n🏦 <b>ព័ត៌មានគណនី៖</b>\n<code>{_esc(pay_info)}</code>" if pay_info else ""
        if lang == "km":
            reply = (
                "💳 <b>របៀបដាក់ប្រាក់ (Deposit / Bakong KHQR)៖</b>\n\n"
                "១. ចុចប៊ូតុង <b>💰 My Wallet / Top Up</b> ខាងក្រោម\n"
                "២. ជ្រើសរើសចំនួនទឹកប្រាក់ដែលចង់បញ្ចូល\n"
                "៣. ស្កេន <b>Bakong KHQR</b> ដោយប្រើ App ធនាគារ (ABA, ACLEDA, Wing, Bakong...)\n"
                "៤. បន្ទាប់ពីបង់រួច ចុច <b>🔄 ពិនិត្យការទូទាត់ (Check Paid)</b> ដើម្បីទទួល Credit ភ្លាមៗ"
                f"{pay_note}"
            )
        else:
            reply = (
                "💳 <b>How to Deposit (Bakong KHQR):</b>\n\n"
                "1. Tap <b>💰 My Wallet / Top Up</b> below\n"
                "2. Enter or select the amount you want to deposit\n"
                "3. Scan the <b>Bakong KHQR</b> with any Cambodian banking app\n"
                "4. Tap <b>🔄 Check Paid</b> to verify and credit your wallet automatically"
                f"{pay_note}"
            )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("💰 My Wallet / Top Up", callback_data="credit:topup")],
                [InlineKeyboardButton("💳 Payment Problem", callback_data="support:pay_help")],
            ]
        )

    elif intent == "mobile_phones":
        phones = await asyncio.to_thread(support_db.list_available_phones, "")
        avail_phones = [p for p in phones if p["stock"] > 0 and p["status"] == "AVAILABLE"]
        if avail_phones:
            lines = [
                f"• <b>{_esc(p['brand'])} {_esc(p['model_name'])}</b> ({_esc(p['storage'])}, {_esc(p['condition'])}) — "
                f"<b>{_fmt_price(p['price'], currency)}</b> (Stock: {p['stock']})"
                for p in avail_phones[:6]
            ]
            reply = (
                ("📱 <b>ទូរស័ព្ទដែលមានក្នុងស្តុក៖</b>\n\n" if lang == "km" else "📱 <b>Available Mobile Phones:</b>\n\n")
                + "\n".join(lines)
            )
        else:
            reply = (
                "📱 បច្ចុប្បន្នមិនទាន់មានទូរស័ព្ទនៅក្នុងស្តុកទេ ឬសូមចុចមើលក្នុងម៉ឺនុយ Mobile Phones។"
                if lang == "km"
                else "📱 No mobile phones are currently in stock. Check the Mobile Phones menu or ask Admin."
            )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("📱 Mobile Phones", callback_data="aio:phones:ALL:0")],
                [InlineKeyboardButton("👨‍💻 Contact Admin", url=admin_contact_url)],
            ]
        )

    elif intent == "imei_check":
        services = await asyncio.to_thread(support_db.list_sickw_services_safe, "")
        if services:
            lines = [
                f"• <b>{_esc(s['service_name'])}</b> — <b>{_fmt_price(s['price'], currency)}</b>"
                for s in services[:8]
            ]
            reply = (
                ("🔍 <b>សេវាកម្មពិនិត្យ IMEI + Serial (SICKW)៖</b>\n\n" if lang == "km" else "🔍 <b>IMEI + Serial Check Services:</b>\n\n")
                + "\n".join(lines)
            )
        else:
            reply = (
                "🔍 សេវាកម្មពិនិត្យ IMEI + Serial មាននៅក្នុង Mini App ឬសូមទាក់ទង Admin។"
                if lang == "km"
                else "🔍 IMEI + Serial Check services are available in the Mini App, or contact Admin for pricing."
            )
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("👨‍💻 Contact Admin", url=admin_contact_url)]])

    elif intent == "younlocker_services":
        services = await asyncio.to_thread(support_db.list_younlocker_services_safe, "")
        if services:
            lines = [
                f"• <b>{_esc(s['service_name'])}</b> ({_esc(s['group_name'])}) — <b>{_fmt_price(s['price'], currency)}</b>"
                for s in services[:8]
            ]
            reply = (
                ("⚡ <b>សេវាកម្ម YounLocker (Instant Source)៖</b>\n\n" if lang == "km" else "⚡ <b>YounLocker Services:</b>\n\n")
                + "\n".join(lines)
            )
        else:
            reply = (
                "⚡ សូមចុចប៊ូតុង <b>⚡ Instant Source</b> ខាងក្រោមដើម្បីមើលសេវាកម្ម YounLocker ទាំងអស់។"
                if lang == "km"
                else "⚡ Tap <b>⚡ Instant Source</b> below to browse all YounLocker services."
            )
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("⚡ Instant Source", callback_data="yl:menu")]])

    elif intent == "camstore_services":
        prods = await asyncio.to_thread(support_db.search_shop_products, "")
        if prods:
            lines = [
                f"• <b>{_esc(p['name'])}</b> ({_esc(p['category'])}) — <b>{_fmt_price(p['price'], currency)}</b> "
                + (f"(Stock: {p['stock']})" if p["stock"] > 0 else "(Out of Stock)")
                for p in prods[:6]
            ]
            reply = (
                ("🌐 <b>ផលិតផល Digital / CamStore KH៖</b>\n\n" if lang == "km" else "🌐 <b>Digital Products / CamStore KH:</b>\n\n")
                + "\n".join(lines)
            )
        else:
            reply = (
                "🌐 សូមចុចប៊ូតុង <b>🌐 Digital Tools</b> ខាងក្រោមដើម្បីមើលសេវាកម្ម CamStore KH។"
                if lang == "km"
                else "🌐 Tap <b>🌐 Digital Tools</b> below to browse CamStore KH products."
            )
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🌐 Digital Tools", callback_data="shop:categories")]])

    elif intent == "order_status":
        ref = _extract_order_ref(raw)
        orders = await asyncio.to_thread(support_db.get_verified_user_orders, uid, ref, 5)
        if orders:
            lines = [
                f"• <b>{_esc(o['ref'])}</b> [{_esc(o['module'])}] — {_esc(o['title'])}\n"
                f"  💵 {_fmt_price(o['amount'], currency)} | 📌 <b>{_esc(o['status'])}</b>"
                for o in orders
            ]
            reply = (
                ("📦 <b>ស្ថានភាព Order របស់លោកអ្នក (ផ្ទៀងផ្ទាត់តាម User ID រួចរាល់)៖</b>\n\n" if lang == "km" else "📦 <b>Your Verified Order Status:</b>\n\n")
                + "\n".join(lines)
            )
        else:
            reply = (
                "📦 មិនមាន Order ដែលត្រូវនឹងគណនីរបស់លោកអ្នកនៅក្នុងប្រព័ន្ធទេ។\n"
                "ប្រសិនបើលោកអ្នកមានលេខ Order ជាក់លាក់ សូមផ្ញើមក ឬទាក់ទង Admin។"
                if lang == "km"
                else "📦 No matching orders were found for your Telegram account.\n"
                "If you need help locating an order, please contact Admin."
            )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("📦 My Orders", callback_data="aio:my_orders")],
                [InlineKeyboardButton("👨‍💻 Contact Admin", url=admin_contact_url)],
            ]
        )

    elif intent == "refund_request":
        escalated = True
        await _notify_admins_handover(
            context, admin_ids, uid, username, first_name, "refund_request", raw, is_test=is_test_run
        )
        if lang == "km":
            reply = (
                "💰 <b>នីតិវិធីស្នើសុំសងប្រាក់វិញ (Refund)៖</b>\n\n"
                "• ការសងប្រាក់វិញត្រូវបានត្រួតពិនិត្យ និងអនុម័តដោយ Admin ផ្ទាល់ (Bot មិនអាចអនុម័តដោយស្វ័យប្រវត្តិទេ)។\n"
                "• សូមចុចប៊ូតុង <b>💰 Request Refund</b> ខាងក្រោម ដោយភ្ជាប់ Order ID និងមូលហេតុ។\n"
                "• ខ្ញុំបានជូនដំណឹងទៅ Admin រួចហើយដើម្បីជួយលោកអ្នក។"
            )
        else:
            reply = (
                "💰 <b>Refund Procedure:</b>\n\n"
                "• Refunds are reviewed and approved only by an authorized Admin.\n"
                "• Please tap <b>💰 Request Refund</b> below with your Order ID and reason.\n"
                "• I have also notified Admin to assist you."
            )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("💰 Request Refund", callback_data="support:refund_start")],
                [InlineKeyboardButton("👨‍💻 Contact Admin", url=admin_contact_url)],
            ]
        )

    elif intent in ("payment_problem", "failed_order", "admin_handover"):
        escalated = True
        winfo = await asyncio.to_thread(support_db.get_verified_user_wallet_info, uid)
        await _notify_admins_handover(
            context, admin_ids, uid, username, first_name, intent, raw, is_test=is_test_run
        )
        if intent == "payment_problem":
            if lang == "km":
                reply = (
                    "💳 <b>ជំនួយបញ្ហាការទូទាត់ (Payment Problem)៖</b>\n\n"
                    f"• សមតុល្យ Credit បច្ចុប្បន្នរបស់លោកអ្នក៖ <b>{_fmt_price(winfo['balance'], currency)}</b>\n"
                    "• ប្រសិនបើលោកអ្នកបានស្កេន Bakong KHQR រួចហើយ តែប្រាក់មិនទាន់ចូល សូមកុំបារម្ភ!\n"
                    "• ខ្ញុំបានបញ្ជូនព័ត៌មាន និង User ID របស់លោកអ្នកទៅកាន់ Admin រួចហើយ។ សូមផ្ញើវិក្កយបត្រទៅ Admin ប្រសិនបើមាន។"
                )
            else:
                reply = (
                    "💳 <b>Payment Issue Support:</b>\n\n"
                    f"• Your current Credit balance: <b>{_fmt_price(winfo['balance'], currency)}</b>\n"
                    "• I cannot confirm a payment without verified records, so I have forwarded your User ID and message to Admin.\n"
                    "• Please share your payment receipt with Admin if needed."
                )
        elif intent == "failed_order":
            if lang == "km":
                reply = (
                    "🛠️ <b>ជំនួយបញ្ហា Order / Tool៖</b>\n\n"
                    "• ខ្ញុំបានបញ្ជូនបញ្ហា និង User ID របស់លោកអ្នកទៅកាន់ Admin រួចហើយ។\n"
                    "• សូមត្រៀម <b>Order ID</b> និង <b>Screenshot</b> ដើម្បីឱ្យ Admin ជួយដោះស្រាយបានលឿន។"
                )
            else:
                reply = (
                    "🛠️ <b>Order / Technical Support:</b>\n\n"
                    "• I have forwarded your issue and User ID to Admin.\n"
                    "• Please have your <b>Order ID</b> and a <b>Screenshot</b> ready so Admin can assist you quickly."
                )
        else:
            reply = (
                "👨‍💻 ខ្ញុំបានបញ្ជូនសារ និង Telegram User ID របស់លោកអ្នកទៅកាន់ Admin រួចហើយ។ Admin នឹងឆ្លើយតបជូនលោកអ្នកឆាប់ៗ!"
                if lang == "km"
                else "👨‍💻 I have forwarded your message and Telegram User ID to Admin. An Admin will assist you shortly!"
            )
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("👨‍💻 Contact Admin", url=admin_contact_url)],
                [InlineKeyboardButton("💰 Request Refund", callback_data="support:refund_start")],
            ]
        )

    else:
        # Unknown intent: first check if any product in db.products matches tokens
        tokens = [t for t in re.split(r"\s+", raw.lower()) if len(t) >= 2]
        prods = await asyncio.to_thread(support_db.search_shop_products, "")
        matches = [
            p for p in prods
            if any(t in p["name"].lower() or t in p["category"].lower() for t in tokens)
        ]
        if matches:
            rows = []
            for p in matches[:6]:
                st = "" if p["stock"] > 0 else " (Out of Stock)"
                rows.append(
                    [
                        InlineKeyboardButton(
                            f"{p['name']} • {_fmt_price(p['price'], currency)}{st}",
                            callback_data=f"shop:prod:{p['id']}",
                        )
                    ]
                )
            rows.append([InlineKeyboardButton("👨‍💻 Contact Admin", url=admin_contact_url)])
            kb = InlineKeyboardMarkup(rows)
            reply = (
                "🔎 <b>ទំនិញដែលត្រូវនឹងសំណួររបស់លោកអ្នក៖</b>\nសូមចុចលើទំនិញខាងក្រោមដើម្បីមើលតម្លៃ និងស្តុក៖"
                if lang == "km"
                else "🔎 <b>Matching products in our store:</b>\nTap an item below to view price & stock:"
            )
            intent = "product_search"
        else:
            escalated = True
            await _notify_admins_handover(
                context, admin_ids, uid, username, first_name, "unanswered_question", raw, is_test=is_test_run
            )
            reply = (
                "🙏 សូមអរគុណសម្រាប់សាររបស់លោកអ្នក!\n"
                "សំណួរនេះត្រូវបានបញ្ជូនទៅកាន់ Admin រួចហើយ។ Admin នឹងជួយឆ្លើយតបជូនលោកអ្នកឆាប់ៗ!"
                if lang == "km"
                else "🙏 Thank you for your message!\n"
                "I have forwarded your question and User ID to Admin. An Admin will assist you shortly!"
            )
            kb = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("👨‍💻 Contact Admin", url=admin_contact_url)],
                    [InlineKeyboardButton("🛍️ Browse Store", callback_data="shop:categories")],
                ]
            )

    if is_test_run:
        reply = f"🧪 <b>[TEST MODE]</b> <i>(Intent: {_esc(intent)})</i>\n\n{reply}"

    await update.message.reply_text(reply, reply_markup=kb, parse_mode="HTML")
    await asyncio.to_thread(
        support_db.log_support_interaction,
        uid, username, lang, raw, intent, reply, escalated, is_test_run,
    )
    return True


# ---------------------------------------------------------------------------
# Admin Customer Support Panel & /testsupport Command
# ---------------------------------------------------------------------------

async def show_cs_admin_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    enabled = await asyncio.to_thread(support_db.is_support_enabled)
    test_mode = await asyncio.to_thread(support_db.is_test_mode)
    stats = await asyncio.to_thread(support_db.get_support_stats)

    en_label = "🟢 Customer Support: ON (ចុចដើម្បីបិទ)" if enabled else "🔴 Customer Support: OFF (ចុចដើម្បីបើក)"
    tm_label = "🧪 Test Mode: ON (Admin Only)" if test_mode else "🧪 Test Mode: OFF (Live for All)"

    text = (
        "🎧 <b>Customer Support Management (Free Rule-Based)</b>\n\n"
        f"• <b>Status:</b> {'🟢 ENABLED' if enabled else '🔴 DISABLED'}\n"
        f"• <b>Test Mode:</b> {'🧪 ON (Admin only)' if test_mode else '🌐 OFF (Production)'}\n"
        f"• <b>Total Queries:</b> {stats['total']} (Today: {stats['today']})\n"
        f"• <b>Admin Handovers:</b> {stats['escalated']}\n\n"
        "<i>Tip: Admin can also run <code>/testsupport តើជួល UnlockTool តម្លៃប៉ុន្មាន?</code> anytime.</i>"
    )
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(en_label, callback_data="admin:cs_toggle")],
            [InlineKeyboardButton(tm_label, callback_data="admin:cs_test_toggle")],
            [InlineKeyboardButton("📜 Recent Support Logs", callback_data="admin:cs_logs")],
            [InlineKeyboardButton("🔙 ត្រឡប់ Admin Panel", callback_data="admin:menu")],
        ]
    )
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=kb, parse_mode="HTML")
    elif update.message:
        await update.message.reply_text(text, reply_markup=kb, parse_mode="HTML")


async def handle_cs_admin_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    is_admin_fn: Callable[[int], bool],
) -> bool:
    query = update.callback_query
    if not query or not query.data:
        return False
    data = query.data
    if not data.startswith("admin:cs_"):
        return False
    if not is_admin_fn(update.effective_user.id):
        await query.answer("⛔ Admin only!", show_alert=True)
        return True

    await query.answer()
    if data == "admin:cs_menu":
        await show_cs_admin_menu(update, context)
    elif data == "admin:cs_toggle":
        cur = await asyncio.to_thread(support_db.is_support_enabled)
        await asyncio.to_thread(support_db.set_support_enabled, not cur)
        await show_cs_admin_menu(update, context)
    elif data == "admin:cs_test_toggle":
        cur = await asyncio.to_thread(support_db.is_test_mode)
        await asyncio.to_thread(support_db.set_test_mode, not cur)
        await show_cs_admin_menu(update, context)
    elif data == "admin:cs_logs":
        logs = await asyncio.to_thread(support_db.get_recent_support_logs, 10)
        if not logs:
            txt = "📜 <b>Recent Support Logs</b>\n\n(No logs recorded yet)"
        else:
            lines = []
            for l in logs:
                tag = "🧪" if l.get("is_test") else ("🚨" if l.get("escalated") else "✅")
                lines.append(
                    f"{tag} <code>{l.get('user_id')}</code> [{_esc(l.get('lang'))}] "
                    f"<b>{_esc(l.get('matched_intent'))}</b>: {_esc((l.get('user_message') or '')[:50])}"
                )
            txt = "📜 <b>Recent Support Logs (Last 10)</b>\n\n" + "\n".join(lines)
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="admin:cs_menu")]])
        await query.edit_message_text(txt, reply_markup=kb, parse_mode="HTML")
    return True
