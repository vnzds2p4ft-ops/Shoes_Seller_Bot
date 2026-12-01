import os
import logging
from catalog import load_catalog

from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import Message, CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.webhook.aiohttp_server import (
    SimpleRequestHandler,
    setup_application,
)

logging.basicConfig(level=logging.INFO)

TOKEN = os.environ["BOT_TOKEN"]
MANAGER = os.getenv("MANAGER_USERNAME", "")
BASE_URL = os.environ["RENDER_EXTERNAL_URL"]
SECRET = os.environ["WEBHOOK_SECRET"]
PORT = int(os.getenv("PORT", "10000"))

bot = Bot(token=TOKEN)
dp = Dispatcher()


def main_menu():
    kb = InlineKeyboardBuilder()

    kb.button(text="👟 Каталог кросівок", callback_data="catalog")
    kb.button(text="🔥 Новинки", callback_data="new")
    kb.button(text="🔎 Знайти модель", callback_data="search")
    kb.button(text="📦 Наявність розмірів", callback_data="sizes")
    kb.button(text="📩 Зв'язатися з менеджером", callback_data="contact")

    kb.adjust(1)
    return kb.as_markup()


def back_menu():
    kb = InlineKeyboardBuilder()
    kb.button(text="↩️ Головне меню", callback_data="home")
    return kb.as_markup()


@dp.message(CommandStart())
async def start(message: Message):
    await message.answer(
        "👟 Вітаємо у SHOESSELLER!\n\n"
        "Твій стиль. Твій вибір.\n\n"
        "Обирай потрібний розділ нижче:",
        reply_markup=main_menu()
    )


@dp.callback_query(F.data == "home")
async def home(callback: CallbackQuery):
    await callback.answer()
    await callback.message.edit_text(
        "👟 SHOESSELLER\n\n"
        "Обирай, що тебе цікавить:",
        reply_markup=main_menu()
    )


@dp.callback_query(F.data == "catalog")
async def catalog(callback: CallbackQuery):
    await callback.answer()

    await callback.message.edit_text(
        "⏳ Завантажуємо каталог..."
    )

    try:
        products = await load_catalog()

        if not products:
            await callback.message.edit_text(
                "Каталог поки порожній.",
                reply_markup=back_menu()
            )
            return

        product = products[0]

        name = product.get("name") or "Кросівки"
        price = product.get("price") or "Уточнюйте"
        sizes = ", ".join(
            str(s) for s in product.get("sizes", [])
        ) or "Уточнюйте"

        pictures = product.get("pictures") or []

        caption = (
            f"👟 {name}\n\n"
            f"💰 Ціна: {price} грн\n"
            f"📏 Розміри: {sizes}\n\n"
            f"📦 Товар 1 із {len(products)}"
        )

        if pictures:
            await callback.message.answer_photo(
                photo=pictures[0],
                caption=caption
            )
        else:
            await callback.message.answer(caption)

        await callback.message.edit_text(
            "👟 КАТАЛОГ КРОСІВОК",
            reply_markup=back_menu()
        )

    except Exception:
        logging.exception("Catalog error")
        await callback.message.edit_text(
            "⚠️ Не вдалося завантажити каталог.",
            reply_markup=back_menu()
        )



@dp.callback_query(F.data == "new")
async def new(callback: CallbackQuery):
    await callback.answer()
    await callback.message.edit_text(
        "🔥 НОВИНКИ\n\n"
        "Тут з'являтимуться найновіші "
        "моделі SHOESSELLER.",
        reply_markup=back_menu()
    )


@dp.callback_query(F.data == "search")
async def search(callback: CallbackQuery):
    await callback.answer()
    await callback.message.edit_text(
        "🔎 ПОШУК КРОСІВОК\n\n"
        "Незабаром тут можна буде шукати "
        "моделі за назвою або брендом.",
        reply_markup=back_menu()
    )


@dp.callback_query(F.data == "sizes")
async def sizes(callback: CallbackQuery):
    await callback.answer()
    await callback.message.edit_text(
        "📦 НАЯВНІСТЬ РОЗМІРІВ\n\n"
        "Розділ актуальної наявності "
        "незабаром буде доступний.",
        reply_markup=back_menu()
    )


@dp.callback_query(F.data == "contact")
async def contact(callback: CallbackQuery):
    await callback.answer()

    kb = InlineKeyboardBuilder()

    if MANAGER:
        kb.button(
            text="📩 Написати менеджеру",
            url=f"https://t.me/{MANAGER.lstrip('@')}"
        )

    kb.button(
        text="↩️ Головне меню",
        callback_data="home"
    )
    kb.adjust(1)

    await callback.message.edit_text(
        "📩 ЗВ'ЯЗОК З МЕНЕДЖЕРОМ\n\n"
        "Маєш питання щодо моделі, розміру "
        "або замовлення? Напиши нам!",
        reply_markup=kb.as_markup()
    )


@dp.message()
async def unknown(message: Message):
    await message.answer(
        "Скористайся кнопками меню SHOESSELLER 👟",
        reply_markup=main_menu()
    )


async def on_startup(bot: Bot):
    await bot.set_webhook(
        url=f"{BASE_URL.rstrip('/')}/webhook",
        secret_token=SECRET,
        allowed_updates=dp.resolve_used_update_types()
    )


async def health(request):
    return web.Response(text="SHOESSELLER BOT is online")


def main():
    dp.startup.register(on_startup)

    app = web.Application()
    app.router.add_get("/", health)

    SimpleRequestHandler(
        dispatcher=dp,
        bot=bot,
        secret_token=SECRET
    ).register(app, path="/webhook")

    setup_application(app, dp, bot=bot)

    web.run_app(
        app,
        host="0.0.0.0",
        port=PORT
    )


if __name__ == "__main__":
    main()
