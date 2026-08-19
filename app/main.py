from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.config import get_settings
from app.data_layer.database import get_session_factory, init_db
from app.data_layer.seed import seed_catalog
from app.web_layer.router import router

WEB_DIR = Path(__file__).resolve().parent / "web_layer"
TEMPLATES = Jinja2Templates(directory=str(WEB_DIR / "templates"))


def money(cents: int) -> str:
    return f"${cents / 100:.2f}"


TEMPLATES.env.filters["money"] = money


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await init_db()
    async with get_session_factory()() as session:
        await seed_catalog(session)
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")
    app.include_router(router)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.exception_handler(404)
    async def not_found(request: Request, _exc: Exception) -> HTMLResponse:
        return TEMPLATES.TemplateResponse(
            request, "404.html", {"title": "Not found", "user": None, "is_guest": True}, status_code=404
        )

    return app


app = create_app()
