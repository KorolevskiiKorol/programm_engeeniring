import os
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from app.auth import create_user
from app.db import DEMO_MODE, STORE_TZ, lock_store, one

DEMO_USERS = (
    ("admin@flowershop.dev", "Администратор", "admin"),
    ("buyer@flowershop.dev", "Покупатель", "customer"),
    ("florist@flowershop.dev", "Флорист", "florist"),
    ("courier@flowershop.dev", "Курьер", "courier"),
)
PHOTO_ROSES = "/media/red-roses.jpg"
PHOTO_BOUQUET = "/media/tulip-bouquet.jpg"
PHOTO_TULIPS = "/media/white-tulip.jpg"


def bootstrap(conn):
    lock_store(conn)
    admin_email, admin_password = os.getenv("ADMIN_EMAIL"), os.getenv("ADMIN_PASSWORD")
    if admin_email and admin_password and not conn.execute("SELECT 1 FROM users WHERE email=%s", (admin_email.lower(),)).fetchone():
        create_user(conn, admin_email, "Администратор магазина", admin_password, "admin")
    if not DEMO_MODE:
        return
    for email, name, role in DEMO_USERS:
        if not conn.execute("SELECT 1 FROM users WHERE email=%s", (email,)).fetchone():
            create_user(conn, email, name, os.getenv("DEMO_PASSWORD", "FlowerDemo123!"), role)
    if not conn.execute("SELECT 1 FROM skus WHERE code='ROSE-RED'", ()).fetchone():
        seed_catalog(conn)
    seed_slots(conn)


def seed_catalog(conn):
    categories = [one(conn, "INSERT INTO categories(name) VALUES (%s) RETURNING id", (name,))["id"]
                  for name in ("Готовые букеты", "Цветы поштучно", "Дополнения")]
    sample_skus = (
        ("ROSE-RED", "Красная роза", "stem", "красный", 30000, True, 160),
        ("ROSE-RED-ALT", "Красная роза Гран-при", "stem", "красный", 32000, True, 70),
        ("ROSE-PINK", "Розовая роза", "stem", "розовый", 29000, True, 90),
        ("TULIP-WHITE", "Белый тюльпан", "stem", "белый", 19000, True, 220),
        ("WRAP-KRAFT", "Крафтовая упаковка", "material", "крафтовый", 14000, True, 200),
        ("CARD-FLOWER", "Открытка с цветами", "accessory", "", 25000, False, 180),
    )
    skus = []
    for code, name, kind, color, price, custom, quantity in sample_skus:
        sku_id = one(conn, """
            INSERT INTO skus(code,name,kind,color,unit_price,custom_allowed) VALUES (%s,%s,%s,%s,%s,%s) RETURNING id
        """, (code, name, kind, color, price, custom))["id"]
        skus.append(sku_id)
        expiry = datetime.now(timezone.utc) + timedelta(days=14) if kind == "stem" else None
        conn.execute("INSERT INTO batches(sku_id,lot,expires_at,quantity) VALUES (%s,%s,%s,%s)", (sku_id, "DEMO-01", expiry, quantity))
    conn.execute("INSERT INTO sku_substitutions VALUES (%s,%s,true),(%s,%s,false)", (skus[0], skus[1], skus[0], skus[2]))
    sample_products = (
        (0, "Букет красных роз", "Семь красных роз в крафтовой упаковке.", 249000, PHOTO_ROSES,
         ["годовщина", "день рождения"], ["красный"], [(0, 7, True), (4, 1, False)]),
        (0, "Весеннее утро", "Девять белых тюльпанов в крафтовой упаковке.", 199000, PHOTO_BOUQUET,
         ["день рождения", "8 марта"], ["белый"], [(3, 9, False), (4, 1, False)]),
        (1, "Красная роза поштучно", "Один стебель красной розы длиной около 50 см.", 34000, PHOTO_ROSES,
         ["день рождения"], ["красный"], [(0, 1, True)]),
        (1, "Белый тюльпан поштучно", "Один стебель белого тюльпана.", 21000, PHOTO_TULIPS,
         ["8 марта"], ["белый"], [(3, 1, False)]),
        (2, "Цветочная открытка", "Бумажная открытка для пожеланий к букету.", 25000, "/media/flower-card.jpg",
         ["день рождения"], ["белый"], [(5, 1, False)]),
    )
    for category, name, description, price, photo, occasions, colors, parts in sample_products:
        product_id = one(conn, """
            INSERT INTO products(category_id,name,description,price,photos,keywords,occasions,colors,attributes,active)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,true) RETURNING id
        """, (categories[category], name, description, price, [photo], name.lower().split(), occasions, colors,
              Jsonb({"формат": "поштучно" if category == 1 else "готовый товар"})))["id"]
        for sku_index, quantity, eligible in parts:
            conn.execute("INSERT INTO recipes VALUES (%s,%s,%s,%s)", (product_id, skus[sku_index], quantity, eligible))
    conn.execute("""
        INSERT INTO zones(name,postal_prefixes,tariff,active)
        VALUES ('Санкт-Петербург',ARRAY['19'],45000,true),('Ленинградская область',ARRAY['188'],80000,true)
    """)


def seed_slots(conn):
    tz = ZoneInfo(STORE_TZ)
    today = datetime.now(tz).date()
    zones = conn.execute("SELECT id FROM zones WHERE name IN ('Санкт-Петербург','Ленинградская область')").fetchall()
    for zone in zones:
        for offset in range(8):
            day = today + timedelta(days=offset)
            for hour, surcharge in ((10, 0), (14, 0), (18, 10000)):
                starts = datetime.combine(day, time(hour), tzinfo=tz)
                ends = starts + timedelta(hours=3)
                conn.execute("""
                    INSERT INTO slots(zone_id,starts_at,ends_at,capacity,surcharge,active) VALUES (%s,%s,%s,6,%s,true)
                    ON CONFLICT (zone_id,starts_at,ends_at) DO NOTHING
                """, (zone["id"], starts, ends, surcharge))
