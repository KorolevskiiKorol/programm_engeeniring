from datetime import date
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from app.db import DB, one, rows, settings
from app.delivery import slots_for, zone_for_postcode
from app.inventory import (VARIATION, allocate, custom_quote, demands, recipes, sku_availability, stock_batches,
                           substitute_rules)
from app.schemas import ID, CustomRecipe, DeliverySlot, Money, Policy, PostalCode, Sort

router = APIRouter(prefix="/api", tags=["Каталог и доставка"])
SORT_SQL = {
    Sort.newest: "p.created_at DESC, p.id DESC",
    Sort.price_asc: "p.price, p.id",
    Sort.price_desc: "p.price DESC, p.id",
    Sort.popularity: "popularity DESC, p.id",
}


def product_view(product, recipe, stock, rules):
    product["components"] = [
        {**line, "substitutions": rules.get(line["sku_id"], []) if line["allow_substitution"] else []}
        for line in recipe
    ]
    item = [{"id": product["id"], "recipe": recipe, "quantity": 1}]
    product["available"] = bool(recipe) and not allocate(demands(item, rules, Policy.approval), stock)[1]
    product["available_without_substitution"] = bool(recipe) and not allocate(demands(item, rules, Policy.none), stock)[1]
    product["available_with_equivalent"] = bool(recipe) and not allocate(demands(item, rules, Policy.equivalent), stock)[1]
    product["photo"] = product["photos"][0] if product["photos"] else None
    product["currency"] = "RUB"
    product["warning"] = VARIATION
    return product


@router.get("/catalog/categories", summary="Активные категории")
def list_categories(conn: DB):
    return rows(conn, "SELECT id, name FROM categories WHERE active ORDER BY name")


@router.get("/catalog/products", summary="Поиск, фильтрация и сортировка каталога")
def catalog(conn: DB, q: Annotated[str, Query(max_length=150)] = "", category_id: ID | None = None,
            min_price: Money | None = None, max_price: Money | None = None,
            occasion: Annotated[str, Query(max_length=100)] = "", color: Annotated[str, Query(max_length=100)] = "",
            available: bool | None = None, sort: Sort = Sort.newest,
            limit: Annotated[int, Query(ge=1, le=100)] = 20, offset: Annotated[int, Query(ge=0, le=100000)] = 0):
    if min_price is not None and max_price is not None and min_price > max_price:
        raise HTTPException(422, "Минимальная цена превышает максимальную")
    products = rows(conn, """
        SELECT p.*, c.name AS category, COALESCE(sales.qty, 0) AS popularity
        FROM products p JOIN categories c ON c.id=p.category_id
        LEFT JOIN LATERAL (
            SELECT SUM(i.quantity) AS qty FROM order_items i JOIN orders o ON o.id=i.order_id
            WHERE i.product_id=p.id AND o.status='delivered'
        ) sales ON true
        WHERE p.active AND c.active AND (%(cat)s::bigint IS NULL OR p.category_id=%(cat)s)
          AND (%(min)s::integer IS NULL OR p.price >= %(min)s) AND (%(max)s::integer IS NULL OR p.price <= %(max)s)
          AND (%(q)s='' OR strpos(lower(concat_ws(' ', p.name, c.name, array_to_string(p.keywords,' '))), lower(%(q)s))>0)
          AND (%(occasion)s='' OR EXISTS (SELECT 1 FROM unnest(p.occasions) value WHERE lower(value)=lower(%(occasion)s)))
          AND (%(color)s='' OR EXISTS (SELECT 1 FROM unnest(p.colors) value WHERE lower(value)=lower(%(color)s)))
        ORDER BY """ + SORT_SQL[sort], {"cat": category_id, "min": min_price, "max": max_price, "q": q,
                                       "occasion": occasion, "color": color})
    parts = recipes(conn, [p["id"] for p in products])
    stock = sku_availability(stock_batches(conn))
    rules = substitute_rules(conn)
    results = [product_view(p, parts[p["id"]], stock, rules) for p in products]
    if available is not None:
        results = [p for p in results if p["available"] == available]
    return {"items": results[offset:offset + limit], "total": len(results), "limit": limit, "offset": offset,
            "message": None if results else "Товары не найдены. Попробуйте снять часть фильтров"}


@router.get("/catalog/products/{product_id}", summary="Карточка товара с составом и правилами замены")
def product(product_id: ID, conn: DB):
    result = one(conn, """
        SELECT p.*, c.name AS category FROM products p JOIN categories c ON c.id=p.category_id
        WHERE p.id=%s AND p.active AND c.active
    """, (product_id,), "Товар не найден")
    return product_view(result, recipes(conn, [product_id])[product_id], sku_availability(stock_batches(conn)), substitute_rules(conn))


@router.get("/catalog/custom-bouquets/components", summary="Компоненты и ограничения конструктора букетов")
def custom_components(conn: DB):
    stock = sku_availability(stock_batches(conn))
    config = settings(conn)
    components = rows(conn, "SELECT id, name, code, kind, color, unit_price FROM skus WHERE active AND custom_allowed AND kind <> 'accessory' ORDER BY name")
    for component in components:
        component["available_quantity"] = stock[component["id"]]
    return {"components": components, "min_stems": config["custom_min_stems"], "max_stems": config["custom_max_stems"],
            "assembly_fee": config["custom_fee"], "currency": "RUB"}


@router.post("/catalog/custom-bouquets/quote", summary="Пересчитать цену и наличие индивидуального букета")
def quote_custom(data: CustomRecipe, conn: DB):
    price, recipe = custom_quote(conn, data.model_dump()["components"])
    _, shortages = allocate(demands([{"id": 0, "recipe": recipe, "quantity": 1}], {}, Policy.none),
                            sku_availability(stock_batches(conn)))
    return {"price": price, "currency": "RUB", "components": recipe, "available": not shortages, "shortages": shortages}


@router.get("/delivery/availability", summary="Зона доставки и свободные интервалы по индексу")
def availability(postal_code: PostalCode, conn: DB, day: date | None = None):
    zone = zone_for_postcode(conn, postal_code)
    intervals = slots_for(conn, zone["id"], day) if zone else []
    return {"available": bool(intervals), "zone": zone, "slots": [DeliverySlot.model_validate(slot) for slot in intervals], "currency": "RUB"}
