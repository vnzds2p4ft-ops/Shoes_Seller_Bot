
import os
import re
import logging
import hashlib
import secrets

from decimal import Decimal, InvalidOperation

from aiogram import Router, F
from aiogram.types import Message, CallbackQuery
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.exceptions import TelegramBadRequest

from nova_poshta import cities, warehouses, NPUnavailable
from catalog import load_catalog
from new_products import product_key
from orders import create_order, save_admin_messages, create_financial_order
from loyalty import _rpc, get_loyalty_account, get_personal_discount

from order_admin import (
    router as admin_router,
    admin_keyboard,
    sync_admin_messages
)


router = Router()
router.include_router(admin_router)

ADMIN_IDS = list(dict.fromkeys(
    int(value.strip())
    for value in os.getenv("ADMIN_IDS", "").split(",")
    if value.strip().isdigit()
))

processing_users = set()


class Checkout(StatesGroup):
    size = State()
    name = State()
    phone = State()
    city = State()
    warehouse = State()
    np_city_pick = State()
    np_kind = State()
    np_warehouse_pick = State()
    np_fallback = State()
    payment = State()
    promo = State()
    bonus = State()
    confirm = State()


def short_key(key):
    return hashlib.sha256(
        str(key).encode("utf-8")
    ).hexdigest()[:32]


def get_article(product):
    description = re.sub(
        r"<[^>]+>",
        " ",
        product.get("description") or ""
    )

    match = re.search(
        r"Артикул\s*:\s*([^\s<]+)",
        description,
        re.IGNORECASE
    )

    if match:
        return match.group(1)

    return product.get("vendor_code") or ""


def get_price(product):
    price = str(
        product.get("price") or ""
    ).replace(" ", "").replace(",", ".")

    try:
        value = Decimal(price)

        if value.is_finite() and value > 0:
            return value

    except InvalidOperation:
        pass

    return None


def order_button(kb, product):
    key = short_key(product_key(product))

    kb.button(
        text="🛒 Замовити",
        callback_data=f"order:{key}"
    )


def cancel_keyboard():
    kb = InlineKeyboardBuilder()

    kb.button(
        text="❌ Скасувати замовлення",
        callback_data="checkout_cancel"
    )

    return kb.as_markup()


def home_keyboard():
    kb = InlineKeyboardBuilder()

    kb.button(
        text="🏠 Головне меню",
        callback_data="catalog_home"
    )

    return kb.as_markup()


async def safe_answer(callback):
    try:
        await callback.answer()

    except TelegramBadRequest as error:
        if "query is too old" not in str(error).lower():
            raise


async def find_product(key):
    products = await load_catalog()

    matches = [
        p for p in products
        if short_key(product_key(p)) == key
    ]

    if len(matches) != 1:
        return None

    return matches[0]


def order_summary(data):
    return (
        f"👟 {data['product_name']}\n"
        f"🏷 Артикул: {data['article'] or '—'}\n"
        f"📏 Розмір: {data['size']}\n"
        + financial_text(data) + "\n\n"
        + f"👤 Отримувач: {data['customer_name']}\n"
        f"📱 Телефон: {data['phone']}\n"
        f"🏙 Місто: {data['city']}\n"
        f"📦 Нова пошта: {data['warehouse']}\n"
        f"💳 Оплата: {data['payment_method']}"
    )


@router.callback_query(F.data.startswith("order:"))
async def begin_order(
    callback: CallbackQuery,
    state: FSMContext
):
    if not callback.message or callback.message.chat.type != "private" or callback.message.chat.id != callback.from_user.id:
        await callback.answer("Оформлення доступне в особистому чаті.", show_alert=True)
        return
    await safe_answer(callback)

    if callback.from_user.id in processing_users:
        return

    try:
        key = callback.data.split(":", 1)[1]
        product = await find_product(key)

        if not product:
            await callback.message.answer(
                "⚠️ Модель наразі недоступна."
            )
            return

        sizes = list(dict.fromkeys(
            str(size)
            for size in product.get("sizes", [])
        ))

        price = get_price(product)

        if not sizes or price is None:
            await callback.message.answer(
                "⚠️ Уточни наявність та ціну "
                "у менеджера."
            )
            return

        pictures = product.get("pictures") or []
        session = secrets.token_hex(16)

        await state.clear()

        await state.set_data({
            "key": key,
            "session": session,
            "product_key": str(product_key(product)),
            "product_name": product.get("name") or "Кросівки",
            "article": get_article(product),
            "price": str(price),
            "photo_url": pictures[0] if pictures else "",
            "sizes": sizes
        })

        await state.set_state(Checkout.size)

        kb = InlineKeyboardBuilder()

        for index, size in enumerate(sizes):
            kb.button(
                text=size,
                callback_data=f"os:{session}:{index}"
            )

        kb.adjust(4)

        kb.row(
            *cancel_keyboard().inline_keyboard[0]
        )

        await callback.message.answer(
            "🛒 ОФОРМЛЕННЯ ЗАМОВЛЕННЯ\n\n"
            f"👟 {product['name']}\n"
            f"💰 {price} грн\n\n"
            "📏 Обери свій розмір:",
            reply_markup=kb.as_markup()
        )

    except Exception:
        logging.error("Checkout start error")

        await callback.message.answer(
            "⚠️ Не вдалося розпочати замовлення."
        )


