from datetime import date

from fastapi import APIRouter, HTTPException
from fastapi.encoders import jsonable_encoder
from psycopg import sql
from psycopg.types.json import Jsonb

from app.auth import Admin, actor, create_user
from app.db import DB, audit, conflict, lock_store, one, rows, settings
from app.inventory import recipes, stock_batches
from app.schemas import (ID, ActiveInput, Adjustment, BatchInput, CategoryInput, HolidayInput, ProductInput, Profile,
                         ReplacementRule, SettingsInput, SkuInput, SlotInput, StaffInput, ZoneInput)

router = APIRouter(prefix="/api/admin", tags=["Управление магазином"])


def write(conn, table, values, row_id=None):
    fields = [sql.Identifier(field) for field in values]
    if row_id is None:
        query = sql.SQL("INSERT INTO {} ({}) VALUES ({}) RETURNING *").format(
            sql.Identifier(table), sql.SQL(", ").join(fields), sql.SQL(", ").join([sql.Placeholder()] * len(fields)))
        params = tuple(values.values())
    else:
        query = sql.SQL("UPDATE {} SET {} WHERE id=%s RETURNING *").format(
            sql.Identifier(table), sql.SQL(", ").join(sql.SQL("{}=%s").format(field) for field in fields))
        params = (*values.values(), row_id)
    return one(conn, query, params)


def save(conn, user, table, values, row_id=None):
    lock_store(conn)
    result = write(conn, table, values, row_id)
    audit(conn, actor(user), f"{table}.{'created' if row_id is None else 'updated'}", table, result["id"], changes=jsonable_encoder(values))
    return result


def confirm_ids(conn, table, ids):
    existing = rows(conn, sql.SQL("SELECT id FROM {} WHERE id=ANY(%s)").format(sql.Identifier(table)), (ids,))
    missing = set(ids) - {row["id"] for row in existing}
    if missing:
        conflict("Связанные записи отсутствуют", ids=sorted(missing))


@router.get("/staff", summary="Список сотрудников и их ролей")
def list_staff(conn: DB, user: Admin) -> list[Profile]:
    return rows(conn, "SELECT id,email,name,role FROM users WHERE role <> 'customer' ORDER BY role,id")


@router.post("/staff", status_code=201, summary="Добавить сотрудника")
def add_staff(data: StaffInput, conn: DB, user: Admin) -> Profile:
    employee = create_user(conn, data.email, data.name, data.password, data.role)
    audit(conn, actor(user), "user.staff_created", "user", employee["id"], role=data.role)
    return employee


@router.get("/settings", summary="Настройки резервирования, предзаказа и конструктора")
def get_settings(conn: DB, user: Admin):
    return settings(conn)


@router.put("/settings", summary="Изменить параметры магазина")
def update_settings(data: SettingsInput, conn: DB, user: Admin):
    return save(conn, user, "settings", data.model_dump(), 1)


@router.get("/categories", summary="Все категории")
def list_categories(conn: DB, user: Admin):
    return rows(conn, "SELECT * FROM categories ORDER BY name,id")


@router.post("/categories", status_code=201, summary="Создать категорию")
def add_category(data: CategoryInput, conn: DB, user: Admin):
    return save(conn, user, "categories", data.model_dump())


@router.put("/categories/{category_id}", summary="Редактировать или отключить категорию")
def update_category(category_id: ID, data: CategoryInput, conn: DB, user: Admin):
    return save(conn, user, "categories", data.model_dump(), category_id)


@router.get("/products", summary="Все товары, включая скрытые, с рецептами")
def list_products(conn: DB, user: Admin):
    products = rows(conn, "SELECT * FROM products ORDER BY id")
    composition = recipes(conn, [item["id"] for item in products])
    return [{**item, "components": composition[item["id"]]} for item in products]


def save_product(conn, user, data, product_id=None):
    lock_store(conn)
    confirm_ids(conn, "categories", [data.category_id])
    confirm_ids(conn, "skus", [line.sku_id for line in data.components])
    values = data.model_dump(exclude={"components"})
    values["attributes"] = Jsonb(values["attributes"])
    result = write(conn, "products", values, product_id)
    conn.execute("DELETE FROM recipes WHERE product_id=%s", (result["id"],))
    for component in data.components:
        conn.execute("INSERT INTO recipes VALUES (%s,%s,%s,%s)",
                     (result["id"], component.sku_id, component.quantity, component.allow_substitution))
    audit(conn, actor(user), "product.saved", "product", result["id"], price=data.price,
          active=data.active, components=data.model_dump()["components"])
    return {**result, "components": data.model_dump()["components"]}


@router.post("/products", status_code=201, summary="Создать товар с ценой, фото, атрибутами и рецептом")
def add_product(data: ProductInput, conn: DB, user: Admin):
    return save_product(conn, user, data)


