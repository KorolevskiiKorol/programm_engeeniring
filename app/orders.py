import json
from datetime import datetime
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.auth import digest
from app.cart import cart_summary
from app.db import audit, conflict, one, rows, settings
from app.delivery import select_slot, snapshot
from app.inventory import (active_order_stock, actual_recipe, allocate, demands, reserve, sku_availability,
                           stock_batches, substitute_rules)
from app.schemas import Policy

UNPAID = ("created", "awaiting_payment")
BEFORE_ASSEMBLY = (*UNPAID, "paid", "confirmed")
TRANSITIONS = {
    "created": {"awaiting_payment", "cancelled"},
    "awaiting_payment": {"paid", "cancelled"},
    "paid": {"confirmed", "cancelled"},
    "confirmed": {"assembling", "cancelled"},
    "assembling": {"ready", "cancelled"},
    "ready": {"in_delivery", "cancelled"},
    "in_delivery": {"delivered"},
    "delivered": set(),
    "cancelled": set(),
}
NOTICE = {"paid": "payment_succeeded", "confirmed": "order_confirmed",
          "in_delivery": "order_in_delivery", "delivered": "order_delivered"}
ORDER_LIST = """
    SELECT o.id, o.status, o.delivery, o.subtotal, o.delivery_fee, o.subtotal+o.delivery_fee AS total,
           o.created_at, o.updated_at, o.reserve_until, o.cancellation_requested, o.archive, o.version,
           p.status AS payment_status, d.status AS delivery_status
    FROM orders o LEFT JOIN payments p ON p.order_id=o.id LEFT JOIN deliveries d ON d.order_id=o.id
"""


def order_for(conn, order_id, cart_id=None, *, staff=False):
    return one(conn, "SELECT * FROM orders WHERE id=%s AND (%s OR cart_id=%s)", (order_id, staff, cart_id), "Заказ не найден")


def notify(conn, order, event, **payload):
    conn.execute("""
        INSERT INTO notifications(order_id,event,recipient,payload) VALUES (%s,%s,%s,%s)
        ON CONFLICT (order_id,event) DO NOTHING
    """, (order["id"], event, order["checkout"]["buyer_email"], Jsonb({"order_id": str(order["id"]), **payload})))


def transition(conn, order, target, actor, **details):
    previous = order["status"]
    if target not in TRANSITIONS[previous]:
        conflict("Недопустимый переход статуса", current=previous, requested=target)
    conn.execute("""
        UPDATE orders SET status=%s, updated_at=clock_timestamp(),
        cancellation_requested=CASE WHEN %s='cancelled' THEN NULL ELSE cancellation_requested END WHERE id=%s
    """, (target, target, order["id"]))
    audit(conn, actor, "order.status", "order", order["id"], previous=previous, status=target, **details)
    order["status"] = target
    if target in NOTICE:
        notify(conn, order, NOTICE[target], status=target)


def pricing(conn, cart_id, data, slot):
    if data.substitution_policy not in slot["substitution_policies"]:
        conflict("Выбранное правило замены недоступно на эту дату", allowed=slot["substitution_policies"])
    # Approval orders hold the original stems. Each future proposal requires a buyer decision.
    allocation_policy = Policy.equivalent if data.substitution_policy == Policy.equivalent else Policy.none
    return cart_summary(conn, cart_id, slot, allocation_policy)


