"""Celery application configuration for Docker / Production mode (PostgreSQL + Redis + Celery).

IMPORTANT macOS Apple Silicon (M4) note:
PyTorch MPS and Apple Metal contexts cannot survive POSIX fork(). Always start Celery on macOS with:
    celery -A app.workers.celery_app:celery_app worker --loglevel=info --pool=solo
"""

from __future__ import annotations

from typing import Any

from celery import Celery

from app.core.config import get_settings

settings = get_settings()

celery_app = Celery(
    "building_3dtiles_worker",
    broker=settings.REDIS_URL,
    backend=settings.REDIS_URL,
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    worker_prefetch_multiplier=1,
    task_acks_late=True,
)


def _update_task_db(task_id: str, status: str, progress: float, message: str, result: dict[str, Any] | None = None, error: str | None = None):
    from app.core.database import SessionLocal
    from app.models.orm import TaskJob

    db = SessionLocal()
    try:
        job = db.get(TaskJob, task_id)
        if job:
            job.status = status
            job.progress = progress
            job.message = message[:480]
            if result is not None:
                job.result_json = result
            if error is not None:
                job.error = error
            db.commit()
    finally:
        db.close()


@celery_app.task(name="tasks.cog_convert")
def task_convert_cog(task_id: str, project_id: int, params: dict[str, Any]) -> dict[str, Any]:
    from app.core.database import SessionLocal
    from app.models.orm import RasterAsset
    from app.services.raster_service import convert_to_cog

    def cb(pct: float, msg: str):
        _update_task_db(task_id, "running", pct, msg)

    try:
        res = convert_to_cog(
            src_path=params["source_path"],
            dst_path=params["cog_path"],
            asset_type=params.get("asset_type", "satellite"),
            progress_cb=cb,
        )
        db = SessionLocal()
        try:
            asset = db.get(RasterAsset, params["raster_id"])
            if asset:
                asset.cog_path = res["cog_path"]
                asset.status = "ready"
                db.commit()
        finally:
            db.close()
        _update_task_db(task_id, "succeeded", 100.0, res["summary_message"], result=res)
        return res
    except Exception as exc:
        _update_task_db(task_id, "failed", 0.0, str(exc), error=str(exc))
        raise


@celery_app.task(name="tasks.ai_infer")
def task_run_ai_inference(task_id: str, project_id: int, params: dict[str, Any]) -> dict[str, Any]:
    from app.services.ai_service import run_project_ai_inference

    def cb(pct: float, msg: str):
        _update_task_db(task_id, "running", pct, msg)

    try:
        res = run_project_ai_inference(project_id=project_id, progress_cb=cb, **params)
        _update_task_db(task_id, "succeeded", 100.0, res["summary_message"], result=res)
        return res
    except Exception as exc:
        _update_task_db(task_id, "failed", 0.0, str(exc), error=str(exc))
        raise


@celery_app.task(name="tasks.ndsm_height")
def task_compute_ndsm_heights(task_id: str, project_id: int, params: dict[str, Any]) -> dict[str, Any]:
    from app.services.height_service import compute_project_ndsm_heights

    def cb(pct: float, msg: str):
        _update_task_db(task_id, "running", pct, msg)

    try:
        res = compute_project_ndsm_heights(project_id=project_id, progress_cb=cb, **params)
        _update_task_db(task_id, "succeeded", 100.0, res["summary_message"], result=res)
        return res
    except Exception as exc:
        _update_task_db(task_id, "failed", 0.0, str(exc), error=str(exc))
        raise


@celery_app.task(name="tasks.tiles3d_bake")
def task_bake_tiles3d(task_id: str, project_id: int, params: dict[str, Any]) -> dict[str, Any]:
    from app.services.tiles3d_service import bake_project_tiles3d

    def cb(pct: float, msg: str):
        _update_task_db(task_id, "running", pct, msg)

    try:
        res = bake_project_tiles3d(
            project_id=project_id,
            use_base_height=bool(params.get("use_base_height", True)),
            progress_cb=cb,
        )
        _update_task_db(task_id, "succeeded", 100.0, res["summary_message"], result=res)
        return res
    except Exception as exc:
        _update_task_db(task_id, "failed", 0.0, str(exc), error=str(exc))
        raise


_TASK_DISPATCH = {
    "cog_convert": task_convert_cog,
    "ai_infer": task_run_ai_inference,
    "ndsm_height": task_compute_ndsm_heights,
    "tiles3d_bake": task_bake_tiles3d,
}


def dispatch_celery_task(task_id: str, project_id: int, task_type: str, params: dict[str, Any]) -> bool:
    task_fn = _TASK_DISPATCH.get(task_type)
    if task_fn is None:
        return False
    task_fn.delay(task_id, project_id, params)
    return True
