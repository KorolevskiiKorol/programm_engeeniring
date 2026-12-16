import hashlib
import hmac
import json
import logging
import os
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from psycopg.types.json import Jsonb

from app.db import DEMO_MODE, audit, conflict, lock_store, one
from app.delivery import courier_payload
from app.orders import UNPAID, cancellation, notify, transition

log = logging.getLogger(__name__)
URLS = {service: os.getenv(f"{service.upper()}_URL", "") for service in ("payment", "delivery", "notification")}
SECRETS = {service: os.getenv(f"{service.upper()}_SECRET", "") for service in URLS}


def sandbox(service):
    return DEMO_MODE and not URLS[service]


def sign(secret, body):
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def verify_signature(service, signature, body):
    secret = SECRETS[service]
    if not secret or not signature or not hmac.compare_digest(sign(secret, body), signature):
        raise HTTPException(401, "Недействительная подпись события")


def send(service, operation, payload, key):
    base = URLS[service]
    if not base:
        raise ValueError("provider_not_configured")
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    headers = {"Content-Type": "application/json", "Idempotency-Key": key, "X-Signature": sign(SECRETS[service], body)}
    response = httpx.post(f"{base.rstrip('/')}/{operation}", content=body, headers=headers, timeout=2.5)
    response.raise_for_status()
    return response


def error_type(error):
    if isinstance(error, httpx.HTTPStatusError):
        return f"HTTP_{error.response.status_code}"
    return type(error).__name__


def report_error(conn, service, operation, order_id, error):
    kind = error_type(error)
    log.warning("Integration %s/%s order=%s error=%s", service, operation, order_id, kind)
    conn.execute("INSERT INTO integration_errors(service,operation,order_id,error_type) VALUES (%s,%s,%s,%s)",
                 (service, operation, order_id, kind))


