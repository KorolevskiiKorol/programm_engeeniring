from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.security import OAuth2PasswordRequestForm

from app.auth import Customer, OptionalUser, access_token, create_user, unauthorized
from app.db import DB, one, rows
from app.schemas import ID, PasswordInput, Profile, Token

router = APIRouter(prefix="/api", tags=["Аккаунт"])


@router.post("/auth/register", status_code=201, summary="Регистрация покупателя")
def register(data: PasswordInput, conn: DB) -> Profile:
    return create_user(conn, data.email, data.name, data.password, "customer")


@router.post("/auth/token", summary="Вход по email и паролю")
def token(form: Annotated[OAuth2PasswordRequestForm, Depends()], conn: DB) -> Token:
    return Token(access_token=access_token(conn, form.username, form.password))


@router.get("/auth/me", summary="Текущий аккаунт")
def me(user: OptionalUser) -> Profile:
    if user is None:
        raise unauthorized()
    return user


@router.get("/favorites", summary="Избранные товары")
def favorites(conn: DB, user: Customer):
    return rows(conn, """
        SELECT p.id, p.name, p.price, p.photos[1] AS photo FROM favorites f
        JOIN products p ON p.id=f.product_id JOIN categories c ON c.id=p.category_id
        WHERE f.user_id=%s AND p.active AND c.active ORDER BY p.name, p.id
    """, (user["id"],))


@router.put("/favorites/{product_id}", status_code=204, summary="Добавить товар в избранное")
def favorite(product_id: ID, conn: DB, user: Customer):
    one(conn, """
        SELECT p.id FROM products p JOIN categories c ON c.id=p.category_id
        WHERE p.id=%s AND p.active AND c.active
    """, (product_id,))
    conn.execute("INSERT INTO favorites VALUES (%s, %s) ON CONFLICT DO NOTHING", (user["id"], product_id))


@router.delete("/favorites/{product_id}", status_code=204, summary="Удалить товар из избранного")
def unfavorite(product_id: ID, conn: DB, user: Customer):
    conn.execute("DELETE FROM favorites WHERE user_id=%s AND product_id=%s", (user["id"], product_id))
