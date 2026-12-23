import asyncio
import json
import os
from aiohttp import web
import gspread
from google.oauth2.service_account import Credentials
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import CommandStart
from aiogram.types import ReplyKeyboardMarkup, KeyboardButton

API_TOKEN = os.environ["API_TOKEN"]
SPREADSHEET_ID = os.environ["SPREADSHEET_ID"]
CREDS_JSON = os.environ["GOOGLE_CREDENTIALS_JSON"]
SUPPORT_USERNAME = os.environ.get("SUPPORT_USERNAME", "@support")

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


def get_or_create_ws(title: str, headers: list[str]):
    try:
        ws = spreadsheet.worksheet(title)
    except gspread.WorksheetNotFound:
        ws = spreadsheet.add_worksheet(title=title, rows=200, cols=10)
        ws.append_row(headers)
    values = ws.get_all_values()
    if not values:
        ws.append_row(headers)
    return ws


def init_sheets():
    users_ws = get_or_create_ws("Users", ["user_id", "username", "balance", "ref_by", "orders_count"])
    stock_ws = get_or_create_ws("Stock", ["item_name", "price", "email", "status"])
    orders_ws = get_or_create_ws("Orders", ["user_id", "item_name", "price", "email"])
    return users_ws, stock_ws, orders_ws


USERS_WS, STOCK_WS, ORDERS_WS = init_sheets()


async def get_or_create_user(user: types.User, ref_by: str = "") -> dict:
    async with sheets_lock:
        rows = USERS_WS.get_all_values()
        uid = str(user.id)
        for idx, row in enumerate(rows[1:], start=2):
            if row and row[0] == uid:
                balance = float(row[2]) if len(row) > 2 and row[2] else 0.0
                orders_count = int(row[4]) if len(row) > 4 and row[4].isdigit() else 0
                return {"row": idx, "user_id": uid, "balance": balance, "orders_count": orders_count}

        USERS_WS.append_row([uid, user.username or "", "0.00", ref_by, "0"])
        return {"row": len(rows) + 1, "user_id": uid, "balance": 0.0, "orders_count": 0}


@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    args = message.text.split(maxsplit=1)
    ref_by = args[1].strip() if len(args) > 1 else ""
    user_data = await get_or_create_user(message.from_user, ref_by=ref_by)

    text = (
        "أهلاً بك في متجر الإيميلات الفوري! 📧✨\n\n"
        f"💰 رصيدك الحالي: {user_data['balance']:.2f}$\n\n"
        "اختر الخدمة من الأزرار أدناه:"
    )
    await message.answer(text, reply_markup=main_menu)


@dp.message(F.text == "📧 قائمة الإيميلات والمخزن")
async def show_stock(message: types.Message):
    async with sheets_lock:
        rows = STOCK_WS.get_all_values()[1:]
        available = [r for r in rows if len(r) >= 4 and r[3].strip().lower() == "available"]

    if not available:
        await message.answer("📭 المخزن فارغ حالياً. أضف إيميلات في ورقة Stock بحالة available.")
        return

    lines = ["📧 **الإيميلات المتوفرة حالياً:**\n"]
    for i, r in enumerate(available[:20], start=1):
        lines.append(f"{i}. {r[0]} — السعر: {r[1]}$")
    await message.answer("\n".join(lines))


@dp.message(F.text == "💳 شحن الرصيد وطرق الدفع")
async def topup_info(message: types.Message):
    await message.answer(
        "💳 **شحن الرصيد وطرق الدفع**\n\n"
        f"لشحن رصيدك، أرسل رقم حسابك (`{message.from_user.id}`) إلى الدعم الفني: {SUPPORT_USERNAME}"
    )


@dp.message(F.text == "👤 حسابي وسجلي الشامل")
async def my_account(message: types.Message):
    user_data = await get_or_create_user(message.from_user)
    async with sheets_lock:
        orders = [r for r in ORDERS_WS.get_all_values()[1:] if r and r[0] == str(message.from_user.id)]

    await message.answer(
        "👤 **حسابي وسجلي الشامل**\n\n"
        f"🆔 المعرف: `{message.from_user.id}`\n"
        f"💰 الرصيد: {user_data['balance']:.2f}$\n"
        f"🛒 عدد الطلبات: {len(orders)}"
    )


@dp.message(F.text == "🎁 نظام الإحالة والمكافآت")
async def referral_info(message: types.Message):
    me = await bot.get_me()
    link = f"https://t.me/{me.username}?start={message.from_user.id}"
    await message.answer(
        "🎁 **نظام الإحالة والمكافآت**\n\n"
        f"شارك رابطك الخاص:\n{link}"
    )


@dp.message(F.text == "🛠 الدعم الفني")
async def support_info(message: types.Message):
    await message.answer(f"🛠 للدعم الفني تواصل مع: {SUPPORT_USERNAME}")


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


async def main():
    await start_web_server()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