@router.callback_query(
    Checkout.size,
    F.data.startswith("os:")
)
async def choose_size(
    callback: CallbackQuery,
    state: FSMContext
):
    await safe_answer(callback)

    data = await state.get_data()
    _, session, index = callback.data.split(":")

    if session != data.get("session"):
        return

    index = int(index)

    if not 0 <= index < len(data["sizes"]):
        return

    size = data["sizes"][index]

    await state.update_data(size=size)
    await state.set_state(Checkout.name)

    await callback.message.answer(
        f"✅ Обраний розмір: {size}\n\n"
        "👤 Вкажи ім'я та прізвище отримувача:",
        reply_markup=cancel_keyboard()
    )


@router.message(Checkout.name, F.text)
async def customer_name(
    message: Message,
    state: FSMContext
):
    value = message.text.strip()

    if not 3 <= len(value) <= 80 or len(value.split()) < 2:
        await message.answer(
            "Вкажи ім'я та прізвище отримувача."
        )
        return

    await state.update_data(customer_name=value)
    await state.set_state(Checkout.phone)

    await message.answer(
        "📱 Вкажи номер телефону:\n\n"
        "Наприклад: +380991234567",
        reply_markup=cancel_keyboard()
    )


@router.message(Checkout.phone, F.text)
async def customer_phone(
    message: Message,
    state: FSMContext
):
    phone = re.sub(
        r"[\s()\-]",
        "",
        message.text
    )

    if re.fullmatch(r"0\d{9}", phone):
        phone = "+38" + phone

    elif re.fullmatch(r"380\d{9}", phone):
        phone = "+" + phone

    if not re.fullmatch(r"\+380\d{9}", phone):
        await message.answer(
            "⚠️ Некоректний номер телефону.\n"
            "Спробуй ще раз: +380991234567"
        )
        return

    await state.update_data(phone=phone)
    await state.set_state(Checkout.city)

    await message.answer(
        "🏙 Вкажи місто доставки:",
        reply_markup=cancel_keyboard()
    )


def np_enabled(user_id):
    return os.getenv("NP_CHECKOUT_PUBLIC_ENABLED", "0") == "1" or user_id in ADMIN_IDS


def np_keyboard(data, options):
    kb = InlineKeyboardBuilder()
    for text, action in options:
        kb.button(text=text[:100], callback_data=f"np:{data['session']}:{data['np_token']}:{action}")
    kb.adjust(1)
    kb.row(*cancel_keyboard().inline_keyboard[0])
    return kb.as_markup()


async def np_screen(message, state, target, text, options, **updates):
    await state.update_data(np_token=secrets.token_hex(4), **updates)
    await state.set_state(target)
    await message.answer(text, reply_markup=np_keyboard(await state.get_data(), options))


async def np_failure(message, state, stage):
    await np_screen(message, state, Checkout.np_fallback,
        "⚠️ Нова пошта тимчасово недоступна. Спробуй ще раз або введи адресу вручну.",
        [("🔄 Повторити пошук", "retry"), ("✍️ Ввести вручну", "manual")], np_failed_stage=stage)


async def np_city_search(message, state, query, page=1):
    try:
        rows = await cities(query, page)
    except NPUnavailable:
        await np_failure(message, state, "city")
        return
    options = [(r['name'], str(i)) for i,r in enumerate(rows)]
    if page > 1:
        options.append(("⬅️ Попередня сторінка", "prev"))
    if len(rows) == 10:
        options.append(("Наступна сторінка ➡️", "next"))
    options.append(("🔎 Інший населений пункт", "search"))
    await np_screen(message, state, Checkout.np_city_pick,
        "🏙 Обери населений пункт:" if rows else "Нічого не знайдено. Спробуй іншу назву.",
        options, np_rows=rows, np_query=query, np_page=page)


