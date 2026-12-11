"""Browser sign-in with single-use high entropy codes issued only in the private admin chat."""
import hashlib
import secrets
import re
from datetime import datetime, timezone, timedelta
from admin_finance import api
from admin_reports import admins

COOKIE = "ss_admin_session"
SESSION_SECONDS = 8*3600
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")

def now():
    return datetime.now(timezone.utc)

def digest(raw):
    return hashlib.sha256(raw.encode("ascii")).hexdigest()

def valid(raw):
    return isinstance(raw,str) and TOKEN_RE.fullmatch(raw) is not None

async def issue(uid):
    if uid not in admins():
        raise PermissionError
    raw = secrets.token_urlsafe(32)
    stamp = now()
    await api("POST","admin_web_login_tokens",data={"token_hash":digest(raw),"admin_id":uid,"expires_at":(stamp+timedelta(minutes=5)).isoformat()},prefer="return=representation")
    return raw

async def exchange(raw):
    if not valid(raw):
        return None
    stamp=now()
    rows=await api("PATCH","admin_web_login_tokens",{"token_hash":"eq."+digest(raw),"consumed_at":"is.null","expires_at":"gt."+stamp.isoformat()},{"consumed_at":stamp.isoformat()},"return=representation")
    if len(rows)!=1 or rows[0]["admin_id"] not in admins():
        return None
    uid=rows[0]["admin_id"]
    session=secrets.token_urlsafe(32)
    await api("POST","admin_web_sessions",data={"session_hash":digest(session),"admin_id":uid,"expires_at":(stamp+timedelta(seconds=SESSION_SECONDS)).isoformat()},prefer="return=representation")
    return session

async def identity(raw):
    if not valid(raw):
        return None
    rows=await api("GET","admin_web_sessions",{"select":"admin_id","session_hash":"eq."+digest(raw),"revoked_at":"is.null","expires_at":"gt."+now().isoformat(),"limit":"1"})
    if len(rows)!=1 or rows[0]["admin_id"] not in admins():
        return None
    return rows[0]["admin_id"]

async def revoke(raw):
    if valid(raw):
        await api("PATCH","admin_web_sessions",{"session_hash":"eq."+digest(raw),"revoked_at":"is.null"},{"revoked_at":now().isoformat()},"return=representation")

async def revoke_all(uid):
    if uid not in admins():
        raise PermissionError
    stamp=now().isoformat()
    await api("PATCH","admin_web_sessions",{"admin_id":f"eq.{uid}","revoked_at":"is.null"},{"revoked_at":stamp},"return=representation")
    await api("PATCH","admin_web_login_tokens",{"admin_id":f"eq.{uid}","consumed_at":"is.null"},{"consumed_at":stamp},"return=representation")
