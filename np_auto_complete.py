import asyncio
import logging
from loyalty import _rpc
from order_admin import sync_admin_messages

async def complete_cycle(bot):
    after = 0
    for _ in range(50):
        rows = await _rpc('get_np_orders_ready_to_complete', {'p_limit':20,'p_after_id':after}, timeout=30)
        if not rows:
            break
        for row in rows:
            oid = row['order_id']
            after = oid
            try:
                result = await _rpc('auto_complete_np_order', {'p_order_id':oid,'p_expected_ttn':row['ttn']}, timeout=30, mutation=True)
                if not result.get('success') or result.get('duplicate'):
                    continue
                order = result['order']
                if order.get('status') != 'completed':
                    raise RuntimeError('Unexpected completion status')
                await sync_admin_messages(bot, order, None)
                text = f'✅ Твоє замовлення №{oid} виконано!'
                if order.get('cashback_awarded'):
                    text += f"\n💎 Нараховано кешбек: {order['cashback_amount']} грн."
                if order.get('bonus_used'):
                    text += f"\n💎 Списано бонусів: {order['bonus_used']} грн."
                reward = order.get('referral_reward')
                if isinstance(reward, dict) and reward.get('referred_id') == order['user_id'] and reward.get('amount') == 50:
                    text += '\n🎁 Нараховано 50 бонусів за запрошення.'
                    try:
                        await bot.send_message(reward['referrer_id'], '🎁 Твій друг виконав перше замовлення! Нараховано 50 бонусів.', parse_mode=None)
                    except Exception:
                        logging.warning('NP referral notification failed: order=%s',oid)
                await bot.send_message(order['user_id'], text+'\n\nДякуємо, що обираєш SHOESSELLER! 👟', parse_mode=None)
            except Exception:
                logging.warning('NP auto completion or post-completion action failed: order=%s',oid)
        if len(rows)<20:
            break

async def auto_complete_loop(bot):
    logging.info('NP auto completion worker started')
    while True:
        try:
            await complete_cycle(bot)
        except Exception:
            logging.warning('NP auto completion cycle failed')
        await asyncio.sleep(60)