@router.message(Checkout.city, F.text, ~F.text.startswith("/"))
async def customer_city(message, state):
    if message.chat.type != "private" or message.chat.id != message.from_user.id:
        return
    city = message.text.strip()
    if not 2 <= len(city) <= 100:
        await message.answer("Вкажи назву населеного пункту.")
        return
    data = await state.get_data()
    if np_enabled(message.from_user.id) and not data.get("np_manual"):
        await np_city_search(message, state, city)
        return
    await state.update_data(city=city, np_city_ref=None, np_warehouse_ref=None, np_manual=True)
    await state.set_state(Checkout.warehouse)
    await message.answer("📦 Вкажи номер відділення або поштомата Нової пошти:", reply_markup=cancel_keyboard())


@router.callback_query(F.data.startswith("np:"))
async def np_choice(callback, state):
    if not callback.message or callback.message.chat.type != "private" or callback.message.chat.id != callback.from_user.id:
        return
    await safe_answer(callback)
    data = await state.get_data()
    parts = callback.data.split(":")
    if len(parts) != 4 or parts[1:3] != [data.get("session"), data.get("np_token")]:
        return
    current = await state.get_state()
    action = parts[3]
    message = callback.message
    if current == Checkout.np_fallback.state:
        if action not in ("retry", "manual"):
            return
        manual = action == "manual"
        await state.update_data(np_manual=manual, np_city_ref=None, np_warehouse_ref=None, np_token=None)
        await state.set_state(Checkout.city)
        await message.answer("🏙 Вкажи назву населеного пункту:", reply_markup=cancel_keyboard())
    elif current == Checkout.np_city_pick.state:
        if action == "search":
            await state.set_state(Checkout.city)
            await message.answer("🏙 Введи назву населеного пункту:", reply_markup=cancel_keyboard())
        elif action in ("prev", "next"):
            await np_city_search(message, state, data['np_query'], max(1,data['np_page'] + (1 if action == 'next' else -1)))
        elif action.isascii() and action.isdigit() and int(action) < len(data['np_rows']):
            row = data['np_rows'][int(action)]
            await np_screen(message, state, Checkout.np_kind, "📦 Обери спосіб доставки:",
                [("🏤 Відділення", "branch"), ("📦 Поштомат", "locker"), ("⬅️ Інше місто", "search")], city=row['name'], np_city_ref=row['ref'], np_warehouse_ref=None)
    elif current == Checkout.np_kind.state:
        if action == "search":
            await state.set_state(Checkout.city)
            await message.answer("🏙 Введи назву населеного пункту:", reply_markup=cancel_keyboard())
        elif action in ("branch", "locker"):
            await state.update_data(np_kind=action)
            await state.set_state(Checkout.warehouse)
            await message.answer("🔎 Введи номер відділення або поштомата (лише цифри):", reply_markup=cancel_keyboard())
    elif current == Checkout.np_warehouse_pick.state:
        if action == "search":
            await np_screen(message, state, Checkout.np_kind, "📦 Обери спосіб доставки:", [("🏤 Відділення", "branch"), ("📦 Поштомат", "locker"), ("⬅️ Інше місто", "search")])
        elif action.isascii() and action.isdigit() and int(action) < len(data['np_rows']):
            row = data['np_rows'][int(action)]
            await state.update_data(warehouse=row['name'], np_warehouse_ref=row['ref'])
            await payment_prompt(message, state)


@router.message(Checkout.warehouse, F.text, ~F.text.startswith("/"))
async def customer_warehouse(message, state):
    if message.chat.type != "private" or message.chat.id != message.from_user.id:
        return
    warehouse = message.text.strip()
    data = await state.get_data()
    if data.get('np_city_ref') and not data.get('np_manual'):
        if not re.fullmatch(r"[0-9]{1,8}", warehouse):
            await message.answer("Введи лише номер пункту видачі.")
            return
        try:
            rows = await warehouses(data['np_city_ref'], str(int(warehouse)), data['np_kind'])
        except NPUnavailable:
            await np_failure(message, state, "warehouse")
            return
        await np_screen(message, state, Checkout.np_warehouse_pick,
            "📦 Підтвердь пункт видачі:" if rows else "Пункт видачі не знайдено. Перевір номер і тип доставки.",
            [(r['name'],str(i)) for i,r in enumerate(rows)] + [("🔎 Інший пункт видачі", "search")], np_rows=rows)
        return
    if not warehouse or len(warehouse) > 120:
        await message.answer("Вкажи номер відділення або поштомата.")
        return
    await state.update_data(warehouse=warehouse, np_warehouse_ref=None)
    await payment_prompt(message, state)


