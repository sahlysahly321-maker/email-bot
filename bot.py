import asyncio
import json
import logging
import os
import re
from aiohttp import web
import gspread
from google.oauth2.service_account import Credentials
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("alaa_bot")

API_TOKEN = os.environ["API_TOKEN"]
SPREADSHEET_ID = os.environ["SPREADSHEET_ID"]
CREDS_JSON = os.environ["GOOGLE_CREDENTIALS_JSON"]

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

bot = Bot(token=API_TOKEN)
dp = Dispatcher()

main_menu = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📧 قائمة الإيميلات والمخزن")],
        [KeyboardButton(text="💳 شحن الرصيد وطرق الدفع")],
        [KeyboardButton(text="👤 حسابي وسجلي الشامل")],
        [KeyboardButton(text="🎁 نظام الإحالة والمكافآت")],
        [KeyboardButton(text="🛠 الدعم الفني")],
    ],
    resize_keyboard=True,
)

DEFAULT_SETTINGS = {
    "support_username": "@support",
    "sham_cash_address": "18a4c2941387daeaf0256639ffc705e8",
    "usdt_network": "BEP20",
    "usdt_address": "0xd22ccb682b5a8f1dbf6152882673b0130620cb11",
    "payment_methods": "بعد التحويل على شام كاش أو USDT (BEP20)، أرسل رقم العملية أو صورة الإيصال للدعم الفني.",
    "ref_percent": "5",
    "old_email_price": "0.60",
    "new_email_price": "1.00",
    "welcome_text": "أهلاً بك في متجر الإيميلات الفوري! 📧✨",
}


def get_or_create_ws(title: str, headers: list[str]):
    try:
        ws = spreadsheet.worksheet(title)
    except gspread.WorksheetNotFound:
        ws = spreadsheet.add_worksheet(title=title, rows=400, cols=10)
        ws.append_row(headers)
    values = ws.get_all_values()
    if not values:
        ws.append_row(headers)
    return ws


def init_sheets():
    users_ws = get_or_create_ws("Users", ["user_id", "username", "balance", "ref_by", "orders_count"])
    stock_ws = get_or_create_ws("Stock", ["item_name", "price", "email", "status"])
    orders_ws = get_or_create_ws("Orders", ["user_id", "item_name", "price", "email"])
    settings_ws = get_or_create_ws("Settings", ["key", "value"])

    existing_keys = {r[0].strip() for r in settings_ws.get_all_values()[1:] if r and r[0].strip()}
    for k, v in DEFAULT_SETTINGS.items():
        if k not in existing_keys:
            settings_ws.append_row([k, v])

    return users_ws, stock_ws, orders_ws, settings_ws


USERS_WS, STOCK_WS, ORDERS_WS, SETTINGS_WS = init_sheets()


def parse_price(raw: str) -> float:
    cleaned = re.sub(r"[^0-9.]", "", str(raw or ""))
    try:
        return float(cleaned) if cleaned else 0.0
    except ValueError:
        return 0.0


async def get_settings() -> dict[str, str]:
    async with sheets_lock:
        rows = SETTINGS_WS.get_all_values()[1:]
    data = dict(DEFAULT_SETTINGS)
    for r in rows:
        if len(r) >= 2 and r[0].strip() and r[1].strip():
            data[r[0].strip()] = r[1].strip()
    return data


async def get_or_create_user(user: types.User, ref_by: str = "") -> dict:
    async with sheets_lock:
        rows = USERS_WS.get_all_values()
        uid = str(user.id)
        for idx, row in enumerate(rows[1:], start=2):
            if row and row[0].strip() == uid:
                balance = parse_price(row[2]) if len(row) > 2 else 0.0
                orders_count = int(row[4]) if len(row) > 4 and row[4].strip().isdigit() else 0
                ref_val = row[3].strip() if len(row) > 3 else ""
                return {"row": idx, "user_id": uid, "balance": balance, "ref_by": ref_val, "orders_count": orders_count}

        clean_ref = ref_by.strip() if ref_by.strip() != uid else ""
        existing_ids = {r[0].strip() for r in rows[1:] if r and r[0].strip()}
        if clean_ref not in existing_ids:
            clean_ref = ""

        USERS_WS.append_row([uid, user.username or "", "0.00", clean_ref, "0"])
        return {"row": len(rows) + 1, "user_id": uid, "balance": 0.0, "ref_by": clean_ref, "orders_count": 0}


def classify_category(item_name: str) -> str:
    name = item_name.strip().lower()
    if "جديد" in name or "new" in name:
        return "new"
    if "قديم" in name or "old" in name:
        return "old"
    return "other"


