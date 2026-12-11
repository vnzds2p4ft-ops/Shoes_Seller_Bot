
import os
import logging

from aiogram import Router, F
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, WebAppInfo, CopyTextButton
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
        ("📑 Звіти та Excel", "ap:reports"),
        ("💰 Фінанси", "ap:finance:all"),
        ("👥 Аналітика клієнтів", "ap:insights:customers:all"),
        ("👟 Аналітика товарів", "ap:insights:products:all"),
        ("🛍 Вітрина", "ss:home"),
        ("📣 Smart Marketing", "sm:home"),
        ("📊 Аналітика маркетингу", "ap:marketing:all"),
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

    admin_url = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
    if admin_url.startswith("https://"):
        kb.button(text="📈 Admin Mini App", web_app=WebAppInfo(url=admin_url+"/admin-app"))
        kb.button(text="🌐 Вхід на сайт", callback_data="ap:web_login")
        kb.button(text="🔒 Завершити веб-сесії", callback_data="ap:web_logout_confirm")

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
        ("365 днів", "year"),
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
    if len(args) == 2 and args[1].lower() == "login":
        await send_web_login(message, message.from_user.id)
        return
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


# Smart Analytics 1.3.4 — read-only private CRM analytics.
async def marketing_insights_report(period):
    import asyncio
    from collections import Counter, defaultdict
    from decimal import Decimal
    from datetime import date, time
    from html import escape
    from admin_stats import fetch_rows, get_period, in_period, parse_date, order_amount, money
    start,end = get_period(period)
    zero = Decimal("0")
    deliveries, opens, attribution, orders, manual, promos, referrals, journal, expenses, campaigns = await asyncio.gather(
        fetch_rows("smart_marketing_deliveries","id,user_id,scenario_key,campaign_id,status,created_at,sent_at","id.asc"),
        fetch_rows("smart_marketing_opens","delivery_id,opened_at","delivery_id.asc"),
        fetch_rows("smart_marketing_order_attribution","order_id,delivery_id,attributed_at","order_id.asc"),
        fetch_rows("orders","id,user_id,status,price,final_price,created_at,np_return_status,promo_id,promo_discount_amount","id.asc",precise=True),
        fetch_rows("broadcast_recipients","broadcast_id,user_id,status,sent_at","broadcast_id.asc,user_id.asc"),
        fetch_rows("promo_codes","id,code,audience","id.asc"),
        fetch_rows("referrals","id,referred_id,status,order_id,created_at,rewarded_at","id.asc"),
        fetch_rows("loyalty_visible_transactions","id,operation_type,amount,created_at","id.asc",precise=True),
        fetch_rows("analytics_expenses","id,expense_date,category,amount,voided_at","id.asc",precise=True),
        fetch_rows("smart_marketing_campaigns","id,title","id.asc"))
    def within(value):
        return bool(value) and in_period(value,start,end)
    def dec(value):
        return Decimal(str(value if value is not None else 0))
    def eligible(o):
        return o["status"]=="completed" and o.get("np_return_status")=="none"
    def pct(n,d):
        return f"{100*n/d:.1f}%" if d else "—"
    def label(value):
        return escape(" ".join(str(value or "—").split())[:48])
    order_map = {o["id"]:o for o in orders}
    selected = [o for o in orders if within(o.get("created_at"))]
    completed = [o for o in selected if eligible(o)]
    delivered = {d["id"]:d for d in deliveries if d["status"]=="sent" and within(d.get("sent_at"))}
    opened = {r["delivery_id"] for r in opens if r["delivery_id"] in delivered and r.get("opened_at") and parse_date(r["opened_at"])>=parse_date(delivered[r["delivery_id"]]["sent_at"])}
    # Sent cohort: later opens/attributions are included through report generation.
    # Deduplicate by order and require the same recipient and chronological consistency.
    attributed = {}
    for row in attribution:
        d = delivered.get(row["delivery_id"])
        o = order_map.get(row["order_id"])
        if d and o and row.get("attributed_at") and o.get("created_at") and o["user_id"]==d["user_id"] and parse_date(o["created_at"])>=parse_date(d["sent_at"]):
            attributed.setdefault(o["id"],(d,o))
    linked_completed = [(d,o) for d,o in attributed.values() if eligible(o)]
    attributed_revenue = sum((order_amount(o) for d,o in linked_completed),zero)
    campaign_names = {c["id"]:c["title"] for c in campaigns}
    scenario_names = {"abandoned_cart":"Покинуті кошики","inactive_14":"Повернення 14 днів","inactive_30":"Повернення 30 днів","inactive_60":"Повернення 60 днів","bonus_reminder":"Нагадування про бонуси","personal_offer":"Персональні пропозиції","new_arrivals":"Новинки"}
    def group(d):
        if d.get("campaign_id") is not None:
            return ("campaign",d["campaign_id"])
        return ("scenario",d.get("scenario_key") or "unknown")
    by_group = Counter(group(d) for d in delivered.values())
    opens_group = Counter(group(delivered[i]) for i in opened)
    completed_group = Counter(group(d) for d,o in linked_completed)
    rev_group = defaultdict(lambda:zero)
    for d,o in linked_completed:
        rev_group[group(d)] += order_amount(o)
    statuses = Counter(d["status"] for d in deliveries if within(d.get("created_at")))
    manual_sent = [r for r in manual if r["status"]=="sent" and within(r.get("sent_at"))]
    promo_map = {p["id"]:p for p in promos}
    promo_orders = [o for o in completed if o.get("promo_id") is not None and dec(o.get("promo_discount_amount"))>0]
    promo_discount = sum((dec(o["promo_discount_amount"]) for o in promo_orders),zero)
    promo_rev = sum((order_amount(o) for o in promo_orders),zero)
    promo_groups = defaultdict(list)
    for o in promo_orders:
        promo_groups[o["promo_id"]].append(o)
    referral_signups = {r["referred_id"] for r in referrals if within(r.get("created_at"))}
    rewarded = [r for r in referrals if within(r.get("rewarded_at"))]
    ref_orders = {r["order_id"]:order_map[r["order_id"]] for r in rewarded if r.get("order_id") in order_map and eligible(order_map[r["order_id"]])}
    ref_rewards = sum((dec(r["amount"]) for r in journal if within(r.get("created_at")) and r["operation_type"] in ("referral_inviter","referral_invited","referral_reversal")),zero)
    ad_spend = zero
    ad_count = 0
    for e in expenses:
        if e["category"]!="advertising" or e.get("voided_at"):
            continue
        day = date.fromisoformat(e["expense_date"])
        if start is not None and not (start.date()<=day<=end.date() and (day!=end.date() or end.time()!=time.min)):
            continue
        ad_spend += dec(e["amount"])
        ad_count += 1
    first = {}
    for o in orders:
        if eligible(o) and o.get("created_at"):
            t = parse_date(o["created_at"])
            uid = o["user_id"]
            if uid not in first or t<first[uid]:
                first[uid]=t
    new_buyers = sum(start is None or start<=t<end for t in first.values())
    lines = [
        "📣 SMART MARKETING — АНАЛІТИКА", PERIODS[period], "",
        f"Автоматичних повідомлень надіслано: {len(delivered)}",
        f"Унікальних отримувачів: {len({d['user_id'] for d in delivered.values()})}",
        f"Підтверджені переходи: {len(opened)} ({pct(len(opened),len(delivered))})",
        f"Пов’язані замовлення: {len(attributed)}",
        f"Виконані без ознак повернення: {len(linked_completed)}",
        f"Оборот пов’язаних виконаних: {money(attributed_revenue)} грн",
        f"Помилки / невідомий результат (створені за період): {statuses['failed']} / {statuses['unknown']}",
        f"Ручні розсилки, надіслано: {len(manual_sent)}",
        f"Унікальні отримувачі ручних: {len({r['user_id'] for r in manual_sent})}",
        "", "🏆 Топ сценаріїв / кампаній:"
    ]
    for k,n in by_group.most_common(5):
        title = scenario_names.get(k[1],k[1]) if k[0]=="scenario" else campaign_names.get(k[1],f"#{k[1]}")
        lines.append(f"• {label(title)}: {n} надс. / {opens_group[k]} перех. / {completed_group[k]} викон. / {money(rev_group[k])} грн")
    if not by_group:
        lines.append("Немає відправок за період.")
    lines.extend(["","🎟 Промокоди", f"Виконані замовлення зі знижкою: {len(promo_orders)}",f"Сума знижок: {money(promo_discount)} грн",f"Оборот: {money(promo_rev)} грн"])
    for pid,group_orders in sorted(promo_groups.items(),key=lambda x:(-len(x[1]),x[0]))[:3]:
        p = promo_map.get(pid,{})
        title = p.get("code") if p.get("audience")=="all" else f"#{pid}"
        lines.append(f"• {label(title)}: {len(group_orders)} зам.")
    lines.extend(["","🤝 Реферальна програма",f"Нові запрошені: {len(referral_signups)}",f"Записів винагород: {len(rewarded)}",f"Пов'язані виконані замовлення: {len(ref_orders)}",f"Оборот: {money(sum((order_amount(o) for o in ref_orders.values()),zero))} грн",f"Чисті нарахування бонусів: {money(ref_rewards)} грн", "", "💸 Рекламні витрати",f"Внесено: {money(ad_spend)} грн ({ad_count} записів)",f"Нові покупці за період: {new_buyers}"])
    if ad_count and new_buyers:
        lines.append(f"Витрати / усі нові покупці: {money(ad_spend/new_buyers)} грн (змішаний показник, не CAC платного каналу).")
    else:
        lines.append("Витрати на нового покупця: недостатньо даних.")
    lines.extend(["CAC платної реклами / ROAS: немає зв'язку витрат із джерелом покупок.", "", "Автоматичні розсилки — когорта за датою відправки, переходи та замовлення можуть бути пізнішими. Атрибуція не доводить приріст продажів. Ручні розсилки не мають трекінгу переходів. Промо — дата замовлення; реферали — дата запрошення/винагороди; витрати — дата витрати. Оборот не є прибутком. Тестові записи можуть враховуватись."])
    return "\n".join(lines)


