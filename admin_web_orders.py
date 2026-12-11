"""Business order management using existing transactional order/payment RPCs."""
import re
import logging
from decimal import Decimal
from admin_finance import api
from admin_reports import admins
from orders import get_order, update_order_status, STATUS_TRANSITIONS
from order_admin import order_locks, sync_admin_messages, CUSTOMER_MESSAGES
from loyalty import _rpc

LIST_FIELDS = "id,status,product_name,article,size,customer_name,phone,price,final_price,created_at,payment_status,paid_amount,np_ttn,np_return_status"
DETAIL_FIELDS = LIST_FIELDS.split(",") + ["username","city","warehouse","payment_method","np_status_text","np_return_ttn","np_return_status_text","original_price","personal_discount_amount","promo_discount_amount","bonus_used","cashback_amount","cashback_awarded"]
CATEGORIES={"all":None,"new":"eq.new","active":"in.(accepted,shipped)","completed":"eq.completed","cancelled":"eq.cancelled","returns":None}
SEARCH_FIELDS=("product_name","article","customer_name","phone","np_ttn")
LIMIT=20


def clean_order(o,detail=False):
    keys=DETAIL_FIELDS if detail else LIST_FIELDS.split(",")
    data={k:o.get(k) for k in keys}
    data["id"]=str(o["id"])
    if detail:
        data["actions"]=sorted(STATUS_TRANSITIONS.get(o["status"],set()))
        if o.get("np_return_status")!="none" or o.get("np_return_ttn"):
            data["actions"]=[]
        data["can_pay"]=o["status"] in ("new","accepted","shipped") and o.get("final_price") is not None
    return data


async def listing(uid,query):
    if uid not in admins():
        raise PermissionError
    category=query.get("category","all")
    if category not in CATEGORIES:
        raise ValueError("invalid_category")
    offset=int(query.get("offset","0"))
    if not 0<=offset<=100000:
        raise ValueError("invalid_offset")
    q=query.get("q","").strip()
    if len(q)>80 or (q and not re.fullmatch(r"[\w\s+\-.'’@#]+",q)):
        raise ValueError("invalid_search")
    params={"select":LIST_FIELDS,"order":"id.desc","limit":str(LIMIT+1),"offset":str(offset)}
    if CATEGORIES[category]:
        params["status"]=CATEGORIES[category]
    if category=="returns":
        params["np_return_status"]="neq.none"
    if q:
        terms=[f'{field}.ilike.*{q}*' for field in SEARCH_FIELDS]
        oid=q.lstrip("#")
        if oid.isdecimal() and oid.isascii() and len(oid)<=18:
            terms.insert(0,f"id.eq.{int(oid)}")
        params["or"]="("+",".join(terms)+")"
    rows=await api("GET","orders",params)
    return {"items":[clean_order(o) for o in rows[:LIMIT]],"next_offset":offset+LIMIT if len(rows)>LIMIT else None}


def order_id(raw):
    if not isinstance(raw,str) or not re.fullmatch(r"[1-9][0-9]{0,17}",raw):
        raise ValueError("invalid_order_id")
    return int(raw)


async def detail(uid,raw):
    if uid not in admins():
        raise PermissionError
    o=await get_order(order_id(raw))
    return clean_order(o,True) if o else None


async def change(uid,body,bot):
    if uid not in admins():
        raise PermissionError
    if not isinstance(body,dict):
        raise ValueError("invalid_body")
    oid=order_id(body.get("id"))
    kind=body.get("kind")
    if kind not in ("status","payment"):
        raise ValueError("invalid_action")
    async with order_locks.setdefault(oid,__import__("asyncio").Lock()):
        o=await get_order(oid)
        if not o or o["status"]!=body.get("expected_status"):
            return {"ok":False,"error":"order_changed"}
        if kind=="payment":
            raw=body.get("amount")
            if not isinstance(raw,str) or not re.fullmatch(r"[0-9]{1,10}(?:[.,][0-9]{1,2})?",raw):
                raise ValueError("invalid_amount")
            amount=Decimal(raw.replace(",","."))
            if o["status"] not in ("new","accepted","shipped") or o.get("final_price") is None or amount<=0 or not Decimal(str(o.get("paid_amount") or 0))<=amount<=Decimal(str(o["final_price"])):
                return {"ok":False,"error":"payment_unavailable"}
            result=await _rpc("confirm_order_payment",{"p_order_id":oid,"p_paid_amount":str(amount),"p_admin_id":uid},timeout=30,mutation=True)
            if not isinstance(result,dict) or result.get("success") is not True:
                return {"ok":False,"error":"payment_unconfirmed"}
            current=await get_order(oid)
            return {"ok":True,"order":clean_order(current,True) if current else None}
        action=body.get("status")
        if action not in STATUS_TRANSITIONS.get(o["status"],set()) or o.get("np_return_status")!="none" or o.get("np_return_ttn"):
            return {"ok":False,"error":"status_unavailable"}
        updated=await update_order_status(oid,action)
        if not updated:
            return {"ok":False,"error":"order_changed"}
        warning=False
        # Same transactional function as Telegram; only notify after a successful transition.
        try:
            await sync_admin_messages(bot,updated,None)
        except Exception:
            warning=True
            logging.warning("Web order keyboard sync failed: %s",oid)
        text=CUSTOMER_MESSAGES[action].format(id=oid)
        if action=="completed" and updated.get("cashback_awarded"):
            text+=f"\n💎 Нараховано кешбек: {updated['cashback_amount']} грн."
        if action in ("completed","cancelled") and Decimal(str(updated.get("bonus_used") or 0))>0:
            label="Списано бонусів" if action=="completed" else "Розблоковано бонусів"
            text+=f"\n💎 {label}: {updated['bonus_used']} грн."
        if action=="cancelled" and updated.get("promo_id"):
            text+="\n🎟 Промокод звільнено. Повторне використання можливе за умовами акції."
        reward=updated.get("referral_reward") if action=="completed" else None
        if isinstance(reward,dict) and reward.get("referred_id")==updated["user_id"] and reward.get("amount")==50:
            text+="\n🎁 Нараховано 50 бонусів за запрошення."
            try:
                await bot.send_message(reward["referrer_id"],"🎁 Твій друг виконав перше замовлення! Нараховано 50 бонусів.",parse_mode=None)
            except Exception:
                warning=True
        if action!="cancelled":
            text+="\n\nДякуємо, що обираєш SHOESSELLER! 👟"
        try:
            await bot.send_message(updated["user_id"],text,parse_mode=None)
        except Exception:
            warning=True
            logging.warning("Web order customer notification failed: %s",oid)
        return {"ok":True,"order":clean_order(updated,True),"notification_warning":warning}
