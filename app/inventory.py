from collections import defaultdict, deque
from dataclasses import dataclass

from app.db import conflict, rows, settings
from app.schemas import Policy

VARIATION = "Оттенок, форма и размер натуральных цветов могут отличаться от фотографии. Замены зависят от выбранного правила."
LIVE_RESERVATION = "(r.state='committed' OR (r.state='held' AND o.reserve_until > clock_timestamp()))"


def stock_batches(conn, valid_until=None):
    return rows(conn, f"""
        SELECT b.*, s.name AS sku_name, s.code, s.active,
               (b.expires_at IS NULL OR b.expires_at > COALESCE(%s::timestamptz, clock_timestamp())) AS fresh,
               COALESCE(SUM(r.quantity) FILTER (WHERE {LIVE_RESERVATION}), 0) AS reserved
        FROM batches b JOIN skus s ON s.id=b.sku_id
        LEFT JOIN reservations r ON r.batch_id=b.id
        LEFT JOIN order_items oi ON oi.id=r.order_item_id LEFT JOIN orders o ON o.id=oi.order_id
        GROUP BY b.id, s.id ORDER BY b.sku_id, b.expires_at NULLS LAST, b.id
    """, (valid_until,))


def sku_availability(batches):
    stock = defaultdict(int)
    for batch in batches:
        if batch["fresh"] and batch["active"]:
            stock[batch["sku_id"]] += batch["quantity"] - batch["reserved"]
    return stock


def substitute_rules(conn):
    result = defaultdict(list)
    for rule in rows(conn, """
        SELECT ss.*, s.name, s.color FROM sku_substitutions ss JOIN skus s ON s.id=ss.replacement_id
        WHERE s.active ORDER BY ss.equivalent DESC, ss.replacement_id
    """):
        result[rule["original_id"]].append(rule)
    return result


def recipes(conn, product_ids):
    result = defaultdict(list)
    for line in rows(conn, """
        SELECT r.*, s.name, s.code, s.kind, s.color FROM recipes r JOIN skus s ON s.id=r.sku_id
        WHERE r.product_id=ANY(%s) ORDER BY r.product_id, r.sku_id
    """, (product_ids,)):
        product_id = line.pop("product_id")
        result[product_id].append(line)
    return result


def custom_quote(conn, components):
    config = settings(conn)
    ids = [line["sku_id"] for line in components]
    skus = {sku["id"]: sku for sku in rows(conn, "SELECT * FROM skus WHERE id=ANY(%s)", (ids,))}
    price = config["custom_fee"]
    recipe = []
    stems = 0
    for line in components:
        sku = skus.get(line["sku_id"])
        if not sku or not sku["custom_allowed"] or not sku["active"] or sku["kind"] == "accessory":
            conflict("Компонент недоступен в конструкторе", sku_id=line["sku_id"])
        if sku["kind"] == "stem":
            stems += line["quantity"]
        price += sku["unit_price"] * line["quantity"]
        recipe.append({**line, "name": sku["name"], "code": sku["code"], "kind": sku["kind"], "color": sku["color"],
                       "allow_substitution": sku["kind"] == "stem"})
    if not config["custom_min_stems"] <= stems <= config["custom_max_stems"]:
        conflict("Количество стеблей выходит за пределы конструктора",
                 min_stems=config["custom_min_stems"], max_stems=config["custom_max_stems"])
    return price, recipe


@dataclass(frozen=True)
class Demand:
    item_id: int
    sku_id: int
    quantity: int
    alternatives: tuple[int, ...]


def demands(lines, alternatives, policy):
    result = []
    for item in lines:
        for part in item["recipe"]:
            sku_id = part["sku_id"]
            options = []
            if part["allow_substitution"] and policy != Policy.none:
                options = [rule["replacement_id"] for rule in alternatives.get(sku_id, [])
                           if policy == Policy.approval or rule["equivalent"]]
            result.append(Demand(item["id"], sku_id, item["quantity"] * part["quantity"], (sku_id, *options)))
    return result


def allocate(requirements, stock):
    """Find a feasible assignment, rerouting previous allocations when components share substitutes."""
    source, sink = ("source", 0), ("sink", 0)
    capacities = defaultdict(dict)

    def edge(start, end, amount):
        capacities[start][end] = amount
        capacities[end][start] = 0

    for index, demand in enumerate(requirements):
        edge(source, ("demand", index), demand.quantity)
        for sku in demand.alternatives:
            if stock.get(sku, 0) > 0:
                edge(("demand", index), ("sku", sku), demand.quantity)
    for sku, amount in stock.items():
        if amount > 0 and ("sku", sku) in capacities:
            edge(("sku", sku), sink, amount)
    while True:
        queue = deque([source])
        previous = {source: None}
        while queue and sink not in previous:
            node = queue.popleft()
            for neighbor, available in capacities[node].items():
                if available > 0 and neighbor not in previous:
                    previous[neighbor] = node
                    queue.append(neighbor)
        if sink not in previous:
            break
        path = []
        end = sink
        while end != source:
            start = previous[end]
            path.append((start, end))
            end = start
        amount = min(capacities[start][end] for start, end in path)
        for start, end in path:
            capacities[start][end] -= amount
            capacities[end][start] += amount
    allocations, shortages = [], []
    for index, demand in enumerate(requirements):
        node = ("demand", index)
        missing = capacities[source][node]
        if missing:
            shortages.append({"item_id": demand.item_id, "sku_id": demand.sku_id, "missing_quantity": missing})
        for sku in demand.alternatives:
            qty = capacities.get(("sku", sku), {}).get(node, 0)
            if qty:
                allocations.append((demand.item_id, demand.sku_id, sku, qty))
    return allocations, shortages


def reserve(conn, allocations, batches, state):
    by_sku = defaultdict(list)
    for batch in batches:
        if batch["fresh"] and batch["active"] and batch["quantity"] > batch["reserved"]:
            by_sku[batch["sku_id"]].append([batch["id"], batch["quantity"] - batch["reserved"]])
    for item_id, original, sku_id, remaining in allocations:
        for batch in by_sku[sku_id]:
            qty = min(remaining, batch[1])
            if qty:
                conn.execute("""
                    INSERT INTO reservations(order_item_id, batch_id, original_sku, sku_id, quantity, state)
                    VALUES (%s, %s, %s, %s, %s, %s)
                """, (item_id, batch[0], original, sku_id, qty, state))
                batch[1] -= qty
                remaining -= qty
            if not remaining:
                break
        if remaining:
            conflict("Не удалось зарезервировать партию", sku_id=sku_id)


def actual_recipe(conn, item_id):
    return rows(conn, """
        SELECT r.original_sku AS original_id, r.sku_id, s.name, s.code, SUM(r.quantity) AS quantity
        FROM reservations r JOIN skus s ON s.id=r.sku_id WHERE r.order_item_id=%s AND r.state <> 'released'
        GROUP BY r.original_sku, r.sku_id, s.id ORDER BY r.original_sku, r.sku_id
    """, (item_id,))


def active_order_stock(conn, order_id, new_ends_at=None, valid_now=False):
    return rows(conn, """
        SELECT r.id, r.batch_id, r.quantity, r.sku_id FROM reservations r
        JOIN order_items i ON i.id=r.order_item_id JOIN batches b ON b.id=r.batch_id
        WHERE i.order_id=%s AND r.state IN ('held','committed') AND b.expires_at IS NOT NULL
          AND b.expires_at <= GREATEST(%s::timestamptz, CASE WHEN %s THEN clock_timestamp() ELSE NULL END)
    """, (order_id, new_ends_at, valid_now))
