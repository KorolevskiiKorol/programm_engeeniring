from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Query
from fastapi.responses import JSONResponse

from app.auth import Customer, GuestToken, OptionalUser, actor
from app.cart import cart_for
from app.db import DB, audit, conflict, lock_store, one, rows
from app.delivery import select_slot, snapshot
from app.integrations import start_payment
from app.orders import (BEFORE_ASSEMBLY, ORDER_LIST, UNPAID, apply_substitution, cancellation, change_delivery, checkout,
                        expire_orders, order_detail, order_for, pricing, substitution_audit)
from app.schemas import ID, Checkout, Decision, DeliveryChange, Note, OrderCreated, PaymentView, ReviewInput

router = APIRouter(prefix="/api", tags=["Оформление и заказы"])


@router.post("/checkout/quote", summary="Проверить корзину, доставку и итог до оформления")
def quote(data: Checkout, conn: DB, user: OptionalUser, token: GuestToken):
    cart_id = cart_for(conn, user, token)
    slot = select_slot(conn, data.slot_id, data.postal_code)
    result = pricing(conn, cart_id, data, slot)
    result["delivery"] = snapshot(slot, data.postal_code, data.address)
    result["substitution_policy"] = data.substitution_policy
    return result


@router.post("/checkout", response_model=OrderCreated, status_code=201, summary="Создать заказ и зарезервировать комплектующие и доставку")
def create_order(data: Checkout, conn: DB, user: OptionalUser, token: GuestToken,
                 key: Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[A-Za-z0-9._-]{8,100}$", examples=["flower-order-001"])]):
    lock_store(conn)
    expire_orders(conn)
    cart_id = cart_for(conn, user, token)
    return checkout(conn, cart_id, data, key, actor(user))


@router.get("/orders", summary="Мои заказы или заказы гостевой корзины")
def customer_orders(conn: DB, user: OptionalUser, token: GuestToken,
                    limit: Annotated[int, Query(ge=1, le=100)] = 20, offset: Annotated[int, Query(ge=0)] = 0):
    return rows(conn, ORDER_LIST + " WHERE o.cart_id=%s ORDER BY o.created_at DESC LIMIT %s OFFSET %s",
                (cart_for(conn, user, token), limit, offset))


@router.get("/orders/{order_id}", summary="Мой заказ и его история")
def get_order(order_id: UUID, conn: DB, user: OptionalUser, token: GuestToken):
    order = order_for(conn, order_id, cart_for(conn, user, token))
    return order_detail(conn, order)


@router.post("/orders/{order_id}/payment", response_model=PaymentView, summary="Создать платеж и получить ссылку")
def pay_order(order_id: UUID, conn: DB, user: OptionalUser, token: GuestToken):
    lock_store(conn)
    order = order_for(conn, order_id, cart_for(conn, user, token))
    payment, error = start_payment(conn, order, actor(user))
    return JSONResponse({"detail": error}, status_code=502) if error else payment


@router.post("/orders/{order_id}/cancel-request", summary="Запросить отмену до начала сборки")
def request_cancel(order_id: UUID, data: Note, conn: DB, user: OptionalUser, token: GuestToken):
    lock_store(conn)
    order = order_for(conn, order_id, cart_for(conn, user, token))
    if order["status"] not in BEFORE_ASSEMBLY:
        conflict("Самостоятельная отмена доступна до начала сборки")
    if order["status"] in UNPAID:
        cancellation(conn, order, actor(user), data.reason)
        return {"status": "cancelled", "request_pending": False}
    conn.execute("UPDATE orders SET cancellation_requested=%s,updated_at=clock_timestamp() WHERE id=%s", (data.reason, order_id))
    audit(conn, actor(user), "order.cancellation_requested", "order", order_id, reason=data.reason)
    return {"status": order["status"], "request_pending": True}


@router.patch("/orders/{order_id}/delivery", summary="Изменить доставку до начала сборки")
def customer_change_delivery(order_id: UUID, data: DeliveryChange, conn: DB, user: OptionalUser, token: GuestToken):
    lock_store(conn)
    order = order_for(conn, order_id, cart_for(conn, user, token))
    if order["status"] not in BEFORE_ASSEMBLY:
        conflict("Изменить доставку самостоятельно можно до начала сборки")
    change_delivery(conn, order, data, actor(user))
    return order_detail(conn, order_for(conn, order_id, order["cart_id"]))


@router.post("/orders/{order_id}/substitutions/{proposal_id}/decision", summary="Согласовать или отклонить замену компонента")
def decide(order_id: UUID, proposal_id: ID, data: Decision, conn: DB, user: OptionalUser, token: GuestToken):
    lock_store(conn)
    order = order_for(conn, order_id, cart_for(conn, user, token))
    proposal = one(conn, """
        SELECT s.* FROM substitutions s JOIN order_items i ON i.id=s.item_id
        WHERE s.id=%s AND i.order_id=%s
    """, (proposal_id, order_id), "Предложение не найдено")
    if order["status"] not in ("confirmed", "assembling") or proposal["status"] != "pending":
        conflict("Замена уже обработана или заказ вышел из сборки")
    if data.accept:
        apply_substitution(conn, order, proposal, actor(user))
    else:
        conn.execute("UPDATE substitutions SET status='rejected',decided_at=clock_timestamp() WHERE id=%s", (proposal_id,))
        substitution_audit(conn, order, proposal_id, actor(user), "rejected")
    return one(conn, "SELECT * FROM substitutions WHERE id=%s", (proposal_id,))


@router.post("/orders/{order_id}/review", status_code=201, summary="Оставить отзыв о доставленном заказе")
def add_review(order_id: UUID, data: ReviewInput, conn: DB, user: Customer):
    order = order_for(conn, order_id, cart_for(conn, user, None))
    if order["status"] != "delivered":
        conflict("Отзыв можно оставить после доставки")
    result = conn.execute("""
        INSERT INTO reviews(order_id,user_id,rating,text) VALUES (%s,%s,%s,%s)
        ON CONFLICT (order_id) DO NOTHING RETURNING *
    """, (order_id, user["id"], data.rating, data.text)).fetchone()
    if not result:
        conflict("Отзыв об этом заказе уже оставлен")
    return result


@router.get("/reviews", tags=["Каталог и доставка"], summary="Опубликованные отзывы")
def public_reviews(conn: DB, product_id: ID | None = None, limit: Annotated[int, Query(ge=1, le=100)] = 20,
                   offset: Annotated[int, Query(ge=0)] = 0):
    return rows(conn, """
        SELECT r.id,r.rating,r.text,r.created_at FROM reviews r WHERE r.visible
        AND (%s::bigint IS NULL OR EXISTS (SELECT 1 FROM order_items i WHERE i.order_id=r.order_id AND i.product_id=%s))
        ORDER BY r.created_at DESC,r.id DESC LIMIT %s OFFSET %s
    """, (product_id, product_id, limit, offset))
