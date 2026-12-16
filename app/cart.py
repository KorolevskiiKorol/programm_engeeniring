import secrets
from uuid import uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from app.auth import digest, unauthorized
from app.db import conflict, one, rows
from app.inventory import allocate, custom_quote, demands, recipes, sku_availability, stock_batches, substitute_rules
from app.schemas import Policy


def cart_for(conn, user, token, *, create=False):
    if user:
        if user["role"] != "customer":
            raise HTTPException(403, "Корзина доступна покупателям")
        row = conn.execute("SELECT id FROM carts WHERE user_id=%s", (user["id"],)).fetchone()
        if row or not create:
            return row["id"] if row else None
        return one(conn, "INSERT INTO carts(id,user_id) VALUES (%s,%s) RETURNING id", (uuid4(), user["id"]))["id"]
    if token:
        return one(conn, "SELECT id FROM carts WHERE guest_token_hash=%s", (digest(token),), "Гостевая корзина не найдена")["id"]
    raise unauthorized("Войдите как покупатель или создайте гостевую корзину")


def new_guest_cart(conn):
    token = secrets.token_urlsafe(32)
    cart_id = uuid4()
    conn.execute("INSERT INTO carts(id, guest_token_hash) VALUES (%s,%s)", (cart_id, digest(token)))
    return {"id": cart_id, "cart_token": token}


def cart_lines(conn, cart_id):
    items = rows(conn, """
        SELECT ci.*, p.name AS product_name, p.price, p.photos[1] AS photo, p.active AND c.active AS active
        FROM cart_items ci LEFT JOIN products p ON p.id=ci.product_id LEFT JOIN categories c ON c.id=p.category_id
        WHERE ci.cart_id=%s ORDER BY ci.id
    """, (cart_id,))
    parts = recipes(conn, [item["product_id"] for item in items if item["product_id"] is not None])
    result = []
    for item in items:
        line = {"id": item["id"], "product_id": item["product_id"], "quantity": item["quantity"], "photo": item["photo"],
                "name": item["product_name"] or "Индивидуальный букет", "custom_recipe": item["custom_recipe"],
                "recipe": parts[item["product_id"]], "unit_price": item["price"], "issue": None}
        if item["product_id"] is None:
            try:
                line["unit_price"], line["recipe"] = custom_quote(conn, item["custom_recipe"])
            except HTTPException as error:
                line["issue"] = error.detail
        elif not item["active"] or not line["recipe"]:
            line["issue"] = "Товар снят с продажи"
        line["line_total"] = line["unit_price"] * line["quantity"] if line["unit_price"] is not None else None
        result.append(line)
    return result


def cart_summary(conn, cart_id, slot=None, policy=Policy.approval):
    lines = cart_lines(conn, cart_id)
    for line in lines:
        if slot and line["product_id"] in slot["disabled_products"]:
            line["issue"] = "Товар недоступен на выбранную дату"
    batches = stock_batches(conn, slot["ends_at"] if slot else None)
    available = sku_availability(batches)
    rules = substitute_rules(conn)
    allocations, shortages = allocate(demands([line for line in lines if line["issue"] is None], rules, policy), available)
    substitutions = [{"item_id": item, "original_id": original, "replacement_id": new, "quantity": quantity}
                     for item, original, new, quantity in allocations if original != new]
    unavailable = {error["item_id"] for error in shortages}
    for line in lines:
        line["available"] = line["issue"] is None and line["id"] not in unavailable
    subtotal = sum(line["line_total"] or 0 for line in lines)
    fee = slot["delivery_fee"] if slot else None
    return {"id": cart_id, "items": lines, "subtotal": subtotal, "delivery_fee": fee,
            "total": subtotal + (fee or 0), "currency": "RUB", "shortages": shortages, "planned_substitutions": substitutions,
            "can_checkout": bool(lines) and all(line["available"] for line in lines)}


def ensure_line_available(conn, cart_id, item_id):
    current = cart_summary(conn, cart_id)
    line = next(item for item in current["items"] if item["id"] == item_id)
    if not current["can_checkout"]:
        conflict("Для указанных позиций недостаточно доступного остатка", item_id=item_id, product_id=line["product_id"],
                 issue=line["issue"], shortages=current["shortages"])
    return current


def upsert_item(conn, cart_id, data, *, increment=False):
    count = one(conn, "SELECT count(*) AS n FROM cart_items WHERE cart_id=%s", (cart_id,))["n"]
    if count >= 60 and (data.product_id is None or not conn.execute(
        "SELECT 1 FROM cart_items WHERE cart_id=%s AND product_id=%s", (cart_id, data.product_id)
    ).fetchone()):
        conflict("В корзине допускается до 60 позиций")
    row = conn.execute("""
        INSERT INTO cart_items(cart_id, product_id, custom_recipe, quantity) VALUES (%s,%s,%s,%s)
        ON CONFLICT (cart_id, product_id) DO UPDATE
        SET quantity=EXCLUDED.quantity + CASE WHEN %s THEN cart_items.quantity ELSE 0 END
        WHERE NOT %s OR cart_items.quantity + EXCLUDED.quantity <= 1000
        RETURNING id
    """, (cart_id, data.product_id, Jsonb(data.model_dump()["components"]) if data.components is not None else None,
          data.quantity, increment, increment)).fetchone()
    if row is None:
        conflict("В одной позиции допускается до 1000 единиц товара")
    return row["id"]