def checkout(conn, cart_id, data, key, actor):
    request_hash = digest(json.dumps(data.model_dump(mode="json"), sort_keys=True, ensure_ascii=False))
    prior = conn.execute("SELECT * FROM orders WHERE cart_id=%s AND idempotency_key=%s", (cart_id, key)).fetchone()
    if prior:
        if prior["request_hash"] != request_hash:
            conflict("Этот Idempotency-Key уже использован для другого запроса")
        return order_totals(prior)
    slot = select_slot(conn, data.slot_id, data.postal_code)
    summary = pricing(conn, cart_id, data, slot)
    if not summary["can_checkout"]:
        conflict("Проверьте корзину. Часть позиций недоступна на выбранное время" if summary["items"] else "Корзина пуста",
                 items=[{"id": line["id"], "product_id": line["product_id"], "name": line["name"], "issue": line["issue"]}
                        for line in summary["items"] if not line["available"]], shortages=summary["shortages"])
    if data.expected_total is not None and data.expected_total != summary["total"]:
        conflict("Итог изменился. Подтвердите актуальную сумму", total=summary["total"])
    delivery = snapshot(slot, data.postal_code, data.address)
    reserve_minutes = settings(conn)["reserve_minutes"]
    payload = data.model_dump(mode="json", exclude={"expected_total", "slot_id", "address", "postal_code"})
    order = one(conn, """
        INSERT INTO orders(id,cart_id,idempotency_key,request_hash,status,checkout,slot_id,delivery,subtotal,delivery_fee,reserve_until)
        VALUES (%s,%s,%s,%s,'created',%s,%s,%s,%s,%s,LEAST(clock_timestamp()+make_interval(mins=>%s),%s)) RETURNING *
    """, (uuid4(), cart_id, key, request_hash, Jsonb(payload), slot["id"], Jsonb(delivery), summary["subtotal"],
          summary["delivery_fee"], reserve_minutes, slot["ready_by"]))
    items = []
    for line in summary["items"]:
        item = one(conn, """
            INSERT INTO order_items(order_id,product_id,name,quantity,unit_price,original_recipe,actual_recipe)
            VALUES (%s,%s,%s,%s,%s,%s,'[]') RETURNING id
        """, (order["id"], line["product_id"], line["name"], line["quantity"], line["unit_price"], Jsonb(line["recipe"])))
        items.append({**line, "id": item["id"]})
    batches = stock_batches(conn, slot["ends_at"])
    policy = Policy.equivalent if data.substitution_policy == Policy.equivalent else Policy.none
    allocations, shortages = allocate(demands(items, substitute_rules(conn), policy), sku_availability(batches))
    if shortages:
        conflict("Не удалось подтвердить наличие", shortages=shortages)
    reserve(conn, allocations, batches, "held")
    audit(conn, actor, "order.status", "order", order["id"], status="created", reserve_minutes=reserve_minutes,
          substitution_policy=data.substitution_policy.value)
    for item in items:
        conn.execute("UPDATE order_items SET actual_recipe=%s WHERE id=%s", (Jsonb(actual_recipe(conn, item["id"])), item["id"]))
    for item_id, original, sku, quantity in allocations:
        if original != sku:
            replacement = one(conn, """
                INSERT INTO substitutions(item_id,original_id,replacement_id,quantity,status,reason,decided_at)
                VALUES (%s,%s,%s,%s,'accepted','Правило эквивалентной замены',clock_timestamp()) RETURNING id
            """, (item_id, original, sku, quantity))
            substitution_audit(conn, order, replacement["id"], actor, "accepted", original_id=original, replacement_id=sku, quantity=quantity)
    conn.execute("DELETE FROM cart_items WHERE cart_id=%s", (cart_id,))
    return order_totals(order)


def order_totals(order):
    return {"id": order["id"], "status": order["status"], "subtotal": order["subtotal"], "delivery_fee": order["delivery_fee"],
            "total": order["subtotal"] + order["delivery_fee"], "currency": "RUB", "reserve_until": order["reserve_until"],
            "version": order["version"]}


def order_detail(conn, order, audience="customer"):
    order_id = order["id"]
    result = {**order_totals(order), "created_at": order["created_at"], "updated_at": order["updated_at"],
              "checkout": order["checkout"], "delivery": order["delivery"], "cancellation_requested": order["cancellation_requested"],
              "archive": order["archive"]}
    result["items"] = rows(conn, "SELECT * FROM order_items WHERE order_id=%s ORDER BY id", (order_id,))
    result["substitutions"] = rows(conn, """
        SELECT s.*, a.name AS original_name, b.name AS replacement_name, 0 AS price_change
        FROM substitutions s JOIN order_items i ON i.id=s.item_id JOIN skus a ON a.id=s.original_id
        JOIN skus b ON b.id=s.replacement_id WHERE i.order_id=%s ORDER BY s.id
    """, (order_id,))
    result["history"] = rows(conn, """
        SELECT action, details->>'status' AS status, created_at FROM audit_log
        WHERE entity='order' AND entity_id=%s AND action IN ('order.status','order.substitution','order.delivery_changed', 'delivery.event')
        ORDER BY id
    """, (str(order_id),))
    if audience == "florist":
        result["checkout"] = {key: order["checkout"][key] for key in ("wishes", "card_text", "substitution_policy")}
        result["delivery"] = {"ready_by": order["delivery"]["ready_by"]}
        policy = result["checkout"]["substitution_policy"]
        rules = substitute_rules(conn)
        result["replacement_options"] = {
            line["sku_id"]: [rule for rule in rules[line["sku_id"]] if policy == Policy.approval or rule["equivalent"]]
            for item in result["items"] for line in item["original_recipe"]
            if line["allow_substitution"] and policy != Policy.none
        }
        return result
    result["payment"] = conn.execute("SELECT * FROM payments WHERE order_id=%s", (order_id,)).fetchone()
    result["delivery_status"] = conn.execute("SELECT status, delivered_at FROM deliveries WHERE order_id=%s", (order_id,)).fetchone()
    if audience == "admin":
        result["reservations"] = rows(conn, """
            SELECT r.*, b.lot, b.expires_at FROM reservations r JOIN order_items i ON i.id=r.order_item_id
            JOIN batches b ON b.id=r.batch_id WHERE i.order_id=%s ORDER BY r.id
        """, (order_id,))
        result["audit"] = rows(conn, "SELECT * FROM audit_log WHERE entity='order' AND entity_id=%s ORDER BY id", (str(order_id),))
        result["delivery_task"] = conn.execute("SELECT * FROM deliveries WHERE order_id=%s", (order_id,)).fetchone()
    return result


