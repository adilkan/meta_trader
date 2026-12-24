import asyncio
import os
import sys

from aiogram import Bot, Dispatcher
from aiogram.types import CallbackQuery

from database import AccountStore
from paper import PaperController
from telegram_bot.handlers import router
from dotenv import load_dotenv

load_dotenv()

async def main():
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    allowed_id = int(os.environ["TELEGRAM_ALLOWED_USER_ID"])
    store = AccountStore()
    await store.init_schema()
    bot = Bot(token)
    dp = Dispatcher()

    async def restrict(handler, event, data):
        if event.from_user is None or event.from_user.id != allowed_id:
            if isinstance(event, CallbackQuery):
                await event.answer("Нет доступа", show_alert=True)
            return
        return await handler(event, data)

    dp.message.outer_middleware(restrict)
    dp.callback_query.outer_middleware(restrict)
    dp.include_router(router)
    paper = PaperController()
    try:
        await dp.start_polling(bot, store=store, paper=paper)
    finally:
        await paper.shutdown()
        await bot.session.close()
        await store.close()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
