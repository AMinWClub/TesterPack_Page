from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError

from app.config import APP_NAME, MONGODB_DB_NAME, MONGODB_TIMEOUT_MS, MONGODB_URI, TESTER_SELECTION_RATE_LIMIT_PER_MINUTE
from app.selection_config import TESTER_SELECTION_COUNT
from app.catalog import CatalogCache, router as catalog_router
from app.services.matcher.pack_catalog import PackCatalog
from app.services.matcher.pack_preview import router as pack_preview_router
from app.selections import SIMPLE, router as selection_router, validate_token
from app.googlesheetapi.routes import router as googlesheet_router
from app.googlesheetapi.repository import close_mongo_clients
from app.selection_security import PRIVATE_HEADERS, SelectionSecurity, install_access_log_redaction
from app.workers.tester_sms import SELECTIONS, TOKEN_VERSION, WorkerConfigurationError, WorkerSettings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    client = AsyncMongoClient(
        MONGODB_URI,
        serverSelectionTimeoutMS=MONGODB_TIMEOUT_MS,
        timeoutMS=MONGODB_TIMEOUT_MS,
    )
    try:
        await client.admin.command("ping")
        app.state.mongo_client = client
        app.state.db = client[MONGODB_DB_NAME]
        app.state.catalog = CatalogCache(app.state.db)
        app.state.pack_catalog = PackCatalog(app.state.db)
        try:
            app.state.selection_settings = WorkerSettings.from_environment()
        except WorkerConfigurationError:
            # A catalog-only development install can still start without worker settings.
            app.state.selection_settings = None
        yield
    finally:
        close_mongo_clients()
        await client.close()
        app.state.mongo_client = None
        app.state.db = None
        app.state.catalog = None
        app.state.pack_catalog = None
        app.state.selection_settings = None


app = FastAPI(title=APP_NAME, lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5)
app.add_middleware(SelectionSecurity, requests_per_minute=TESTER_SELECTION_RATE_LIMIT_PER_MINUTE)
app.include_router(catalog_router)
app.include_router(pack_preview_router)
app.include_router(selection_router)
app.include_router(googlesheet_router)
install_access_log_redaction()


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


FRONTEND = Path(__file__).resolve().parent.parent / "frontend"


@app.get("/", include_in_schema=False)
async def frontend():
    count = str(TESTER_SELECTION_COUNT)
    html = (FRONTEND / "index.html").read_text(encoding="utf-8")
    html = html.replace("__TESTER_COUNT__", count).replace(
        "__TESTER_COUNT_FA__", count.translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")),
    )
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.get("/catalog-v2", include_in_schema=False)
async def catalog_preview():
    from app.catalog_preview import render_preview

    return HTMLResponse(render_preview(TESTER_SELECTION_COUNT), headers=PRIVATE_HEADERS)


async def selection_frontend(request: Request, token: str):
    db = getattr(request.app.state, "db", None)
    if db is not None:
        try:
            selection = await db[SELECTIONS].find_one(
                {"token_hash": validate_token(token), "token_version": TOKEN_VERSION},
                projection={"flow_version": 1, "_id": 0}, collation=SIMPLE,
            )
        except PyMongoError:
            return HTMLResponse("سرویس انتخاب تستر موقتاً در دسترس نیست.",
                                status_code=503, headers=PRIVATE_HEADERS)
        if selection and selection.get("flow_version") == 2:
            from app.catalog_preview import render_preview

            return HTMLResponse(render_preview(TESTER_SELECTION_COUNT, production=True),
                                headers=PRIVATE_HEADERS)
    return await frontend()


app.add_api_route("/frontend/index.html", frontend, methods=["GET"], include_in_schema=False)
app.mount("/frontend", StaticFiles(directory=FRONTEND), name="frontend")
app.add_api_route("/{token:selection_token}", selection_frontend, methods=["GET"], include_in_schema=False)
