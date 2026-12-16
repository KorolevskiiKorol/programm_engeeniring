import os
import secrets
from typing import Annotated

import psycopg
from fastapi import Depends, HTTPException, Request
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

DEMO_MODE = os.getenv("DEMO_MODE", "true").lower() == "true"
DATABASE_URL = os.getenv("DATABASE_URL", "")
JWT_SECRET = os.getenv("JWT_SECRET") or (secrets.token_urlsafe(48) if DEMO_MODE else "")
STORE_TZ = "Europe/Moscow"


def make_pool():
    return ConnectionPool(DATABASE_URL, kwargs={"row_factory": dict_row}, min_size=1, max_size=12, open=False)


def get_db(request: Request):
    with request.app.state.pool.connection() as conn:
        yield conn


DB = Annotated[psycopg.Connection, Depends(get_db, scope="function")]


def lock_store(conn):
    # Inventory, cart and slot changes share a lock so checking and reserving are atomic across workers.
    conn.execute("SELECT pg_advisory_xact_lock(421301)")


def one(conn, sql, args=(), message="Запись не найдена"):
    row = conn.execute(sql, args).fetchone()
    if row is None:
        raise HTTPException(404, message)
    return row


def rows(conn, sql, args=()):
    return conn.execute(sql, args).fetchall()


def conflict(message, **details):
    raise HTTPException(409, {"message": message, **details})


def audit(conn, actor, action, entity, entity_id, **details):
    from psycopg.types.json import Jsonb

    conn.execute("""
        INSERT INTO audit_log(actor, action, entity, entity_id, details)
        VALUES (%s, %s, %s, %s, %s)
    """, (actor, action, entity, str(entity_id), Jsonb(details)))


def settings(conn):
    return one(conn, "SELECT * FROM settings WHERE id=1")