def marketing_insights_keyboard(period):
    kb = InlineKeyboardBuilder()
    for key,title in PERIODS.items():
        kb.button(text=("✓ " if key==period else "")+title,callback_data=f"ap:marketing:{key}")
    kb.button(text="⬅️ Адмін-панель",callback_data="ap:home")
    kb.adjust(2,2,1,1)
    return kb.as_markup()


@router.callback_query(F.data.startswith("ap:marketing:"))
async def marketing_insights_screen(callback: CallbackQuery):
    if not await check_admin(callback):
        return
    await safe_answer(callback)
    period=callback.data.split(":")[-1]
    if period not in PERIODS:
        return
    keyboard=marketing_insights_keyboard(period)
    try:
        report=await marketing_insights_report(period)
        await safe_edit(callback.message,report,keyboard)
    except Exception:
        logging.exception("Marketing insights failed")
        await callback.message.answer("⚠️ Не вдалося завантажити аналітику маркетингу.",reply_markup=keyboard)


# Smart Reports 1.3.5
async def reports_screen(callback):
    from admin_reports import preferences, CADENCES
    prefs=await preferences(callback.from_user.id)
    kb=InlineKeyboardBuilder()
    for cadence,title in CADENCES.items():
        enabled=bool(prefs.get(cadence))
        kb.button(text=f"{'🟢' if enabled else '⚪'} {title}",callback_data=f"ap:reports:toggle:{cadence}:{'off' if enabled else 'on'}")
    for period,title in PERIODS.items():
        kb.button(text=f"📥 Excel · {title}",callback_data=f"ap:reports:export:{period}")
    kb.button(text="⬅️ Адмін-панель",callback_data="ap:home")
    kb.adjust(1,1,1,2,2,1,1)
    await safe_edit(callback.message,"📑 SMART REPORTS\n\nАвтоматичні звіти о 09:00 (Київ), за попередній завершений день, тиждень (понеділок) або місяць (1 число). Якщо сервер спить, можливе надсилання пізніше того ж дня. Усі розклади початково вимкнені.\n\nExcel — зведення, дні, моделі, витрати, маркетинг. Обери період.",kb.as_markup())


