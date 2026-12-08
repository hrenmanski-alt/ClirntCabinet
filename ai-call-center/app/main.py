from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from . import db
from .business_api import router as business_router
from .calls_api import router as calls_router
from .portal import router as portal_router
from .mail_api import router as mail_router, start_pending, stop_all
from .social_api import router as social_router, start_worker, stop_worker

app = FastAPI(title="ClirntCabinet", description="Готовые сайты и автоматизация бизнеса без программистов")

app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
app.include_router(portal_router)
app.include_router(calls_router)
app.include_router(business_router)
app.include_router(social_router)
app.include_router(mail_router)

db.init_db()


@app.on_event("startup")
async def on_startup() -> None:
    start_worker()
    start_pending()


@app.on_event("shutdown")
async def on_shutdown() -> None:
    stop_worker()
    stop_all()


@app.get("/api/health")
@app.get("/health", include_in_schema=False)
def health() -> dict[str, str]:
    return {"status": "ok"}
