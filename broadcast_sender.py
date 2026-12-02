)
async def send_broadcast(
    callback: CallbackQuery
):

    if not await check_admin(callback):
        return

    admin_id = callback.from_user.id

    try:

        _, _, draft_id, token = (
            callback.data.split(":")
        )

        draft_id = int(draft_id)

    except (ValueError, TypeError):

        await callback.answer(
            "⚠️ Некоректне підтвердження.",
            show_alert=True
        )

        return

    if draft_id in active_broadcasts:

        await callback.answer(
            "⏳ Розсилка вже виконується.",
            show_alert=True
        )

        return

    active_broadcasts.add(draft_id)

    try:

        await callback.answer(
            "🔍 Перевіряємо розсилку..."
        )

        confirmation = await validate_confirmation(
            draft_id,
            admin_id,
            token
        )

        started = await start_broadcast(
            draft_id,
            admin_id,
            confirmation
        )

        if not started:

            await callback.message.answer(
                "⚠️ Розсилку не запущено.\n\n"
                "Підтвердження застаріло "
                "або розсилку вже запущено.",
                reply_markup=report_keyboard()
            )

            return

        try:

            await callback.message.edit_text(
                "📨 РОЗСИЛКУ ЗАПУЩЕНО\n\n"
                f"Розсилка №{draft_id}\n"
                "🧪 Тестова розсилка\n"
                f"Отримувачів: "
                f"{confirmation['count']}\n\n"
                "⏳ Очікуй підсумковий звіт.",
                reply_markup=None
            )

        except Exception:

            logging.exception(
                "Broadcast progress message error"
            )

        await process_broadcast(
            callback.bot,
            admin_id,
            confirmation
        )

    except asyncio.CancelledError:

        raise

    except ValueError as error:

        await callback.message.answer(
            f"⚠️ {error}",
            reply_markup=report_keyboard(),
            parse_mode=None
        )

    except Exception:

        logging.exception(
            "Broadcast start error"
        )

        await callback.message.answer(
            "⚠️ Не вдалося підтвердити "
            "виконання розсилки.\n\n"
            "Перевір її статус перед "
            "повторною спробою.",
            reply_markup=report_keyboard()
        )

    finally:

        active_broadcasts.discard(
            draft_id
        )
