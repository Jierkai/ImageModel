from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    crs: Mapped[str] = mapped_column(String(64), default="EPSG:4326", nullable=False)
    bounds_json: Mapped[list[float] | None] = mapped_column(JSON, nullable=True)
    default_height: Mapped[float] = mapped_column(Float, default=9.0, nullable=False)
    tiles3d_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tiles3d_ready: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    rasters: Mapped[list[RasterAsset]] = relationship(
        "RasterAsset", back_populates="project", cascade="all, delete-orphan"
    )
    buildings: Mapped[list[Building]] = relationship(
        "Building", back_populates="project", cascade="all, delete-orphan"
    )
    tasks: Mapped[list[TaskJob]] = relationship(
        "TaskJob", back_populates="project", cascade="all, delete-orphan"
    )


class RasterAsset(Base):
    __tablename__ = "raster_assets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    # "satellite" | "dsm" | "dem" | "ndsm"
    asset_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    source_path: Mapped[str] = mapped_column(Text, nullable=False)
    cog_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    crs: Mapped[str] = mapped_column(String(128), default="EPSG:4326", nullable=False)
    width: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    height: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bands: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    dtype: Mapped[str] = mapped_column(String(32), default="uint8", nullable=False)
    bounds_4326_json: Mapped[list[float] | None] = mapped_column(JSON, nullable=True)
    pixel_res_m_json: Mapped[dict[str, float] | None] = mapped_column(JSON, nullable=True)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="ready", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    project: Mapped[Project] = relationship("Project", back_populates="rasters")


class Building(Base):
    __tablename__ = "buildings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    footprint_geojson: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    minx: Mapped[float] = mapped_column(Float, nullable=False, index=True)
    miny: Mapped[float] = mapped_column(Float, nullable=False, index=True)
    maxx: Mapped[float] = mapped_column(Float, nullable=False, index=True)
    maxy: Mapped[float] = mapped_column(Float, nullable=False, index=True)
    base_height: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    height: Mapped[float] = mapped_column(Float, default=9.0, nullable=False)
    floors: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    floor_height: Mapped[float] = mapped_column(Float, default=3.0, nullable=False)
    # "ndsm" | "default" | "manual"
    height_source: Mapped[str] = mapped_column(String(32), default="default", nullable=False, index=True)
    confidence: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    area_m2: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # "ai_raw" | "edited" | "verified"
    edit_status: Mapped[str] = mapped_column(String(32), default="ai_raw", nullable=False)
    source_task_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    tile_key: Mapped[str] = mapped_column(String(64), default="tile_0", nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    project: Mapped[Project] = relationship("Project", back_populates="buildings")


class TaskJob(Base):
    __tablename__ = "task_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    # "cog_convert" | "ai_infer" | "ndsm_height" | "tiles3d_bake"
    task_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # "pending" | "running" | "succeeded" | "failed"
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False, index=True)
    progress: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    message: Mapped[str] = mapped_column(String(500), default="Queued", nullable=False)
    params_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    project: Mapped[Project] = relationship("Project", back_populates="tasks")
