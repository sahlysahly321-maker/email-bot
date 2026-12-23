import asyncio
import json
import os
from aiohttp import web
import gspread
from google.oauth2.service_account import Credentials
from aiogram import Bot, Dispatcher, types
from aiogram.filters import CommandStart

API_TOKEN = os.environ["API_TOKEN"]
SPREADSHEET_ID = os.environ["SPREADSHEET_ID"]
CREDS_JSON = os.environ["GOOGLE_CREDENTIALS_JSON"]

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]
creds_dict = json.loads(CREDS_JSON)
creds = Credentials.from_service_account_info(creds_dict, scopes=SCOPES)
gc = gspread.authorize(creds)
sheet = gc.open_by_key(SPREADSHEET_ID)

sheets_lock = asyncio.Lock()

bot = Bot(token=API_TOKEN)
dp = Dispatcher()


async def health_check(request):
    return web.Response(text="OK")


@dp.message(CommandStart())
async def start_handler(message: types.Message):
    async with sheets_lock:
        ws = sheet.sheet1
        # مثال بسيط: قراءة الصفوف أو تسجيل المستخدم إذا لم يكن موجوداً
        rows = ws.get_all_values()
    await message.answer(f"أهلاً بك! المتجر متصل بقاعدة البيانات ({len(rows)} صف).")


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