async def payment_prompt(message, state):
    await state.set_state(Checkout.payment)

    data = await state.get_data()
    session = data["session"]

    kb = InlineKeyboardBuilder()

    kb.button(
        text="💵 Післяплата",
        callback_data=f"op:{session}:cash"
    )

    kb.button(
        text="💵 Післяплата з передоплатою",
        callback_data=f"op:{session}:partial"
    )

    kb.button(
        text="💳 Повна оплата",
        callback_data=f"op:{session}:full"
    )

    kb.button(
        text="❌ Скасувати замовлення",
        callback_data="checkout_cancel"
    )

    kb.adjust(1)

    await message.answer(
        "💳 Обери бажаний спосіб оплати:\n\n"
        "Умови оплати підтвердить менеджер.",
        reply_markup=kb.as_markup()
    )


@router.callback_query(
    Checkout.payment,
    F.data.startswith("op:")
)
async def choose_payment(
    callback: CallbackQuery,
    state: FSMContext
):
    await safe_answer(callback)

    data = await state.get_data()
    _, session, method = callback.data.split(":")

    if session != data.get("session"):
        return

    methods = {
        "cash": "Післяплата",
        "partial": "Післяплата з передоплатою",
        "full": "Повна оплата"
    }

    if method not in methods:
        return

    await state.update_data(
        payment_method=methods[method]
    )

    try:
        if os.getenv("LOYALTY_PUBLIC_ENABLED", "0") != "1" and callback.from_user.id not in ADMIN_IDS:
            await show_confirmation(callback.message, state)
            return
        account = await get_loyalty_account(callback.from_user.id)
        if not account or not account["is_active"]:
            raise RuntimeError("Account unavailable")
        discount = await get_personal_discount(callback.from_user.id)
        data = await state.get_data()
        quote = await calculate_quote(data["price"], discount, Decimal(0))
        maximum = min(account["available_balance"], Decimal(500)-Decimal(quote["personal_discount_amount"]), Decimal(quote["final_price"]))
        await state.update_data(discount=discount, max_bonus=str(maximum))
        if discount == 0 and (os.getenv("PROMO_PUBLIC_ENABLED", "0") == "1" or callback.from_user.id in ADMIN_IDS):
            await state.set_state(Checkout.promo)
            kb = InlineKeyboardBuilder()
            kb.button(text="➡️ Без промокоду", callback_data=f"cp:{session}:skip")
            kb.adjust(1)
            kb.row(*cancel_keyboard().inline_keyboard[0])
            await callback.message.answer("🎟 Введи промокод або продовжуй без нього. Промокод не поєднується з бонусами.", reply_markup=kb.as_markup())
            return
        await state.set_state(Checkout.bonus)
        await callback.message.answer(f"💎 Доступно для цього замовлення: {maximum:.2f} грн.\nВведи суму бонусів або 0, щоб не використовувати їх.", reply_markup=cancel_keyboard())
    except Exception:
        await callback.message.answer("⚠️ Не вдалося розрахувати бонуси. Спробуй ще раз.")


@router.callback_query(Checkout.promo, F.data.startswith("cp:"))
async def skip_promo(callback, state):
    await safe_answer(callback)
    data = await state.get_data()
    if callback.data != f"cp:{data.get('session')}:skip":
        return
    await state.set_state(Checkout.bonus)
    await callback.message.answer(f"💎 Доступно: {data['max_bonus']} грн. Введи суму бонусів або 0.", reply_markup=cancel_keyboard())


@router.message(Checkout.promo, F.text, ~F.text.startswith("/"))
async def enter_promo(message, state):
    if message.chat.type != "private" or message.chat.id != message.from_user.id:
        return
    from promocodes import validate_promo
    data = await state.get_data()
    try:
        promo = await validate_promo(message.from_user.id, message.text)
        quote = await calculate_quote(data["price"], 0, 0, promo["discount_amount"])
        quote["promo_code"] = promo["code"]
        await state.update_data(quote=quote)
        await show_confirmation(message, state)
    except Exception:
        await message.answer("⚠️ Промокод недоступний або не підходить для цього замовлення. Спробуй інший код або продовжуй без нього.")