@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    args = message.text.split(maxsplit=1)
    ref_by = args[1].strip() if len(args) > 1 else ""
    settings = await get_settings()
    user_data = await get_or_create_user(message.from_user, ref_by=ref_by)

    text = (
        f"{settings['welcome_text']}\n\n"
        f"💰 رصيدك الحالي: {user_data['balance']:.2f}$\n\n"
        "اختر الخدمة من الأزرار أدناه:"
    )
    await message.answer(text, reply_markup=main_menu)


@dp.message(F.text == "📧 قائمة الإيميلات والمخزن")
async def show_categories(message: types.Message):
    settings = await get_settings()
    async with sheets_lock:
        rows = STOCK_WS.get_all_values()[1:]

    old_count = sum(1 for r in rows if len(r) >= 4 and r[3].strip().lower() == "available" and classify_category(r[0]) == "old")
    new_count = sum(1 for r in rows if len(r) >= 4 and r[3].strip().lower() == "available" and classify_category(r[0]) == "new")
    other_count = sum(1 for r in rows if len(r) >= 4 and r[3].strip().lower() == "available" and classify_category(r[0]) == "other")

    old_price = parse_price(settings["old_email_price"])
    new_price = parse_price(settings["new_email_price"])

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"📁 إيميلات قديمة ({old_count}) — ~{old_price:.2f}$", callback_data="cat:old")],
            [InlineKeyboardButton(text=f"🆕 إيميلات جديدة ({new_count}) — ~{new_price:.2f}$", callback_data="cat:new")],
            [InlineKeyboardButton(text=f"📦 أصناف أخرى ({other_count})", callback_data="cat:other")],
        ]
    )
    await message.answer("اختر فئة الإيميلات لعرض المتوفر والشراء:", reply_markup=keyboard)


