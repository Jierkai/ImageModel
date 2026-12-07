from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db, reclaim_sqlite_space
from app.core.storage import get_storage
from app.core.tasks import task_runner, ws_manager
from app.models.orm import Building, Project, RasterAsset, TaskJob
from app.models.schemas import (
    AIInferenceRequest,
    DeleteRecordResultOut,
    NDSMHeightRequest,
    ProjectStorageStatsOut,
    RecognitionRecordOut,
    RecognitionRecordsListOut,
    TaskJobOut,
    Tiles3DBakeRequest,
)
from app.services.ai_service import MODEL_SPECS, run_project_ai_inference
from app.services.height_service import compute_project_ndsm_heights
from app.services.tiles3d_service import bake_project_tiles3d

router = APIRouter(tags=["tasks"])


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        return path.stat().st_size
    total = 0
    for p in path.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


def compute_project_storage_stats(project_id: int, db: Session) -> ProjectStorageStatsOut:
    settings = get_settings()
    storage = get_storage()

    # SQLite DB + WAL + SHM size
    db_bytes = 0
    db_url = settings.resolved_database_url
    if db_url.startswith("sqlite:///"):
        db_file = Path(db_url[len("sqlite:///") :])
        for p in (db_file, Path(f"{db_file}-wal"), Path(f"{db_file}-shm")):
            if p.exists():
                try:
                    db_bytes += p.stat().st_size
                except OSError:
                    pass

    tiles3d_bytes = _dir_size_bytes(storage.get_path(f"tiles3d/project_{project_id}"))

    exports_bytes = 0
    exports_dir = storage.get_path("exports")
    if exports_dir.exists():
        for p in exports_dir.glob(f"project_{project_id}_*"):
            if p.is_file():
                try:
                    exports_bytes += p.stat().st_size
                except OSError:
                    pass

    cog_bytes = 0
    rasters = db.query(RasterAsset).filter(RasterAsset.project_id == project_id).all()
    seen_cogs: set[str] = set()
    for r in rasters:
        if r.cog_path and r.cog_path not in seen_cogs:
            seen_cogs.add(r.cog_path)
            cp = Path(r.cog_path)
            if cp.exists():
                try:
                    cog_bytes += cp.stat().st_size
                except OSError:
                    pass

    total_buildings = int(db.query(func.count(Building.id)).filter(Building.project_id == project_id).scalar() or 0)
    ai_raw_buildings = int(
        db.query(func.count(Building.id))
        .filter(Building.project_id == project_id, Building.edit_status == "ai_raw")
        .scalar()
        or 0
    )
    edited_buildings = total_buildings - ai_raw_buildings
    untracked_buildings = int(
        db.query(func.count(Building.id))
        .filter(Building.project_id == project_id, Building.source_task_id.is_(None))
        .scalar()
        or 0
    )

    mb = 1024.0 * 1024.0
    total_bytes = db_bytes + tiles3d_bytes + exports_bytes + cog_bytes
    return ProjectStorageStatsOut(
        db_size_mb=round(db_bytes / mb, 2),
        tiles3d_size_mb=round(tiles3d_bytes / mb, 2),
        exports_size_mb=round(exports_bytes / mb, 2),
        cog_size_mb=round(cog_bytes / mb, 2),
        total_disk_mb=round(total_bytes / mb, 2),
        total_buildings=total_buildings,
        ai_raw_buildings=ai_raw_buildings,
        edited_buildings=edited_buildings,
        untracked_buildings=untracked_buildings,
    )


