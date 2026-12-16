import hashlib
from datetime import datetime, timedelta, timezone
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Security
from fastapi.security import APIKeyHeader, OAuth2PasswordBearer
from pwdlib import PasswordHash

from app.db import DB, JWT_SECRET, conflict, one

passwords = PasswordHash.recommended()
dummy_hash = passwords.hash("random-unused-login-check")
bearer = OAuth2PasswordBearer(tokenUrl="/api/auth/token", auto_error=False)
guest_header = APIKeyHeader(name="X-Cart-Token", scheme_name="GuestCart", auto_error=False)


def create_user(conn, email, name, password, role):
    row = conn.execute("""
        INSERT INTO users(email, name, password_hash, role) VALUES (%s, %s, %s, %s)
        ON CONFLICT (email) DO NOTHING RETURNING id, email, name, role
    """, (email.lower(), name, passwords.hash(password), role)).fetchone()
    if row is None:
        conflict("Этот email уже зарегистрирован")
    return row


def unauthorized(message="Войдите в систему"):
    return HTTPException(401, message, headers={"WWW-Authenticate": "Bearer"})


def access_token(conn, email, password):
    user = conn.execute("SELECT * FROM users WHERE email=%s", (email.lower(),)).fetchone()
    valid = len(password) <= 128 and passwords.verify(password, user["password_hash"] if user else dummy_hash)
    if not valid or not user:
        raise unauthorized("Неверный email или пароль")
    expires = datetime.now(timezone.utc) + timedelta(hours=8)
    return jwt.encode({"sub": str(user["id"]), "exp": expires, "iss": "flower-lr3"}, JWT_SECRET, algorithm="HS256")


def optional_user(conn: DB, token: Annotated[str | None, Security(bearer)]):
    if token is None:
        return None
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"], issuer="flower-lr3", options={"require": ["sub", "exp"]})
        user_id = int(payload["sub"])
    except (jwt.InvalidTokenError, ValueError):
        raise unauthorized("Недействительный или просроченный токен") from None
    return one(conn, "SELECT id, email, name, role FROM users WHERE id=%s", (user_id,))


OptionalUser = Annotated[dict | None, Depends(optional_user)]
GuestToken = Annotated[str | None, Security(guest_header)]


def role(*allowed):
    def dependency(user: OptionalUser):
        if user is None:
            raise unauthorized()
        if user["role"] not in allowed:
            raise HTTPException(403, "Для операции нужны другие права")
        return user
    return dependency


Admin = Annotated[dict, Depends(role("admin"))]
Customer = Annotated[dict, Depends(role("customer"))]
Florist = Annotated[dict, Depends(role("admin", "florist"))]
Courier = Annotated[dict, Depends(role("courier"))]


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def actor(user):
    return f"user:{user['id']}" if user else "guest"
