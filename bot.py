import asyncio
import hashlib
import hmac
import json
import logging
import os
import random
import re
import time
import uuid
from datetime import datetime, timezone
from html import escape
from zoneinfo import ZoneInfo
import aiohttp
from aiohttp import web
import gspread
from google.oauth2.service_account import Credentials
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    LinkPreviewOptions,
    ReplyKeyboardMarkup,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("vortex_mail_bot")

API_TOKEN = os.environ["API_TOKEN"]
SPREADSHEET_ID = os.environ["SPREADSHEET_ID"]
CREDS_JSON = os.environ["GOOGLE_CREDENTIALS_JSON"]
BSCSCAN_API_KEY = os.environ.get("BSCSCAN_API_KEY", "").strip()
ETHERSCAN_API_KEY = os.environ.get("ETHERSCAN_API_KEY", "").strip()
BINANCE_PAY_ID = os.environ.get("BINANCE_PAY_ID", "").strip()
SHAMCASH_WEBHOOK_SECRET = os.environ.get("SHAMCASH_WEBHOOK_SECRET", "").strip()

USDT_BEP20_CONTRACT = "0x55d398326f99059fF775485246999027B3197955".lower()
USDT_DECIMALS = 18
MIN_DEPOSIT_USD = 0.25
AUTO_MATCH_MAX_USD = 50.0
MAX_BULK_QTY = 100
WHEEL_SPIN_COST_USD = 0.35
WHEEL_FREE_SPIN_STEP_USD = 5.0
SHAMCASH_MATCH_WINDOW_SEC = 300        # 5 دقائق
SHAMCASH_DUP_COOLDOWN_SEC = 30         # منع إغراق Sheets عند تكرار نفس الإشعار
SHAMCASH_AMOUNT_TOLERANCE_USD = 0.05
SETTINGS_TTL = 300                     # 5 دقائق كاش للإعدادات
FORCE_SUB_CHANNEL = "VortexMail_Channel"
DAMASCUS_TZ = ZoneInfo("Asia/Damascus")
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)

ADMIN_IDS = {
    int(x.strip())
    for x in os.environ.get("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]
creds = Credentials.from_service_account_info(json.loads(CREDS_JSON), scopes=SCOPES)
gc = gspread.authorize(creds)
spreadsheet = gc.open_by_key(SPREADSHEET_ID)

sheets_lock = asyncio.Lock()
wheel_lock = asyncio.Lock()
shamcash_match_lock = asyncio.Lock()
pending_verifications: dict[int, str] = {}
pending_shamcash_tx: dict[int, str] = {}
pending_bulk_buy: dict[int, str] = {}
pending_coupon_users: set[int] = set()
pending_manual_requests: dict[str, dict] = {}
recent_shamcash_notifications: list[dict] = []
shamcash_recent_dedup_ts: dict[str, float] = {}
admin_waiting_amount: dict[int, str] = {}
banned_users: set[int] = set()
_SETTINGS_CACHE: dict[str, object] = {"data": None, "ts": 0.0}

bot = Bot(token=API_TOKEN)
dp = Dispatcher()

main_menu = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📧 قائمة الإيميلات والمخزن")],
        [KeyboardButton(text="🎡 عجلة الحظ")],
        [KeyboardButton(text="💳 شحن رصيد")],
        [KeyboardButton(text="👤 حسابي")],
        [KeyboardButton(text="🎁 نظام الإحالة والمكافآت")],
        [KeyboardButton(text="🛠 الدعم الفني")],
    ],
    resize_keyboard=True,
)

DEFAULT_SETTINGS = {
    "support_username": "@VortexMail_Support",
    "channel_username": "VortexMail_Channel",
    "sham_cash_address": "18a4c2941387daeaf0256639ffc705e8",
    "usdt_network": "BEP20",
    "usdt_address": "0xd22ccb682b5a8f1dbf6152882673b0130620cb11",
    "usd_rate": "145",
    "payment_methods": "بعد التحويل، اضغط على تحقق من الدفع وأرسل رقم العملية فقط.",
    "ref_percent": "5",
    "aged_1w_1m_price": "0.75",
    "old_email_price": "0.80",
    "new_good_price": "0.45",
    "new_normal_price": "0.18",
    "domain_price": "0.12",
    "outlook_price": "0.12",
    "welcome_text": "أهلاً بك في متجر Vortex Mail! ⚡📧",
}

CATEGORY_META = {
    "aged_1w_1m": {
        "title": "⏳ إيميلات عمر (7-30 يوم)",
        "price_key": "aged_1w_1m_price",
        "warranty": "إيميلات بعمر تقريبي من أسبوع إلى شهر — كفالة يومين من تاريخ الشراء.",
    },
    "old": {
        "title": "📁 إيميلات قديمة (1–7 سنوات)",
        "price_key": "old_email_price",
        "warranty": "حسابات بعمر 1 إلى 7 سنوات — يرجى تسجيلها أول مرة على إنترنت (بيانات) سوري، كفالة لمدة 3 أيام من تاريخ الشراء.",
    },
    "new_good": {
        "title": "✨ إيميلات جديدة جودة ممتازة",
        "price_key": "new_good_price",
        "warranty": "كفالة يومين من تاريخ الشراء.",
    },
    "new_normal": {
        "title": "🆕 إيميلات جديدة جودة عادية",
        "price_key": "new_normal_price",
        "checkout_note": (
            "⚠️ ملاحظة: السعر منخفض، كفالة تسجيل دخول فقط.\n"
            "📦 لطلب كمية كبيرة يرجى التواصل مع الدعم."
        ),
    },
    "domain": {
        "title": "🌐 حسابات دومين",
        "price_key": "domain_price",
        "warranty": "كفالة 24 ساعة من تاريخ الشراء.",
    },
    "outlook": {
        "title": "📨 إيميلات أوتلوك (Outlook)",
        "price_key": "outlook_price",
        "warranty": "كفالة أسبوع (7 أيام) من تاريخ الشراء.",
    },
}

ANTI_BAN_NOTES = (
    "📌 ملاحظات لتجنب حظر أو قفل الحسابات:\n"
    "• عدم استخدام بروكسي عند تسجيل الدخول على الحساب لأول مرة\n"
    "• تجنب تسجيل الحسابات على أجهزة كثيرة في نفس الوقت\n"
    "• يمكنك تغيير كلمة السر إن كنت تريد ولكن يجب إجراؤه بين 6 ساعات إلى 24 ساعة"
)

ANTI_BAN_CATEGORIES = {"aged_1w_1m", "old", "new_good", "new_normal"}


def build_category_notes(cat: str, meta: dict) -> str:
    parts = []
    if cat in ANTI_BAN_CATEGORIES:
        parts.append(escape(ANTI_BAN_NOTES))
    if meta.get("checkout_note"):
        parts.append(escape(meta["checkout_note"]))
    return ("\n\n" + "\n\n".join(parts)) if parts else ""


WHEEL_WEIGHTS = [
    ("domain", 22),
    ("new_normal", 23),
    ("new_good", 20),
    ("aged_1w_1m", 15),
    ("old", 5),
    ("none", 15),
]

WHEEL_LABELS = {
    "domain": "🌐 حساب دومين",
    "new_normal": "🆕 إيميل جديد جودة عادية",
    "new_good": "✨ إيميل جديد جودة ممتازة",
    "old": "📁 إيميل قديم",
    "aged_1w_1m": "⏳ إيميل عمر (7-30 يوم)",
    "none": "😔 حظ أوفر",
}

USER_HEADERS = [
    "user_id",
    "username",
    "balance",
    "ref_by",
    "orders_count",
    "ref_balance",
    "free_spins",
    "spin_progress_usd",
]

ORDER_HEADERS = ["user_id", "item_name", "price", "email", "created_at"]
USED_HEADERS = ["ref_key", "method", "user_id", "amount", "source_type", "created_at"]
COUPON_HEADERS = ["code", "amount_usd", "max_uses", "used_count", "active"]
SHAMCASH_LOG_HEADERS = [
    "created_at",
    "dedup_key",
    "title",
    "message",
    "amount_usd",
    "tx_id",
    "status",
    "matched_user_id",
]


def now_damascus_str() -> str:
    return datetime.now(DAMASCUS_TZ).strftime("%Y-%m-%d %H:%M:%S")


def now_utc_epoch() -> float:
    return time.time()


def parse_damascus_epoch(ts_str: str) -> float | None:
    raw = (ts_str or "").strip()
    if not raw:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(raw, fmt).replace(tzinfo=DAMASCUS_TZ)
            return dt.astimezone(timezone.utc).timestamp()
        except ValueError:
            continue
    return None


def stable_text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def get_or_create_ws(title: str, headers: list[str]):
    try:
        ws = spreadsheet.worksheet(title)
    except gspread.WorksheetNotFound:
        ws = spreadsheet.add_worksheet(title=title, rows=800, cols=max(10, len(headers)))
        ws.append_row(headers)
    values = ws.get_all_values()
    if not values:
        ws.append_row(headers)
    elif title == "Users" and values[0] != headers:
        ws.update("A1:H1", [headers])
    elif title == "Orders" and values[0] != headers:
        ws.update("A1:E1", [headers])
    elif title == "UsedPayments" and values[0] != headers:
        ws.update("A1:F1", [headers])
    elif title == "Coupons" and values[0] != headers:
        ws.update("A1:E1", [headers])
    elif title == "ShamCashLogs" and values[0] != headers:
        ws.update("A1:H1", [headers])
    return ws


def init_sheets():
    users_ws = get_or_create_ws("Users", USER_HEADERS)
    stock_ws = get_or_create_ws("Stock", ["item_name", "price", "email", "status"])
    orders_ws = get_or_create_ws("Orders", ORDER_HEADERS)
    settings_ws = get_or_create_ws("Settings", ["key", "value"])
    used_ws = get_or_create_ws("UsedPayments", USED_HEADERS)
    coupons_ws = get_or_create_ws("Coupons", COUPON_HEADERS)
    shamcash_logs_ws = get_or_create_ws("ShamCashLogs", SHAMCASH_LOG_HEADERS)
    wheel_logs_ws = get_or_create_ws(
        "WheelLogs", ["user_id", "spin_type", "prize_key", "prize_label", "delivered_item", "created_at"]
    )
    banned_ws = get_or_create_ws("BannedUsers", ["user_id", "reason", "banned_at"])

    existing_keys = {r[0].strip() for r in settings_ws.get_all_values()[1:] if r and r[0].strip()}
    for k, v in DEFAULT_SETTINGS.items():
        if k not in existing_keys:
            settings_ws.append_row([k, v])

    return (
        users_ws,
        stock_ws,
        orders_ws,
        settings_ws,
        used_ws,
        coupons_ws,
        shamcash_logs_ws,
        wheel_logs_ws,
        banned_ws,
    )


(
    USERS_WS,
    STOCK_WS,
    ORDERS_WS,
    SETTINGS_WS,
    USED_WS,
    COUPONS_WS,
    SHAMCASH_LOGS_WS,
    WHEEL_LOGS_WS,
    BANNED_WS,
) = init_sheets()


def load_banned_users():
    rows = BANNED_WS.get_all_values()[1:]
    banned_users.clear()
    for r in rows:
        if r and r[0].strip().isdigit():
            banned_users.add(int(r[0].strip()))