def _to_task_out(job: TaskJob) -> TaskJobOut:
    return TaskJobOut(
        id=job.id,
        project_id=job.project_id,
        task_type=job.task_type,
        status=job.status,
        progress=round(float(job.progress), 1),
        message=job.message,
        params=job.params_json,
        result=job.result_json,
        error=job.error,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


@router.get("/api/tasks/models")
def list_available_models():
    settings = get_settings()
    models = []
    for model_id, spec in MODEL_SPECS.items():
        cached_path = None
        for d in settings.model_search_dirs:
            cand = d / spec["dir_name"] / spec["filename"]
            if cand.exists() and cand.stat().st_size > 0:
                cached_path = str(cand)
                break
        models.append(
            {
                "id": model_id,
                "label": spec["label"],
                "runtime": spec["runtime"],
                "tile_size": spec["tile_size"],
                "default_threshold": spec["default_threshold"],
                "supports_boundary_split": spec["supports_boundary_split"],
                "is_default": model_id == settings.DEFAULT_AI_MODEL,
                "cached_locally": cached_path is not None,
                "cached_path": cached_path,
            }
        )
    return {"models": models}


@router.get("/api/projects/{project_id}/tasks", response_model=list[TaskJobOut])
def list_project_tasks(project_id: int, limit: int = 30, db: Session = Depends(get_db)):
    jobs = (
        db.query(TaskJob)
        .filter(TaskJob.project_id == project_id)
        .order_by(TaskJob.created_at.desc())
        .limit(max(1, min(100, limit)))
        .all()
    )
    return [_to_task_out(j) for j in jobs]


@router.get("/api/tasks/{task_id}", response_model=TaskJobOut)
def get_task_status(task_id: str, db: Session = Depends(get_db)):
    job = db.get(TaskJob, task_id)
    if not job:
        raise HTTPException(status_code=404, detail="Task not found")
    return _to_task_out(job)


@router.post("/api/tasks/ai-infer", response_model=TaskJobOut, status_code=202)
def trigger_ai_inference(payload: AIInferenceRequest, db: Session = Depends(get_db)):
    project = db.get(Project, payload.project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if payload.model_id not in MODEL_SPECS:
        raise HTTPException(status_code=400, detail=f"Unknown model_id: {payload.model_id}")

    task_id = str(uuid.uuid4())
    params = payload.model_dump(exclude={"project_id"})

    def _job(progress_cb):
        res = run_project_ai_inference(
            project_id=payload.project_id,
            source_task_id=task_id,
            progress_cb=progress_cb,
            **params,
        )
        if res.get("tiles3d"):
            ws_manager.broadcast_from_thread(payload.project_id, "tiles3d_ready", res["tiles3d"])
        return res

    job = task_runner.submit(
        project_id=payload.project_id,
        task_type="ai_infer",
        fn=_job,
        params=params,
        done_event_type="buildings_updated",
        task_id=task_id,
    )
    return _to_task_out(job)


@router.get("/api/projects/{project_id}/recognition-records", response_model=RecognitionRecordsListOut)
def list_recognition_records(
    project_id: int,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    jobs = (
        db.query(TaskJob)
        .filter(TaskJob.project_id == project_id, TaskJob.task_type == "ai_infer")
        .order_by(TaskJob.created_at.desc())
        .limit(limit)
        .all()
    )

    # Aggregate current live building stats per source_task_id
    stats_rows = (
        db.query(
            Building.source_task_id,
            func.count(Building.id),
            func.coalesce(func.sum(Building.area_m2), 0.0),
        )
        .filter(Building.project_id == project_id, Building.source_task_id.is_not(None))
        .group_by(Building.source_task_id)
        .all()
    )
    live_map: dict[str, tuple[int, float]] = {
        str(tid): (int(cnt), round(float(area), 2)) for tid, cnt, area in stats_rows
    }

    edited_rows = (
        db.query(Building.source_task_id, func.count(Building.id))
        .filter(
            Building.project_id == project_id,
            Building.source_task_id.is_not(None),
            Building.edit_status != "ai_raw",
        )
        .group_by(Building.source_task_id)
        .all()
    )
    edited_map: dict[str, int] = {str(tid): int(cnt) for tid, cnt in edited_rows}

    records: list[RecognitionRecordOut] = []
    for j in jobs:
        p = j.params_json or {}
        r = j.result_json or {}
        cur_cnt, cur_area = live_map.get(j.id, (0, 0.0))
        records.append(
            RecognitionRecordOut(
                id=j.id,
                project_id=j.project_id,
                status=j.status,
                progress=round(float(j.progress), 1),
                message=j.message,
                model_id=str(r.get("model_id") or p.get("model_id") or ""),
                roi_bbox=p.get("roi_bbox"),
                multi_scale=bool(r.get("multi_scale", p.get("multi_scale", False))),
                use_tta=bool(r.get("use_tta", p.get("use_tta", False))),
                use_boundary_split=bool(r.get("use_boundary_split", p.get("use_boundary_split", False))),
                use_ndsm_assist=bool(r.get("ndsm_assisted", p.get("use_ndsm_assist", False))),
                threshold=r.get("threshold", p.get("threshold")),
                replace_existing=bool(p.get("replace_existing", False)),
                detected_count=int(r.get("detected_count", 0)),
                removed_count=int(r.get("removed_count", 0)),
                current_building_count=cur_cnt,
                manual_edited_count=edited_map.get(j.id, 0),
                total_area_m2=cur_area,
                infer_sec=r.get("infer_sec"),
                total_sec=r.get("total_sec"),
                provider=r.get("provider"),
                created_at=j.created_at,
                updated_at=j.updated_at,
            )
        )

    storage = compute_project_storage_stats(project_id, db)
    return RecognitionRecordsListOut(project_id=project_id, records=records, storage=storage)


@router.delete(
    "/api/projects/{project_id}/recognition-records/{task_id}",
    response_model=DeleteRecordResultOut,
)
def delete_recognition_record(
    project_id: int,
    task_id: str,
    include_edited: bool = Query(default=True, description="是否同时删除该批次中已被人工编辑过的建筑"),
    delete_record: bool = Query(default=True, description="是否同时删除该条识别记录"),
    db: Session = Depends(get_db),
):
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    job = (
        db.query(TaskJob)
        .filter(TaskJob.id == task_id, TaskJob.project_id == project_id, TaskJob.task_type == "ai_infer")
        .first()
    )
    if not job:
        raise HTTPException(status_code=404, detail="识别记录不存在")

    q = db.query(Building).filter(
        Building.project_id == project_id,
        Building.source_task_id == task_id,
    )
    if not include_edited:
        q = q.filter(Building.edit_status == "ai_raw")

    deleted_buildings = int(q.delete(synchronize_session=False))
    deleted_rec = False
    if delete_record:
        db.delete(job)
        deleted_rec = True
    db.commit()

    # Re-bake (or delete empty) 3D Tiles immediately to reclaim GLB/ZIP space
    bake_res = bake_project_tiles3d(project_id=project_id, use_base_height=True)
    reclaim_sqlite_space(vacuum=(deleted_buildings >= 20 or bake_res.get("building_count", 0) == 0))

    remaining = int(db.query(func.count(Building.id)).filter(Building.project_id == project_id).scalar() or 0)
    storage = compute_project_storage_stats(project_id, db)

    ws_manager.broadcast_from_thread(
        project_id,
        "buildings_updated",
        {"deleted_task_id": task_id, "deleted_buildings": deleted_buildings},
    )
    ws_manager.broadcast_from_thread(project_id, "tiles3d_ready", bake_res)

    return DeleteRecordResultOut(
        task_id=task_id,
        deleted_buildings=deleted_buildings,
        deleted_record=deleted_rec,
        remaining_buildings=remaining,
        tiles3d_ready=bool(bake_res.get("tileset_ready", False)),
        tiles3d_version=int(bake_res.get("tiles3d_version", project.tiles3d_version)),
        storage=storage,
    )


@router.post("/api/tasks/ndsm-height", response_model=TaskJobOut, status_code=202)
def trigger_ndsm_heights(payload: NDSMHeightRequest, db: Session = Depends(get_db)):
    project = db.get(Project, payload.project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    params = payload.model_dump(exclude={"project_id"})

    def _job(progress_cb):
        res = compute_project_ndsm_heights(project_id=payload.project_id, progress_cb=progress_cb, **params)
        if res.get("tiles3d"):
            ws_manager.broadcast_from_thread(payload.project_id, "tiles3d_ready", res["tiles3d"])
        return res

    job = task_runner.submit(
        project_id=payload.project_id,
        task_type="ndsm_height",
        fn=_job,
        params=params,
        done_event_type="buildings_updated",
    )
    return _to_task_out(job)


@router.post("/api/tasks/bake-tiles3d", response_model=TaskJobOut, status_code=202)
def trigger_bake_tiles3d(payload: Tiles3DBakeRequest, db: Session = Depends(get_db)):
    project = db.get(Project, payload.project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    params = payload.model_dump(exclude={"project_id"})

    def _job(progress_cb):
        return bake_project_tiles3d(
            project_id=payload.project_id,
            use_base_height=payload.use_base_height,
            progress_cb=progress_cb,
        )

    job = task_runner.submit(
        project_id=payload.project_id,
        task_type="tiles3d_bake",
        fn=_job,
        params=params,
        done_event_type="tiles3d_ready",
    )
    return _to_task_out(job)


@router.websocket("/ws/projects/{project_id}")
async def project_websocket(websocket: WebSocket, project_id: int):
    await ws_manager.connect(project_id, websocket)
    try:
        await websocket.send_json({"type": "connected", "project_id": project_id, "payload": {}})
        while True:
            # Keep connection alive and reply to client heartbeats
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_json({"type": "pong", "project_id": project_id})
    except WebSocketDisconnect:
        ws_manager.disconnect(project_id, websocket)
    except Exception:
        ws_manager.disconnect(project_id, websocket)
