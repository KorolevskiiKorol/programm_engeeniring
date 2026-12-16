from app.db import STORE_TZ, conflict, rows

SLOT_QUERY = """
    SELECT s.*, z.name AS zone, z.tariff + s.surcharge AS delivery_fee,
           s.starts_at - make_interval(mins=>cfg.assembly_minutes) AS ready_by,
           LEAST(s.capacity, COALESCE(h.capacity_limit, s.capacity)) AS effective_capacity,
           COALESCE(h.disabled_products, ARRAY[]::bigint[]) AS disabled_products,
           COALESCE(h.substitution_policies, ARRAY['none','approval','equivalent']) AS substitution_policies,
           GREATEST(0, LEAST(s.capacity, COALESCE(h.capacity_limit, s.capacity)) - used.orders) AS remaining
    FROM slots s JOIN zones z ON z.id=s.zone_id CROSS JOIN settings cfg
    LEFT JOIN holiday_rules h ON h.day=(s.starts_at AT TIME ZONE %(tz)s)::date
    CROSS JOIN LATERAL (
        SELECT count(*) AS orders FROM orders o WHERE o.slot_id=s.id AND o.status <> 'cancelled'
        AND (o.status NOT IN ('created','awaiting_payment') OR o.reserve_until > clock_timestamp())
    ) used
    WHERE z.active AND s.active AND s.starts_at - make_interval(mins=>cfg.assembly_minutes) > clock_timestamp()
      AND (s.starts_at AT TIME ZONE %(tz)s)::date <= (clock_timestamp() AT TIME ZONE %(tz)s)::date + cfg.preorder_days
      AND (h.cutoff_at IS NULL OR h.cutoff_at > clock_timestamp())
"""


def zone_for_postcode(conn, postal_code):
    return conn.execute("""
        SELECT z.id, z.name, z.tariff FROM zones z, unnest(z.postal_prefixes) prefix
        WHERE z.active AND left(%s, length(prefix))=prefix
        ORDER BY length(prefix) DESC, z.id LIMIT 1
    """, (postal_code,)).fetchone()


def slots_for(conn, zone_id, day=None):
    return rows(conn, SLOT_QUERY + """
        AND s.zone_id=%(zone)s AND used.orders < LEAST(s.capacity, COALESCE(h.capacity_limit,s.capacity))
        AND (%(day)s::date IS NULL OR (s.starts_at AT TIME ZONE %(tz)s)::date=%(day)s)
        ORDER BY s.starts_at, s.id
    """, {"tz": STORE_TZ, "zone": zone_id, "day": day})


def select_slot(conn, slot_id, postal_code, same_slot=False):
    zone = zone_for_postcode(conn, postal_code)
    if not zone:
        conflict("Доставка по этому почтовому индексу недоступна", postal_code=postal_code)
    slot = conn.execute(SLOT_QUERY + " AND s.id=%(slot)s AND s.zone_id=%(zone)s",
                        {"tz": STORE_TZ, "slot": slot_id, "zone": zone["id"]}).fetchone()
    if not slot or (not same_slot and slot["remaining"] == 0):
        conflict("Интервал недоступен для этого адреса. Выберите другой интервал", slot_id=slot_id)
    return slot


def snapshot(slot, postal_code, address):
    return {"zone_id": slot["zone_id"], "zone": slot["zone"], "postal_code": postal_code, "address": address,
            "slot_id": slot["id"], "starts_at": slot["starts_at"].isoformat(), "ends_at": slot["ends_at"].isoformat(),
            "ready_by": slot["ready_by"].isoformat()}


def courier_payload(order):
    checkout = order["checkout"]
    contact = checkout["recipient"] if checkout["contact_recipient"] else checkout["buyer"]
    delivery = order["delivery"]
    return {"order_id": str(order["id"]), "address": delivery["address"], "postal_code": delivery["postal_code"],
            "starts_at": delivery["starts_at"], "ends_at": delivery["ends_at"], "recipient_name": checkout["recipient"]["name"],
            "contact_phone": contact["phone"], "comment": checkout["courier_comment"]}
