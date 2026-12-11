import os
import re
import asyncio
import logging
import hashlib

from contextlib import suppress
from urllib.parse import quote

from catalog import load_catalog
from new_products import sync_new_products, product_key
from checkout import router as checkout_router, order_button
from my_orders import router as my_orders_router
from user_middleware import UserMiddleware
from admin_panel import router as admin_panel_router, open_admin
from admin_search import find_order, find_user
from subscriptions import router as subscriptions_router
from broadcast_builder import receive_broadcast, is_broadcast_reply
from broadcast_editor import receive_edit, is_edit_reply
from broadcast_recovery import recovery_loop
from np_tracking import tracking_loop
from np_notifications import notifications_loop
from np_auto_complete import auto_complete_loop
from np_return_tracking import return_tracking_loop
from np_return_notifications import return_notifications_loop
from admin_payment import payment_command
from aiogram.filters import Command
from loyalty_cabinet import router as loyalty_router, open_cabinet

from favorites import (
    get_favorites,
    is_favorite,
    add_favorite,
    remove_favorite,
)

from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    Message, CallbackQuery, InputMediaPhoto, WebAppInfo, MenuButtonWebApp,
)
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
MINI_APP_URL = "https://shoesseller-mini-app.onrender.com"

bot = Bot(token=TOKEN)
dp = Dispatcher()
dp.include_router(checkout_router)
dp.include_router(my_orders_router)
dp.include_router(admin_panel_router)
dp.include_router(subscriptions_router)
dp.include_router(loyalty_router)

from admin_promocodes import create_command
dp.message.register(create_command, Command("promo"))
from nova_poshta_test import np_test
dp.message.register(np_test, Command("nptest"))
from admin_np import router as np_admin_router, ttn_command
dp.include_router(np_admin_router)
dp.message.register(ttn_command, Command("ttn"))
dp.message.register(payment_command, Command("payorder"))
dp.message.register(open_admin, Command("admin"))
dp.message.register(find_order, Command("findorder"))
dp.message.register(find_user, Command("finduser"))

# Dispatcher handlers run before child routers. Register Smart Store commands
# before the generic message fallback so CRM commands and photo captions reach
# the existing admin-only handler. Authorization remains in that handler.
from admin_smart_store import COMMANDS as smart_store_commands, command as smart_store_command
dp.message.register(smart_store_command, Command(*smart_store_commands))
dp.message.register(smart_store_command, F.photo, F.caption.startswith("/ssphoto"))
from admin_smart_marketing import COMMANDS as marketing_commands, command as marketing_command
dp.message.register(marketing_command, Command(*marketing_commands))
dp.message.register(receive_broadcast, is_broadcast_reply)
dp.message.register(receive_edit, is_edit_reply)

user_middleware = UserMiddleware()

dp.message.outer_middleware(user_middleware)
dp.callback_query.outer_middleware(user_middleware)

search_users = set()
search_results = {}

new_products_cache = []
new_products_ready = False
new_products_task = None
broadcast_recovery_task = None
np_tracking_task = None
np_notifications_task = None
np_auto_complete_task = None
np_return_tasks = []
marketing_task = None
reports_task = None
new_products_lock = asyncio.Lock()


async def safe_answer(callback, text=None, show_alert=False):
    try:
        await callback.answer(
            text=text,
            show_alert=show_alert
        )

    except TelegramBadRequest as error:
        if "query is too old" not in str(error).lower():
            raise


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


def mini_app_enabled():
    return os.getenv("MINI_APP_API_ENABLED", "0") == "1"


def welcome_text(private=True):
    lines = [
        "🖤 Вітаємо у SHOESSELLER!",
        "",
        "Твій стиль. Твій вибір. Твої правила.",
        "",
        "👟 Тисячі моделей кросівок",
        "🔄 Актуальні ціни та наявність",
    ]
    if os.getenv("LOYALTY_PUBLIC_ENABLED", "0") == "1":
        lines.append("💎 Отримуй кешбек за покупки")
    if os.getenv("REFERRAL_PUBLIC_ENABLED", "0") == "1":
        lines.append("🎁 По 50 ₴ тобі та другу після його першого виконаного замовлення за умовами програми")
    lines.extend([
        "📦 Доставка Новою поштою",
        "",
        "Відкривай магазин та обирай свою пару!"
        if private and mini_app_enabled() else "Обирай потрібний розділ нижче!",
    ])
    return "\n".join(lines)