@dp.callback_query(F.data.startswith("cat:"))
async def show_category_items(callback: types.CallbackQuery):
    cat = callback.data.split(":", 1)[1]
    async with sheets_lock:
        rows = STOCK_WS.get_all_values()

    items = []
    for row_idx, r in enumerate(rows[1:], start=2):
        if len(r) >= 4 and r[3].strip().lower() == "available":
            if classify_category(r[0]) == cat:
                items.append((row_idx, r[0].strip(), parse_price(r[1])))

    title_map = {
        "old": "📁 الإيميلات القديمة المتوفرة:",
        "new": "🆕 الإيميلات الجديدة المتوفرة:",
        "other": "📦 أصناف أخرى متوفرة:",
    }

    if not items:
        await callback.message.answer(f"{title_map.get(cat, 'المخزون')}\n\nلا توجد عناصر متوفرة حالياً.")
        await callback.answer()
        return

    lines = [title_map.get(cat, "المخزون"), ""]
    buttons = []
    for i, (row_idx, name, price) in enumerate(items[:15], start=1):
        lines.append(f"{i}. {name} — السعر: {price:.2f}$")
        buttons.append(
            [InlineKeyboardButton(text=f"🛒 شراء #{i} ({price:.2f}$)", callback_data=f"buy:{row_idx}")]
        )

    await callback.message.answer("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    await callback.answer()


@dp.callback_query(F.data.startswith("buy:"))
async def process_buy(callback: types.CallbackQuery):
    row_idx = int(callback.data.split(":", 1)[1])
    uid = str(callback.from_user.id)

    async with sheets_lock:
        stock_rows = STOCK_WS.get_all_values()
        if row_idx < 2 or row_idx > len(stock_rows):
            await callback.answer("هذا العنصر غير متوفر.", show_alert=True)
            return

        item_row = stock_rows[row_idx - 1]
        if len(item_row) < 4 or item_row[3].strip().lower() != "available":
            await callback.answer("تم بيع هذا الإيميل مسبقاً.", show_alert=True)
            return

        item_name = item_row[0].strip()
        price = parse_price(item_row[1])
        email_val = item_row[2].strip()

        user_rows = USERS_WS.get_all_values()
        user_row_idx = None
        user_balance = 0.0
        orders_count = 0

        for idx, r in enumerate(user_rows[1:], start=2):
            if r and r[0].strip() == uid:
                user_row_idx = idx
                user_balance = parse_price(r[2]) if len(r) > 2 else 0.0
                orders_count = int(r[4]) if len(r) > 4 and r[4].strip().isdigit() else 0
                break

        if user_row_idx is None:
            await callback.answer("أرسل /start أولاً.", show_alert=True)
            return

        if user_balance < price:
            await callback.answer(
                f"رصيدك غير كافٍ ({user_balance:.2f}$). المطلوب: {price:.2f}$",
                show_alert=True,
            )
            return

        new_balance = user_balance - price
        USERS_WS.update_cell(user_row_idx, 3, f"{new_balance:.2f}")
        USERS_WS.update_cell(user_row_idx, 5, str(orders_count + 1))
        STOCK_WS.update_cell(row_idx, 4, "sold")
        ORDERS_WS.append_row([uid, item_name, f"{price:.2f}", email_val])

    await callback.message.answer(
        "✅ تم الشراء بنجاح!\n\n"
        f"📦 الصنف: {item_name}\n"
        f"✉️ الإيميل: {email_val}\n"
        f"💵 المبلغ المخصوم: {price:.2f}$\n"
        f"💰 رصيدك المتبقي: {new_balance:.2f}$"
    )
    await callback.answer()


@dp.message(F.text == "💳 شحن الرصيد وطرق الدفع")
async def topup_info(message: types.Message):
    settings = await get_settings()
    await message.answer(
        "💳 شحن الرصيد وطرق الدفع\n\n"
        "🏦 شام كاش (ShamCash):\n"
        f"{settings['sham_cash_address']}\n\n"
        f"🪙 USDT ({settings['usdt_network']}):\n"
        f"{settings['usdt_address']}\n\n"
        f"{settings['payment_methods']}\n\n"
        f"رقم حسابك: {message.from_user.id}\n"
        "الدعم الفني:\n"
        f"{settings['support_username']}"
    )


@dp.message(F.text == "👤 حسابي وسجلي الشامل")
async def my_account(message: types.Message):
    user_data = await get_or_create_user(message.from_user)
    async with sheets_lock:
        orders = [r for r in ORDERS_WS.get_all_values()[1:] if r and r[0].strip() == str(message.from_user.id)]

    await message.answer(
        "👤 حسابي وسجلي الشامل\n\n"
        f"🆔 المعرف: {message.from_user.id}\n"
        f"💰 الرصيد: {user_data['balance']:.2f}$\n"
        f"🛒 عدد الطلبات: {len(orders)}"
    )


@dp.message(F.text == "🎁 نظام الإحالة والمكافآت")
async def referral_info(message: types.Message):
    settings = await get_settings()
    ref_pct = parse_price(settings["ref_percent"])
    me = await bot.get_me()
    link = f"https://t.me/{me.username}?start={message.from_user.id}"
    await message.answer(
        "🎁 نظام الإحالة والمكافآت\n\n"
        f"تحصل على عمولة {ref_pct:.0f}% من كل إيداع يشحنه الأشخاص الذين تدعوهم.\n\n"
        f"شارك رابطك الخاص:\n{link}"
    )


@dp.message(F.text == "🛠 الدعم الفني")
async def support_info(message: types.Message):
    settings = await get_settings()
    await message.answer(f"🛠 للدعم الفني تواصل مع:\n{settings['support_username']}")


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

    async with sheets_lock:
        settings_rows = SETTINGS_WS.get_all_values()[1:]
        ref_pct = 5.0
        for r in settings_rows:
            if len(r) >= 2 and r[0].strip() == "ref_percent":
                ref_pct = parse_price(r[1])
                break

        rows = USERS_WS.get_all_values()
        target_row_idx = None
        target_bal = 0.0
        ref_by = ""

        for idx, r in enumerate(rows[1:], start=2):
            if r and r[0].strip() == target_uid:
                target_row_idx = idx
                target_bal = parse_price(r[2]) if len(r) > 2 else 0.0
                ref_by = r[3].strip() if len(r) > 3 else ""
                break

        if target_row_idx is None:
            await message.answer("❌ المستخدم غير موجود في ورقة Users.")
            return

        new_bal = target_bal + amount
        USERS_WS.update_cell(target_row_idx, 3, f"{new_bal:.2f}")

        bonus_msg = ""
        if ref_by and ref_pct > 0:
            bonus = (amount * ref_pct) / 100.0
            for idx, r in enumerate(rows[1:], start=2):
                if r and r[0].strip() == ref_by:
                    ref_bal = parse_price(r[2]) if len(r) > 2 else 0.0
                    USERS_WS.update_cell(idx, 3, f"{ref_bal + bonus:.2f}")
                    bonus_msg = f"\n🎁 تمت إضافة عمولة إحالة {bonus:.2f}$ ({ref_pct:.0f}%) إلى {ref_by}."
                    break

    await message.answer(
        f"✅ تم شحن {amount:.2f}$ للحساب {target_uid}. الرصيد الجديد: {new_bal:.2f}${bonus_msg}"
    )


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


async def health_check(request):
    return web.Response(text="OK")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()


async def run_polling_forever():
    backoff = 3
    while True:
        try:
            logger.info("Starting Telegram polling...")
            await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
            backoff = 3
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Polling crashed: %s. Restarting in %s seconds...", exc, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)


async def main():
    await start_web_server()
    await run_polling_forever()


if __name__ == "__main__":
    asyncio.run(main())


