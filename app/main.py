import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg import errors
from pydantic import EmailStr, TypeAdapter, ValidationError
from starlette.concurrency import run_in_threadpool

from app.db import DB, DEMO_MODE, JWT_SECRET, lock_store, make_pool, one
from app.integrations import SECRETS, URLS, send_notifications
from app.orders import expire_orders
from app.routes import accounts, admin, cart, catalog, fulfillment, integrations, orders
from app.seed import bootstrap

log = logging.getLogger(__name__)


def upkeep(pool):
    with pool.connection() as conn:
        lock_store(conn)
        expire_orders(conn)
    with pool.connection() as conn:
        send_notifications(conn, limit=4)


async def worker(pool, stop):
    while not stop.is_set():
        try:
            await run_in_threadpool(upkeep, pool)
        except Exception:
            log.exception("Ошибка обработки резерва или очереди уведомлений")
        try:
            await asyncio.wait_for(stop.wait(), timeout=2)
        except TimeoutError:
            continue


def validate_config():
    admin_email, admin_password = os.getenv("ADMIN_EMAIL"), os.getenv("ADMIN_PASSWORD")
    if bool(admin_email) != bool(admin_password):
        raise RuntimeError("ADMIN_EMAIL и ADMIN_PASSWORD задаются вместе")
    if admin_email:
        try:
            TypeAdapter(EmailStr).validate_python(admin_email)
        except ValidationError:
            raise RuntimeError("Некорректный ADMIN_EMAIL") from None
        if not 10 <= len(admin_password) <= 128:
            raise RuntimeError("Длина ADMIN_PASSWORD должна быть от 10 до 128 символов")
    if not DEMO_MODE and len(JWT_SECRET) < 32:
        raise RuntimeError("Для DEMO_MODE=false задайте JWT_SECRET длиной не менее 32 символов")
    for service, url in URLS.items():
        if url and len(SECRETS[service]) < 32:
            raise RuntimeError(f"Для {service.upper()}_URL задайте секрет длиной не менее 32 символов")
        if url and not DEMO_MODE and not url.startswith("https://"):
            raise RuntimeError(f"Для {service.upper()}_URL требуется HTTPS")


@asynccontextmanager
async def lifespan(app):
    validate_config()
    pool = make_pool()
    app.state.pool = pool
    pool.open(wait=True, timeout=15)
    try:
        with pool.connection() as conn:
            bootstrap(conn)
        stop = asyncio.Event()
        task = asyncio.create_task(worker(pool, stop))
        try:
            yield
        finally:
            stop.set()
            await task
    finally:
        pool.close()


app = FastAPI(title="Интернет-магазин цветов", version="1.1.0", lifespan=lifespan, docs_url=None, redoc_url=None,
              description="API для ЛР3. Суммы в копейках, даты и время в ISO 8601. "
                          "Для защищенных запросов используйте Authorize с email в поле username. "
                          "Для гостевой корзины используйте X-Cart-Token. В демонстрационном режиме внешние операции имитируются.",
              swagger_ui_parameters={"persistAuthorization": True, "docExpansion": "list"})
WEB_DIR = Path(__file__).parent / "web"
app.mount("/assets", StaticFiles(directory=WEB_DIR / "assets"), name="store-assets")
app.mount("/media", StaticFiles(directory=Path(__file__).parent / "media"), name="media")
app.mount("/swagger-assets", StaticFiles(directory=Path(__file__).parent / "swagger"), name="swagger-assets")
app.add_middleware(CORSMiddleware, allow_origins=os.getenv("CORS_ORIGINS", "").split(","),
                   allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"], allow_headers=["*"])


@app.get("/", include_in_schema=False)
def root():
    return FileResponse(WEB_DIR / "index.html", media_type="text/html")


@app.get("/docs", include_in_schema=False)
def swagger_docs():
    return get_swagger_ui_html(openapi_url=app.openapi_url, title=f"Swagger UI · {app.title}",
                               swagger_js_url="/swagger-assets/swagger-ui-bundle.js",
                               swagger_css_url="/swagger-assets/swagger-ui.css",
                               swagger_favicon_url="/swagger-assets/favicon-32x32.png",
                               swagger_ui_parameters=app.swagger_ui_parameters)


@app.get("/health", tags=["Система"], summary="Готовность API и PostgreSQL")
def health(conn: DB):
    one(conn, "SELECT 1")
    return {"status": "ok", "demo_mode": DEMO_MODE}


@app.exception_handler(RequestValidationError)
async def validation_error(request, error):
    details = [{"loc": item["loc"], "msg": item["msg"], "type": item["type"]} for item in error.errors()]
    return JSONResponse({"detail": details}, status_code=422)


@app.exception_handler(errors.UniqueViolation)
@app.exception_handler(errors.ForeignKeyViolation)
@app.exception_handler(errors.CheckViolation)
async def constraint_error(request, error):
    return JSONResponse({"detail": "Дублирующаяся запись или недопустимое значение справочника"}, status_code=409)


for module in (accounts, catalog, cart, orders, admin, fulfillment, integrations):
    app.include_router(module.router)