def main_menu(private=False):
    kb = InlineKeyboardBuilder()
    show_app = private and mini_app_enabled()
    if show_app:
        kb.button(
            text="🛍 Відкрити магазин",
            web_app=WebAppInfo(url=MINI_APP_URL),
        )
    for text, callback_data in (
        ("👟 Каталог", "catalog"),
        ("🔥 Новинки", "new"),
        ("🔎 Знайти модель", "search"),
        ("📏 Розміри", "sizes"),
        ("❤️ Обране", "favorites"),
        ("📦 Мої замовлення", "my_orders"),
        ("💎 Мої бонуси", "lc:open"),
        ("🔔 Сповіщення", "sub:menu"),
        ("📩 Зв'язатися з менеджером", "contact"),
    ):
        kb.button(text=text, callback_data=callback_data)
    if show_app:
        kb.adjust(1, 2, 2, 2, 2, 1)
    else:
        kb.adjust(2, 2, 2, 2, 1)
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


def short_key(key):
    return hashlib.sha256(
        str(key).encode("utf-8")
    ).hexdigest()[:32]


def manager_button(kb, product, selected_size=None):
    order_button(kb, product)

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


async def favorite_button(kb, user_id, product):
    key = short_key(product_key(product))

    try:
        saved = await is_favorite(
            user_id,
            product
        )

        if saved:
            kb.button(
                text="❤️ Видалити з обраного",
                callback_data=f"favremove:{key}"
            )
        else:
            kb.button(
                text="🤍 Додати в обране",
                callback_data=f"favadd:{key}"
            )

    except Exception:
        logging.exception("Favorite button error")

        kb.button(
            text="🤍 Додати в обране",
            callback_data=f"favadd:{key}"
        )


