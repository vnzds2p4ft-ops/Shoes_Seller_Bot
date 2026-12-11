
import os
import logging

from aiogram import Router, F
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery
from aiogram.exceptions import TelegramBadRequest
from aiogram.utils.keyboard import InlineKeyboardBuilder

from admin_stats import (
    get_statistics,
    statistics_text,
    PERIODS
)

from admin_finance import command as finance_command, report as finance_report, HELP as FINANCE_HELP

from admin_orders import router as admin_orders_router
from admin_users import router as admin_users_router
from admin_search import router as admin_search_router
from admin_broadcast import router as admin_broadcast_router


from admin_loyalty import router as loyalty_router

from admin_returns import router as returns_router

from admin_smart_store import router as smart_store_router

router = Router()
router.include_router(smart_store_router)
from admin_smart_marketing import router as marketing_router
router.include_router(marketing_router)
router.include_router(returns_router)
router.include_router(loyalty_router)
from admin_promocodes import router as promo_router
router.include_router(promo_router)

router.include_router(admin_orders_router)
router.include_router(admin_users_router)
router.include_router(admin_search_router)
router.include_router(admin_broadcast_router)


ADMIN_IDS = {
    int(value.strip())
    for value in os.getenv(
        "ADMIN_IDS", ""
    ).split(",")
    if value.strip().isdigit()
}


def is_admin(user_id):
    return user_id in ADMIN_IDS


def admin_menu():
    kb = InlineKeyboardBuilder()

    buttons = [
        ("📊 Статистика", "ap:stats"),
        ("💰 Фінанси", "ap:finance:all"),
        ("👥 Аналітика клієнтів", "ap:insights:customers:all"),
        ("👟 Аналітика товарів", "ap:insights:products:all"),
        ("🛍 Вітрина", "ss:home"),
        ("📣 Smart Marketing", "sm:home"),
        ("🆕 Нові замовлення", "ap:new"),
        ("📦 Активні замовлення", "ap:active"),
        ("⚠️ Повернення", "rt:home"),
        ("✅ Виконані замовлення", "ap:completed"),
        ("❌ Скасовані замовлення", "ap:cancelled"),
        ("👥 Клієнти", "ap:users"),
        ("💎 Бонусна система", "al:audit"),
        ("🎟 Промокоди", "pc:home"),
        ("🔍 Пошук замовлення", "ap:search"),
        ("📢 Розсилка", "ap:broadcast")
    ]

    for title, action in buttons:
        kb.button(
            text=title,
            callback_data=action
        )

    kb.button(
        text="🏠 Головне меню",
        callback_data="catalog_home"
    )

    kb.adjust(1)

    return kb.as_markup()


def admin_text():
    return (
        "⚙️ SHOESSELLER ADMIN\n\n"
        "Панель керування магазином.\n\n"
        "Обери необхідний розділ:"
    )


def stats_keyboard(period="all"):
    kb = InlineKeyboardBuilder()

    buttons = [
        ("Сьогодні", "today"),
        ("Вчора", "yesterday"),
        ("7 днів", "week"),
        ("30 днів", "month"),
        ("📅 За весь час", "all")
    ]

    for title, value in buttons:
        if value == period:
            title = f"✓ {title}"

        kb.button(
            text=title,
            callback_data=f"ap:stats:{value}"
        )

    kb.button(
        text="🔄 Оновити статистику",
        callback_data=f"ap:refresh:{period}"
    )

    kb.button(
        text="⬅️ Адмін-панель",
        callback_data="ap:home"
    )

    kb.adjust(2, 2, 1, 1, 1)

    return kb.as_markup()


async def check_admin(callback):
    if (
        not is_admin(callback.from_user.id)
        or not callback.message
        or callback.message.chat.type != "private"
    ):
        await callback.answer(
            "⛔ Доступ заборонено.",
            show_alert=True
        )

        return False

    return True


async def safe_edit(message, text, keyboard):

    if message.photo:

        await message.answer(
            text,
            reply_markup=keyboard
        )

        try:
            await message.edit_reply_markup(
                reply_markup=None
            )

        except TelegramBadRequest as error:
            if "message is not modified" not in str(error).lower():
                logging.warning(
                    "Old admin keyboard removal failed"
                )

        return

    try:
        await message.edit_text(
            text,
            reply_markup=keyboard
        )

    except TelegramBadRequest as error:
        if "message is not modified" not in str(error).lower():
            raise


async def safe_answer(callback, text=None):
    try:
        await callback.answer(
            text=text
        )

    except TelegramBadRequest as error:
        if "query is too old" not in str(error).lower():
            raise