def parse_price(raw: str) -> float:
    cleaned = re.sub(r"[^0-9.]", "", str(raw or ""))
    try:
        return float(cleaned) if cleaned else 0.0
    except ValueError:
        return 0.0


def parse_amount_to_usd(text_body: str, usd_rate: float) -> float:
    lower_txt = text_body.lower()
    amount = parse_price(text_body)
    if ("syp" in lower_txt or "ليرة" in lower_txt or "ل.س" in lower_txt) and usd_rate > 0:
        amount = round(amount / usd_rate, 2)
    return round(amount, 2)


def parse_int(raw: str) -> int:
    try:
        return int(float(str(raw or "").strip()))
    except ValueError:
        return 0


def format_tg_user_label(user: types.User) -> str:
    name = (user.full_name or "").strip()
    if user.username:
        return f"{escape(name or 'مستخدم')} (@{escape(user.username)})"
    return escape(name or "مستخدم")


def clear_settings_cache():
    _SETTINGS_CACHE["data"] = None
    _SETTINGS_CACHE["ts"] = 0.0


async def is_user_subscribed_to_channel(user_id: int, channel_username: str) -> bool:
    if user_id in ADMIN_IDS:
        return True
    channel = (channel_username or "").strip().lstrip("@") or FORCE_SUB_CHANNEL
    try:
        member = await bot.get_chat_member(chat_id=f"@{channel}", user_id=user_id)
        return member.status in {"member", "administrator", "creator"}
    except Exception as exc:
        logger.warning("Force-subscribe check failed for user=%s channel=%s: %s", user_id, channel, exc)
        return False


def build_force_sub_keyboard(channel_username: str) -> InlineKeyboardMarkup:
    channel = (channel_username or "").strip().lstrip("@") or FORCE_SUB_CHANNEL
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📢 الاشتراك في القناة العامة", url=f"https://t.me/{channel}")],
            [InlineKeyboardButton(text="✅ تحققت من الاشتراك", callback_data="check_sub")],
        ]
    )


def build_topup_hub_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➕ شحن الرصيد", callback_data="open_topup")],
            [InlineKeyboardButton(text="📜 سجل الإيداعات", callback_data="deposit_history")],
            [InlineKeyboardButton(text="🎟 استخدام كوبون", callback_data="use_coupon")],
        ]
    )


async def get_settings() -> dict[str, str]:
    now = time.monotonic()
    cached = _SETTINGS_CACHE["data"]
    if isinstance(cached, dict) and (now - float(_SETTINGS_CACHE["ts"])) < SETTINGS_TTL:
        return dict(cached)

    async with sheets_lock:
        rows = SETTINGS_WS.get_all_values()[1:]
    data = dict(DEFAULT_SETTINGS)
    for r in rows:
        if len(r) >= 2 and r[0].strip() and r[1].strip():
            key = r[0].strip()
            if key in DEFAULT_SETTINGS:
                data[key] = r[1].strip()
    _SETTINGS_CACHE["data"] = dict(data)
    _SETTINGS_CACHE["ts"] = now
    return data


async def is_payment_used(ref_key: str) -> bool:
    norm = ref_key.strip().lower()
    async with sheets_lock:
        rows = USED_WS.get_all_values()[1:]
    return any(r and r[0].strip().lower() == norm for r in rows)


async def mark_payment_used(
    ref_key: str,
    method: str,
    uid: int,
    amount: float,
    source_type: str = "unknown",
):
    now_str = now_damascus_str()
    async with sheets_lock:
        USED_WS.append_row([
            ref_key.strip().lower(),
            method,
            str(uid),
            f"{amount:.2f}",
            source_type,
            now_str,
        ])


async def append_shamcash_log(
    dedup_key: str,
    title: str,
    message: str,
    amount_usd: float,
    tx_id: str,
    status: str,
    matched_user_id: int = 0,
):
    now_str = now_damascus_str()
    async with sheets_lock:
        SHAMCASH_LOGS_WS.append_row([
            now_str,
            dedup_key,
            title,
            message,
            f"{amount_usd:.2f}",
            tx_id,
            status,
            str(matched_user_id) if matched_user_id else "",
        ])


async def update_shamcash_log_status(dedup_key: str, status: str, matched_user_id: int):
    if not dedup_key:
        return
    async with sheets_lock:
        rows = SHAMCASH_LOGS_WS.get_all_values()
        for idx in range(len(rows) - 1, 0, -1):
            row = rows[idx]
            if len(row) >= 2 and row[1].strip() == dedup_key:
                row_num = idx + 1
                SHAMCASH_LOGS_WS.update_cell(row_num, 7, status)
                SHAMCASH_LOGS_WS.update_cell(row_num, 8, str(matched_user_id))
                break


async def get_or_create_user(user: types.User, ref_by: str = "") -> dict:
    async with sheets_lock:
        rows = USERS_WS.get_all_values()
        uid = str(user.id)
        for idx, row in enumerate(rows[1:], start=2):
            if row and row[0].strip() == uid:
                balance = parse_price(row[2]) if len(row) > 2 else 0.0
                orders_count = parse_int(row[4]) if len(row) > 4 else 0
                ref_val = row[3].strip() if len(row) > 3 else ""
                ref_balance = parse_price(row[5]) if len(row) > 5 else 0.0
                free_spins = parse_int(row[6]) if len(row) > 6 else 0
                spin_progress = parse_price(row[7]) if len(row) > 7 else 0.0
                if user.username and (len(row) < 2 or row[1].strip() != user.username):
                    USERS_WS.update_cell(idx, 2, user.username)
                return {
                    "row": idx,
                    "user_id": uid,
                    "balance": balance,
                    "ref_by": ref_val,
                    "orders_count": orders_count,
                    "ref_balance": ref_balance,
                    "free_spins": free_spins,
                    "spin_progress_usd": spin_progress,
                }

        clean_ref = ref_by.strip() if ref_by.strip() != uid else ""
        existing_ids = {r[0].strip() for r in rows[1:] if r and r[0].strip()}
        if clean_ref not in existing_ids:
            clean_ref = ""

        USERS_WS.append_row([uid, user.username or "", "0.00", clean_ref, "0", "0.00", "0", "0.00"])
        return {
            "row": len(rows) + 1,
            "user_id": uid,
            "balance": 0.0,
            "ref_by": clean_ref,
            "orders_count": 0,
            "ref_balance": 0.0,
            "free_spins": 0,
            "spin_progress_usd": 0.0,
        }


def classify_category(item_name: str) -> str:
    name = item_name.strip().lower()
    if "اوتلوك" in name or "أوتلوك" in name or "outlook" in name or "hotmail" in name:
        return "outlook"
    if "دومين" in name or "domain" in name:
        return "domain"
    if (
        "عمر" in name
        or "aged" in name
        or "7-30" in name
        or "7–30" in name
        or "اسبوع" in name
        or "أسبوع" in name
        or "شهر" in name
    ):
        return "aged_1w_1m"
    if "ممتاز" in name or "good" in name or "vip" in name:
        return "new_good"
    if "جديد" in name or "new" in name:
        return "new_normal"
    if "قديم" in name or "old" in name:
        return "old"
    return "new_normal"


