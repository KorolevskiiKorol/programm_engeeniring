from datetime import datetime, timezone
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request

from app.auth import Admin, actor
from app.db import DB, audit, lock_store, one, rows
from app.integrations import delivery_event, payment_event, sandbox, verify_signature
from app.schemas import ID, DeliveryEvent, DemoPayment, Label, PaymentEvent

router = APIRouter(prefix="/api", tags=["Интеграции и тестовый режим"])
Signature = Annotated[str | None, Header(alias="X-Signature")]


async def request_body(request: Request):
    return await request.body()


RawBody = Annotated[bytes, Depends(request_body)]


@router.post("/webhooks/payment", summary="Подписанное событие платежной системы")
def webhook_payment(data: PaymentEvent, body: RawBody, conn: DB, signature: Signature = None):
    verify_signature("payment", signature, body)
    lock_store(conn)
    return payment_event(conn, data)


@router.post("/webhooks/delivery", summary="Подписанное событие службы доставки")
def webhook_delivery(data: DeliveryEvent, body: RawBody, conn: DB, signature: Signature = None):
    verify_signature("delivery", signature, body)
    lock_store(conn)
    task = one(conn, "SELECT * FROM deliveries WHERE external_id=%s", (data.external_id,), "Доставка не найдена")
    return delivery_event(conn, task, data, "integration:delivery")


@router.get("/demo/payments/{external_id}", summary="Информация о тестовом платеже")
def view_demo_payment(external_id: Label, conn: DB):
    if not sandbox("payment"):
        raise HTTPException(404, "Учебная оплата отключена")
    return one(conn, "SELECT external_id,amount,currency,status FROM payments WHERE external_id=%s AND external_id LIKE 'demo-pay-%%'", (external_id,))


@router.post("/demo/payments/{external_id}/event", summary="Сымитировать результат платежа из Swagger")
def demo_payment_event(external_id: Label, data: DemoPayment, conn: DB, user: Admin):
    if not sandbox("payment"):
        raise HTTPException(404, "Учебная оплата отключена")
    lock_store(conn)
    payment = one(conn, "SELECT * FROM payments WHERE external_id=%s AND external_id LIKE 'demo-pay-%%'", (external_id,))
    event_id = data.event_id or str(uuid4())
    existing = conn.execute("SELECT payload FROM integration_events WHERE source='payment' AND event_id=%s", (event_id,)).fetchone()
    occurred_at = existing["payload"]["occurred_at"] if existing else datetime.now(timezone.utc)
    event = PaymentEvent(event_id=event_id, status=data.status, external_id=external_id,
                         amount=payment["amount"], currency=payment["currency"], occurred_at=occurred_at)
    return payment_event(conn, event)


@router.get("/admin/notifications", summary="Очередь и история отправки уведомлений")
def notifications(conn: DB, user: Admin, limit: Annotated[int, Query(ge=1, le=100)] = 20,
                  offset: Annotated[int, Query(ge=0)] = 0):
    return rows(conn, "SELECT * FROM notifications ORDER BY id DESC LIMIT %s OFFSET %s", (limit, offset))


@router.post("/admin/notifications/{notification_id}/retry", summary="Повторить отправку уведомления")
def retry_notification(notification_id: ID, conn: DB, user: Admin):
    row = one(conn, """
        UPDATE notifications SET attempts=0,status='pending',next_attempt_at=clock_timestamp(),last_error=NULL
        WHERE id=%s AND status='failed' RETURNING id,status
    """, (notification_id,), "Не найдено неотправленное уведомление")
    audit(conn, actor(user), "notification.retry", "notification", notification_id)
    return row


@router.get("/admin/integration-errors", summary="Ошибки внешних операций")
def integration_errors(conn: DB, user: Admin, limit: Annotated[int, Query(ge=1, le=100)] = 20,
                       offset: Annotated[int, Query(ge=0)] = 0):
    return rows(conn, "SELECT * FROM integration_errors ORDER BY id DESC LIMIT %s OFFSET %s", (limit, offset))
