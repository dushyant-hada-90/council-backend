"""FastAPI application entrypoint.
Creates app with CORS, REST router, and WebSocket handler.
Calls setup_logging on startup; runs uvicorn via run().
"""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from council_backend.api.router import api_router
from council_backend.logging import get_logger, setup_logging
from council_backend.settings import get_settings
from council_backend.ws.handler import ws_router

log = get_logger("SYSTEM")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    setup_logging(app_env=settings.app_env, log_level=settings.log_level)
    log.info("Council backend starting (env=%s)", settings.app_env)
    yield
    from council_backend.conference.rooms import room_manager
    from council_backend.integrations.transcript_persister import flush_all_transcripts

    await flush_all_transcripts()
    await room_manager.destroy_all()
    log.info("Council backend shutdown complete")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Council of Agents API", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Authorization", "X-Guest-Session-Id", "X-Guest-Fingerprint"],
    )
    app.include_router(api_router, prefix="/api/v1")
    app.include_router(ws_router)

    if settings.app_env == "development":
        manual_dir = Path(__file__).resolve().parent.parent.parent / "manual"
        if manual_dir.is_dir():
            app.mount("/dev", StaticFiles(directory=manual_dir, html=True), name="dev")
            log.info("Dev harness at /dev/meeting.html")

    return app


def run() -> None:
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "council_backend.main:create_app",
        factory=True,
        host="0.0.0.0",
        port=settings.port,
        reload=settings.app_env == "development",
    )


app = create_app()
