from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime

from app.auth import Admin, Courier, Florist, actor
from app.db import DB, audit, conflict, lock_store, one, rows
from app.delivery import courier_payload
from app.integrations import delivery_event, handoff
from app.orders import (ORDER_LIST, cancellation, change_delivery, finish_assembly, notify, order_detail, order_for,
                        propose_substitution, transition)
from app.schemas import ID, CourierEvent, DeliveryChange, DeliveryEvent, Handoff, Note, ReplaceInput, Status, Visibility

router = APIRouter(prefix="/api", tags=["Обработка и доставка заказов"])


@router.get("/admin/orders", summary="Заказы с фильтрами по дате, статусу, интервалу и оплате")
def admin_orders(conn: DB, user: Admin, status: Status | None = None, slot_id: ID | None = None,
                 payment_status: Annotated[str | None, Query(pattern=r"^(unpaid|pending|succeeded|failed|expired|refund_required|refunded)$")] = None,
                 created_from: AwareDatetime | None = None, created_to: AwareDatetime | None = None, archived: bool = False,
                 limit: Annotated[int, Query(ge=1, le=100)] = 20, offset: Annotated[int, Query(ge=0)] = 0):
    return rows(conn, ORDER_LIST + """
        WHERE o.archive=%(archived)s AND (%(status)s::text IS NULL OR o.status=%(status)s)
        AND (%(slot)s::bigint IS NULL OR o.slot_id=%(slot)s)
        AND (%(payment)s::text IS NULL OR COALESCE(p.status,'unpaid')=%(payment)s)
        AND (%(start)s::timestamptz IS NULL OR o.created_at >= %(start)s)
        AND (%(finish)s::timestamptz IS NULL OR o.created_at < %(finish)s)
        ORDER BY o.created_at DESC LIMIT %(limit)s OFFSET %(offset)s
    """, dict(archived=archived, status=status, slot=slot_id, payment=payment_status, start=created_from,
              finish=created_to, limit=limit, offset=offset))


@router.get("/admin/operations/attention", summary="Просроченные заказы и операции, требующие внимания")
def attention(conn: DB, user: Admin):
    return rows(conn, ORDER_LIST + """
        WHERE NOT o.archive AND (o.cancellation_requested IS NOT NULL AND o.status IN ('paid','confirmed')
            OR p.status='refund_required' OR d.status='failed'
            OR o.status IN ('paid','confirmed','assembling') AND (o.delivery->>'ready_by')::timestamptz < clock_timestamp()
            OR o.status IN ('ready','in_delivery') AND (o.delivery->>'ends_at')::timestamptz < clock_timestamp())
        ORDER BY o.updated_at LIMIT 100
    """)


@router.get("/admin/orders/{order_id}", summary="Карточка заказа с оплатой, резервом и аудитом")
def admin_order(order_id: UUID, conn: DB, user: Admin):
    return order_detail(conn, order_for(conn, order_id, staff=True), "admin")


@router.post("/admin/orders/{order_id}/confirm", summary="Подтвердить оплаченный заказ")
def confirm(order_id: UUID, conn: DB, user: Admin):
    lock_store(conn)
    order = order_for(conn, order_id, staff=True)
    transition(conn, order, "confirmed", actor(user))
    return {"id": order_id, "status": order["status"]}


@router.post("/admin/orders/{order_id}/cancel", summary="Отменить заказ с указанием причины")
def cancel_order(order_id: UUID, data: Note, conn: DB, user: Admin):
    lock_store(conn)
    order = order_for(conn, order_id, staff=True)
    cancellation(conn, order, actor(user), data.reason)
    return {"id": order_id, "status": order["status"]}


@router.post("/admin/orders/{order_id}/cancel-request/reject", summary="Отклонить запрос отмены")
def reject_cancel_request(order_id: UUID, data: Note, conn: DB, user: Admin):
    lock_store(conn)
    order = order_for(conn, order_id, staff=True)
    if not order["cancellation_requested"] or order["status"] not in ("paid", "confirmed"):
        conflict("У заказа нет запроса отмены, который можно отклонить")
    conn.execute("UPDATE orders SET cancellation_requested=NULL,updated_at=clock_timestamp() WHERE id=%s", (order_id,))
    audit(conn, actor(user), "order.cancellation_rejected", "order", order_id, reason=data.reason)
    notify(conn, order, "cancellation_rejected", reason=data.reason)
    return {"id": order_id, "status": order["status"], "request_pending": False}


@router.post("/admin/orders/{order_id}/archive", summary="Архивировать завершенный или отмененный заказ")
def archive_order(order_id: UUID, data: Note, conn: DB, user: Admin):
    lock_store(conn)
    order = order_for(conn, order_id, staff=True)
    if order["status"] not in ("delivered", "cancelled"):
        conflict("Архивация доступна для доставленного или отмененного заказа")
    conn.execute("UPDATE orders SET archive=true,updated_at=clock_timestamp() WHERE id=%s", (order_id,))
    audit(conn, actor(user), "order.archived", "order", order_id, reason=data.reason)
    return {"id": order_id, "archived": True}