async def apply_balance_with_referral(target_uid: str, amount: float) -> tuple[bool, str]:
    ref_notify_uid: int | None = None
    ref_bonus = 0.0
    settings = await get_settings()
    ref_pct = parse_price(settings.get("ref_percent", "5"))
    earned_spins = 0

    async with sheets_lock:
        rows = USERS_WS.get_all_values()
        target_row_idx = None
        target_bal = 0.0
        ref_by = ""
        free_spins = 0
        spin_progress = 0.0

        for idx, r in enumerate(rows[1:], start=2):
            if r and r[0].strip() == target_uid:
                target_row_idx = idx
                target_bal = parse_price(r[2]) if len(r) > 2 else 0.0
                ref_by = r[3].strip() if len(r) > 3 else ""
                free_spins = parse_int(r[6]) if len(r) > 6 else 0
                spin_progress = parse_price(r[7]) if len(r) > 7 else 0.0
                break

        if target_row_idx is None:
            return False, "❌ المستخدم غير موجود في ورقة Users."

        new_bal = round(target_bal + amount, 2)
        USERS_WS.update_cell(target_row_idx, 3, f"{new_bal:.2f}")

        total_progress = round(spin_progress + amount, 4)
        earned_spins = int(total_progress // WHEEL_FREE_SPIN_STEP_USD)
        rem_progress = round(total_progress - (earned_spins * WHEEL_FREE_SPIN_STEP_USD), 2)
        new_free_spins = free_spins + earned_spins

        USERS_WS.update_cell(target_row_idx, 7, str(new_free_spins))
        USERS_WS.update_cell(target_row_idx, 8, f"{rem_progress:.2f}")

        bonus_msg = ""
        if ref_by and ref_pct > 0:
            bonus = (amount * ref_pct) / 100.0
            for idx, r in enumerate(rows[1:], start=2):
                if r and r[0].strip() == ref_by:
                    ref_bal = parse_price(r[5]) if len(r) > 5 else 0.0
                    USERS_WS.update_cell(idx, 6, f"{ref_bal + bonus:.2f}")
                    bonus_msg = f"\n🎁 تمت إضافة عمولة إحالة {bonus:.2f}$ ({ref_pct:.0f}%) إلى رصيد إحالات {ref_by}."
                    if ref_by.isdigit():
                        ref_notify_uid = int(ref_by)
                        ref_bonus = bonus
                    break

    if ref_notify_uid and ref_bonus > 0:
        try:
            await bot.send_message(
                ref_notify_uid,
                f"🎁 وصلك <b>{ref_bonus:.2f}$</b> عمولة إحالة ({ref_pct:.0f}%) من شحن رصيد أحد المدعوين.",
                parse_mode="HTML",
            )
        except Exception:
            pass

    spin_msg = ""
    if earned_spins > 0:
        spin_msg = f"\n🎡 حصلت على <b>{earned_spins}</b> لفة مجانية في عجلة الحظ (كل {WHEEL_FREE_SPIN_STEP_USD:.0f}$ شحن)!"
        if target_uid.isdigit():
            try:
                await bot.send_message(
                    int(target_uid),
                    f"🎡 مبروك! أُضيفت لك <b>{earned_spins}</b> لفة مجانية في عجلة الحظ بسبب شحن رصيدك.",
                    parse_mode="HTML",
                )
            except Exception:
                pass

    return True, f"✅ تم شحن {amount:.2f}$ للحساب {target_uid}. الرصيد الجديد: {new_bal:.2f}${bonus_msg}{spin_msg}"


async def settle_manual_payment(
    method: str,
    tx_id: str,
    uid: int,
    amount_usd: float,
    source_type: str = "manual_admin",
    dedup_key: str = "",
):
    if amount_usd < MIN_DEPOSIT_USD:
        return False, f"المبلغ ({amount_usd:.2f}$) أقل من الحد الأدنى {MIN_DEPOSIT_USD:.2f}$."

    ref_key = f"{method}:{tx_id.strip().lower()}"
    if await is_payment_used(ref_key):
        return False, "تم استخدام رقم العملية هذا مسبقاً."

    credited_key = (
        dedup_key
        if dedup_key.startswith("sham_cash_credited:")
        else (f"sham_cash_credited:{dedup_key}" if dedup_key else "")
    )

    await mark_payment_used(ref_key, method, uid, amount_usd, source_type=source_type)
    if credited_key:
        await mark_payment_used(credited_key, "sham_cash_credited", uid, amount_usd, source_type=source_type)

    ok, msg = await apply_balance_with_referral(str(uid), amount_usd)
    method_label = "Binance Pay ID" if method == "binance_pay" else "شام كاش (ShamCash)"

    if ok:
        try:
            await bot.send_message(
                uid,
                f"✅ <b>تم اعتماد شحن {method_label}!</b>\n"
                f"💵 المبلغ المضاف: <b>{amount_usd:.2f}$</b>\n"
                f"🔖 رقم العملية: <code>{escape(tx_id)}</code>",
                parse_mode="HTML",
                link_preview_options=NO_PREVIEW,
            )
        except Exception:
            pass
        for admin_id in ADMIN_IDS:
            try:
                await bot.send_message(
                    admin_id,
                    f"✅ شحن ({method_label} | {source_type}): <code>{uid}</code> | {amount_usd:.2f}$ | <code>{escape(tx_id)}</code>",
                    parse_mode="HTML",
                    link_preview_options=NO_PREVIEW,
                )
            except Exception:
                pass
    return ok, msg


def prune_old_shamcash_notifications(now_ts: float):
    cutoff = now_ts - SHAMCASH_MATCH_WINDOW_SEC
    recent_shamcash_notifications[:] = [
        n for n in recent_shamcash_notifications
        if n["ts"] >= cutoff and n.get("status") == "unmatched"
    ]
    expired_keys = [k for k, ts in shamcash_recent_dedup_ts.items() if now_ts - ts > 3600]
    for k in expired_keys:
        shamcash_recent_dedup_ts.pop(k, None)


def prune_old_manual_requests(now_ts: float):
    expired_ids = [
        req_id for req_id, req in pending_manual_requests.items()
        if req.get("status") == "pending" and (now_ts - float(req.get("created_ts", 0.0))) > SHAMCASH_MATCH_WINDOW_SEC * 2
    ]
    for req_id in expired_ids:
        pending_manual_requests[req_id]["status"] = "expired"


async def find_recent_unmatched_sheet_log(now_ts: float, expected_amount_usd: float | None = None) -> dict | None:
    async with sheets_lock:
        rows = SHAMCASH_LOGS_WS.get_all_values()
    matches = []
    for idx in range(len(rows) - 1, 0, -1):
        row = rows[idx]
        if len(row) < 7:
            continue
        created_at = row[0].strip()
        dedup_key = row[1].strip()
        amount_usd = parse_price(row[4])
        tx_id = row[5].strip()
        status = row[6].strip().lower()
        if status != "unmatched":
            continue
        if amount_usd < MIN_DEPOSIT_USD or amount_usd > AUTO_MATCH_MAX_USD:
            continue
        ts = parse_damascus_epoch(created_at)
        if ts is None or abs(now_ts - ts) > SHAMCASH_MATCH_WINDOW_SEC:
            continue
        if expected_amount_usd is not None and abs(amount_usd - expected_amount_usd) > SHAMCASH_AMOUNT_TOLERANCE_USD:
            continue
        matches.append({
            "ts": ts,
            "dedup_key": dedup_key,
            "amount_usd": amount_usd,
            "tx_id": tx_id,
            "status": "unmatched",
            "title": row[2].strip() if len(row) > 2 else "",
            "message": row[3].strip() if len(row) > 3 else "",
        })
    if len(matches) == 1:
        return matches[0]
    return None


async def safe_json_get(session: aiohttp.ClientSession, url: str, params: dict) -> dict | None:
    try:
        async with session.get(url, params=params) as resp:
            raw_text = await resp.text()
            if resp.status != 200:
                logger.warning("HTTP %s from %s: %s", resp.status, url, raw_text[:120])
                return None
            data = json.loads(raw_text)
            return data if isinstance(data, dict) else None
    except Exception as exc:
        logger.warning("GET error for %s: %s", url, exc)
        return None


async def safe_json_post(session: aiohttp.ClientSession, url: str, payload: dict) -> dict | None:
    try:
        async with session.post(url, json=payload) as resp:
            raw_text = await resp.text()
            if resp.status != 200:
                logger.warning("RPC HTTP %s from %s: %s", resp.status, url, raw_text[:120])
                return None
            data = json.loads(raw_text)
            return data if isinstance(data, dict) else None
    except Exception as exc:
        logger.warning("RPC POST error for %s: %s", url, exc)
        return None


async def verify_usdt_bep20_tx(tx_hash: str, expected_address: str) -> tuple[bool, float, str]:
    tx_hash = tx_hash.strip().lower()
    expected_address = expected_address.strip().lower()
    if not re.fullmatch(r"0x[a-f0-9]{64}", tx_hash):
        return False, 0.0, "صيغة رقم العملية (TxHash) غير صحيحة."

    transfer_topic = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
    receipt = None
    api_key = ETHERSCAN_API_KEY or BSCSCAN_API_KEY

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
        if api_key:
            params = {
                "chainid": "56",
                "module": "proxy",
                "action": "eth_getTransactionReceipt",
                "txhash": tx_hash,
                "apikey": api_key,
            }
            data = await safe_json_get(session, "https://api.etherscan.io/v2/api", params)
            if data and isinstance(data.get("result"), dict):
                receipt = data["result"]

        if receipt is None:
            rpc_urls = [
                "https://bsc-dataseed.binance.org/",
                "https://bsc-dataseed1.defibit.io/",
                "https://bsc-dataseed1.ninicoin.io/",
                "https://bsc-rpc.publicnode.com",
            ]
            payload = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "eth_getTransactionReceipt",
                "params": [tx_hash],
            }
            for rpc_url in rpc_urls:
                data = await safe_json_post(session, rpc_url, payload)
                if data and isinstance(data.get("result"), dict):
                    receipt = data["result"]
                    break

    if not isinstance(receipt, dict):
        return False, 0.0, "لم يتم العثور على العملية أو تعذر الوصول إلى عقد BSC حالياً."

    if receipt.get("status") != "0x1":
        return False, 0.0, "العملية فشلت أو لم تُؤكد على الشبكة."

    total_usdt = 0.0
    for log in receipt.get("logs", []):
        contract = (log.get("address") or "").lower()
        topics = log.get("topics") or []
        if contract != USDT_BEP20_CONTRACT or len(topics) < 3:
            continue
        if topics[0].lower() != transfer_topic:
            continue
        to_addr = "0x" + topics[2][-40:].lower()
        if to_addr == expected_address:
            raw_val = log.get("data", "0x0")
            try:
                amount = int(raw_val, 16) / (10**USDT_DECIMALS)
                total_usdt += amount
            except ValueError:
                pass

    if total_usdt <= 0:
        return False, 0.0, "العملية لا تحتوي على تحويل USDT BEP20 إلى عنوان المتجر."

    return True, round(total_usdt, 4), "تم التحقق تلقائياً من الشبكة."


def pick_wheel_category() -> str:
    keys = [k for k, _ in WHEEL_WEIGHTS]
    weights = [w for _, w in WHEEL_WEIGHTS]
    return random.choices(keys, weights=weights, k=1)[0]