def cancellation(conn, order, actor, reason, *, expired=False):
    transition(conn, order, "cancelled", actor, reason=reason)
    conn.execute("""
        UPDATE reservations SET state='released' FROM order_items i WHERE i.id=reservations.order_item_id
        AND i.order_id=%s AND reservations.state IN ('held','committed')
    """, (order["id"],))
    conn.execute("""
        UPDATE payments SET status=CASE WHEN status='succeeded' THEN 'refund_required' ELSE 'expired' END,
        updated_at=clock_timestamp() WHERE order_id=%s AND status IN ('succeeded','pending','failed')
    """, (order["id"],))
    for proposal in rows(conn, """
        UPDATE substitutions s SET status='rejected',decided_at=clock_timestamp()
        FROM order_items i WHERE i.id=s.item_id AND i.order_id=%s AND s.status='pending' RETURNING s.id
    """, (order["id"],)):
        substitution_audit(conn, order, proposal["id"], actor, "rejected", reason=reason)
    notify(conn, order, "reserve_expired" if expired else "order_cancelled", status="cancelled")


def expire_orders(conn):
    stale = rows(conn, "SELECT * FROM orders WHERE status=ANY(%s) AND reserve_until <= clock_timestamp() LIMIT 100", (list(UNPAID),))
    for order in stale:
        cancellation(conn, order, "system:reservation", "Срок резерва истёк", expired=True)
    return len(stale)


def change_delivery(conn, order, data, actor):
    if data.expected_version is not None and data.expected_version != order["version"]:
        conflict("Заказ изменился. Обновите карточку перед повтором", version=order["version"])
    same_slot = order["slot_id"] == data.slot_id
    slot = select_slot(conn, data.slot_id, data.postal_code, same_slot)
    if not same_slot and slot["delivery_fee"] != order["delivery_fee"]:
        conflict("Для переноса выберите интервал с тем же тарифом", delivery_fee=slot["delivery_fee"])
    products = rows(conn, "SELECT product_id FROM order_items WHERE order_id=%s", (order["id"],))
    if any(item["product_id"] in slot["disabled_products"] for item in products):
        conflict("На эту дату действуют ограничения ассортимента заказа")
    if order["checkout"]["substitution_policy"] not in slot["substitution_policies"]:
        conflict("На эту дату действует другое правило замены")
    if active_order_stock(conn, order["id"], slot["ends_at"]):
        conflict("Срок годности зарезервированной партии не покрывает новый интервал")
    delivery = snapshot(slot, data.postal_code, data.address)
    conn.execute("""
        UPDATE orders SET slot_id=%s, delivery=%s,
            reserve_until=CASE WHEN status IN ('created','awaiting_payment') THEN LEAST(reserve_until,%s) ELSE reserve_until END,
            updated_at=clock_timestamp() WHERE id=%s
    """, (slot["id"], Jsonb(delivery), slot["ready_by"], order["id"]))
    audit(conn, actor, "order.delivery_changed", "order", order["id"], previous_slot=order["slot_id"], slot_id=data.slot_id, reason=data.reason)


def finish_assembly(conn, order, actor):
    if order["status"] != "assembling":
        conflict("Завершить можно только начатую сборку")
    if conn.execute("""
        SELECT 1 FROM substitutions s JOIN order_items i ON i.id=s.item_id
        WHERE i.order_id=%s AND s.status='pending'
    """, (order["id"],)).fetchone():
        conflict("Сначала получите решение покупателя по предложенным заменам")
    stale = active_order_stock(conn, order["id"], datetime.fromisoformat(order["delivery"]["ends_at"]), valid_now=True)
    if stale:
        conflict("Партия неприменима к заказу. Замените компонент или отмените заказ", batches=stale)
    conn.execute("""
        UPDATE batches b SET quantity=b.quantity - t.quantity FROM (
            SELECT r.batch_id, SUM(r.quantity)::integer AS quantity FROM reservations r JOIN order_items i ON i.id=r.order_item_id
            WHERE i.order_id=%s AND r.state='committed' GROUP BY r.batch_id
        ) t WHERE b.id=t.batch_id
    """, (order["id"],))
    conn.execute("""
        UPDATE reservations SET state='consumed' FROM order_items i WHERE i.id=reservations.order_item_id
        AND i.order_id=%s AND reservations.state='committed'
    """, (order["id"],))
    transition(conn, order, "ready", actor)


