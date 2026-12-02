import os
import re
import asyncio
import logging
from contextlib import suppress
from urllib.parse import quote
from catalog import load_catalog
from new_products import sync_new_products

from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import Message, CallbackQuery, InputMediaPhoto
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.webhook.aiohttp_server import (
    SimpleRequestHandler,
    setup_application,
)

logging.basicConfig(level=logging.INFO)

TOKEN = os.environ["BOT_TOKEN"]
MANAGER = os.getenv("MANAGER_USERNAME", "").strip().lstrip("@")
BASE_URL = os.environ["RENDER_EXTERNAL_URL"]
SECRET = os.environ["WEBHOOK_SECRET"]
PORT = int(os.getenv("PORT", "10000"))

bot = Bot(token=TOKEN)
dp = Dispatcher()

search_users = set()
search_results = {}

new_products_cache = []
new_products_ready = False
new_products_task = None
new_products_lock = asyncio.Lock()


async def refresh_new_products():
    global new_products_cache, new_products_ready

    async with new_products_lock:
        products = await load_catalog()

        if not products:
            raise RuntimeError("Catalog is empty")

        new_products_cache = await sync_new_products(products)
        new_products_ready = True

        logging.info(
            "New products available: %s",
            len(new_products_cache)
        )

        return new_products_cache


async def new_products_worker():
    while True:
        try:
            await refresh_new_products()

        except Exception:
            logging.exception("New products sync error")

        await asyncio.sleep(300)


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

    kb.button(
        text="↩️ Головне меню",
        callback_data="catalog_home"
    )

    return kb.as_markup()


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


def size_sort_key(size):
    size = str(size)

    try:
        return (0, float(size.replace(",", ".")))
    except (ValueError, TypeError):
        return (1, size)


def get_article(product):
    description = product.get("description") or ""

    description = re.sub(
        r"<[^>]+>",
        " ",
        description
    )

    match = re.search(
        r"Артикул\s*:\s*([^\s<]+)",
        description,
        re.IGNORECASE
    )

    if match:
        return match.group(1)

    return product.get("vendor_code") or ""


def manager_button(kb, product, selected_size=None):
    if not MANAGER:
        kb.button(
            text="📩 Зв'язатися з менеджером",
            callback_data="contact"
        )
        return

    name = product.get("name") or "Кросівки"
    article = get_article(product)

    text = (
        f"Добрий день! Цікавить модель {name}.\n"
    )

    if article:
        text += f"Артикул: {article}.\n"

    if selected_size:
        text += f"Розмір: {selected_size}.\n"

    text += (
        "\nПідкажіть, будь ласка, розмірну "
        "сітку та надішліть додаткові фото."
    )

    url = f"https://t.me/{MANAGER}?text={quote(text, safe='')}"

    kb.button(
        text="📩 Написати менеджеру",
        url=url
    )


def product_caption(
    product,
    index,
    total,
    selected_size=None,
    is_search=False,
    is_new=False
):
    name = product.get("name") or "Кросівки"
    price = product.get("price") or ""
    article = get_article(product)

    available_sizes = sorted(
        product.get("sizes") or [],
        key=size_sort_key
    )

    sizes_text = ", ".join(
        str(s) for s in available_sizes
    ) or "Уточнюйте"

    caption = ""

    if is_new:
        caption += "🔥 НОВИНКА\n\n"

    caption += f"👟 {name}\n\n"

    if article:
        caption += f"🏷 Артикул: {article}\n"

    if price:
        caption += f"💰 Ціна: {price} грн\n"
    else:
        caption += "💰 Ціна: уточнюйте\n"

    caption += (
        f"📏 Доступні розміри: {sizes_text}\n"
    )

    if selected_size:
        caption += (
            f"✅ Обраний розмір: {selected_size}\n"
        )

    caption += (
        "\nℹ️ Розмірну сітку в сантиметрах "
        "та додаткові фото уточнюйте "
        "у менеджера.\n\n"
    )

    if is_search:
        caption += (
            f"🔎 Результат {index + 1} із {total}"
        )
    elif is_new:
        caption += (
            f"🔥 Новинка {index + 1} із {total}"
        )
    else:
        caption += (
            f"📦 Товар {index + 1} із {total}"
        )

    return caption