async def calculate_quote(price, discount, bonus, promo=None):
    payload = {"p_original_price": str(price), "p_personal_discount_percent": discount, "p_bonus_used": str(bonus)}
    if promo is not None:
        payload["p_promo_amount"] = str(promo)
    result = await _rpc("calculate_cashback", payload, timeout=15)
    if not isinstance(result, dict) or result.get("success") is not True:
        raise RuntimeError("Invalid quote")
    quote = {k: str(result[k]) for k in ("original_price", "personal_discount_percent", "personal_discount_amount", "bonus_used", "final_price", "cashback_amount")}
    quote["promo_discount_amount"] = str(result.get("promo_discount_amount", 0))
    return quote


def financial_text(data):
    q = data.get("quote")
    if not q:
        return f"💰 Ціна: {data['price']} грн"
    return (f"💰 Початкова ціна: {q['original_price']} грн\n"
            f"🏷 Знижка: {q['personal_discount_amount']} грн\n"
            + (f"🎟 Промокод {q['promo_code']}: −{q['promo_discount_amount']} грн\n" if q.get("promo_code") else "") +
            f"💎 Бонуси: {q['bonus_used']} грн\n"
            f"💳 До сплати: {q['final_price']} грн\n"
            f"🎁 Очікуваний кешбек: {q['cashback_amount']} грн")


@router.message(Checkout.bonus, F.text, ~F.text.startswith("/"))
async def choose_bonus(message, state):
    data = await state.get_data()
    try:
        raw = message.text.strip().replace(",", ".")
        if not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,2})?", raw):
            raise ValueError
        bonus = Decimal(raw)
        if bonus > Decimal(data["max_bonus"]):
            raise ValueError
    except (ValueError, InvalidOperation):
        await message.answer("Введи коректну суму в межах доступних бонусів.")
        return
    try:
        quote = await calculate_quote(data["price"], data["discount"], bonus)
        await state.update_data(quote=quote)
        await show_confirmation(message, state)
    except Exception:
        await message.answer("⚠️ Не вдалося розрахувати замовлення. Спробуй ще раз.")


async def show_confirmation(message, state):
    await state.set_state(Checkout.confirm)
    data = await state.get_data()
    session = data["session"]

    kb = InlineKeyboardBuilder()

    kb.button(
        text="✅ Підтвердити замовлення",
        callback_data=f"oc:{session}"
    )

    kb.button(
        text="❌ Скасувати замовлення",
        callback_data="checkout_cancel"
    )

    kb.adjust(1)

    await message.answer(
        "📝 ПЕРЕВІР ЗАМОВЛЕННЯ\n\n"
        + order_summary(data)
        + "\n\nПідтверджуючи заявку, ти погоджуєшся "
        "на передачу контактних даних менеджерам "
        "SHOESSELLER для оформлення та доставки.",
        reply_markup=kb.as_markup()
    )


