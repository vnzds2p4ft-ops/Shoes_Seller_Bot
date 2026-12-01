
import asyncio
import os
import logging

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import Message, CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder

logging.basicConfig(level=logging.INFO)

TOKEN = os.getenv("BOT_TOKEN")
MANAGER = os.getenv("MANAGER_USERNAME", "")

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
    await callback.message.answer(
        "👟 SHOESSELLER\n\nОбирай, що тебе цікавить:",
        reply_markup=main_menu()
    )


@dp.callback_query(F.data == "catalog")
async def catalog(callback: Callback):
    await callback.answer()
    await callback.message.answer(
        "👟 КАТАЛОГ КРОСІВОК\n\n"
        "Наш каталог скоро поповниться моделями.\n"
        "Тут ти зможеш переглядати асортимент, "
        "ціни та доступні розміри.",
        reply_markup=back_menu()
    )


@dp.callback_query(F.data == "new")
async def new(callback: Callback):
    await callback.answer()
    await callback.message.answer(
        "🔥 НОВИНКИ\n\n"
        "У цьому розділі з'являтимуться найновіші "
        "моделі SHOESSELLER.",
        reply_markup=back_menu()
    )


@dp.callback_query(F.data == "search")
async def search(callback: Callback):
    await callback.answer()
    await callback.message.answer(
        "🔎 ПОШУК КРОСІВОК\n\n"
        "Незабаром тут можна буде шукати моделі "
        "за назвою або брендом.",
        reply_markup=back_menu()
    )


@dp.callback_query(F.data == "sizes")
async def sizes(callback: Callback):
    await callback.answer()
    await callback.message.answer(
        "📦 НАЯВНІСТЬ РОЗМІРІВ\n\n"
        "Ми додамо автоматичне оновлення залишків, "
        "щоб ти бачив актуальні розміри.",
        reply_markup=back_menu()
    )


@dp.callback_query(F.data == "contact")
async def contact(callback: Callback):
    await callback.answer()

    if MANAGER:
        kb = InlineKeyboardBuilder()
        kb.button(
            text="📩 Написати менеджеру",
            url=f"https://t.me/{MANAGER.lstrip('@')}"
        )

        await callback.message.answer(
            "📩 Зв'язок з менеджером\n\n"
            "Якщо виникли питання щодо моделі, "
            "розміру або замовлення — напиши нам.",
            reply_markup=kb.as_markup()
        )
    else:
        await callback.message.answer(
            "📩 Зв'язок з менеджером\n\n"
            "Контакт менеджера буде додано незабаром.",
            reply_markup=back_menu()
        )


@dp.message()
async def unknown(message: Message):
    await message.answer(
        "Я поки не розумію це повідомлення 🤔\n\n"
        "Скористайся кнопками меню SHOESSELLER.",
        reply_markup=main_menu()
    )


async def main():
    if not TOKEN:
        raise ValueError("BOT_TOKEN не налаштований!")

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