async def show_menu(message, text, keyboard):
    if message.photo:
        await message.answer(
            text,
            reply_markup=keyboard
        )
    else:
        if message.text == text and message.reply_markup == keyboard:
            return

        await message.edit_text(
            text,
            reply_markup=keyboard
        )


async def show_product(
    message,
    product,
    caption,
    keyboard,
    edit=False
):
    pictures = product.get("pictures") or []

    if pictures:
        if edit and message.photo:
            if message.caption == caption and message.reply_markup == keyboard:
                return

            await message.edit_media(
                media=InputMediaPhoto(
                    media=pictures[0],
                    caption=caption
                ),
                reply_markup=keyboard
            )
        else:
            await message.answer_photo(
                photo=pictures[0],
                caption=caption,
                reply_markup=keyboard
            )
    else:
        if edit and message.text:
            if message.text == caption and message.reply_markup == keyboard:
                return

            await message.edit_text(
                caption,
                reply_markup=keyboard
            )
        else:
            await message.answer(
                caption,
                reply_markup=keyboard
            )


@dp.message(CommandStart())
async def start(message: Message):
    search_users.discard(message.from_user.id)

    await message.answer(
        "👟 Вітаємо у SHOESSELLER!\n\n"
        "Твій стиль. Твій вибір.\n\n"
        "Обирай потрібний розділ нижче:",
        reply_markup=main_menu()
    )


@dp.callback_query(F.data == "home")
@dp.callback_query(F.data == "catalog_home")
async def home(callback: CallbackQuery):
    await callback.answer()

    search_users.discard(callback.from_user.id)

    await callback.message.answer(
        "👟 SHOESSELLER\n\n"
        "Обирай, що тебе цікавить:",
        reply_markup=main_menu()
    )


