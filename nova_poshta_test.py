import os
import re
import asyncio
import aiohttp
from aiogram.types import Message
from aiogram.filters import CommandObject

URL = 'https://api.novaposhta.ua/v2.0/json/'
_lock = asyncio.Lock()

async def request(session, key, model, method, props):
    try:
        async with session.post(URL, json={'apiKey': key, 'modelName': model, 'calledMethod': method, 'methodProperties': props}, allow_redirects=False) as response:
            if response.status != 200:
                return None, f'HTTP {response.status}'
            result = await response.json(content_type=None)
        if not isinstance(result, dict) or result.get('success') is not True:
            return None, 'API відхилив запит'
        data = result.get('data')
        if not isinstance(data, list):
            return None, 'Некоректна відповідь API'
        return data, None
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        return None, 'Помилка мережі або відповіді API'

async def np_test(message: Message, command: CommandObject):
    admins = {x.strip() for x in os.getenv('ADMIN_IDS', '').split(',') if re.fullmatch(r'[0-9]+', x.strip())}
    if not message.from_user or message.chat.type != 'private' or message.chat.id != message.from_user.id or str(message.from_user.id) not in admins:
        return
    key = os.getenv('NOVA_POSHTA_API_KEY', '').strip()
    if not key:
        await message.answer('❌ API-ключ не налаштовано.')
        return
    args = (command.args or '').strip()
    if args and not re.fullmatch(r'[0-9]{14}', args):
        await message.answer('Використання: /nptest або /nptest НОМЕР_ТТН (14 цифр).')
        return
    if _lock.locked():
        await message.answer('Тест уже виконується.')
        return
    async with _lock:
        lines = ['🧪 ТЕСТ API НОВОЇ ПОШТИ']
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            if not args:
                data, err = await request(session, key, 'Address', 'searchSettlements', {'CityName':'Одеса','Limit':'10','Page':'1'})
                addresses = [a for row in (data or []) if isinstance(row, dict) for a in (row.get('Addresses') or []) if isinstance(a, dict)]
                lines.append('Пошук міста: ' + (err or (f'знайдено {len(addresses)}' if addresses else 'немає результатів')))
                data, err = await request(session, key, 'Address', 'getWarehouses', {'CityName':'Одеса','Limit':'500','Page':'1'})
                rows = [r for r in (data or []) if isinstance(r, dict)]
                lockers = sum('поштомат' in str(r.get('Description','')).lower() for r in rows)
                lines.append('Пункти видачі: ' + (err or str(len(rows))))
                lines.append(f'Поштомати за назвою: {lockers} (перша сторінка)')
                lines.append('Для перевірки доставки: /nptest НОМЕР_ТТН')
            else:
                data, err = await request(session, key, 'TrackingDocument', 'getStatusDocuments', {'Documents':[{'DocumentNumber':args,'Phone':''}]})
                row = next((r for r in (data or []) if isinstance(r,dict) and str(r.get('Number','')) == args), None)
                if err or row is None:
                    lines.append('Відстеження: ' + (err or 'немає відповідного документа'))
                else:
                    code = str(row.get('StatusCode',''))
                    lines.append('Код статусу: ' + (code if re.fullmatch(r'[0-9]{1,4}',code) else 'невідомий'))
                    lines.append('Статус: ' + str(row.get('Status','Невідомий'))[:300])
                lines.append('Запит без номера телефону. Замовлення не змінено.')
        await message.answer('\n'.join(lines), parse_mode=None)