@router.message(Command("admin"))
async def open_admin(message: Message):
    if message.chat.type != "private":
        return

    if not message.from_user:
        return

    if not is_admin(message.from_user.id):
        await message.answer(
            "⛔ Доступ заборонено."
        )
        return

    args = (message.text or "").split(maxsplit=2)
    if len(args) > 1 and args[1].lower() in ("finance", "cost", "expense", "expenses", "voidexpense"):
        try:
            result = await finance_command(message, args[1].lower(), args[2] if len(args) > 2 else "")
            await message.answer(result, parse_mode=None)
        except ValueError as error:
            await message.answer(str(error), parse_mode=None)
        except Exception:
            logging.exception("Finance command failed")
            await message.answer("⚠️ Не вдалося обробити фінансову команду. Перевір журнал перед повтором.")
        return
    await message.answer(
        admin_text(),
        reply_markup=admin_menu()
    )


@router.callback_query(F.data == "ap:home")
async def admin_home(callback: CallbackQuery):
    if not await check_admin(callback):
        return

    await safe_answer(callback)

    await safe_edit(
        callback.message,
        admin_text(),
        admin_menu()
    )


@router.callback_query(F.data == "ap:stats")
@router.callback_query(
    F.data.startswith("ap:stats:")
)
@router.callback_query(
    F.data.startswith("ap:refresh:")
)
async def admin_statistics(
    callback: CallbackQuery
):
    if not await check_admin(callback):
        return

    parts = callback.data.split(":")

    period = (
        parts[2]
        if len(parts) == 3
        else "all"
    )

    if period not in PERIODS:
        period = "all"

    refreshing = callback.data.startswith(
        "ap:refresh:"
    )

    try:
        stats = await get_statistics(period)

        text = statistics_text(stats)

        keyboard = stats_keyboard(period)

        await safe_edit(
            callback.message,
            text,
            keyboard
        )

        if refreshing:
            await safe_answer(
                callback,
                "✅ Статистику оновлено"
            )
        else:
            await safe_answer(callback)

    except Exception:
        logging.exception(
            "Admin statistics error"
        )

        await safe_answer(
            callback,
            "⚠️ Помилка завантаження"
        )

        await callback.message.answer(
            "⚠️ Не вдалося завантажити "
            "статистику.\n\n"
            "Спробуй трохи пізніше.",
            reply_markup=stats_keyboard(period)
        )




def finance_keyboard(period):
    kb = InlineKeyboardBuilder()
    for key, title in PERIODS.items():
        kb.button(text=("✓ " if key == period else "") + title, callback_data=f"ap:finance:{key}")
    kb.button(text="📝 Як внести дані", callback_data="ap:financehelp")
    kb.button(text="⬅️ Адмін-панель", callback_data="ap:home")
    kb.adjust(2, 2, 1, 1, 1)
    return kb.as_markup()


@router.callback_query(F.data.startswith("ap:finance:"))
async def finance_screen(callback: CallbackQuery):
    if not await check_admin(callback):
        return
    await safe_answer(callback)
    period = callback.data.split(":")[-1]
    if period not in PERIODS:
        period = "all"
    try:
        report = await finance_report(period)
        await safe_edit(callback.message, report, finance_keyboard(period))
    except Exception:
        logging.exception("Finance report failed")
        await callback.message.answer("⚠️ Фінансові дані тимчасово недоступні.", reply_markup=finance_keyboard(period))


@router.callback_query(F.data == "ap:financehelp")
async def finance_help(callback: CallbackQuery):
    if not await check_admin(callback):
        return
    await safe_answer(callback)
    await callback.message.answer(FINANCE_HELP, parse_mode=None, reply_markup=finance_keyboard("all"))