@dp.callback_query(F.data == "catalog")
async def choose_brand(callback: CallbackQuery):
    await callback.answer()

    search_users.discard(callback.from_user.id)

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

        kb.button(
            text=f"👟 Усі кросівки ({len(products)})",
            callback_data="brand:all"
        )

        kb.button(
            text="🏠 Головне меню",
            callback_data="catalog_home"
        )

        rows = [2] * (len(counts) // 2)

        if len(counts) % 2:
            rows.append(1)

        kb.adjust(*(rows + [1, 1]))

        await callback.message.answer(
            "👟 КАТАЛОГ КРОСІВОК\n\n"
            "Обери потрібний бренд:",
            reply_markup=kb.as_markup()
        )

    except Exception:
        logging.exception("Brand menu error")

        await callback.message.answer(
            "⚠️ Не вдалося завантажити каталог.",
            reply_markup=back_menu()
        )


@dp.callback_query(F.data.startswith("brand:"))
@dp.callback_query(F.data.startswith("page:"))
@dp.callback_query(F.data.startswith("sizebrand:"))
@dp.callback_query(F.data.startswith("sizepage:"))
async def catalog(callback: CallbackQuery):
    await callback.answer()

    try:
        products = await load_catalog()

        parts = callback.data.split(":")
        action = parts[0]

        selected_size = None
        index = 0

        if action in ("sizebrand", "sizepage"):
            selected_size = parts[1]
            brand = parts[2]

            if action == "sizepage":
                index = int(parts[3])

            products = [
                p for p in products
                if selected_size in p.get("sizes", [])
            ]

        else:
            brand = parts[1]

            if action == "page":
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

        caption = product_caption(
            product,
            index,
            len(products),
            selected_size=selected_size
        )

        kb = InlineKeyboardBuilder()

        if selected_size:
            kb.button(
                text="⬅️ Назад",
                callback_data=(
                    f"sizepage:{selected_size}:"
                    f"{brand}:{index - 1}"
                )
            )

            kb.button(
                text="Далі ➡️",
                callback_data=(
                    f"sizepage:{selected_size}:"
                    f"{brand}:{index + 1}"
                )
            )

            manager_button(
                kb,
                product,
                selected_size
            )

            kb.button(
                text="🏷 Обрати бренд",
                callback_data=f"size:{selected_size}"
            )

            kb.button(
                text="📏 Обрати інший розмір",
                callback_data="sizes"
            )

            kb.button(
                text="🏠 Головне меню",
                callback_data="catalog_home"
            )

            kb.adjust(2, 1, 1, 1, 1)

        else:
            kb.button(
                text="⬅️ Назад",
                callback_data=f"page:{brand}:{index - 1}"
            )

            kb.button(
                text="Далі ➡️",
                callback_data=f"page:{brand}:{index + 1}"
            )

            manager_button(kb, product)

            kb.button(
                text="🏷 Обрати бренд",
                callback_data="catalog"
            )

            kb.button(
                text="🏠 Головне меню",
                callback_data="catalog_home"
            )

            kb.adjust(2, 1, 1, 1)

        await show_product(
            callback.message,
            product,
            caption,
            kb.as_markup(),
            edit=True
        )

    except Exception:
        logging.exception("Catalog error")

        await callback.message.answer(
            "⚠️ Не вдалося завантажити каталог.",
            reply_markup=back_menu()
        )


async def show_new_products(message, index=0):
    products = new_products_cache

    if not products:
        await show_menu(
            message,
            "🔥 НОВИНКИ\n\n"
            "За останні 7 днів нових моделей "
            "поки немає.\n\n"
            "Зазирни сюди пізніше!",
            back_menu()
        )
        return

    index = index % len(products)
    product = products[index]

    caption = product_caption(
        product,
        index,
        len(products),
        is_new=True
    )

    kb = InlineKeyboardBuilder()

    kb.button(
        text="⬅️ Назад",
        callback_data=f"newpage:{index - 1}"
    )

    kb.button(
        text="Далі ➡️",
        callback_data=f"newpage:{index + 1}"
    )

    manager_button(kb, product)

    kb.button(
        text="👟 Каталог кросівок",
        callback_data="catalog"
    )

    kb.button(
        text="🏠 Головне меню",
        callback_data="catalog_home"
    )

    kb.adjust(2, 1, 1, 1)

    await show_product(
        message,
        product,
        caption,
        kb.as_markup(),
        edit=True
    )


@dp.callback_query(F.data == "new")
async def new(callback: CallbackQuery):
    await callback.answer()

    search_users.discard(callback.from_user.id)

    try:
        await refresh_new_products()

        await show_new_products(
            callback.message
        )

    except Exception:
        logging.exception("New products error")

        await callback.message.answer(
            "⚠️ Не вдалося завантажити новинки. "
            "Спробуй трохи пізніше.",
            reply_markup=back_menu()
        )


@dp.callback_query(F.data.startswith("newpage:"))
async def new_page(callback: CallbackQuery):
    await callback.answer()

    try:
        if not new_products_ready:
            await refresh_new_products()

        index = int(
            callback.data.split(":")[1]
        )

        await show_new_products(
            callback.message,
            index
        )

    except Exception:
        logging.exception("New products page error")

        await callback.message.answer(
            "⚠️ Не вдалося завантажити товар.",
            reply_markup=back_menu()
        )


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

    search_users.discard(callback.from_user.id)

    try:
        products = await load_catalog()
        available_sizes = set()

        for product in products:
            for size in product.get("sizes", []):
                available_sizes.add(size)

        available_sizes = sorted(
            available_sizes,
            key=size_sort_key
        )

        kb = InlineKeyboardBuilder()

        for size in available_sizes:
            kb.button(
                text=size,
                callback_data=f"size:{size}"
            )

        kb.button(
            text="🏠 Головне меню",
            callback_data="catalog_home"
        )

        rows = [4] * (len(available_sizes) // 4)

        if len(available_sizes) % 4:
            rows.append(len(available_sizes) % 4)

        kb.adjust(*(rows + [1]))

        await show_menu(
            callback.message,
            "📏 ОБЕРИ СВІЙ РОЗМІР\n\n"
            "Показані лише доступні розміри.",
            kb.as_markup()
        )

    except Exception:
        logging.exception("Sizes menu error")

        await callback.message.answer(
            "⚠️ Не вдалося завантажити розміри.",
            reply_markup=back_menu()
        )


@dp.callback_query(F.data.startswith("size:"))
async def size_brands(callback: CallbackQuery):
    await callback.answer()

    try:
        size = callback.data.split(":", 1)[1]

        products = await load_catalog()

        products = [
            p for p in products
            if size in p.get("sizes", [])
        ]

        counts = {}

        for product in products:
            brand = get_brand(product)
            counts[brand] = counts.get(brand, 0) + 1

        kb = InlineKeyboardBuilder()

        for brand in sorted(counts):
            kb.button(
                text=f"{brand} ({counts[brand]})",
                callback_data=f"sizebrand:{size}:{brand}"
            )

        kb.button(
            text=f"👟 Усі кросівки ({len(products)})",
            callback_data=f"sizebrand:{size}:all"
        )

        kb.button(
            text="📏 Обрати інший розмір",
            callback_data="sizes"
        )

        kb.button(
            text="🏠 Головне меню",
            callback_data="catalog_home"
        )

        rows = [2] * (len(counts) // 2)

        if len(counts) % 2:
            rows.append(1)

        kb.adjust(*(rows + [1, 1, 1]))

        await show_menu(
            callback.message,
            f"👟 РОЗМІР {size}\n\n"
            f"Знайдено моделей: {len(products)}\n\n"
            "Обери потрібний бренд:",
            kb.as_markup()
        )

    except Exception:
        logging.exception("Size brands error")

        await callback.message.answer(
            "⚠️ Не вдалося завантажити товари.",
            reply_markup=back_menu()
        )


@dp.callback_query(F.data == "contact")
async def contact(callback: CallbackQuery):
    await callback.answer()

    search_users.discard(callback.from_user.id)

    kb = InlineKeyboardBuilder()

    if MANAGER:
        kb.button(
            text="📩 Написати менеджеру",
            url=f"https://t.me/{MANAGER}"
        )

    kb.button(
        text="↩️ Головне меню",
        callback_data="catalog_home"
    )

    kb.adjust(1)

    await show_menu(
        callback.message,
        "📩 ЗВ'ЯЗОК З МЕНЕДЖЕРОМ\n\n"
        "Маєш питання щодо моделі, розміру "
        "або замовлення? Напиши нам!",
        kb.as_markup()
    )


async def show_search(
    message,
    products,
    index=0,
    edit=False
):
    index = index % len(products)
    product = products[index]

    caption = product_caption(
        product,
        index,
        len(products),
        is_search=True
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

    manager_button(kb, product)

    kb.button(
        text="🔎 Новий пошук",
        callback_data="search"
    )

    kb.button(
        text="🏠 Головне меню",
        callback_data="catalog_home"
    )

    kb.adjust(2, 1, 1, 1)

    await show_product(
        message,
        product,
        caption,
        kb.as_markup(),
        edit=edit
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
                word in (
                    p.get("name", "") + " " + get_article(p)
                ).lower()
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

    try:
        index = int(callback.data.split(":")[1])

        await show_search(
            callback.message,
            products,
            index,
            edit=True
        )

    except Exception:
        logging.exception("Search page error")

        await callback.message.answer(
            "⚠️ Не вдалося завантажити товар.",
            reply_markup=back_menu()
        )


@dp.message()
async def unknown(message: Message):
    await message.answer(
        "Скористайся кнопками меню SHOESSELLER 👟",
        reply_markup=main_menu()
    )


async def on_startup(bot: Bot):
    global new_products_task

    await bot.set_webhook(
        url=f"{BASE_URL.rstrip('/')}/webhook",
        secret_token=SECRET,
        allowed_updates=dp.resolve_used_update_types()
    )

    new_products_task = asyncio.create_task(
        new_products_worker()
    )


async def on_shutdown():
    if new_products_task is not None:
        new_products_task.cancel()

        with suppress(asyncio.CancelledError):
            await new_products_task


async def health(request):
    return web.Response(
        text="SHOESSELLER BOT is online"
    )


def main():
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)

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