@router.put("/products/{product_id}", summary="Обновить карточку товара и рецепт")
def update_product(product_id: ID, data: ProductInput, conn: DB, user: Admin):
    return save_product(conn, user, data, product_id)


@router.patch("/products/{product_id}/visibility", summary="Опубликовать или скрыть товар")
def product_visibility(product_id: ID, data: ActiveInput, conn: DB, user: Admin):
    return save(conn, user, "products", data.model_dump(), product_id)


@router.get("/skus", summary="Все SKU и разрешенные заменители")
def list_skus(conn: DB, user: Admin):
    return {"skus": rows(conn, "SELECT * FROM skus ORDER BY id"),
            "substitutions": rows(conn, "SELECT * FROM sku_substitutions ORDER BY original_id,replacement_id")}


@router.post("/skus", status_code=201, summary="Создать SKU")
def add_sku(data: SkuInput, conn: DB, user: Admin):
    return save(conn, user, "skus", data.model_dump())


@router.put("/skus/{sku_id}", summary="Изменить SKU")
def update_sku(sku_id: ID, data: SkuInput, conn: DB, user: Admin):
    return save(conn, user, "skus", data.model_dump(), sku_id)


@router.put("/skus/{sku_id}/substitutes/{replacement_id}", summary="Настроить допустимую замену SKU")
def replacement_rule(sku_id: ID, replacement_id: ID, data: ReplacementRule, conn: DB, user: Admin):
    lock_store(conn)
    original = one(conn, "SELECT * FROM skus WHERE id=%s", (sku_id,))
    substitute = one(conn, "SELECT * FROM skus WHERE id=%s", (replacement_id,))
    if sku_id == replacement_id or original["kind"] != substitute["kind"]:
        conflict("Заменитель должен быть другим SKU того же типа")
    if data.equivalent and original["color"] != substitute["color"]:
        conflict("Для автоматической замены цвет SKU должен совпадать")
    result = one(conn, """
        INSERT INTO sku_substitutions VALUES (%s,%s,%s) ON CONFLICT (original_id,replacement_id)
        DO UPDATE SET equivalent=EXCLUDED.equivalent RETURNING *
    """, (sku_id, replacement_id, data.equivalent))
    audit(conn, actor(user), "sku.substitution_rule", "sku", sku_id, replacement_id=replacement_id, equivalent=data.equivalent)
    return result


@router.delete("/skus/{sku_id}/substitutes/{replacement_id}", status_code=204, summary="Убрать разрешение на замену SKU")
def delete_replacement_rule(sku_id: ID, replacement_id: ID, conn: DB, user: Admin):
    lock_store(conn)
    one(conn, "DELETE FROM sku_substitutions WHERE original_id=%s AND replacement_id=%s RETURNING original_id", (sku_id, replacement_id))
    audit(conn, actor(user), "sku.substitution_rule_removed", "sku", sku_id, replacement_id=replacement_id)


@router.get("/inventory", summary="Фактические, зарезервированные и доступные остатки по SKU и партиям")
def inventory(conn: DB, user: Admin):
    batches = stock_batches(conn)
    for batch in batches:
        batch["available"] = batch["quantity"] - batch["reserved"] if batch["fresh"] and batch["active"] else 0
    totals = {sku["id"]: {"sku_id": sku["id"], "code": sku["code"], "name": sku["name"],
                           "quantity": 0, "reserved": 0, "available": 0} for sku in rows(conn, "SELECT id,code,name FROM skus ORDER BY id")}
    for batch in batches:
        for field in ("quantity", "reserved", "available"):
            totals[batch["sku_id"]][field] += batch[field]
    return {"skus": list(totals.values()), "batches": batches}


@router.post("/inventory/batches", status_code=201, summary="Принять партию SKU на склад")
def add_batch(data: BatchInput, conn: DB, user: Admin):
    lock_store(conn)
    sku = one(conn, "SELECT * FROM skus WHERE id=%s", (data.sku_id,))
    if sku["kind"] == "stem" and data.expires_at is None:
        conflict("Для партии цветов требуется срок годности")
    result = write(conn, "batches", data.model_dump(exclude={"reason"}))
    audit(conn, actor(user), "inventory.received", "batch", result["id"], quantity=data.quantity, reason=data.reason, sku_id=data.sku_id)
    return result


@router.patch("/inventory/batches/{batch_id}", summary="Скорректировать физический остаток партии")
def adjust_batch(batch_id: ID, data: Adjustment, conn: DB, user: Admin):
    lock_store(conn)
    batch = next((batch for batch in stock_batches(conn) if batch["id"] == batch_id), None)
    if not batch:
        raise HTTPException(404, "Партия не найдена")
    if data.quantity < batch["reserved"]:
        conflict("Снижение ниже резерва недопустимо. Сначала согласуйте замену или отмену заказа", reserved=batch["reserved"])
    updated = write(conn, "batches", {"quantity": data.quantity}, batch_id)
    audit(conn, actor(user), "inventory.adjusted", "batch", batch_id, previous=batch["quantity"],
          quantity=data.quantity, reason=data.reason, sku_id=batch["sku_id"])
    return updated