# Smart Analytics 1.3.3 — admin-only, read-only snapshot.
async def customer_product_report(section, period):
    from collections import Counter, defaultdict
    from decimal import Decimal
    from datetime import datetime, timedelta
    from html import escape
    from admin_stats import fetch_rows, get_period, in_period, parse_date, order_amount, money, KYIV
    import asyncio

    start, end = get_period(period)
    zero = Decimal("0")
    orders = await fetch_rows("orders", "id,user_id,status,price,final_price,created_at,product_key,product_name,article,size,np_return_status", "id.asc", precise=True)
    selected = [o for o in orders if in_period(o["created_at"],start,end)]
    completed = [o for o in selected if o["status"] == "completed" and o.get("np_return_status") == "none"]
    lifetime = [o for o in orders if o["status"] == "completed" and o.get("np_return_status") == "none"]
    def label(value):
        return escape(" ".join(str(value or "—").split())[:48])
    def percent(n,d):
        return f"{100*n/d:.1f}%" if d else "—"
    def model(o):
        return o.get("product_key") or o.get("article") or o.get("product_name")
    names = {model(o):o.get("product_name") or o.get("article") or model(o) for o in orders if model(o)}
    lines = [("👥 АНАЛІТИКА КЛІЄНТІВ" if section=="customers" else "👟 АНАЛІТИКА ТОВАРІВ"), PERIODS[period], ""]
    if section == "customers":
        users, activity, cart = await asyncio.gather(
            fetch_rows("bot_users","user_id,first_seen,last_seen,broadcast_subscribed,is_blocked","user_id.asc"),
            fetch_rows("smart_marketing_activity","user_id,last_app_seen_at","user_id.asc"),
            fetch_rows("mini_app_cart","id,user_id,updated_at,quantity","id.asc"))
        first_buy = {}
        last_order = {}
        total_by = defaultdict(lambda:zero)
        order_counts = Counter()
        for o in orders:
            uid = o["user_id"]
            t = parse_date(o["created_at"])
            if t and (uid not in last_order or t>last_order[uid]):
                last_order[uid] = t
        for o in lifetime:
            uid = o["user_id"]
            t = parse_date(o["created_at"])
            if t and (uid not in first_buy or t<first_buy[uid]):
                first_buy[uid] = t
            total_by[uid] += order_amount(o)
            order_counts[uid] += 1
        active = {u["user_id"] for u in users if u.get("last_seen") and in_period(u["last_seen"],start,end)}
        active.update(a["user_id"] for a in activity if a.get("last_app_seen_at") and in_period(a["last_app_seen_at"],start,end))
        registered = {u["user_id"] for u in users if u.get("first_seen") and in_period(u["first_seen"],start,end)}
        active &= {u["user_id"] for u in users}
        purchasers = {o["user_id"] for o in completed}
        new_buyers = {uid for uid in purchasers if uid in first_buy and (start is None or start<=first_buy[uid]<end)}
        repeat = {uid for uid in purchasers if order_counts[uid]>=2}
        repeat_period = purchasers-new_buyers
        cart_latest = {}
        for row in cart:
            if (row.get("quantity") or 0)<=0:
                continue
            t = parse_date(row["updated_at"])
            uid = row["user_id"]
            if t and (uid not in cart_latest or t>cart_latest[uid]):
                cart_latest[uid] = t
        cutoff = datetime.now(KYIV)-timedelta(hours=24)
        abandoned = {uid for uid,t in cart_latest.items() if t<=cutoff and (uid not in last_order or last_order[uid]<t)}
        lines.extend([
            f"Усього зареєстровано: {len(users)}",
            f"Нові реєстрації: {len(registered)}",
            f"Остання активність за період: {len(active)}",
            f"Покупці за період: {len(purchasers)}",
            f"Перші покупки: {len(new_buyers)}",
            f"Покупці з попередніх періодів: {len(repeat_period)}",
            f"Покупці з 2+ замовленнями за весь час: {len(repeat)}",
            f"Частка активних із покупкою: {percent(len(active & purchasers),len(active))}",
            "",
            "📊 За весь час / поточний стан",
            f"Зареєстровані з покупкою: {percent(len(set(first_buy)&{u['user_id'] for u in users}),len(users))}",
            f"Повторні покупці серед усіх покупців: {percent(sum(n>=2 for n in order_counts.values()),len(order_counts))}",
            f"Середній оборот на покупця (LTV за оборотом): {money(sum(total_by.values(),zero)/len(total_by) if total_by else zero)} грн",
            f"Підписані та незаблоковані: {sum(bool(u['broadcast_subscribed']) and not u['is_blocked'] for u in users)}",
            f"Користувачів із кошиком: {len(cart_latest)}",
            f"Ймовірно покинуті кошики (24+ год): {len(abandoned)}",
            "",
            "🏆 Топ покупців за оборотом (весь час):",
        ])
        lines.extend(f"• ID {uid}: {money(total)} грн / {order_counts[uid]} зам." for uid,total in sorted(total_by.items(),key=lambda pair:(-pair[1],pair[0]))[:5])
        if not total_by:
            lines.append("Немає даних.")
        lines.extend(["", "Покупки — виконані без ознак повернення, за датою створення; старі ціни можуть бути price. LTV — оборот, не прибуток. Активність — остання зафіксована дія, не повна історія сесій. Кошики — поточний стан, без історичної конверсії."])
    else:
        favorites, views, finance = await asyncio.gather(
            fetch_rows("favorites","user_id,product_key,product_name,created_at","user_id.asc,product_key.asc"),
            fetch_rows("smart_store_recent_views","user_id,product_key,article,last_viewed_at","user_id.asc,product_key.asc"),
            fetch_rows("analytics_order_finance","id,order_id,purchase_cost,received,customer_refund,supplier_recovery,settled","id.asc",precise=True))
        counts = Counter(model(o) for o in completed if model(o))
        sizes = Counter(str(o["size"]) for o in completed if o.get("size"))
        revenue = defaultdict(lambda:zero)
        for o in completed:
            if model(o):
                revenue[model(o)] += order_amount(o)
        fav_counts = Counter(r["product_key"] for r in favorites if r.get("product_key"))
        for r in favorites:
            if r.get("product_key") and r.get("product_name"):
                names.setdefault(r["product_key"],r["product_name"])
        view_counts = Counter(r["product_key"] for r in views if r.get("product_key") and r.get("last_viewed_at") and in_period(r["last_viewed_at"],start,end))
        for r in views:
            if r.get("product_key") and r.get("article"):
                names.setdefault(r["product_key"],r["article"])
        latest = {r["order_id"]:r for r in finance}
        gross = defaultdict(lambda:zero)
        covered = 0
        for o in completed:
            r = latest.get(o["id"])
            if r and r["settled"] and model(o):
                gross[model(o)] += Decimal(str(r["received"]))-Decimal(str(r["customer_refund"]))-Decimal(str(r["purchase_cost"]))+Decimal(str(r["supplier_recovery"]))
                covered += 1
        lines.extend([f"Виконано без ознак повернення: {len(completed)}",f"Різних моделей: {len(counts)}",f"Скасовані: {sum(o['status']=='cancelled' for o in selected)}",f"З ознакою повернення: {sum(o.get('np_return_status') not in (None,'none') for o in selected)}","", "🏆 Моделі за кількістю:"])
        def ranking(items, formatter):
            pairs = sorted(items.items(),key=lambda pair:(-pair[1],str(pair[0])))[:5]
            return [f"• {label(names.get(k,k))}: {formatter(v)}" for k,v in pairs] or ["Немає даних."]
        lines.extend(ranking(counts,lambda n:f"{n} зам."))
        lines.extend(["","💰 Моделі за оборотом:"])
        lines.extend(ranking(revenue,lambda n:money(n)+" грн"))
        lines.extend(["",f"Маржа за внесеними записами ({covered}/{len(completed)} зам.):"])
        lines.extend(ranking(gross,lambda n:money(n)+" грн"))
        lines.extend(["","📏 Розміри:"])
        lines.extend([f"• {label(k)}: {v} зам." for k,v in sizes.most_common(5)] or ["Немає даних."])
        lines.extend(["","❤️ Поточне обране:"])
        lines.extend(ranking(fav_counts,lambda n:f"{n} корист."))
        lines.extend(["","👀 Збережені останні перегляди:"])
        lines.extend(ranking(view_counts,lambda n:f"{n} корист."))
        lines.extend(["","Обране — поточний стан; перегляди — збережені останні записи, не кількість усіх переглядів. Маржа часткова, до загальних витрат. Бренд не збережено у замовленні; рейтинг брендів поки недоступний."])
    lines.append("Тестові записи можуть враховуватись.")
    return "\n".join(lines)


def customer_product_keyboard(section, period):
    kb = InlineKeyboardBuilder()
    for key,title in PERIODS.items():
        kb.button(text=("✓ " if key==period else "")+title,callback_data=f"ap:insights:{section}:{key}")
    other = "products" if section=="customers" else "customers"
    kb.button(text="👟 Товари" if other=="products" else "👥 Клієнти",callback_data=f"ap:insights:{other}:{period}")
    kb.button(text="⬅️ Адмін-панель",callback_data="ap:home")
    kb.adjust(2,2,1,1,1)
    return kb.as_markup()


@router.callback_query(F.data.startswith("ap:insights:"))
async def customer_product_screen(callback: CallbackQuery):
    if not await check_admin(callback):
        return
    await safe_answer(callback)
    parts = callback.data.split(":")
    if len(parts)!=4 or parts[2] not in ("customers","products") or parts[3] not in PERIODS:
        return
    section,period = parts[2:4]
    keyboard = customer_product_keyboard(section,period)
    try:
        report = await customer_product_report(section,period)
        await safe_edit(callback.message,report,keyboard)
    except Exception:
        logging.exception("Customer/product analytics failed")
        await callback.message.answer("⚠️ Не вдалося завантажити аналітику.",reply_markup=keyboard)