@router.patch("/admin/orders/{order_id}/delivery", summary="Изменить адрес или интервал с указанием причины")
def admin_change_delivery(order_id: UUID, data: DeliveryChange, conn: DB, user: Admin):
    lock_store(conn)
    order = order_for(conn, order_id, staff=True)
    if order["status"] in ("ready", "in_delivery", "delivered", "cancelled"):
        conflict("Изменить интервал можно до окончания сборки")
    change_delivery(conn, order, data, actor(user))
    return order_detail(conn, order_for(conn, order_id, staff=True), "admin")


@router.get("/florist/orders", summary="Очередь сборки по времени готовности")
def queue(conn: DB, user: Florist):
    return rows(conn, """
        SELECT id,status,(delivery->>'ready_by')::timestamptz AS ready_by,
               checkout->>'wishes' AS wishes FROM orders WHERE status IN ('confirmed','assembling')
        ORDER BY ready_by,created_at
    """)


@router.get("/florist/orders/{order_id}", summary="Карточка сборки букета")
def assembly_order(order_id: UUID, conn: DB, user: Florist):
    order = order_for(conn, order_id, staff=True)
    if order["status"] not in ("confirmed", "assembling", "ready"):
        conflict("Заказ недоступен для сборки")
    return order_detail(conn, order, "florist")


@router.post("/florist/orders/{order_id}/start", summary="Начать сборку")
def start(order_id: UUID, conn: DB, user: Florist):
    lock_store(conn)
    order = order_for(conn, order_id, staff=True)
    if order["cancellation_requested"]:
        conflict("Покупатель запросил отмену. Администратор должен обработать запрос")
    transition(conn, order, "assembling", actor(user))
    return {"id": order_id, "status": order["status"]}


@router.post("/florist/orders/{order_id}/finish", summary="Завершить сборку и списать зарезервированные партии")
def finish(order_id: UUID, conn: DB, user: Florist):
    lock_store(conn)
    order = order_for(conn, order_id, staff=True)
    finish_assembly(conn, order, actor(user))
    return {"id": order_id, "status": order["status"]}


@router.post("/florist/orders/{order_id}/substitutions", status_code=201, summary="Предложить или применить разрешенную замену")
def propose(order_id: UUID, data: ReplaceInput, conn: DB, user: Florist):
    lock_store(conn)
    return propose_substitution(conn, order_for(conn, order_id, staff=True), data, actor(user))


@router.post("/admin/orders/{order_id}/handoff", summary="Передать готовый заказ в доставку")
def admin_handoff(order_id: UUID, data: Handoff, conn: DB, user: Admin):
    lock_store(conn)
    task, error = handoff(conn, order_for(conn, order_id, staff=True), data.courier_id, actor(user))
    return JSONResponse({"detail": error}, status_code=502) if error else task


def courier_tasks(conn, courier_id, order_id=None):
    tasks = rows(conn, """
        SELECT o.id, o.checkout, o.delivery, d.status, d.external_id, d.delivered_at
        FROM deliveries d JOIN orders o ON o.id=d.order_id WHERE d.courier_id=%s
        AND (%s::uuid IS NULL OR d.order_id=%s) ORDER BY (o.delivery->>'starts_at')::timestamptz
    """, (courier_id, order_id, order_id))
    return [{**courier_payload(task), "status": task["status"], "external_id": task["external_id"],
             "delivered_at": task["delivered_at"]} for task in tasks]


@router.get("/courier/tasks", summary="Назначенные курьеру доставки")
def courier_list(conn: DB, user: Courier):
    return courier_tasks(conn, user["id"])


@router.get("/courier/tasks/{order_id}", summary="Данные конкретной доставки")
def courier_task(order_id: UUID, conn: DB, user: Courier):
    tasks = courier_tasks(conn, user["id"], order_id)
    if not tasks:
        raise HTTPException(404, "Задание не найдено")
    return tasks[0]


@router.post("/courier/tasks/{order_id}/events", summary="Зафиксировать вручение или проблему доставки")
def courier_status(order_id: UUID, data: CourierEvent, conn: DB, user: Courier):
    lock_store(conn)
    task = one(conn, "SELECT * FROM deliveries WHERE order_id=%s AND courier_id=%s", (order_id, user["id"]))
    event = DeliveryEvent(external_id=task["external_id"], **data.model_dump())
    return delivery_event(conn, task, event, actor(user))


@router.get("/admin/reviews", summary="Все отзывы для модерации")
def admin_reviews(conn: DB, user: Admin, limit: Annotated[int, Query(ge=1, le=100)] = 20,
                  offset: Annotated[int, Query(ge=0)] = 0):
    return rows(conn, "SELECT * FROM reviews ORDER BY created_at DESC LIMIT %s OFFSET %s", (limit, offset))


@router.patch("/admin/reviews/{review_id}", summary="Изменить видимость отзыва")
def moderate_review(review_id: ID, data: Visibility, conn: DB, user: Admin):
    review = one(conn, "UPDATE reviews SET visible=%s WHERE id=%s RETURNING *", (data.visible, review_id))
    audit(conn, actor(user), "review.visibility", "review", review_id, visible=data.visible)
    return review
