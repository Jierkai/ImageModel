from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api import buildings, exports, projects, sam, tasks, tiles_cog
from app.core import database as db_module
from app.core.config import get_settings
from app.core.database import init_db
from app.core.storage import get_storage
from app.core.tasks import task_runner, ws_manager
from app.models.schemas import HealthOut


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    get_storage()
    ws_manager.set_event_loop(asyncio.get_running_loop())
    yield
    task_runner.shutdown()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Satellite Building Extraction & Cesium 3D Tiles 1.1 Platform",
        version="0.1.0",
        description="MVP backend supporting Zero-Docker local mode (SQLite + local async runner) and Docker PostGIS + Redis + Celery.",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(projects.router)
    app.include_router(tiles_cog.router)
    app.include_router(tasks.router)
    app.include_router(buildings.router)
    app.include_router(sam.router)
    app.include_router(exports.router)

    # Also mount static 3D Tiles directory for direct static access if needed
    tiles3d_dir = get_storage().ensure_dir("tiles3d")
    app.mount("/static/tiles3d", StaticFiles(directory=str(tiles3d_dir)), name="static-tiles3d")

    @app.get("/api/health", response_model=HealthOut, tags=["system"])
    def health_check():
        sample_sat = Path(settings.SAMPLE_SATELLITE_PATH)
        sample_bld = Path(settings.SAMPLE_BUILDINGS_GEOJSON)
        return HealthOut(
            status="ok",
            runner_mode=settings.TASK_RUNNER_MODE,
            database_dialect=db_module.engine.dialect.name,
            default_ai_model=settings.DEFAULT_AI_MODEL,
            sample_satellite_available=sample_sat.exists(),
            sample_satellite_path=str(sample_sat),
            sample_buildings_available=sample_bld.exists(),
            sample_buildings_path=str(sample_bld),
        )

    return app


app = create_app()