@router.get("/delivery/zones", summary="Все зоны доставки и тарифы")
def delivery_zones(conn: DB, user: Admin):
    return rows(conn, "SELECT * FROM zones ORDER BY id")


@router.post("/delivery/zones", status_code=201, summary="Настроить новую зону доставки")
def add_zone(data: ZoneInput, conn: DB, user: Admin):
    return save(conn, user, "zones", data.model_dump())


@router.put("/delivery/zones/{zone_id}", summary="Обновить зону, индексы и тариф")
def update_zone(zone_id: ID, data: ZoneInput, conn: DB, user: Admin):
    return save(conn, user, "zones", data.model_dump(), zone_id)


@router.get("/delivery/slots", summary="Все интервалы доставки и число занятых мест")
def delivery_slots(conn: DB, user: Admin):
    return rows(conn, """
        SELECT s.*, count(o.id)::integer AS booked FROM slots s LEFT JOIN orders o ON o.slot_id=s.id AND o.status <> 'cancelled'
        AND (o.status NOT IN ('created','awaiting_payment') OR o.reserve_until > clock_timestamp())
        GROUP BY s.id ORDER BY s.starts_at,s.id
    """)


def save_slot(conn, user, data, slot_id=None):
    lock_store(conn)
    one(conn, "SELECT id FROM zones WHERE id=%s", (data.zone_id,))
    if slot_id is not None:
        old = one(conn, "SELECT * FROM slots WHERE id=%s", (slot_id,))
        used = one(conn, """
            SELECT count(*) AS booked FROM orders WHERE slot_id=%s AND status <> 'cancelled'
            AND (status NOT IN ('created','awaiting_payment') OR reserve_until > clock_timestamp())
        """, (slot_id,))["booked"]
        if used > data.capacity:
            conflict("Емкость ниже числа забронированных доставок", booked=used)
        if used and any(old[key] != getattr(data, key) for key in ("zone_id", "starts_at", "ends_at")):
            conflict("У интервала есть брони. Создайте новый интервал для изменения зоны или времени")
    return save(conn, user, "slots", data.model_dump(), slot_id)


@router.post("/delivery/slots", status_code=201, summary="Добавить интервал доставки")
def add_slot(data: SlotInput, conn: DB, user: Admin):
    return save_slot(conn, user, data)


@router.put("/delivery/slots/{slot_id}", summary="Изменить емкость, надбавку или доступность интервала")
def update_slot(slot_id: ID, data: SlotInput, conn: DB, user: Admin):
    return save_slot(conn, user, data, slot_id)


@router.get("/delivery/holidays", summary="Праздничные ограничения магазина")
def holidays(conn: DB, user: Admin):
    return rows(conn, "SELECT * FROM holiday_rules ORDER BY day")


@router.put("/delivery/holidays/{day}", summary="Ограничить ассортимент, замены и емкость на дату")
def holiday(day: date, data: HolidayInput, conn: DB, user: Admin):
    lock_store(conn)
    confirm_ids(conn, "products", data.disabled_products)
    result = one(conn, """
        INSERT INTO holiday_rules VALUES (%s,%s,%s,%s,%s) ON CONFLICT (day) DO UPDATE SET
        disabled_products=EXCLUDED.disabled_products, substitution_policies=EXCLUDED.substitution_policies,
        capacity_limit=EXCLUDED.capacity_limit, cutoff_at=EXCLUDED.cutoff_at RETURNING *
    """, (day, data.disabled_products, sorted(data.substitution_policies), data.capacity_limit, data.cutoff_at))
    audit(conn, actor(user), "holiday.saved", "holiday", day, **data.model_dump(mode="json"))
    return result


@router.delete("/delivery/holidays/{day}", status_code=204, summary="Снять праздничные ограничения")
def delete_holiday(day: date, conn: DB, user: Admin):
    lock_store(conn)
    one(conn, "DELETE FROM holiday_rules WHERE day=%s RETURNING day", (day,))
    audit(conn, actor(user), "holiday.removed", "holiday", day)


@router.get("/audit", summary="Журнал изменений с фильтрами по объекту")
def audit_log(conn: DB, user: Admin, entity: str | None = None, entity_id: str | None = None):
    return rows(conn, """
        SELECT * FROM audit_log WHERE (%s::text IS NULL OR entity=%s) AND (%s::text IS NULL OR entity_id=%s)
        ORDER BY id DESC LIMIT 200
    """, (entity, entity, entity_id, entity_id))