def build_wheel_keyboard(free_spins: int, balance: float) -> InlineKeyboardMarkup:
    rows = []
    if free_spins > 0:
        rows.append([InlineKeyboardButton(text=f"🎁 لف مجاني ({free_spins} متاحة)", callback_data="wheel_spin:free")])
    if balance >= WHEEL_SPIN_COST_USD:
        rows.append([InlineKeyboardButton(text=f"💵 لف مدفوع ({WHEEL_SPIN_COST_USD:.2f}$)", callback_data="wheel_spin:paid")])
    if not rows:
        rows.append([InlineKeyboardButton(text="💳 شحن الرصيد", callback_data="open_topup")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.callback_query(F.data == "check_sub")
async def cb_check_sub(callback: types.CallbackQuery):
    settings = await get_settings()
    channel_user = settings.get("channel_username", FORCE_SUB_CHANNEL)
    if await is_user_subscribed_to_channel(callback.from_user.id, channel_user):
        await callback.answer("✅ تم تأكيد اشتراكك بنجاح!", show_alert=False)
        try:
            await callback.message.delete()
        except Exception:
            pass
        user_data = await get_or_create_user(callback.from_user)
        await callback.message.answer(
            f"{escape(settings['welcome_text'])}\n\n"
            f"💰 رصيدك الحالي: <b>{user_data['balance']:.2f}$</b>\n"
            f"🎁 أرباح الإحالة: <b>{user_data['ref_balance']:.2f}$</b>\n"
            f"🎡 لفات عجلة الحظ المجانية: <b>{user_data['free_spins']}</b>\n\n"
            "اختر الخدمة من الأزرار أدناه:",
            reply_markup=main_menu,
            parse_mode="HTML",
            link_preview_options=NO_PREVIEW,
        )
    else:
        await callback.answer("❌ ما زلت غير مشترك في القناة.", show_alert=True)


@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    args = message.text.split(maxsplit=1)
    ref_by = args[1].strip() if len(args) > 1 else ""
    settings = await get_settings()
    user_data = await get_or_create_user(message.from_user, ref_by=ref_by)

    text = (
        f"{escape(settings['welcome_text'])}\n\n"
        f"💰 رصيدك الحالي: <b>{user_data['balance']:.2f}$</b>\n"
        f"🎁 أرباح الإحالة: <b>{user_data['ref_balance']:.2f}$</b>\n"
        f"🎡 لفات عجلة الحظ المجانية: <b>{user_data['free_spins']}</b>\n\n"
        "اختر الخدمة من الأزرار أدناه:"
    )
    await message.answer(text, reply_markup=main_menu, parse_mode="HTML", link_preview_options=NO_PREVIEW)


@dp.message(F.text == "🎡 عجلة الحظ")
@dp.message(Command("wheel"))
async def show_wheel_menu(message: types.Message):
    user_data = await get_or_create_user(message.from_user)
    free_spins = user_data["free_spins"]
    balance = user_data["balance"]
    progress = user_data["spin_progress_usd"]

    text = (
        "🎡 <b>عجلة الحظ</b>\n"
        f"🏅 سوف تحصل على لفة مجانية على العجلة عبر كل عملية شحن بمبلغ {WHEEL_FREE_SPIN_STEP_USD:.0f}$.\n\n"
        "🏆 فرصة لربح نوع واحد من هذه الإيميلات أو الحسابات:\n"
        "• 🌐 حساب دومين\n"
        "• 🆕 إيميل جديد جودة عادية\n"
        "• ✨ إيميل جديد جودة ممتازة\n"
        "• 📁 إيميل قديم\n"
        "• ⏳ إيميل عمر (7-30 يوم)\n"
        "• 😔 حظ أوفر\n\n"
        f"🎁 لفاتك المجانية: <b>{free_spins}</b>\n"
        f"📊 تقدم الشحن نحو لفة مجانية: <b>{progress:.2f}$ / {WHEEL_FREE_SPIN_STEP_USD:.0f}$</b>\n"
        f"💵 سعر اللفة المدفوعة: <b>{WHEEL_SPIN_COST_USD:.2f}$</b>\n"
        f"💰 رصيدك الحالي: <b>{balance:.2f}$</b>"
    )
    await message.answer(text, reply_markup=build_wheel_keyboard(free_spins, balance), parse_mode="HTML")


@dp.callback_query(F.data == "open_topup")
async def cb_open_topup(callback: types.CallbackQuery):
    await callback.answer()
    await topup_menu(callback.message)


@dp.callback_query(F.data == "use_coupon")
async def cb_use_coupon(callback: types.CallbackQuery):
    pending_coupon_users.add(callback.from_user.id)
    await callback.answer()
    await callback.message.answer(
        "🎟 أرسل الآن <b>كود الكوبون</b> لإضافة قيمته إلى رصيدك (أو أرسل <code>/cancel</code> للإلغاء).",
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "deposit_history")
async def cb_deposit_history(callback: types.CallbackQuery):
    uid_str = str(callback.from_user.id)
    async with sheets_lock:
        rows = USED_WS.get_all_values()[1:]

    user_deposits = [
        r for r in rows
        if len(r) >= 6 and r[2].strip() == uid_str and r[1].strip() != "sham_cash_credited"
    ][-10:]

    await callback.answer()
    if not user_deposits:
        await callback.message.answer("📜 لا توجد إيداعات مسجلة لحسابك حتى الآن.")
        return

    lines = []
    for i, r in enumerate(reversed(user_deposits), start=1):
        method, amount, created_at = r[1].strip(), r[3].strip(), r[5].strip()
        lines.append(f"{i}. <b>{escape(amount)}$</b> — <code>{escape(method)}</code> ({escape(created_at)})")

    await callback.message.answer(
        "📜 <b>سجل الإيداعات (آخر 10 عمليات):</b>\n\n" + "\n".join(lines),
        parse_mode="HTML",
        link_preview_options=NO_PREVIEW,
    )


@dp.callback_query(F.data.startswith("wheel_spin:"))
async def handle_wheel_spin(callback: types.CallbackQuery):
    mode = callback.data.split(":", 1)[1]
    if mode not in ("free", "paid"):
        await callback.answer("خيار غير صالح.", show_alert=True)
        return

    uid = callback.from_user.id
    async with wheel_lock:
        uid_str = str(uid)
        async with sheets_lock:
            rows = USERS_WS.get_all_values()
            user_row_idx = None
            balance = 0.0
            free_spins = 0
            for idx, r in enumerate(rows[1:], start=2):
                if r and r[0].strip() == uid_str:
                    user_row_idx = idx
                    balance = parse_price(r[2]) if len(r) > 2 else 0.0
                    free_spins = parse_int(r[6]) if len(r) > 6 else 0
                    break

            if user_row_idx is None:
                await callback.answer("أرسل /start أولاً.", show_alert=True)
                return

            if mode == "free":
                if free_spins <= 0:
                    await callback.answer("لا تملك لفات مجانية حالياً.", show_alert=True)
                    return
                USERS_WS.update_cell(user_row_idx, 7, str(free_spins - 1))
            else:
                if balance < WHEEL_SPIN_COST_USD:
                    await callback.answer(f"رصيدك غير كافٍ (المطلوب {WHEEL_SPIN_COST_USD:.2f}$).", show_alert=True)
                    return
                new_bal = round(balance - WHEEL_SPIN_COST_USD, 2)
                USERS_WS.update_cell(user_row_idx, 3, f"{new_bal:.2f}")

        await callback.answer("🎡 جاري لف العجلة...")
        spin_msg = await callback.message.answer("🎡 <b>جاري لف العجلة...</b>", parse_mode="HTML")
        await asyncio.sleep(1.2)

        rolled_cat = pick_wheel_category()
        final_cat = rolled_cat
        delivered_item = ""
        now_str = now_damascus_str()

        if rolled_cat != "none":
            async with sheets_lock:
                stock_rows = STOCK_WS.get_all_values()
                chosen_idx = None
                chosen_name = ""
                chosen_email = ""

                for idx, r in enumerate(stock_rows[1:], start=2):
                    if len(r) >= 4 and r[3].strip().lower() == "available":
                        if classify_category(r[0]) == rolled_cat and r[2].strip():
                            chosen_idx = idx
                            chosen_name = r[0].strip()
                            chosen_email = r[2].strip()
                            break

                if chosen_idx is None:
                    for fallback_cat in ("domain", "new_normal", "new_good", "old", "aged_1w_1m"):
                        for idx, r in enumerate(stock_rows[1:], start=2):
                            if len(r) >= 4 and r[3].strip().lower() == "available":
                                if classify_category(r[0]) == fallback_cat and r[2].strip():
                                    chosen_idx = idx
                                    chosen_name = r[0].strip()
                                    chosen_email = r[2].strip()
                                    final_cat = fallback_cat
                                    break
                        if chosen_idx is not None:
                            break

                if chosen_idx is not None:
                    STOCK_WS.update_cell(chosen_idx, 4, "sold")
                    ORDERS_WS.append_row([uid_str, f"[WHEEL] {chosen_name}", "0.00", chosen_email, now_str])
                    delivered_item = chosen_email
                else:
                    final_cat = "none"

        async with sheets_lock:
            WHEEL_LOGS_WS.append_row([
                uid_str,
                mode,
                rolled_cat,
                WHEEL_LABELS[final_cat],
                delivered_item,
                now_str,
            ])

        if final_cat == "none":
            result_text = "🎡 <b>نتيجة العجلة:</b> 😔 حظ أوفر في المرة القادمة!"
        else:
            fallback_note = (
                f"\n<i>(تم التحويل تلقائياً إلى {escape(WHEEL_LABELS[final_cat])} لنفاد الفئة المختارة)</i>"
                if final_cat != rolled_cat
                else ""
            )
            result_text = (
                f"🎉 <b>مبروك! ربحت: {escape(WHEEL_LABELS[final_cat])}</b>{fallback_note}\n\n"
                f"✉️ الحساب:\n<code>{escape(delivered_item)}</code>"
            )

        await spin_msg.edit_text(result_text, parse_mode="HTML", link_preview_options=NO_PREVIEW)


@dp.message(F.text == "📧 قائمة الإيميلات والمخزن")
async def show_categories(message: types.Message):
    settings = await get_settings()
    async with sheets_lock:
        rows = STOCK_WS.get_all_values()[1:]

    counts = {k: 0 for k in CATEGORY_META}
    for r in rows:
        if len(r) >= 4 and r[3].strip().lower() == "available" and r[2].strip():
            cat = classify_category(r[0])
            counts[cat] = counts.get(cat, 0) + 1

    p_aged = parse_price(settings["aged_1w_1m_price"])
    p_old = parse_price(settings["old_email_price"])
    p_good = parse_price(settings["new_good_price"])
    p_norm = parse_price(settings["new_normal_price"])
    p_dom = parse_price(settings["domain_price"])
    p_out = parse_price(settings["outlook_price"])

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"⏳ إيميلات عمر 7-30 يوم ({counts['aged_1w_1m']}) — {p_aged:.2f}$", callback_data="cat:aged_1w_1m")],
            [InlineKeyboardButton(text=f"📁 إيميلات قديمة (1–7 سنوات) ({counts['old']}) — {p_old:.2f}$", callback_data="cat:old")],
            [InlineKeyboardButton(text=f"✨ إيميلات جديدة ممتازة ({counts['new_good']}) — {p_good:.2f}$", callback_data="cat:new_good")],
            [InlineKeyboardButton(text=f"🆕 إيميلات جديدة عادية ({counts['new_normal']}) — {p_norm:.2f}$", callback_data="cat:new_normal")],
            [InlineKeyboardButton(text=f"🌐 حسابات دومين ({counts['domain']}) — {p_dom:.2f}$", callback_data="cat:domain")],
            [InlineKeyboardButton(text=f"📨 إيميلات أوتلوك ({counts['outlook']}) — {p_out:.2f}$", callback_data="cat:outlook")],
        ]
    )
    await message.answer("اختر فئة الإيميلات لعرض الشروط والمخزون:", reply_markup=keyboard)


@dp.callback_query(F.data.startswith("cat:"))
async def show_category_items(callback: types.CallbackQuery):
    cat = callback.data.split(":", 1)[1]
    meta = CATEGORY_META.get(cat, CATEGORY_META["new_normal"])
    settings = await get_settings()
    default_price = parse_price(settings[meta["price_key"]])

    async with sheets_lock:
        rows = STOCK_WS.get_all_values()

    available_count = 0
    for r in rows[1:]:
        if len(r) >= 4 and r[3].strip().lower() == "available" and r[2].strip():
            if classify_category(r[0]) == cat:
                available_count += 1

    warranty_line = f"\n🛡 {escape(meta['warranty'])}" if meta.get("warranty") else ""
    notes_block = build_category_notes(cat, meta)
    text = (
        f"<b>{escape(meta['title'])}</b>\n"
        f"💵 السعر للوحدة: <b>{default_price:.2f}$</b>\n"
        f"📦 المتوفر حالياً: <b>{available_count}</b>"
        f"{warranty_line}"
        f"{notes_block}"
    )

    if available_count == 0:
        await callback.message.answer(f"{text}\n\n📭 لا توجد عناصر متوفرة حالياً.", parse_mode="HTML")
        await callback.answer()
        return

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🛒 شراء (تحديد الكمية)", callback_data=f"ask_qty:{cat}")]
        ]
    )
    await callback.message.answer(text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@dp.callback_query(F.data.startswith("ask_qty:"))
async def ask_buy_quantity(callback: types.CallbackQuery):
    cat = callback.data.split(":", 1)[1]
    meta = CATEGORY_META.get(cat, CATEGORY_META["new_normal"])
    pending_bulk_buy[callback.from_user.id] = cat
    notes_block = build_category_notes(cat, meta)
    await callback.message.answer(
        f"🔢 أرسل الآن <b>الكمية</b> المطلوبة من فئة <b>{escape(meta['title'])}</b>\n"
        f"• مثال: <code>5</code> (الحد الأقصى للطلب الواحد: {MAX_BULK_QTY})\n"
        "• للإلغاء أرسل <code>/cancel</code>"
        f"{notes_block}",
        parse_mode="HTML",
    )
    await callback.answer()


@dp.message(F.text == "💳 شحن رصيد")
async def topup_hub_menu(message: types.Message):
    user_data = await get_or_create_user(message.from_user)
    text = (
        "💳 <b>شحن رصيد</b>\n\n"
        f"💰 رصيدك الحالي: <b>{user_data['balance']:.2f}$</b>\n"
        f"💵 الحد الأدنى للإيداع: <b>{MIN_DEPOSIT_USD:.2f}$</b>\n\n"
        "اختر من الخيارات التالية:"
    )
    await message.answer(text, reply_markup=build_topup_hub_keyboard(), parse_mode="HTML")


async def topup_menu(message: types.Message):
    rows = [
        [InlineKeyboardButton(text="💳 شام كاش — تحقق تلقائي", callback_data="pay_method:sham_cash")],
        [InlineKeyboardButton(text="🪙 عملات رقمية USDT — تحقق تلقائي", callback_data="pay_method:usdt")],
        [InlineKeyboardButton(text="🟡 Binance Pay ID — تحقق يدوي (رقم عملية فقط)", callback_data="pay_method:binance_pay")],
    ]
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    await message.answer(
        f"💳 اختر طريقة الدفع (الحد الأدنى للإيداع <b>{MIN_DEPOSIT_USD:.2f}$</b>):",
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "pay_method:sham_cash")
async def show_sham_cash(callback: types.CallbackQuery):
    settings = await get_settings()
    sham = escape(settings["sham_cash_address"])
    rate = parse_price(settings["usd_rate"]) or 145.0
    support = escape(settings["support_username"])

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ تحقق من الدفع (رقم العملية + المبلغ)", callback_data="verify_payment:sham_cash")]
        ]
    )
    await callback.message.answer(
        "💳 <b>شام كاش (ShamCash) — تحقق تلقائي</b>\n"
        "<i>اضغط على العنوان لنسخه</i>\n\n"
        f"العنوان:\n<code>{sham}</code>\n\n"
        f"💱 سعر الصرف: <b>1$ = {rate:.0f} ليرة</b>\n"
        f"💵 الحد الأدنى للإيداع: <b>{MIN_DEPOSIT_USD:.2f}$</b>\n"
        f"رقم حسابك: <code>{callback.from_user.id}</code>\n"
        f"الدعم الفني: <code>{support}</code>",
        reply_markup=kb,
        parse_mode="HTML",
        link_preview_options=NO_PREVIEW,
    )
    await callback.answer()