def substitution_audit(conn, order, proposal_id, actor, status, **details):
    audit(conn, actor, "order.substitution", "order", order["id"], substitution_id=proposal_id, status=status, **details)


def apply_substitution(conn, order, proposal, actor):
    old_parts = rows(conn, """
        SELECT * FROM reservations WHERE order_item_id=%s AND original_sku=%s AND sku_id=%s AND state='committed' ORDER BY id
    """, (proposal["item_id"], proposal["original_id"], proposal["original_id"]))
    if sum(part["quantity"] for part in old_parts) < proposal["quantity"]:
        conflict("Исходный компонент уже заменен или доступен в меньшем количестве")
    remaining = proposal["quantity"]
    for part in old_parts:
        qty = min(remaining, part["quantity"])
        if qty == part["quantity"]:
            conn.execute("UPDATE reservations SET state='released' WHERE id=%s", (part["id"],))
        else:
            conn.execute("UPDATE reservations SET quantity=quantity-%s WHERE id=%s", (qty, part["id"]))
            conn.execute("""
                INSERT INTO reservations(order_item_id,batch_id,original_sku,sku_id,quantity,state)
                VALUES (%s,%s,%s,%s,%s,'released')
            """, (part["order_item_id"], part["batch_id"], part["original_sku"], part["sku_id"], qty))
        remaining -= qty
        if not remaining:
            break
    reserve(conn, [(proposal["item_id"], proposal["original_id"], proposal["replacement_id"], proposal["quantity"])],
            stock_batches(conn, datetime.fromisoformat(order["delivery"]["ends_at"])), "committed")
    conn.execute("UPDATE order_items SET actual_recipe=%s WHERE id=%s",
                 (Jsonb(actual_recipe(conn, proposal["item_id"])), proposal["item_id"]))
    conn.execute("UPDATE substitutions SET status='accepted',decided_at=clock_timestamp() WHERE id=%s", (proposal["id"],))
    substitution_audit(conn, order, proposal["id"], actor, "accepted")


def propose_substitution(conn, order, data, actor):
    policy = order["checkout"]["substitution_policy"]
    if order["status"] not in ("confirmed", "assembling") or policy == Policy.none:
        conflict("В текущем состоянии или с выбранным правилом замена недоступна")
    item = one(conn, "SELECT * FROM order_items WHERE id=%s AND order_id=%s", (data.item_id, order["id"]))
    if not any(p["sku_id"] == data.original_id and p["allow_substitution"] for p in item["original_recipe"]):
        conflict("Для этого компонента замена запрещена")
    rule = next((r for r in substitute_rules(conn)[data.original_id] if r["replacement_id"] == data.replacement_id), None)
    if not rule or (policy == Policy.equivalent and not rule["equivalent"]):
        conflict("Предложенный SKU не входит в список разрешенных замен")
    original_qty = sum(part["quantity"] for part in item["actual_recipe"]
                       if part["original_id"] == data.original_id and part["sku_id"] == data.original_id)
    if data.quantity > original_qty:
        conflict("Количество для замены превышает остаток исходного компонента в заказе")
    availability = sku_availability(stock_batches(conn, datetime.fromisoformat(order["delivery"]["ends_at"])))
    if data.quantity > availability[data.replacement_id]:
        conflict("Недостаточный остаток альтернативного SKU", sku_id=data.replacement_id)
    proposal = conn.execute("""
        INSERT INTO substitutions(item_id,original_id,replacement_id,quantity,status,reason)
        VALUES (%s,%s,%s,%s,'pending',%s) ON CONFLICT DO NOTHING RETURNING *
    """, (data.item_id, data.original_id, data.replacement_id, data.quantity, data.reason)).fetchone()
    if proposal is None:
        conflict("Для этого компонента уже ожидается согласование")
    substitution_audit(conn, order, proposal["id"], actor, "proposed", original_id=data.original_id,
                       replacement_id=data.replacement_id, quantity=data.quantity, reason=data.reason)
    if policy == Policy.equivalent:
        apply_substitution(conn, order, proposal, actor)
        return one(conn, "SELECT * FROM substitutions WHERE id=%s", (proposal["id"],))
    notify(conn, order, f"substitution_proposed:{proposal['id']}", substitution_id=proposal["id"])
    return proposal
