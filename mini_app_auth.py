"""Validate Telegram Web App initData, never initDataUnsafe."""
import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl
from types import SimpleNamespace


def validate_init_data(raw, token, max_age=3600):
    if not isinstance(raw, str) or not 0 < len(raw) <= 16384:
        raise ValueError('Invalid credentials')
    pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=32, errors='strict')
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('Duplicate fields')
    supplied = fields.pop('hash', '')
    check = '\n'.join(f'{k}={v}' for k,v in sorted(fields.items()))
    secret = hmac.digest(b'WebAppData', token.encode(), 'sha256')
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, supplied):
        raise ValueError('Invalid signature')
    stamp = int(fields.get('auth_date', '0'))
    age = time.time() - stamp
    if age < -30 or age > max_age:
        raise ValueError('Expired credentials')
    user = json.loads(fields.get('user', '{}'))
    if not isinstance(user, dict) or type(user.get('id')) is not int or not 0 < user['id'] < 2**63 or user.get('is_bot', False):
        raise ValueError('Invalid user')
    if not isinstance(user.get('first_name'), str):
        raise ValueError('Invalid name')
    for key in ('username', 'last_name', 'photo_url'):
        if user.get(key) is not None and not isinstance(user[key], str):
            raise ValueError('Invalid user field')
    return SimpleNamespace(id=user['id'], is_bot=False, first_name=user['first_name'], last_name=user.get('last_name'), username=user.get('username'), photo_url=user.get('photo_url'))