@dp.callback_query(F.data == "pay_method:usdt")
async def show_usdt(callback: types.CallbackQuery):
    settings = await get_settings()
    usdt = escape(settings["usdt_address"])
    net = escape(settings["usdt_network"])
    support = escape(settings["support_username"])

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ تحقق من الدفع (تحقق تلقائي)", callback_data="verify_payment:usdt")]
        ]
    )
    await callback.message.answer(
        f"🪙 <b>عملات رقمية USDT ({net}) — تحقق تلقائي</b>\n"
        "<i>اضغط على العنوان لنسخه</i>\n\n"
        f"العنوان:\n<code>{usdt}</code>\n\n"
        f"💵 الحد الأدنى للإيداع: <b>{MIN_DEPOSIT_USD:.2f}$</b>\n"
        f"رقم حسابك: <code>{callback.from_user.id}</code>\n"
        f"الدعم الفني: <code>{support}</code>",
        reply_markup=kb,
        parse_mode="HTML",
        link_preview_options=NO_PREVIEW,
    )
    await callback.answer()


@dp.callback_query(F.data == "pay_method:binance_pay")
async def show_binance_pay(callback: types.CallbackQuery):
    settings = await get_settings()
    pay_id = escape(BINANCE_PAY_ID or "غير مضبوط")
    support = escape(settings["support_username"])

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ تحقق من الدفع (رقم العملية فقط)", callback_data="verify_payment:binance_pay")]
        ]
    )
    await callback.message.answer(
        "🟡 <b>Binance Pay ID — تحقق يدوي</b>\n"
        "<i>اضغط على الـ ID لنسخه</i>\n\n"
        f"Pay ID:\n<code>{pay_id}</code>\n\n"
        f"💵 الحد الأدنى للإيداع: <b>{MIN_DEPOSIT_USD:.2f}$</b> (USDT)\n"
        f"رقم حسابك: <code>{callback.from_user.id}</code>\n"
        f"الدعم الفني: <code>{support}</code>",
        reply_markup=kb,
        parse_mode="HTML",
        link_preview_options=NO_PREVIEW,
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("verify_payment:"))
async def ask_payment_proof(callback: types.CallbackQuery):
    method = callback.data.split(":", 1)[1]
    pending_shamcash_tx.pop(callback.from_user.id, None)
    pending_verifications[callback.from_user.id] = method
    if method == "usdt":
        msg = (
            "🪙 <b>تحقق تلقائي:</b> أرسل الآن <b>TxHash (رقم العملية على BEP20)</b> للتحقق التلقائي وإضافة الرصيد فوراً.\n"
            f"الحد الأدنى للإيداع: <b>{MIN_DEPOSIT_USD:.2f}$</b>."
        )
    elif method == "binance_pay":
        msg = "🟡 <b>تحقق يدوي (Binance Pay):</b> أرسل الآن <b>رقم العملية فقط</b> كنص (ممنوع إرسال صور أو مرفقات)."
    else:
        msg = (
            "💳 <b>تحقق تلقائي (شام كاش):</b> أرسل الآن <b>رقم العملية فقط</b> كنص "
            "(ثم سيطلب منك البوت المبلغ للمطابقة)."
        )
    await callback.message.answer(msg, parse_mode="HTML", link_preview_options=NO_PREVIEW)
    await callback.answer()


@dp.callback_query(F.data.startswith("sc_set:"))
async def manual_admin_set_amount(callback: types.CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("غير مصرح لك.", show_alert=True)
        return

    req_id = callback.data.split(":", 1)[1]
    req = pending_manual_requests.get(req_id)
    if not req or req["status"] != "pending":
        await callback.answer("تمت معالجة هذا الطلب مسبقاً.", show_alert=True)
        return

    admin_waiting_amount[callback.from_user.id] = req_id
    await callback.answer()
    expected_txt = f"{req['expected_amount_usd']:.2f}$" if req.get("expected_amount_usd") is not None else "غير محدد"
    await callback.message.answer(
        f"✍️ أرسل الآن المبلغ المراد إضافته للمستخدم <code>{req['user_id']}</code>\n"
        f"• رقم العملية: <code>{escape(req['tx_id'])}</code>\n"
        f"• المبلغ الذي أدخله الزبون: <b>{escape(expected_txt)}</b>\n"
        f"• مثال بالدولار: <code>5</code> أو <code>5.50</code>\n"
        f"• مثال بالليرة (يُحوّل تلقائياً): <code>72500syp</code>\n"
        f"• لإلغاء الإدخال أرسل <code>/cancel</code>",
        parse_mode="HTML",
        link_preview_options=NO_PREVIEW,
    )


@dp.callback_query(F.data.startswith("sc_reject:"))
async def manual_admin_reject(callback: types.CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("غير مصرح لك.", show_alert=True)
        return

    req_id = callback.data.split(":", 1)[1]
    req = pending_manual_requests.get(req_id)
    if not req or req["status"] != "pending":
        await callback.answer("تمت معالجة هذا الطلب مسبقاً.", show_alert=True)
        return

    req["status"] = "rejected"
    for admin_id, waiting_id in list(admin_waiting_amount.items()):
        if waiting_id == req_id:
            admin_waiting_amount.pop(admin_id, None)

    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass

    await callback.answer("تم رفض الطلب.")
    method_label = "Binance Pay ID" if req["method"] == "binance_pay" else "شام كاش"
    try:
        await bot.send_message(
            req["user_id"],
            f"❌ تم رفض طلب شحن {method_label} (رقم العملية: <code>{escape(req['tx_id'])}</code>).",
            parse_mode="HTML",
            link_preview_options=NO_PREVIEW,
        )
    except Exception:
        pass


@dp.message(Command("cancel"))
async def cmd_cancel(message: types.Message):
    cancelled = False
    if admin_waiting_amount.pop(message.from_user.id, None):
        cancelled = True
    if pending_bulk_buy.pop(message.from_user.id, None):
        cancelled = True
    if pending_verifications.pop(message.from_user.id, None):
        cancelled = True
    if pending_shamcash_tx.pop(message.from_user.id, None):
        cancelled = True
    if message.from_user.id in pending_coupon_users:
        pending_coupon_users.discard(message.from_user.id)
        cancelled = True
    if cancelled:
        await message.answer("✅ تم إلغاء العملية.")


@dp.message(F.text == "👤 حسابي")
async def my_account(message: types.Message):
    user_data = await get_or_create_user(message.from_user)
    user_label = format_tg_user_label(message.from_user)

    kb = None
    if user_data["ref_balance"] > 0:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=f"💸 سحب أرباح الإحالة ({user_data['ref_balance']:.2f}$)", callback_data="claim_ref")]
            ]
        )

    await message.answer(
        "👤 <b>حسابي</b>\n\n"
        f"🆔 المعرف: <code>{message.from_user.id}</code> — {user_label}\n"
        f"💰 الرصيد: <b>{user_data['balance']:.2f}$</b>\n"
        f"🎁 أرباح الإحالة: <b>{user_data['ref_balance']:.2f}$</b>\n"
        f"🎡 لفات عجلة الحظ المجانية: <b>{user_data['free_spins']}</b>",
        reply_markup=kb,
        parse_mode="HTML",
        link_preview_options=NO_PREVIEW,
    )


@dp.message(F.text == "🎁 نظام الإحالة والمكافآت")
async def referral_info(message: types.Message):
    user_data = await get_or_create_user(message.from_user)
    settings = await get_settings()
    ref_pct = parse_price(settings["ref_percent"])
    me = await bot.get_me()
    link = f"https://t.me/{me.username}?start={message.from_user.id}"

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"💸 سحب أرباح الإحالة إلى الرصيد ({user_data['ref_balance']:.2f}$)", callback_data="claim_ref")]
        ]
    )

    await message.answer(
        "🎁 <b>نظام الإحالة والمكافآت</b>\n\n"
        f"تحصل على عمولة <b>{ref_pct:.0f}%</b> تلقائياً من كل إيداع يشحنه الأشخاص الذين تدعوهم.\n"
        f"💰 رصيد الإحالة المتاح للسحب: <b>{user_data['ref_balance']:.2f}$</b>\n\n"
        f"شارك رابطك الخاص:\n<code>{escape(link)}</code>",
        reply_markup=kb,
        parse_mode="HTML",
        link_preview_options=NO_PREVIEW,
    )


@dp.callback_query(F.data == "claim_ref")
async def claim_referral_balance(callback: types.CallbackQuery):
    uid = str(callback.from_user.id)
    async with sheets_lock:
        rows = USERS_WS.get_all_values()
        for idx, r in enumerate(rows[1:], start=2):
            if r and r[0].strip() == uid:
                bal = parse_price(r[2]) if len(r) > 2 else 0.0
                ref_bal = parse_price(r[5]) if len(r) > 5 else 0.0
                if ref_bal <= 0:
                    await callback.answer("لا يوجد رصيد إحالة متاح للسحب حالياً.", show_alert=True)
                    return

                new_bal = round(bal + ref_bal, 2)
                USERS_WS.update_cell(idx, 3, f"{new_bal:.2f}")
                USERS_WS.update_cell(idx, 6, "0.00")
                await callback.message.answer(
                    f"✅ تم تحويل <b>{ref_bal:.2f}$</b> من أرباح الإحالة إلى رصيدك.\n"
                    f"💰 رصيدك الجديد: <b>{new_bal:.2f}$</b>",
                    parse_mode="HTML",
                )
                await callback.answer()
                return

    await callback.answer("أرسل /start أولاً.", show_alert=True)


