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

def get_brand(product):
    name = product.get("name", "").strip().lower()

    brands = [
        "New Balance",
        "Nike",
        "Adidas",
        "Asics",
        "Puma",
        "Reebok",
        "Jordan",
        "Salomon",
        "Converse",
        "Vans",
        "Hoka",
        "Saucony",
        "Under Armour",
        "Mizuno",
        "Skechers",
        "On Running"
    ]

    for brand in brands:
        if name.startswith(brand.lower() + " "):
            return brand

    return "Інші бренди"
@dp.callback_query(F.data == "catalog")
async def choose_brand(callback: CallbackQuery):
    await callback.answer()

    try:
        products = await load_catalog()
        counts = {}

        for product in products:
            brand = get_brand(product)
            counts[brand] = counts.get(brand, 0) + 1

        kb = InlineKeyboardBuilder()

        for brand in sorted(counts):
            kb.button(
                text=f"{brand} ({counts[brand]})",
                callback_data=f"brand:{brand}"
            )

        kb.adjust(2)

        kb.row(
            InlineKeyboardBuilder().button(
                text="👟 Усі кросівки",
                callback_data="brand:all"
            ).as_markup().inline_keyboard[0][0]
        )

        kb.row(
            InlineKeyboardBuilder().button(
                text="🏠 Головне меню",
                callback_data="catalog_home"
            ).as_markup().inline_keyboard[0][0]
        )

        await callback.message.answer(
            "👟 КАТАЛОГ КРОСІВОК\n\n"
            "Обери потрібний бренд:",
            reply_markup=kb.as_markup()
        )

    except Exception:
        logging.exception("Brand menu error")
        await callback.message.answer(
            "⚠️ Не вдалося завантажити каталог."
        )
@dp.callback_query(F.data.startswith("brand:"))
@dp.callback_query(F.data.startswith("page:"))
async def catalog(callback: CallbackQuery):
    from aiogram.types import InputMediaPhoto

    await callback.answer()

    try:
        products = await load_catalog()

        parts = callback.data.split(":")
        brand = parts[1]
        index = 0

        if parts[0] == "page":
            index = int(parts[2])

        if brand != "all":
            products = [
                p for p in products
                if get_brand(p) == brand
            ]

        if not products:
            await callback.message.answer(
                "Товарів не знайдено.",
                reply_markup=back_menu()
            )
            return
        index = index % len(products)
        product = products[index]

        name = product.get("name") or "Кросівки"
        price = product.get("price") or "Уточнюйте"
        sizes = ", ".join(
            str(s) for s in (product.get("sizes") or [])
        ) or "Уточнюйте"

        pictures = product.get("pictures") or []

        caption = (
            f"👟 {name}\n\n"
            f"💰 Ціна: {price} грн\n"
            f"📏 Розміри: {sizes}\n\n"
            f"📦 Товар {index + 1} із {len(products)}"
        )

        kb = InlineKeyboardBuilder()

        kb.button(
            text="⬅️ Назад",
            callback_data=f"page:{brand}:{index - 1}"
        )
        kb.button(
            text="Далі ➡️",
            callback_data=f"page:{brand}:{index + 1}"
        )
        kb.button(
            text="🏷 Обрати бренд",
            callback_data="catalog"
        )
        kb.button(
            text="🏠 Головне меню",
            callback_data="catalog_home"
        )

        kb.adjust(2, 1, 1)

        if pictures and callback.message.photo:
            await callback.message.edit_media(
                media=InputMediaPhoto(
                    media=pictures[0],
                    caption=caption
                ),
                reply_markup=kb.as_markup()
            )
        elif pictures:
            await callback.message.answer_photo(
                photo=pictures[0],
                caption=caption,
                reply_markup=kb.as_markup()
            )
        else:
            await callback.message.answer(
                caption,
                reply_markup=kb.as_markup()
            )

    except Exception:
        logging.exception("Catalog error")
        await callback.message.answer(
            "⚠️ Не вдалося завантажити каталог.",
            reply_markup=back_menu()
        )


@dp.callback_query(F.data == "catalog_home")
async def catalog_home(callback: CallbackQuery):
    await callback.answer()
    await callback.message.answer(
        "👟 SHOESSELLER\n\n"
        "Обирай, що тебе цікавить:",
        reply_markup=main_menu()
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


search_users = set()
search_results = {}


@dp.callback_query(F.data == "search")
async def search(callback: CallbackQuery):
    await callback.answer()

    search_users.add(callback.from_user.id)

    await callback.message.answer(
        "🔎 ПОШУК КРОСІВОК\n\n"
        "Введи назву моделі або бренду.\n\n"
        "Наприклад: New Balance 9060",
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

async def show_search(message, products, index=0):
    index = index % len(products)
    product = products[index]

    name = product.get("name", "")
    price = product.get("price", "")
    sizes = ", ".join(
        str(s) for s in product.get("sizes", [])
    ) or "Уточнюйте"

    pictures = product.get("pictures") or []

    caption = (
        f"👟 {name}\n\n"
        f"💰 Ціна: {price} грн\n"
        f"📏 Розміри: {sizes}\n\n"
        f"🔎 Результат {index + 1} із {len(products)}"
    )

    kb = InlineKeyboardBuilder()
    kb.button(
        text="⬅️ Назад",
        callback_data=f"searchpage:{index - 1}"
    )
    kb.button(
        text="Далі ➡️",
        callback_data=f"searchpage:{index + 1}"
    )
    kb.button(
        text="🔎 Новий пошук",
        callback_data="search"
    )
    kb.button(
        text="🏠 Головне меню",
        callback_data="catalog_home"
    )
    kb.adjust(2, 1, 1)

    if pictures:
        await message.answer_photo(
            photo=pictures[0],
            caption=caption,
            reply_markup=kb.as_markup()
        )
    else:
        await message.answer(
            caption,
            reply_markup=kb.as_markup()
        )


@dp.message(F.text, lambda m: m.from_user.id in search_users)
async def process_search(message: Message):
    user_id = message.from_user.id
    query = message.text.strip().lower()

    if not query:
        return

    try:
        products = await load_catalog()

        results = [
            p for p in products
            if all(
                word in p.get("name", "").lower()
                for word in query.split()
            )
        ]

        if not results:
            await message.answer(
                "🔎 Нічого не знайдено.\n"
                "Спробуй іншу назву моделі."
            )
            return

        search_users.discard(user_id)
        search_results[user_id] = results

        await show_search(message, results)

    except Exception:
        logging.exception("Search error")
        await message.answer(
            "⚠️ Не вдалося виконати пошук."
        )


@dp.callback_query(F.data.startswith("searchpage:"))
async def search_page(callback: CallbackQuery):
    user_id = callback.from_user.id
    products = search_results.get(user_id, [])

    if not products:
        await callback.answer(
            "Повтори пошук.",
            show_alert=True
        )
        return

    await callback.answer()

    index = int(callback.data.split(":")[1])

    await show_search(
        callback.message,
        products,
        index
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