@router.callback_query(F.data == "ap:reports")
@router.callback_query(F.data.startswith("ap:reports:"))
async def admin_reports_callback(callback: CallbackQuery):
    if not await check_admin(callback):
        return
    from admin_reports import export, set_preference, CADENCES
    await safe_answer(callback)
    parts=callback.data.split(":")
    try:
        if len(parts)==5 and parts[2]=="toggle" and parts[3] in CADENCES and parts[4] in ("on","off"):
            await set_preference(callback.from_user.id,parts[3],parts[4]=="on")
            await reports_screen(callback)
        elif len(parts)==4 and parts[2]=="export" and parts[3] in PERIODS:
            await export(callback.message,callback.from_user.id,parts[3])
        elif len(parts)==2:
            await reports_screen(callback)
    except Exception:
        logging.exception("Smart Reports action failed")
        await callback.message.answer("⚠️ Не вдалося обробити звіт.")


async def send_web_login(message, uid):
    from admin_web_auth import issue
    if message.chat.type != "private" or message.chat.id != uid or not is_admin(uid):
        return
    try:
        code=await issue(uid)
        url=os.getenv("RENDER_EXTERNAL_URL","").rstrip("/")+"/admin-app"
        kb=InlineKeyboardBuilder()
        kb.button(text="📋 Скопіювати код",copy_text=CopyTextButton(text=code))
        kb.button(text="🌐 Відкрити адмін-панель",url=url)
        kb.adjust(1)
        await message.answer("🌐 Вхід на сайт SHOESSELLER\n\nНатисни «Скопіювати код», відкрий сайт у Safari або Chrome та встав код:\n\n"+code+"\n\nКод діє 5 хвилин, використовується один раз. Нікому його не передавай.",parse_mode=None,reply_markup=kb.as_markup(),protect_content=False)
    except Exception:
        logging.exception("Web login issue failed")
        await message.answer("⚠️ Не вдалося створити код входу.")


@router.callback_query(F.data == "ap:web_login")
async def web_login_button(callback: CallbackQuery):
    if not await check_admin(callback):
        return
    await safe_answer(callback)
    await send_web_login(callback.message,callback.from_user.id)


@router.callback_query(F.data == "ap:web_logout_confirm")
async def web_logout_confirm(callback: CallbackQuery):
    if not await check_admin(callback):
        return
    await safe_answer(callback)
    kb=InlineKeyboardBuilder()
    kb.button(text="Так, завершити всі",callback_data="ap:web_logout_all")
    kb.button(text="Скасувати",callback_data="ap:home")
    await safe_edit(callback.message,"Завершити всі твої браузерні сесії та скасувати невикористані коди?",kb.as_markup())


@router.callback_query(F.data == "ap:web_logout_all")
async def web_logout_all(callback: CallbackQuery):
    if not await check_admin(callback):
        return
    from admin_web_auth import revoke_all
    await safe_answer(callback)
    try:
        await revoke_all(callback.from_user.id)
        await safe_edit(callback.message,"✅ Браузерні сесії завершено.",admin_menu())
    except Exception:
        logging.exception("Web session revocation failed")
        await callback.message.answer("⚠️ Не вдалося завершити сесії.")