@dp.message(F.text == "🛠 الدعم الفني")
async def support_info(message: types.Message):
    settings = await get_settings()
    support_raw = settings["support_username"].strip() or "@VortexMail_Support"
    support_user = support_raw.lstrip("@")
    channel_user = settings["channel_username"].strip().lstrip("@") or FORCE_SUB_CHANNEL

    buttons = [
        [InlineKeyboardButton(text="💬 التواصل مع الدعم الفني", url=f"https://t.me/{support_user}")],
        [InlineKeyboardButton(text="📢 فتح القناة الرسمية", url=f"https://t.me/{channel_user}")],
    ]
    kb = InlineKeyboardMarkup(inline_keyboard=buttons)

    await message.answer(
        f"🛠 للدعم الفني تواصل مع:\n<code>@{escape(support_user)}</code>\n"
        f"📢 القناة الرسمية: <code>@{escape(channel_user)}</code>",
        reply_markup=kb,
        parse_mode="HTML",
        link_preview_options=NO_PREVIEW,
    )


@dp.message(Command("ban"))
async def cmd_ban(message: types.Message):
    if message.from_user.id not in ADMIN_IDS:
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 2 or not parts[1].strip().isdigit():
        await message.answer("الاستخدام: /ban <user_id> [السبب]")
        return

    target_id = int(parts[1].strip())
    if target_id in ADMIN_IDS:
        await message.answer("❌ لا يمكن حظر أدمن.")
        return

    reason = parts[2].strip() if len(parts) > 2 else "مخالفة"
    async with sheets_lock:
        if target_id not in banned_users:
            banned_users.add(target_id)
            BANNED_WS.append_row([str(target_id), reason, now_damascus_str()])
    await message.answer(f"🚫 تم حظر المستخدم <code>{target_id}</code>.", parse_mode="HTML")


@dp.message(Command("unban"))
async def cmd_unban(message: types.Message):
    if message.from_user.id not in ADMIN_IDS:
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].strip().isdigit():
        await message.answer("الاستخدام: /unban <user_id>")
        return

    target_id = int(parts[1].strip())
    async with sheets_lock:
        banned_users.discard(target_id)
        rows = BANNED_WS.get_all_values()
        for idx in range(len(rows) - 1, 0, -1):
            if rows[idx] and rows[idx][0].strip() == str(target_id):
                BANNED_WS.delete_rows(idx + 1)
    await message.answer(f"✅ تم فك الحظر عن <code>{target_id}</code>.", parse_mode="HTML")


@dp.message(Command("addbalance"))
async def cmd_add_balance(message: types.Message):
    if message.from_user.id not in ADMIN_IDS:
        return
    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer("الاستخدام: /addbalance <user_id> <amount>")
        return

    target_uid = parts[1].strip()
    amount = parse_price(parts[2])
    if amount <= 0:
        await message.answer("المبلغ يجب أن يكون أكبر من 0.")
        return

    _, msg = await apply_balance_with_referral(target_uid, amount)
    await message.answer(msg)


@dp.message(Command("addstock"))
async def cmd_add_stock(message: types.Message):
    if message.from_user.id not in ADMIN_IDS:
        return
    payload = (message.text or "").replace("/addstock", "", 1).strip()
    parts = [p.strip() for p in payload.split("|")]
    if len(parts) != 3:
        await message.answer("الاستخدام: /addstock اسم_الصنف | السعر | الايميل")
        return

    item_name, price_raw, email_val = parts
    price = parse_price(price_raw)
    async with sheets_lock:
        STOCK_WS.append_row([item_name, f"{price:.2f}", email_val, "available"])
    await message.answer(f"✅ تمت إضافة {item_name} ({price:.2f}$) إلى المخزون.")


@dp.message(Command("broadcast"))
async def cmd_broadcast(message: types.Message):
    if message.from_user.id not in ADMIN_IDS:
        return

    raw_text = (message.text or "").replace("/broadcast", "", 1).strip()
    photo_id = None
    if message.reply_to_message and message.reply_to_message.photo:
        photo_id = message.reply_to_message.photo[-1].file_id
        if not raw_text:
            raw_text = (message.reply_to_message.caption or message.reply_to_message.text or "").strip()

    if not raw_text and not photo_id:
        await message.answer(
            "الاستخدام:\n"
            "• <code>/broadcast نورتونا! البوت عاد للعمل</code>\n"
            "• أو رد على صورة واكتب <code>/broadcast النص</code>",
            parse_mode="HTML",
        )
        return

    async with sheets_lock:
        rows = USERS_WS.get_all_values()[1:]

    user_ids = [int(r[0].strip()) for r in rows if r and r[0].strip().isdigit()]
    if not user_ids:
        await message.answer("❌ لا يوجد مستخدمون في ورقة Users.")
        return

    sent = 0
    failed = 0
    for uid in user_ids:
        try:
            if photo_id:
                await bot.send_photo(
                    uid,
                    photo=photo_id,
                    caption=escape(raw_text) if raw_text else None,
                    parse_mode="HTML",
                )
            else:
                await bot.send_message(
                    uid,
                    escape(raw_text),
                    parse_mode="HTML",
                    link_preview_options=NO_PREVIEW,
                )
            sent += 1
            await asyncio.sleep(0.05)
        except Exception:
            failed += 1

    await message.answer(
        f"✅ انتهى البث.\n• وصل: <b>{sent}</b>\n• فشل: <b>{failed}</b>",
        parse_mode="HTML",
    )