def product_caption(
    product,
    index,
    total,
    selected_size=None,
    is_search=False,
    is_new=False,
    is_saved=False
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

    if is_saved:
        caption += "❤️ ОБРАНЕ\n\n"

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

    elif is_saved:
        caption += (
            f"❤️ Обране {index + 1} із {total}"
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


@dp.message(CommandStart(), F.chat.type == "private")
async def start(message: Message, state: FSMContext):
    await state.clear()
    search_users.discard(message.from_user.id)

    await message.answer(
        welcome_text(),
        reply_markup=main_menu(private=True)
    )


@dp.callback_query(F.data == "home")
@dp.callback_query(F.data == "catalog_home")
async def home(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await safe_answer(callback)

    search_users.discard(callback.from_user.id)

    await callback.message.answer(
        "👟 SHOESSELLER\n\n"
        "Обирай, що тебе цікавить:",
        reply_markup=main_menu(private=callback.message.chat.type == "private")
    )


@dp.callback_query(F.data == "lc:open")
async def loyalty_entry(callback: CallbackQuery, state: FSMContext):
    if callback.message and callback.message.chat.type == "private" and callback.message.chat.id == callback.from_user.id:
        search_users.discard(callback.from_user.id)
    await open_cabinet(callback, state)


@dp.callback_query(F.data == "catalog")
async def choose_brand(callback: CallbackQuery):
    await safe_answer(callback)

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
    await safe_answer(callback)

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

            await favorite_button(
                kb,
                callback.from_user.id,
                product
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

            kb.adjust(2, 1, 1, 1, 1, 1)

        else:
            kb.button(
                text="⬅️ Назад",
                callback_data=f"page:{brand}:{index - 1}"
            )

            kb.button(
                text="Далі ➡️",
                callback_data=f"page:{brand}:{index + 1}"
            )

            await favorite_button(
                kb,
                callback.from_user.id,
                product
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

            kb.adjust(2, 1, 1, 1, 1)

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


async def show_new_products(message, user_id, index=0):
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

    await favorite_button(
        kb,
        user_id,
        product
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

    kb.adjust(2, 1, 1, 1, 1)

    await show_product(
        message,
        product,
        caption,
        kb.as_markup(),
        edit=True
    )


@dp.callback_query(F.data == "new")
async def new(callback: CallbackQuery):
    await safe_answer(callback)

    search_users.discard(callback.from_user.id)

    try:
        await refresh_new_products()

        await show_new_products(
            callback.message,
            callback.from_user.id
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
    await safe_answer(callback)

    try:
        if not new_products_ready:
            await refresh_new_products()

        index = int(
            callback.data.split(":")[1]
        )

        await show_new_products(
            callback.message,
            callback.from_user.id,
            index
        )

    except Exception:
        logging.exception("New products page error")

        await callback.message.answer(
            "⚠️ Не вдалося завантажити товар.",
            reply_markup=back_menu()
        )


async def show_favorites(message, user_id, index=0):
    saved = await get_favorites(user_id)

    if not saved:
        kb = InlineKeyboardBuilder()

        kb.button(
            text="👟 Перейти до каталогу",
            callback_data="catalog"
        )

        kb.button(
            text="🏠 Головне меню",
            callback_data="catalog_home"
        )

        kb.adjust(1)

        await show_menu(
            message,
            "❤️ ОБРАНЕ\n\n"
            "Тут поки немає збережених моделей.\n\n"
            "Додавай улюблені кросівки "
            "натискаючи 🤍 у картці товару.",
            kb.as_markup()
        )

        return

    products = await load_catalog()

    catalog_map = {
        product_key(p): p
        for p in products
    }

    index = index % len(saved)

    row = saved[index]
    key = row["product_key"]
    product = catalog_map.get(key)

    kb = InlineKeyboardBuilder()

    kb.button(
        text="⬅️ Назад",
        callback_data=f"favpage:{index - 1}"
    )

    kb.button(
        text="Далі ➡️",
        callback_data=f"favpage:{index + 1}"
    )

    kb.button(
        text="❤️ Видалити з обраного",
        callback_data=(
            f"favdelete:{short_key(key)}:{index}"
        )
    )

    if product:
        manager_button(kb, product)

    kb.button(
        text="👟 Каталог кросівок",
        callback_data="catalog"
    )

    kb.button(
        text="🏠 Головне меню",
        callback_data="catalog_home"
    )

    kb.adjust(2, 1)

    if not product:
        await show_menu(
            message,
            "❤️ ОБРАНЕ\n\n"
            f"👟 {row['product_name']}\n\n"
            "❌ Наразі немає в наявності.\n\n"
            "Модель залишиться в обраному.\n\n"
            f"❤️ Обране {index + 1} із {len(saved)}",
            kb.as_markup()
        )

        return

    caption = product_caption(
        product,
        index,
        len(saved),
        is_saved=True
    )

    await show_product(
        message,
        product,
        caption,
        kb.as_markup(),
        edit=True
    )


@dp.callback_query(F.data == "favorites")
async def favorites_menu(callback: CallbackQuery):
    await safe_answer(callback)

    search_users.discard(callback.from_user.id)

    try:
        await show_favorites(
            callback.message,
            callback.from_user.id
        )

    except Exception:
        logging.exception("Favorites menu error")

        await callback.message.answer(
            "⚠️ Не вдалося завантажити обране.",
            reply_markup=back_menu()
        )


@dp.callback_query(F.data.startswith("favpage:"))
async def favorites_page(callback: CallbackQuery):
    await safe_answer(callback)

    try:
        index = int(
            callback.data.split(":")[1]
        )

        await show_favorites(
            callback.message,
            callback.from_user.id,
            index
        )

    except Exception:
        logging.exception("Favorites page error")

        await callback.message.answer(
            "⚠️ Не вдалося завантажити обране.",
            reply_markup=back_menu()
        )


async def update_favorite_keyboard(
    message,
    key,
    saved
):
    if not message.reply_markup:
        return

    keyboard = type(message.reply_markup).model_validate(
        message.reply_markup.model_dump()
)
    

    changed = False

    for row in keyboard.inline_keyboard:
        for button in row:
            if button.callback_data in (
                f"favadd:{key}",
                f"favremove:{key}"
            ):
                if saved:
                    new_text = "❤️ Видалити з обраного"
                    new_data = f"favremove:{key}"
                else:
                    new_text = "🤍 Додати в обране"
                    new_data = f"favadd:{key}"

                if (
                    button.text != new_text
                    or button.callback_data != new_data
                ):
                    button.text = new_text
                    button.callback_data = new_data
                    changed = True

    if changed:
        await message.edit_reply_markup(
            reply_markup=keyboard
        )


@dp.callback_query(F.data.startswith("favadd:"))
async def favorite_add(callback: CallbackQuery):
    await safe_answer(callback)

    user_id = callback.from_user.id
    key = callback.data.split(":", 1)[1]

    try:
        products = await load_catalog()

        product = next(
            (
                p for p in products
                if short_key(product_key(p)) == key
            ),
            None
        )

        if not product:
            await callback.message.answer(
                "⚠️ Цієї моделі наразі "
                "немає в наявності."
            )
            return

        await add_favorite(
            user_id,
            product
        )

        await update_favorite_keyboard(
            callback.message,
            key,
            True
        )

    except Exception:
        logging.exception("Favorite add error")

        await callback.message.answer(
            "⚠️ Не вдалося додати модель "
            "в обране. Спробуй ще раз."
        )


@dp.callback_query(F.data.startswith("favremove:"))
async def favorite_remove(callback: CallbackQuery):
    await safe_answer(callback)

    user_id = callback.from_user.id
    key = callback.data.split(":", 1)[1]

    try:
        saved = await get_favorites(user_id)

        row = next(
            (
                item for item in saved
                if short_key(item["product_key"]) == key
            ),
            None
        )

        if row:
            await remove_favorite(
                user_id,
                row["product_key"]
            )

        await update_favorite_keyboard(
            callback.message,
            key,
            False
        )

    except Exception:
        logging.exception("Favorite remove error")

        await callback.message.answer(
            "⚠️ Не вдалося видалити модель."
        )


@dp.callback_query(F.data.startswith("favdelete:"))
async def favorite_delete(callback: CallbackQuery):
    await safe_answer(callback)

    user_id = callback.from_user.id

    try:
        _, key, index = callback.data.split(":")
        index = int(index)

        saved = await get_favorites(user_id)

        row = next(
            (
                item for item in saved
                if short_key(item["product_key"]) == key
            ),
            None
        )

        if row:
            await remove_favorite(
                user_id,
                row["product_key"]
            )

        await show_favorites(
            callback.message,
            user_id,
            index
        )

    except Exception:
        logging.exception("Favorite delete error")

        await callback.message.answer(
            "⚠️ Не вдалося оновити обране.",
            reply_markup=back_menu()
        )


@dp.callback_query(F.data == "search")
async def search(callback: CallbackQuery):
    await safe_answer(callback)

    search_users.add(callback.from_user.id)

    await callback.message.answer(
        "🔎 ПОШУК КРОСІВОК\n\n"
        "Введи назву моделі або бренду.\n\n"
        "Наприклад: New Balance 9060",
        reply_markup=back_menu()
    )


@dp.callback_query(F.data == "sizes")
async def sizes(callback: CallbackQuery):
    await safe_answer(callback)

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
    await safe_answer(callback)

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
    await safe_answer(callback)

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
    user_id,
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

    await favorite_button(
        kb,
        user_id,
        product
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

    kb.adjust(2, 1, 1, 1, 1)

    await show_product(
        message,
        product,
        caption,
        kb.as_markup(),
        edit=edit
    )


@dp.message(StateFilter(None), F.text, ~F.text.startswith("/"), lambda m: m.from_user.id in search_users)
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

        await show_search(
            message,
            results,
            user_id
        )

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
        await safe_answer(
            callback,
            "Повтори пошук.",
            show_alert=True
        )
        return

    await safe_answer(callback)

    try:
        index = int(callback.data.split(":")[1])

        await show_search(
            callback.message,
            products,
            user_id,
            index,
            edit=True
        )

    except Exception:
        logging.exception("Search page error")

        await callback.message.answer(
            "⚠️ Не вдалося завантажити товар.",
            reply_markup=back_menu()
        )


@dp.message(StateFilter(None), ~F.text.startswith("/cancel"))
async def unknown(message: Message):
    await message.answer(
        "Скористайся кнопками меню SHOESSELLER 👟",
        reply_markup=main_menu(private=message.chat.type == "private")
    )


async def on_startup(bot: Bot):
    global new_products_task, broadcast_recovery_task, np_tracking_task, np_notifications_task, np_auto_complete_task, np_return_tasks, marketing_task, reports_task

    await bot.set_webhook(
        url=f"{BASE_URL.rstrip('/')}/webhook",
        secret_token=SECRET,
        allowed_updates=dp.resolve_used_update_types()
    )

    if mini_app_enabled():
        try:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(
                    text="🛍 Магазин",
                    web_app=WebAppInfo(url=MINI_APP_URL),
                ),
                request_timeout=10,
            )
            logging.info("SHOESSELLER menu button configured")
        except Exception:
            logging.warning("Could not configure default Mini App menu button", exc_info=True)

    new_products_task = asyncio.create_task(
        new_products_worker()
    )

    broadcast_recovery_task = asyncio.create_task(
        recovery_loop(bot)
    )
    from admin_reports import worker as reports_worker
    reports_task = asyncio.create_task(reports_worker(bot))
    if os.getenv("SMART_MARKETING_ENABLED", "0") == "1":
        from smart_marketing import worker
        marketing_task = asyncio.create_task(worker(bot, get_brand))
    if os.getenv("NP_TRACKING_ENABLED", "0") == "1":
        np_tracking_task = asyncio.create_task(tracking_loop())
    if os.getenv("NP_NOTIFICATIONS_ENABLED", "0") == "1":
        np_notifications_task = asyncio.create_task(notifications_loop(bot))
    if os.getenv("NP_AUTO_COMPLETE_ENABLED", "0") == "1":
        np_auto_complete_task = asyncio.create_task(auto_complete_loop(bot))

    if os.getenv("NP_RETURN_TRACKING_ENABLED", "0") == "1":
        np_return_tasks.append(asyncio.create_task(return_tracking_loop()))
    if os.getenv("NP_RETURN_NOTIFICATIONS_ENABLED", "0") == "1":
        np_return_tasks.append(asyncio.create_task(return_notifications_loop(bot)))


async def on_shutdown():
    global new_products_task, broadcast_recovery_task, np_tracking_task, np_notifications_task, np_auto_complete_task, np_return_tasks, marketing_task, reports_task

    tasks = [
        task for task in (
            new_products_task,
            broadcast_recovery_task,
            np_tracking_task,
            np_notifications_task,
            np_auto_complete_task,
            marketing_task,
            reports_task,
            *np_return_tasks
        )
        if task is not None
    ]

    for task in tasks:
        task.cancel()

    for task in tasks:
        with suppress(asyncio.CancelledError):
            await task

    new_products_task = None
    broadcast_recovery_task = None
    np_tracking_task = None
    np_notifications_task = None
    np_auto_complete_task = None
    np_return_tasks = []
    marketing_task = None
    reports_task = None


async def health(request):
    return web.Response(
        text="SHOESSELLER BOT is online"
    )


def main():
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)

    app = web.Application()
    app.router.add_get("/", health)

    from admin_mini_app import setup_admin_app
    setup_admin_app(app, TOKEN, BASE_URL, bot, get_brand)

    if os.getenv("MINI_APP_API_ENABLED", "0") == "1":
        from mini_app_api import setup_mini_app_api
        setup_mini_app_api(app, TOKEN, get_brand, bot)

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