def validate_id(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 100:
        raise ValueError("invalid_provider_id")
    return value


def start_payment(conn, order, actor):
    existing = conn.execute("SELECT * FROM payments WHERE order_id=%s", (order["id"],)).fetchone()
    if existing is not None:
        return existing, None
    if order["status"] != "created" or one(conn, "SELECT clock_timestamp() >= %s AS expired", (order["reserve_until"],))["expired"]:
        conflict("Оплата заказа недоступна. Проверьте его статус и срок резерва")
    order_id = str(order["id"])
    amount = order["subtotal"] + order["delivery_fee"]
    simulated = sandbox("payment")
    if not simulated:
        # The order and its reserve are already committed. The network call uses the order ID as its retry key.
        conn.commit()
    try:
        if simulated:
            external_id = f"demo-pay-{order_id}"
            payment_url = f"/api/demo/payments/{external_id}"
        else:
            data = send("payment", "payments", {"order_id": order_id, "amount": amount, "currency": "RUB",
                                               "description": f"Цветочный заказ {order_id}"}, order_id).json()
            external_id = validate_id(data["external_id"])
            payment_url = data["payment_url"]
            if urlsplit(payment_url).scheme != "https" or not urlsplit(payment_url).hostname:
                raise ValueError("invalid_payment_url")
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        report_error(conn, "payment", "create", order["id"], error)
        return None, "Платежный сервис временно недоступен. Повторите запрос до окончания резерва"
    if not simulated:
        lock_store(conn)
        order = one(conn, "SELECT * FROM orders WHERE id=%s", (order["id"],))
        existing = conn.execute("SELECT * FROM payments WHERE order_id=%s", (order["id"],)).fetchone()
        if existing is not None:
            return existing, None
    expired = one(conn, "SELECT clock_timestamp() >= %s AS expired", (order["reserve_until"],))["expired"]
    if expired and order["status"] == "created":
        cancellation(conn, order, "system:reservation", "Срок резерва истёк", expired=True)
    status = "pending" if order["status"] == "created" else "expired"
    payment = one(conn, """
        INSERT INTO payments(order_id,external_id,payment_url,amount,status) VALUES (%s,%s,%s,%s,%s) RETURNING *
    """, (order["id"], external_id, payment_url, amount, status))
    if status == "pending":
        transition(conn, order, "awaiting_payment", actor)
    return payment, None


def record_event(conn, source, event, external_id):
    payload = event.model_dump(mode="json")
    inserted = conn.execute("""
        INSERT INTO integration_events(source,event_id,external_id,payload) VALUES (%s,%s,%s,%s)
        ON CONFLICT DO NOTHING RETURNING event_id
    """, (source, event.event_id, external_id, Jsonb(payload))).fetchone()
    if inserted:
        return True
    original = one(conn, "SELECT payload,external_id FROM integration_events WHERE source=%s AND event_id=%s", (source, event.event_id))
    original_payload = original["payload"]
    if original_payload != payload or original["external_id"] != external_id:
        conflict("Идентификатор события уже занят другим сообщением")
    return False


def payment_event(conn, event):
    payment = one(conn, "SELECT * FROM payments WHERE external_id=%s", (event.external_id,), "Платеж не найден")
    if payment["amount"] != event.amount or payment["currency"] != event.currency:
        conflict("Сумма или валюта платежа не совпала с заказом")
    order = one(conn, "SELECT * FROM orders WHERE id=%s", (payment["order_id"],))
    if not record_event(conn, "payment", event, event.external_id):
        return {"status": payment["status"], "duplicate": True}
    target = payment["status"]
    if event.status == "succeeded" and target in ("pending", "failed", "expired"):
        expired = one(conn, "SELECT clock_timestamp() >= %s AS expired", (order["reserve_until"],))["expired"]
        if expired and order["status"] in UNPAID:
            cancellation(conn, order, "system:reservation", "Срок резерва истёк", expired=True)
        if order["status"] == "awaiting_payment":
            conn.execute("""
                UPDATE reservations SET state='committed' FROM order_items i WHERE i.id=reservations.order_item_id
                AND i.order_id=%s AND reservations.state='held'
            """, (order["id"],))
            transition(conn, order, "paid", "integration:payment", occurred_at=event.occurred_at.isoformat())
            target = "succeeded"
        else:
            target = "refund_required"
    elif event.status == "failed" and target == "pending":
        target = "failed"
        notify(conn, order, f"payment_failed:{event.event_id}")
    elif event.status == "refunded" and target == "refund_required":
        target = "refunded"
    elif event.status == "refunded" and target != "refunded":
        conflict("Для этого платежа возврат пока не ожидается")
    if target != payment["status"]:
        conn.execute("UPDATE payments SET status=%s,updated_at=clock_timestamp() WHERE order_id=%s", (target, order["id"]))
        audit(conn, "integration:payment", "payment.status", "order", order["id"], status=target,
              occurred_at=event.occurred_at.isoformat(), external_id=event.external_id)
    return {"status": target, "duplicate": False}


def handoff(conn, order, courier_id, actor):
    if order["status"] != "ready":
        conflict("Передать можно только собранный заказ")
    order_id = str(order["id"])
    if courier_id is not None:
        one(conn, "SELECT id FROM users WHERE id=%s AND role='courier'", (courier_id,), "Курьер не найден")
    if sandbox("delivery") and courier_id is None:
        conflict("Для учебной доставки выберите курьера")
    try:
        if sandbox("delivery"):
            external_id = f"demo-delivery-{order_id}"
        else:
            data = send("delivery", "deliveries", courier_payload(order), order_id).json()
            external_id = validate_id(data["external_id"])
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        report_error(conn, "delivery", "handoff", order["id"], error)
        return None, "Сервис доставки временно недоступен. Заказ остается готовым к передаче"
    delivery = one(conn, """
        INSERT INTO deliveries(order_id,external_id,courier_id,status) VALUES (%s,%s,%s,'in_delivery') RETURNING *
    """, (order["id"], external_id, courier_id))
    transition(conn, order, "in_delivery", actor)
    return delivery, None


def delivery_event(conn, task, event, actor):
    order = one(conn, "SELECT * FROM orders WHERE id=%s", (task["order_id"],))
    if not record_event(conn, "delivery", event, task["external_id"]):
        return {"status": task["status"], "duplicate": True}
    if task["status"] != "delivered" and task["status"] != event.status:
        delivered_at = event.occurred_at if event.status == "delivered" else None
        conn.execute("UPDATE deliveries SET status=%s,delivered_at=%s,updated_at=clock_timestamp() WHERE order_id=%s",
                     (event.status, delivered_at, order["id"]))
        audit(conn, actor, "delivery.event", "order", order["id"], status=event.status, comment=event.comment,
              occurred_at=event.occurred_at.isoformat(), external_id=task["external_id"])
        if event.status == "delivered":
            transition(conn, order, "delivered", actor, occurred_at=event.occurred_at.isoformat())
        return {"status": event.status, "duplicate": False}
    return {"status": task["status"], "duplicate": False}


def send_notifications(conn, limit=10):
    queue = conn.execute("""
        SELECT * FROM notifications WHERE status IN ('pending','failed') AND next_attempt_at <= clock_timestamp()
        AND attempts < 5 ORDER BY id LIMIT %s FOR UPDATE SKIP LOCKED
    """, (limit,)).fetchall()
    for notice in queue:
        try:
            if not sandbox("notification"):
                send("notification", "notifications", {"recipient": notice["recipient"], "template": notice["event"].split(":")[0],
                     "parameters": notice["payload"]}, str(notice["id"]))
        except (httpx.HTTPError, ValueError) as error:
            report_error(conn, "notification", "send", notice["order_id"], error)
            conn.execute("""
                UPDATE notifications SET status='failed',attempts=attempts+1,last_error=%s,
                    next_attempt_at=clock_timestamp()+make_interval(secs=>30*(attempts+1)) WHERE id=%s
            """, (error_type(error), notice["id"]))
        else:
            conn.execute("""
                UPDATE notifications SET status='sent',attempts=attempts+1,last_error=NULL,sent_at=clock_timestamp() WHERE id=%s
            """, (notice["id"],))
    return len(queue)
