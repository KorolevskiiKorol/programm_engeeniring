from fastapi import APIRouter
from psycopg.types.json import Jsonb

from app.auth import GuestToken, OptionalUser
from app.cart import cart_for, cart_summary, ensure_line_available, new_guest_cart, upsert_item
from app.db import DB, conflict, lock_store, one
from app.schemas import ID, CartItemInput, CartItemUpdate

router = APIRouter(prefix="/api/cart", tags=["Корзина"])


@router.post("/guest", status_code=201, summary="Создать гостевую корзину и получить X-Cart-Token")
def guest_cart(conn: DB):
    return new_guest_cart(conn)


@router.get("", summary="Корзина с актуальными ценами и наличием")
def read_cart(conn: DB, user: OptionalUser, token: GuestToken):
    return cart_summary(conn, cart_for(conn, user, token))


@router.post("/items", summary="Добавить товар или индивидуальный букет")
def add_item(data: CartItemInput, conn: DB, user: OptionalUser, token: GuestToken, increment: bool = False):
    lock_store(conn)
    cart_id = cart_for(conn, user, token, create=True)
    if data.product_id is not None:
        one(conn, "SELECT id FROM products WHERE id=%s", (data.product_id,), "Товар не найден")
    item_id = upsert_item(conn, cart_id, data, increment=increment)
    return ensure_line_available(conn, cart_id, item_id)


@router.patch("/items/{item_id}", summary="Изменить количество или состав индивидуального букета")
def update_item(item_id: ID, data: CartItemUpdate, conn: DB, user: OptionalUser, token: GuestToken):
    lock_store(conn)
    cart_id = cart_for(conn, user, token)
    item = one(conn, "SELECT * FROM cart_items WHERE id=%s AND cart_id=%s", (item_id, cart_id), "Позиция не найдена")
    recipe = item["custom_recipe"]
    if data.components is not None:
        if recipe is None:
            conflict("Состав готового товара задается в каталоге")
        recipe = data.model_dump()["components"]
    conn.execute("UPDATE cart_items SET quantity=%s, custom_recipe=%s WHERE id=%s",
                 (data.quantity, Jsonb(recipe) if recipe is not None else None, item_id))
    if data.quantity <= item["quantity"] and data.components is None:
        return cart_summary(conn, cart_id)
    return ensure_line_available(conn, cart_id, item_id)


@router.delete("/items/{item_id}", summary="Удалить позицию из корзины")
def delete_item(item_id: ID, conn: DB, user: OptionalUser, token: GuestToken):
    lock_store(conn)
    cart_id = cart_for(conn, user, token)
    one(conn, "DELETE FROM cart_items WHERE id=%s AND cart_id=%s RETURNING id", (item_id, cart_id), "Позиция не найдена")
    return cart_summary(conn, cart_id)
