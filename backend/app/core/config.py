from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


# backend/app/core/config.py -> parents[3] is repo root (/Volumes/Warehouse/Project/imageModel)
REPO_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_ENV: str = "development"
    API_HOST: str = "127.0.0.1"
    API_PORT: int = 8000
    CORS_ORIGINS: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:4173"

    # Storage & DB (Zero-Docker SQLite default; switch to postgresql+psycopg://... for Docker PostGIS)
    DATABASE_URL: str = "sqlite:///./data/app.db"
    DATA_DIR: str = "./data"

    # Async task runner: "local" (in-process ThreadPoolExecutor) or "celery" (Redis + Celery worker)
    TASK_RUNNER_MODE: Literal["local", "celery"] = "local"
    REDIS_URL: str = "redis://127.0.0.1:6379/0"

    # AI Inference defaults (Step 0 validated winner)
    HF_ENDPOINT: str = "https://hf-mirror.com"
    DEFAULT_AI_MODEL: str = "hotosm/dinov3s-buildings"
    DEFAULT_AI_THRESHOLD: float = 0.4371
    DEFAULT_BUILDING_HEIGHT: float = 9.0
    DEFAULT_FLOOR_HEIGHT: float = 3.0

    # Sample asset convenience paths for local demo
    SAMPLE_SATELLITE_PATH: str = str(REPO_ROOT / "wanhua.tif")
    SAMPLE_BUILDINGS_GEOJSON: str = str(REPO_ROOT / "verification_output" / "buildings_roi1.geojson")

    @property
    def repo_root(self) -> Path:
        return REPO_ROOT

    @property
    def data_dir_path(self) -> Path:
        p = Path(self.DATA_DIR)
        if not p.is_absolute():
            p = (REPO_ROOT / p).resolve()
        return p

    @property
    def resolved_database_url(self) -> str:
        url = self.DATABASE_URL
        if url.startswith("sqlite:///./"):
            rel = url[len("sqlite:///./") :]
            abs_path = (REPO_ROOT / rel).resolve()
            abs_path.parent.mkdir(parents=True, exist_ok=True)
            return f"sqlite:///{abs_path}"
        return url

    @property
    def model_search_dirs(self) -> list[Path]:
        return [
            self.data_dir_path / "models",
            REPO_ROOT / "verification_output" / "hf_cache" / "models",
        ]

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    if settings.HF_ENDPOINT and "HF_ENDPOINT" not in os.environ:
        os.environ["HF_ENDPOINT"] = settings.HF_ENDPOINT
    return settings
