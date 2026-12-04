import logging
from loyalty import _rpc

async def register_user(user, referrer_id=None):
    if not user or user.is_bot or type(user.id) is not int or not 0 < user.id < 2**63:
        return False
    try:
        result = await _rpc('register_referral_user', {
            'p_user_id': user.id, 'p_username': user.username,
            'p_first_name': user.first_name, 'p_last_name': user.last_name,
            'p_referrer_id': referrer_id,
        }, timeout=15, mutation=True)
        return isinstance(result, dict) and result.get('success') is True
    except Exception:
        logging.warning('User registration failed')
        return False