@router.callback_query(
    Checkout.confirm,
    F.data.startswith("oc:")
)
async def confirm_order(
    callback: CallbackQuery,
    state: FSMContext
):
    user_id = callback.from_user.id

    if user_id in processing_users:
        await safe_answer(callback)
        return

    processing_users.add(user_id)

    try:
        await safe_answer(callback)

        data = await state.get_data()
        session = callback.data.split(":", 1)[1]

        if session != data.get("session"):
            return

        from admin_web_settings import checkout_status
        try:
            store = await checkout_status()
        except Exception:
            store = {"checkout_paused": True, "maintenance_message": "Оформлення тимчасово недоступне."}
        if store["checkout_paused"]:
            await callback.message.answer(store["maintenance_message"], parse_mode=None)
            return

        if not ADMIN_IDS:
            await callback.message.answer(
                "⚠️ Оформлення тимчасово недоступне. "
                "Звернись до менеджера."
            )
            return

        product = await find_product(data["key"])

        if not product or data["size"] not in [
            str(size)
            for size in product.get("sizes", [])
        ]:
            await state.clear()

            await callback.message.answer(
                "⚠️ Обраного розміру більше немає "
                "в наявності.",
                reply_markup=home_keyboard()
            )
            return

        current_price = get_price(product)

        if current_price != Decimal(data["price"]):
            await state.clear()

            await callback.message.answer(
                "⚠️ Ціна товару змінилася. "
                "Оформи замовлення повторно.",
                reply_markup=home_keyboard()
            )
            return

        order = {
            "user_id": user_id,
            "username": callback.from_user.username,
            "product_key": data["product_key"],
            "product_name": data["product_name"],
            "article": data["article"],
            "photo_url": data["photo_url"],
            "price": data["price"],
            "size": data["size"],
            "customer_name": data["customer_name"],
            "phone": data["phone"],
            "city": data["city"],
            "warehouse": data["warehouse"],
            "np_city_ref": data.get("np_city_ref"),
            "np_warehouse_ref": data.get("np_warehouse_ref"),
            "payment_method": data["payment_method"]
        }

        if data.get("quote"):
            result = await create_financial_order(order, session, data["quote"])
            order_id = result["id"]
            if result["duplicate"]:
                await state.clear()
                await callback.message.answer(f"✅ Замовлення №{order_id} вже збережено. Перевір його у розділі «Мої замовлення».", reply_markup=home_keyboard())
                return
        else:
            order_id = await create_order(order)

        await state.clear()

        username = callback.from_user.username

        contact = (
            f"@{username}"
            if username
            else f"Telegram ID: {user_id}"
        )

        text = (
            f"🔥 НОВЕ ЗАМОВЛЕННЯ №{order_id}\n\n"
            + order_summary(data)
            + ("\n\n⚠️ Адресу доставки необхідно перевірити вручну" if not data.get("np_warehouse_ref") else "")
            + f"\n\n💬 Клієнт: {contact}"
        )


        delivered = 0
        admin_messages = []

        for admin_id in ADMIN_IDS:
            try:
                if data["photo_url"] and len(text) <= 1024:
                    try:
                        sent = await callback.bot.send_photo(
                            chat_id=admin_id,
                            photo=data["photo_url"],
                            caption=text
                        )

                    except Exception:
                        sent = await callback.bot.send_message(
                            chat_id=admin_id,
                            text=text
                        )

                else:
                    sent = await callback.bot.send_message(
                        chat_id=admin_id,
                        text=text
                    )

                admin_messages.append({
                    "chat_id": sent.chat.id,
                    "message_id": sent.message_id
                })

                delivered += 1

            except Exception:
                logging.error(
                    "Order %s notification failed",
                    order_id
                )

        if admin_messages:
            try:
                saved_order = await save_admin_messages(
                    order_id,
                    admin_messages
                )

                if not saved_order:
                    raise RuntimeError(
                        "Admin messages not saved"
                    )

                await sync_admin_messages(
                    callback.bot,
                    saved_order,
                    None
                )

            except Exception:
                logging.error(
                    "Order %s admin setup failed",
                    order_id
                )


        if delivered:
            result = (
                f"✅ Замовлення №{order_id} оформлено!\n\n"
                "Наш менеджер зв'яжеться з тобою "
                "для підтвердження.\n\n"
                "Дякуємо, що обираєш SHOESSELLER! 👟"
            )

        else:
            result = (
                f"✅ Замовлення №{order_id} збережено.\n\n"
                "Сповіщення менеджеру не доставлено. "
                "Звернись до менеджера та назви "
                "номер замовлення."
            )

        await callback.message.answer(
            result,
            reply_markup=home_keyboard()
        )

    except Exception:
        logging.error("Checkout confirmation error")

        await callback.message.answer(
            "⚠️ Не вдалося завершити оформлення. "
            "Перед повторною спробою уточни "
            "статус заявки у менеджера."
        )

    finally:
        processing_users.discard(user_id)


@router.callback_query(F.data == "checkout_cancel")
async def cancel_order(
    callback: CallbackQuery,
    state: FSMContext
):
    await safe_answer(callback)

    if callback.from_user.id in processing_users:
        return

    await state.clear()

    await callback.message.answer(
        "❌ Оформлення замовлення скасовано.",
        reply_markup=home_keyboard()
    )


@router.message(Command("cancel"))
async def cancel_command(
    message: Message,
    state: FSMContext
):
    if message.from_user.id in processing_users:
        return

    await state.clear()

    await message.answer(
        "❌ Оформлення замовлення скасовано.",
        reply_markup=home_keyboard()
    )


@router.callback_query(F.data.startswith("os:"))
@router.callback_query(F.data.startswith("op:"))
@router.callback_query(F.data.startswith("oc:"))
async def expired_checkout(callback: CallbackQuery):
    await safe_answer(callback)

    await callback.message.answer(
        "⚠️ Ця сесія замовлення вже неактивна. "
        "Розпочни оформлення повторно.",
        reply_markup=home_keyboard()
    )