@dp.message()
async def handle_pending_proof_or_fallback(message: types.Message):
    uid = message.from_user.id
    text_body = (message.caption or message.text or "").strip()

    if uid in pending_coupon_users:
        code_norm = text_body.strip().upper()
        if not code_norm:
            await message.answer("❌ أرسل كود كوبون صحيح أو <code>/cancel</code>.", parse_mode="HTML")
            return

        async with sheets_lock:
            rows = COUPONS_WS.get_all_values()
            target_row = None
            amount_usd = 0.0
            max_uses = 0
            used_count = 0
            active = False

            for idx, r in enumerate(rows[1:], start=2):
                if r and r[0].strip().upper() == code_norm:
                    target_row = idx
                    amount_usd = parse_price(r[1]) if len(r) > 1 else 0.0
                    max_uses = parse_int(r[2]) if len(r) > 2 else 1
                    used_count = parse_int(r[3]) if len(r) > 3 else 0
                    active_raw = (r[4].strip().lower() if len(r) > 4 else "true")
                    active = active_raw in {"1", "true", "yes", "active", "نعم"}
                    break

            if target_row is None or not active or amount_usd <= 0:
                await message.answer("❌ الكوبون غير صالح أو منتهي.")
                return

            if max_uses > 0 and used_count >= max_uses:
                await message.answer("❌ تم استنفاد الحد الأقصى لاستخدام هذا الكوبون.")
                return

            used_rows = USED_WS.get_all_values()[1:]
            coupon_ref = f"coupon:{code_norm.lower()}:{uid}"
            if any(r and r[0].strip().lower() == coupon_ref for r in used_rows):
                await message.answer("❌ لقد استخدمت هذا الكوبون مسبقاً.")
                return

            COUPONS_WS.update_cell(target_row, 4, str(used_count + 1))

        pending_coupon_users.discard(uid)
        await mark_payment_used(coupon_ref, "coupon", uid, amount_usd, source_type="coupon")
        ok, msg = await apply_balance_with_referral(str(uid), amount_usd)
        if ok:
            await message.answer(
                f"🎉 تم تفعيل الكوبون <code>{escape(code_norm)}</code> وإضافة <b>{amount_usd:.2f}$</b> إلى رصيدك!",
                parse_mode="HTML",
            )
        else:
            await message.answer(f"❌ {msg}")
        return

    if uid in ADMIN_IDS and uid in admin_waiting_amount:
        req_id = admin_waiting_amount.pop(uid)
        req = pending_manual_requests.get(req_id)
        if not req or req["status"] != "pending":
            await message.answer("هذا الطلب أُغلق أو تمت معالجته مسبقاً.")
            return

        settings = await get_settings()
        rate = parse_price(settings["usd_rate"]) or 145.0
        amount = parse_amount_to_usd(text_body, rate)

        if amount < MIN_DEPOSIT_USD:
            admin_waiting_amount[uid] = req_id
            await message.answer(f"❌ المبلغ يجب أن يكون {MIN_DEPOSIT_USD:.2f}$ أو أكثر. أعد الإدخال أو أرسل /cancel.")
            return

        req["status"] = "approved"
        ok, msg = await settle_manual_payment(
            req["method"],
            req["tx_id"],
            req["user_id"],
            amount,
            source_type="manual_admin",
        )
        if not ok:
            await message.answer(f"❌ {msg}")
        return

    if uid in pending_bulk_buy:
        cat = pending_bulk_buy.pop(uid)
        meta = CATEGORY_META.get(cat, CATEGORY_META["new_normal"])
        settings = await get_settings()
        default_price = parse_price(settings[meta["price_key"]])

        if not text_body.isdigit() or int(text_body) <= 0:
            pending_bulk_buy[uid] = cat
            await message.answer(
                "❌ أرسل رقماً صحيحاً أكبر من 0 (مثال: <code>5</code>) أو <code>/cancel</code>.",
                parse_mode="HTML",
            )
            return

        qty = int(text_body)
        if qty > MAX_BULK_QTY:
            pending_bulk_buy[uid] = cat
            await message.answer(
                f"❌ الحد الأقصى للكمية في الطلب الواحد هو <b>{MAX_BULK_QTY}</b>. أرسل رقماً أقل أو <code>/cancel</code>.",
                parse_mode="HTML",
            )
            return

        uid_str = str(uid)
        async with sheets_lock:
            stock_rows = STOCK_WS.get_all_values()
            matched = []
            for row_idx, r in enumerate(stock_rows[1:], start=2):
                if len(r) >= 4 and r[3].strip().lower() == "available":
                    if classify_category(r[0]) == cat:
                        price = parse_price(r[1]) or default_price
                        email_val = r[2].strip() if len(r) > 2 else ""
                        if not email_val:
                            continue
                        matched.append((row_idx, r[0].strip(), price, email_val))
                        if len(matched) == qty:
                            break

            if len(matched) < qty:
                await message.answer(
                    f"❌ المتوفر حالياً <b>{len(matched)}</b> فقط من فئة <b>{escape(meta['title'])}</b>.",
                    parse_mode="HTML",
                )
                return

            total_price = round(sum(x[2] for x in matched), 2)

            user_rows = USERS_WS.get_all_values()
            user_row_idx = None
            user_balance = 0.0
            orders_count = 0
            for idx, r in enumerate(user_rows[1:], start=2):
                if r and r[0].strip() == uid_str:
                    user_row_idx = idx
                    user_balance = parse_price(r[2]) if len(r) > 2 else 0.0
                    orders_count = parse_int(r[4]) if len(r) > 4 else 0
                    break

            if user_row_idx is None:
                await message.answer("❌ أرسل /start أولاً.")
                return

            if user_balance < total_price:
                await message.answer(
                    f"❌ رصيدك غير كافٍ (<b>{user_balance:.2f}$</b>). المطلوب لـ {qty} عناصر: <b>{total_price:.2f}$</b>.",
                    parse_mode="HTML",
                )
                return

            new_balance = round(user_balance - total_price, 2)
            USERS_WS.update_cell(user_row_idx, 3, f"{new_balance:.2f}")
            USERS_WS.update_cell(user_row_idx, 5, str(orders_count + qty))

            now_str = now_damascus_str()
            delivered_emails = []
            for row_idx, item_name, price, email_val in matched:
                STOCK_WS.update_cell(row_idx, 4, "sold")
                ORDERS_WS.append_row([uid_str, item_name, f"{price:.2f}", email_val, now_str])
                delivered_emails.append(email_val)

        emails_text = "\n".join(f"{i}. <code>{escape(e)}</code>" for i, e in enumerate(delivered_emails, start=1))
        warranty_line = f"\n\n🛡 {escape(meta['warranty'])}" if meta.get("warranty") else ""
        notes_block = build_category_notes(cat, meta)
        await message.answer(
            "✅ <b>تم الشراء بنجاح!</b>\n\n"
            f"📦 الفئة: {escape(meta['title'])}\n"
            f"🔢 الكمية: <b>{qty}</b>\n"
            f"💵 الإجمالي المخصوم: <b>{total_price:.2f}$</b>\n"
            f"💰 رصيدك المتبقي: <b>{new_balance:.2f}$</b>\n\n"
            f"✉️ <b>الإيميلات:</b>\n{emails_text}"
            f"{warranty_line}"
            f"{notes_block}",
            parse_mode="HTML",
        )
        return

    # الخطوة الثانية لشام كاش: استقبال المبلغ المتوقع من الزبون
    if uid in pending_shamcash_tx:
        tx_id = pending_shamcash_tx[uid]
        settings = await get_settings()
        rate = parse_price(settings["usd_rate"]) or 145.0
        expected_amount_usd = parse_amount_to_usd(text_body, rate)

        if expected_amount_usd < MIN_DEPOSIT_USD or expected_amount_usd > AUTO_MATCH_MAX_USD:
            await message.answer(
                f"❌ أرسل مبلغاً صحيحاً بين <b>{MIN_DEPOSIT_USD:.2f}$</b> و <b>{AUTO_MATCH_MAX_USD:.0f}$</b> "
                "(مثال: <code>2</code> أو <code>290syp</code>) أو <code>/cancel</code>.",
                parse_mode="HTML",
                link_preview_options=NO_PREVIEW,
            )
            return

        pending_shamcash_tx.pop(uid, None)
        ref_key = f"sham_cash:{tx_id.lower()}"
        if await is_payment_used(ref_key):
            await message.answer("❌ تم استخدام رقم العملية هذا مسبقاً.", link_preview_options=NO_PREVIEW)
            return

        async with shamcash_match_lock:
            now_ts = now_utc_epoch()
            prune_old_shamcash_notifications(now_ts)
            prune_old_manual_requests(now_ts)

            candidates = [
                n for n in recent_shamcash_notifications
                if n["status"] == "unmatched"
                and MIN_DEPOSIT_USD <= n["amount_usd"] <= AUTO_MATCH_MAX_USD
                and abs(n["amount_usd"] - expected_amount_usd) <= SHAMCASH_AMOUNT_TOLERANCE_USD
                and (not n["tx_id"] or n["tx_id"].lower() == tx_id.lower())
            ]
            matched_notif = candidates[0] if len(candidates) == 1 else None

            if matched_notif is None and not candidates:
                matched_notif = await find_recent_unmatched_sheet_log(now_ts, expected_amount_usd=expected_amount_usd)

            if matched_notif is not None:
                amount_usd = matched_notif["amount_usd"]
                dedup_key = matched_notif.get("dedup_key", "")
                ok, msg = await settle_manual_payment(
                    "sham_cash",
                    tx_id,
                    uid,
                    amount_usd,
                    source_type="reverse_match",
                    dedup_key=dedup_key,
                )
                if ok:
                    matched_notif["status"] = "matched"
                    matched_notif["matched_user_id"] = uid
                    recent_shamcash_notifications[:] = [
                        n for n in recent_shamcash_notifications if n is not matched_notif
                    ]
                    if dedup_key:
                        await update_shamcash_log_status(dedup_key, "matched", uid)
                    logger.info("ShamCash reverse-matched user=%s amount=%.2f dedup_key=%s", uid, amount_usd, dedup_key)
                else:
                    await message.answer(f"❌ {msg}", link_preview_options=NO_PREVIEW)
                return

        req_id = uuid.uuid4().hex[:10]
        user_label = format_tg_user_label(message.from_user)
        pending_manual_requests[req_id] = {
            "method": "sham_cash",
            "user_id": uid,
            "user_label": user_label,
            "tx_id": tx_id,
            "expected_amount_usd": expected_amount_usd,
            "created_ts": now_utc_epoch(),
            "status": "pending",
        }

        admin_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="💵 تحديد المبلغ وإرسال", callback_data=f"sc_set:{req_id}"),
                    InlineKeyboardButton(text="❌ رفض", callback_data=f"sc_reject:{req_id}"),
                ]
            ]
        )
        admin_text = (
            "🔔 <b>طلب شحن شام كاش (ShamCash) (بانتظار المطابقة/التأكيد)</b>\n"
            f"👤 المستخدم: <code>{uid}</code> — {user_label}\n"
            f"🔖 رقم العملية: <code>{escape(tx_id)}</code>\n"
            f"💵 المبلغ المتوقع: <b>{expected_amount_usd:.2f}$</b>\n"
            "يتم اعتماده تلقائياً عند وصول إشعار شام كاش المطابق، أو اضغط <b>تحديد المبلغ وإرسال</b> يدوياً."
        )
        for admin_id in ADMIN_IDS:
            try:
                await bot.send_message(
                    admin_id,
                    admin_text,
                    reply_markup=admin_kb,
                    parse_mode="HTML",
                    link_preview_options=NO_PREVIEW,
                )
            except Exception:
                pass

        await message.answer(
            f"✅ تم تسجيل رقم العملية والمبلغ المتوقع (<b>{expected_amount_usd:.2f}$</b>) وسيتم التحقق تلقائياً.",
            parse_mode="HTML",
            link_preview_options=NO_PREVIEW,
        )
        return

    method = pending_verifications.get(uid)
    if not method:
        return

    settings = await get_settings()

    if method == "usdt":
        match = re.search(r"0x[a-fA-F0-9]{64}", text_body)
        if not match:
            await message.answer("❌ أرسل TxHash صحيح يبدأ بـ 0x وطوله 66 حرفاً.", link_preview_options=NO_PREVIEW)
            return
        tx_hash = match.group(0).lower()
        ref_key = f"usdt:{tx_hash}"
        if await is_payment_used(tx_hash) or await is_payment_used(ref_key):
            await message.answer("❌ تم استخدام رقم العملية هذا مسبقاً.", link_preview_options=NO_PREVIEW)
            return

        ok, amount, reason = await verify_usdt_bep20_tx(tx_hash, settings["usdt_address"])
        if not ok:
            await message.answer(
                f"❌ فشل التحقق التلقائي: {escape(reason)}",
                parse_mode="HTML",
                link_preview_options=NO_PREVIEW,
            )
            return

        if amount < MIN_DEPOSIT_USD:
            await message.answer(
                f"❌ المبلغ المحوّل (<b>{amount:.2f}$</b>) أقل من الحد الأدنى للإيداع (<b>{MIN_DEPOSIT_USD:.2f}$</b>).",
                parse_mode="HTML",
                link_preview_options=NO_PREVIEW,
            )
            return

        pending_verifications.pop(uid, None)
        await mark_payment_used(ref_key, "usdt", uid, amount, source_type="auto_usdt")
        applied, msg = await apply_balance_with_referral(str(uid), amount)
        if applied:
            await message.answer(
                f"✅ <b>تم التحقق التلقائي من USDT (BEP20)!</b>\n"
                f"💵 المبلغ المضاف: <b>{amount:.2f}$</b>",
                parse_mode="HTML",
                link_preview_options=NO_PREVIEW,
            )
            for admin_id in ADMIN_IDS:
                try:
                    await bot.send_message(
                        admin_id,
                        f"🤖 شحن تلقائي USDT: <code>{uid}</code> | {amount:.2f}$ | <code>{tx_hash}</code>",
                        parse_mode="HTML",
                        link_preview_options=NO_PREVIEW,
                    )
                except Exception:
                    pass
        else:
            await message.answer(msg, link_preview_options=NO_PREVIEW)
        return

    if message.photo or message.document or message.video or message.audio or message.voice or message.sticker:
        await message.answer(
            "❌ لا يُقبل إرسال الصور أو الملفات. أرسل <b>رقم العملية فقط</b> كنص.",
            parse_mode="HTML",
            link_preview_options=NO_PREVIEW,
        )
        return

    tx_match = re.fullmatch(r"[A-Za-z0-9_-]{6,64}", text_body.strip())
    if not tx_match:
        await message.answer(
            "❌ صيغة رقم العملية غير صحيحة. أرسل <b>رقم العملية فقط</b> (أحرف/أرقام).",
            parse_mode="HTML",
            link_preview_options=NO_PREVIEW,
        )
        return

    tx_id = tx_match.group(0).strip()
    ref_key = f"{method}:{tx_id.lower()}"
    if await is_payment_used(ref_key):
        await message.answer("❌ تم استخدام رقم العملية هذا مسبقاً.", link_preview_options=NO_PREVIEW)
        return

    pending_verifications.pop(uid, None)

    if method == "sham_cash":
        pending_shamcash_tx[uid] = tx_id
        rate = parse_price(settings["usd_rate"]) or 145.0
        await message.answer(
            f"💵 أرسل الآن <b>المبلغ الذي حوّلته</b> للمطابقة:\n"
            f"• مثال بالدولار: <code>2</code> أو <code>2.50</code>\n"
            f"• مثال بالليرة (سعر الصرف 1$ = {rate:.0f}): <code>290syp</code>\n"
            f"📌 <b>ملاحظة:</b> إذا كان التحويل بالليرة السورية، يُرجى إضافة <code>syp</code> (أو «ليرة») بعد المبلغ حتى يُحسب بشكل صحيح.\n"
            "• للإلغاء أرسل <code>/cancel</code>",
            parse_mode="HTML",
            link_preview_options=NO_PREVIEW,
        )
        return

    req_id = uuid.uuid4().hex[:10]
    user_label = format_tg_user_label(message.from_user)
    method_label = "Binance Pay ID"

    pending_manual_requests[req_id] = {
        "method": method,
        "user_id": uid,
        "user_label": user_label,
        "tx_id": tx_id,
        "expected_amount_usd": None,
        "created_ts": now_utc_epoch(),
        "status": "pending",
    }

    admin_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="💵 تحديد المبلغ وإرسال", callback_data=f"sc_set:{req_id}"),
                InlineKeyboardButton(text="❌ رفض", callback_data=f"sc_reject:{req_id}"),
            ]
        ]
    )
    admin_text = (
        f"🔔 <b>طلب شحن {escape(method_label)} (بانتظار التأكيد)</b>\n"
        f"👤 المستخدم: <code>{uid}</code> — {user_label}\n"
        f"🔖 رقم العملية: <code>{escape(tx_id)}</code>\n"
        "اضغط <b>تحديد المبلغ وإرسال</b> يدوياً."
    )

    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                admin_text,
                reply_markup=admin_kb,
                parse_mode="HTML",
                link_preview_options=NO_PREVIEW,
            )
        except Exception:
            pass

    await message.answer(
        "✅ تم تسجيل رقم العملية وسيتم التحقق منه واعتماد الرصيد تلقائياً.",
        parse_mode="HTML",
        link_preview_options=NO_PREVIEW,
    )


@dp.update.outer_middleware()
async def block_banned_updates(handler, event, data):
    user = data.get("event_from_user")
    if user and user.id not in ADMIN_IDS and user.id in banned_users:
        if isinstance(event, types.Update) and event.callback_query:
            await event.callback_query.answer("🚫 حسابك محظور من استخدام البوت.", show_alert=True)
        elif isinstance(event, types.Update) and event.message:
            await event.message.answer("🚫 حسابك محظور من استخدام البوت.")
        return

    if user and user.id not in ADMIN_IDS:
        settings = await get_settings()
        channel_user = (settings.get("channel_username") or FORCE_SUB_CHANNEL).strip().lstrip("@") or FORCE_SUB_CHANNEL
        subscribed = await is_user_subscribed_to_channel(user.id, channel_user)
        if not subscribed:
            if isinstance(event, types.Update) and event.callback_query:
                if event.callback_query.data == "check_sub":
                    await event.callback_query.answer("❌ لم يتم رصد اشتراكك بعد، اشترك أولاً.", show_alert=True)
                    return
                await event.callback_query.answer("📢 يجب الاشتراك في القناة العامة أولاً.", show_alert=True)
                try:
                    await event.callback_query.message.answer(
                        f"📢 <b>عذراً، لاستخدام البوت يجب الاشتراك في القناة العامة أولاً:</b>\n"
                        f"<code>@{escape(channel_user)}</code>",
                        reply_markup=build_force_sub_keyboard(channel_user),
                        parse_mode="HTML",
                        link_preview_options=NO_PREVIEW,
                    )
                except Exception:
                    pass
                return
            if isinstance(event, types.Update) and event.message:
                await event.message.answer(
                    f"📢 <b>عذراً، لاستخدام البوت يجب الاشتراك في القناة العامة أولاً:</b>\n"
                    f"<code>@{escape(channel_user)}</code>\n\n"
                    "بعد الاشتراك اضغط <b>تحققت من الاشتراك</b>.",
                    reply_markup=build_force_sub_keyboard(channel_user),
                    parse_mode="HTML",
                    link_preview_options=NO_PREVIEW,
                )
                return

    return await handler(event, data)


def extract_shamcash_fields(text: str, usd_rate: float = 145.0) -> tuple[float, str]:
    cleaned = text.replace(",", "")
    amount = 0.0
    m_usd = re.search(r"(\d+(?:\.\d+)?)\s*(?:\$|usd)", cleaned, re.I)
    m_syp = re.search(r"(\d+(?:\.\d+)?)\s*(?:syp|ليرة|ل\.س)", cleaned, re.I)
    m_sham = re.search(r"(\d+(?:\.\d+)?)\s*(?:sham\s*cash|شام\s*كاش)", cleaned, re.I)
    if m_usd:
        amount = round(float(m_usd.group(1)), 2)
    elif m_syp:
        syp_val = float(m_syp.group(1))
        rate = usd_rate if usd_rate > 0 else 145.0
        amount = round(syp_val / rate, 2)
    elif m_sham:
        amount = round(float(m_sham.group(1)), 2)
    else:
        m_amount_word = re.search(r"(?:بقيمة|مبلغ|amount)\s*[:#-]?\s*(\d+(?:\.\d+)?)", cleaned, re.I)
        if m_amount_word:
            amount = round(float(m_amount_word.group(1)), 2)

    m_tx = re.search(r"(?:ref|tx|id|عملية|رقم|txn)\s*[:#-]?\s*([A-Za-z0-9_-]{5,64})", text, re.I)
    tx_id = m_tx.group(1).strip() if m_tx else ""
    return amount, tx_id


async def shamcash_webhook_handler(request: web.Request) -> web.Response:
    secret = request.headers.get("X-Webhook-Secret", "").strip()
    if not SHAMCASH_WEBHOOK_SECRET or not hmac.compare_digest(secret, SHAMCASH_WEBHOOK_SECRET):
        logger.warning("ShamCash webhook unauthorized (secret_configured=%s)", bool(SHAMCASH_WEBHOOK_SECRET))
        return web.json_response({"ok": False, "error": "unauthorized"}, status=401)

    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid_json"}, status=400)

    if not isinstance(payload, dict):
        return web.json_response({"ok": False, "error": "invalid_payload"}, status=400)

    pkg = str(payload.get("package", "")).strip()
    title = str(payload.get("title", "")).strip()
    message = str(payload.get("message", "")).strip()
    combined = f"{title}\n{message}".strip()

    if not combined:
        return web.json_response({"ok": False, "error": "empty_notification"}, status=400)

    settings = await get_settings()
    rate = parse_price(settings["usd_rate"]) or 145.0
    amount_usd, tx_id = extract_shamcash_fields(combined, usd_rate=rate)
    dedup_key = f"shamcash_notif:{tx_id.lower()}" if tx_id else f"shamcash_notif_hash:{stable_text_hash(combined)}"

    now_ts = now_utc_epoch()
    async with shamcash_match_lock:
        prune_old_shamcash_notifications(now_ts)
        prune_old_manual_requests(now_ts)
        last_seen = shamcash_recent_dedup_ts.get(dedup_key, 0.0)
        if now_ts - last_seen < SHAMCASH_DUP_COOLDOWN_SEC:
            return web.json_response({"ok": True, "status": "duplicate_cooldown"}, status=200)
        shamcash_recent_dedup_ts[dedup_key] = now_ts

    logger.info(
        "ShamCash webhook received | pkg=%s | rate=%.2f | amount_usd=%.2f | title=%s | msg=%s",
        pkg,
        rate,
        amount_usd,
        title,
        message,
    )

    already_credited = await is_payment_used(f"sham_cash_credited:{dedup_key}")

    async with shamcash_match_lock:
        matched_req_id = None
        matched_req = None
        ambiguous_match = False

        if MIN_DEPOSIT_USD <= amount_usd <= AUTO_MATCH_MAX_USD:
            exact_tx_matches = [
                (req_id, req) for req_id, req in pending_manual_requests.items()
                if req.get("status") == "pending"
                and req.get("method") == "sham_cash"
                and (now_ts - float(req.get("created_ts", 0.0))) <= SHAMCASH_MATCH_WINDOW_SEC
                and tx_id and req.get("tx_id", "").lower() == tx_id.lower()
            ]
            if len(exact_tx_matches) == 1:
                matched_req_id, matched_req = exact_tx_matches[0]
            elif len(exact_tx_matches) > 1:
                ambiguous_match = True
            else:
                amount_matches = [
                    (req_id, req) for req_id, req in pending_manual_requests.items()
                    if req.get("status") == "pending"
                    and req.get("method") == "sham_cash"
                    and (now_ts - float(req.get("created_ts", 0.0))) <= SHAMCASH_MATCH_WINDOW_SEC
                    and req.get("expected_amount_usd") is not None
                    and abs(float(req["expected_amount_usd"]) - amount_usd) <= SHAMCASH_AMOUNT_TOLERANCE_USD
                ]
                if len(amount_matches) == 1:
                    matched_req_id, matched_req = amount_matches[0]
                elif len(amount_matches) > 1:
                    ambiguous_match = True

        if matched_req and not ambiguous_match:
            matched_req["status"] = "approved"
            for admin_id, waiting_id in list(admin_waiting_amount.items()):
                if waiting_id == matched_req_id:
                    admin_waiting_amount.pop(admin_id, None)

            ok, msg = await settle_manual_payment(
                "sham_cash",
                matched_req["tx_id"],
                matched_req["user_id"],
                amount_usd,
                source_type="auto_shamcash",
                dedup_key=dedup_key,
            )
            try:
                await append_shamcash_log(
                    dedup_key=dedup_key,
                    title=title,
                    message=message,
                    amount_usd=amount_usd,
                    tx_id=tx_id or matched_req["tx_id"],
                    status="matched" if ok else "failed",
                    matched_user_id=matched_req["user_id"],
                )
            except Exception as exc:
                logger.exception("ShamCash sheet write failed (matched): %s", exc)

            logger.info(
                "ShamCash auto-matched: user=%s amount=%.2f ok=%s dedup_key=%s",
                matched_req["user_id"],
                amount_usd,
                ok,
                dedup_key,
            )
            return web.json_response({"ok": ok, "status": "matched_and_credited", "message": msg}, status=200)

        recent_shamcash_notifications.append({
            "ts": now_ts,
            "dedup_key": dedup_key,
            "amount_usd": amount_usd,
            "tx_id": tx_id,
            "status": "unmatched",
            "title": title,
            "message": message,
        })

    log_status = "repeat_unmatched" if already_credited else "unmatched"
    try:
        await append_shamcash_log(
            dedup_key=dedup_key,
            title=title,
            message=message,
            amount_usd=amount_usd,
            tx_id=tx_id,
            status=log_status,
            matched_user_id=0,
        )
    except Exception as exc:
        logger.exception("ShamCash sheet write failed (%s): %s", log_status, exc)

    reason = (
        "ambiguous_amount_match"
        if ambiguous_match
        else (
            "amount_out_of_range"
            if not (MIN_DEPOSIT_USD <= amount_usd <= AUTO_MATCH_MAX_USD)
            else ("repeat_amount_notification" if already_credited else "no_pending_shamcash_request")
        )
    )
    logger.info("ShamCash webhook logged %s: reason=%s amount=%.2f dedup_key=%s", log_status, reason, amount_usd, dedup_key)

    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                "📲 <b>إشعار شام كاش وصل عبر Webhook</b>\n"
                f"• السبب: <code>{escape(reason)}</code>\n"
                f"• العنوان: <code>{escape(title or '-')}</code>\n"
                f"• النص: <code>{escape(message or '-')}</code>\n"
                f"• المبلغ المقدر: <b>{amount_usd:.2f}$</b> | رقم العملية: <code>{escape(tx_id or '-')}</code>",
                parse_mode="HTML",
                link_preview_options=NO_PREVIEW,
            )
        except Exception:
            pass

    return web.json_response({"ok": True, "status": "logged_for_review", "reason": reason, "amount_usd": amount_usd}, status=200)


async def health_check(request):
    return web.Response(text="OK")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    app.router.add_post("/webhook/shamcash", shamcash_webhook_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()


async def run_polling_forever():
    backoff = 3
    while True:
        try:
            logger.info(
                "Starting Telegram polling... VERIFY_MODE=MANUAL_BINANCE_SHAM_AUTO_USDT_WHEEL | secret_set=%s",
                bool(SHAMCASH_WEBHOOK_SECRET),
            )
            await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
            backoff = 3
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Polling crashed: %s. Restarting in %s seconds...", exc, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)


async def main():
    load_banned_users()
    await start_web_server()
    await run_polling_forever()


if __name__ == "__main__":
    asyncio.run(main())

























































