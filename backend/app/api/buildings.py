from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.tasks import compute_project_storage_stats
from app.core.database import get_db, reclaim_sqlite_space
from app.core.tasks import task_runner, ws_manager
from app.models.orm import Building, Project, TaskJob
from app.models.schemas import (
    BatchHeightUpdateRequest,
    BuildingCreate,
    BuildingOut,
    BuildingUpdate,
    ClearBuildingsResultOut,
    MergeBuildingsRequest,
    RegularizeBuildingsRequest,
    SplitBuildingRequest,
)
from app.services.geometry_service import (
    merge_polygons_4326,
    regularize_polygons_4326,
    split_polygon_4326,
    validate_and_measure_polygon,
)
from app.services.tiles3d_service import bake_project_tiles3d

router = APIRouter(tags=["buildings"])


class BatchDeleteRequest(BaseModel):
    project_id: int
    building_ids: list[int] = Field(..., min_length=1)


def serialize_building(b: Building) -> BuildingOut:
    return BuildingOut(
        id=b.id,
        project_id=b.project_id,
        footprint=b.footprint_geojson,
        bbox=[b.minx, b.miny, b.maxx, b.maxy],
        base_height=b.base_height,
        height=b.height,
        floors=b.floors,
        floor_height=b.floor_height,
        height_source=b.height_source,
        confidence=b.confidence,
        area_m2=b.area_m2,
        edit_status=b.edit_status,
        source_task_id=b.source_task_id,
        tile_key=b.tile_key,
        version=b.version,
        created_at=b.created_at,
        updated_at=b.updated_at,
    )


def building_to_feature(b: Building) -> dict[str, Any]:
    return {
        "type": "Feature",
        "id": b.id,
        "geometry": b.footprint_geojson,
        "properties": {
            "id": b.id,
            "building_id": b.id,
            "project_id": b.project_id,
            "base_height": b.base_height,
            "height": b.height,
            "floors": b.floors,
            "floor_height": b.floor_height,
            "height_source": b.height_source,
            "confidence": b.confidence,
            "area_m2": b.area_m2,
            "edit_status": b.edit_status,
            "source_task_id": b.source_task_id,
            "tile_key": b.tile_key,
            "version": b.version,
        },
    }


def _apply_bbox_filter(q, bbox: str | None):
    if not bbox:
        return q
    parts = [p.strip() for p in bbox.split(",")]
    if len(parts) != 4:
        raise HTTPException(status_code=400, detail="bbox must be minx,miny,maxx,maxy")
    try:
        minx, miny, maxx, maxy = [float(p) for p in parts]
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="bbox contains invalid numbers") from exc
    return q.filter(
        Building.maxx >= minx,
        Building.minx <= maxx,
        Building.maxy >= miny,
        Building.miny <= maxy,
    )


@router.get("/api/projects/{project_id}/buildings/geojson")
def get_project_buildings_geojson(
    project_id: int,
    bbox: str | None = Query(default=None, description="minx,miny,maxx,maxy in EPSG:4326"),
    height_source: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    q = db.query(Building).filter(Building.project_id == project_id)
    q = _apply_bbox_filter(q, bbox)
    if height_source in ("ndsm", "default", "manual"):
        q = q.filter(Building.height_source == height_source)
    buildings = q.order_by(Building.id.asc()).all()
    return {
        "type": "FeatureCollection",
        "features": [building_to_feature(b) for b in buildings],
    }


@router.get("/api/projects/{project_id}/buildings", response_model=list[BuildingOut])
def list_project_buildings(
    project_id: int,
    bbox: str | None = Query(default=None),
    height_source: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    q = db.query(Building).filter(Building.project_id == project_id)
    q = _apply_bbox_filter(q, bbox)
    if height_source in ("ndsm", "default", "manual"):
        q = q.filter(Building.height_source == height_source)
    buildings = q.order_by(Building.id.asc()).all()
    return [serialize_building(b) for b in buildings]


@router.get("/api/buildings/{building_id}", response_model=BuildingOut)
def get_building(building_id: int, db: Session = Depends(get_db)):
    b = db.get(Building, building_id)
    if not b:
        raise HTTPException(status_code=404, detail="Building not found")
    return serialize_building(b)


@router.post("/api/buildings", response_model=BuildingOut, status_code=201)
def create_building(
    payload: BuildingCreate,
    rebake: bool = Query(default=True),
    db: Session = Depends(get_db),
):
    project = db.get(Project, payload.project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    try:
        clean, bbox, area_m2 = validate_and_measure_polygon(payload.footprint)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    floors = payload.floors if payload.floors is not None else max(1, int(round(payload.height / max(1.0, payload.floor_height))))
    b = Building(
        project_id=payload.project_id,
        footprint_geojson=clean,
        minx=bbox[0],
        miny=bbox[1],
        maxx=bbox[2],
        maxy=bbox[3],
        base_height=round(payload.base_height, 2),
        height=round(payload.height, 2),
        floors=floors,
        floor_height=round(payload.floor_height, 2),
        height_source=payload.height_source,
        confidence=round(payload.confidence, 4),
        area_m2=area_m2,
        edit_status=payload.edit_status,
        tile_key="tile_0",
        version=1,
    )
    db.add(b)
    db.commit()
    db.refresh(b)

    ws_manager.broadcast_from_thread(b.project_id, "buildings_updated", {"created_id": b.id})
    if rebake:
        task_runner.trigger_debounced_tiles3d_rebake(b.project_id)
    return serialize_building(b)


@router.patch("/api/buildings/{building_id}", response_model=BuildingOut)
def update_building(
    building_id: int,
    payload: BuildingUpdate,
    rebake: bool = Query(default=True),
    db: Session = Depends(get_db),
):
    b = db.get(Building, building_id)
    if not b:
        raise HTTPException(status_code=404, detail="Building not found")

    changed = False
    if payload.footprint is not None:
        try:
            clean, bbox, area_m2 = validate_and_measure_polygon(payload.footprint)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        b.footprint_geojson = clean
        b.minx, b.miny, b.maxx, b.maxy = bbox
        b.area_m2 = area_m2
        b.edit_status = payload.edit_status or "edited"
        changed = True

    if payload.base_height is not None:
        b.base_height = round(payload.base_height, 2)
        changed = True

    if payload.floor_height is not None:
        b.floor_height = round(payload.floor_height, 2)
        changed = True

    if payload.height is not None:
        b.height = round(payload.height, 2)
        b.floors = payload.floors if payload.floors is not None else max(1, int(round(b.height / max(1.0, b.floor_height))))
        b.height_source = payload.height_source or "manual"
        changed = True
    elif payload.floors is not None:
        b.floors = payload.floors
        b.height = round(max(1.0, b.floors * b.floor_height), 2)
        b.height_source = payload.height_source or "manual"
        changed = True
    elif payload.height_source is not None:
        b.height_source = payload.height_source
        changed = True

    if payload.edit_status is not None:
        b.edit_status = payload.edit_status
        changed = True

    if changed:
        b.version += 1
        db.commit()
        db.refresh(b)
        ws_manager.broadcast_from_thread(b.project_id, "buildings_updated", {"updated_id": b.id})
        if rebake:
            task_runner.trigger_debounced_tiles3d_rebake(b.project_id)

    return serialize_building(b)


@router.delete("/api/buildings/{building_id}", status_code=204)
def delete_building(
    building_id: int,
    rebake: bool = Query(default=True),
    db: Session = Depends(get_db),
):
    b = db.get(Building, building_id)
    if not b:
        raise HTTPException(status_code=404, detail="Building not found")
    project_id = b.project_id
    db.delete(b)
    db.commit()
    ws_manager.broadcast_from_thread(project_id, "buildings_updated", {"deleted_id": building_id})
    if rebake:
        task_runner.trigger_debounced_tiles3d_rebake(project_id)
    return None


@router.post("/api/buildings/batch-delete")
def batch_delete_buildings(
    payload: BatchDeleteRequest,
    rebake: bool = Query(default=True),
    db: Session = Depends(get_db),
):
    deleted = (
        db.query(Building)
        .filter(Building.project_id == payload.project_id, Building.id.in_(payload.building_ids))
        .delete(synchronize_session=False)
    )
    db.commit()
    if deleted > 0:
        ws_manager.broadcast_from_thread(payload.project_id, "buildings_updated", {"deleted_count": deleted})
        if rebake:
            task_runner.trigger_debounced_tiles3d_rebake(payload.project_id)
    return {"deleted_count": deleted}


@router.post("/api/buildings/batch-height")
def batch_update_height(
    payload: BatchHeightUpdateRequest,
    rebake: bool = Query(default=True),
    db: Session = Depends(get_db),
):
    q = db.query(Building).filter(Building.project_id == payload.project_id)
    if payload.building_ids:
        q = q.filter(Building.id.in_(payload.building_ids))
    if payload.filter_height_source:
        q = q.filter(Building.height_source == payload.filter_height_source)

    targets = q.all()
    if not targets:
        return {"updated_count": 0, "building_ids": []}

    updated_ids: list[int] = []
    for b in targets:
        if payload.floor_height is not None:
            b.floor_height = round(payload.floor_height, 2)
        if payload.mode == "set":
            new_h = payload.value
        elif payload.mode == "delta":
            new_h = b.height + payload.value
        elif payload.mode == "scale":
            new_h = b.height * payload.value
        else:
            new_h = b.height

        b.height = round(max(1.5, min(600.0, new_h)), 2)
        b.floors = max(1, int(round(b.height / max(1.0, b.floor_height))))
        if payload.mark_manual:
            b.height_source = "manual"
        b.version += 1
        updated_ids.append(b.id)

    db.commit()
    ws_manager.broadcast_from_thread(payload.project_id, "buildings_updated", {"batch_height_count": len(updated_ids)})
    if rebake:
        task_runner.trigger_debounced_tiles3d_rebake(payload.project_id)
    return {"updated_count": len(updated_ids), "building_ids": updated_ids}


@router.post("/api/buildings/{building_id}/split", response_model=list[BuildingOut])
def split_building(
    building_id: int,
    payload: SplitBuildingRequest,
    rebake: bool = Query(default=True),
    db: Session = Depends(get_db),
):
    b = db.get(Building, building_id)
    if not b:
        raise HTTPException(status_code=404, detail="Building not found")

    try:
        pieces = split_polygon_4326(b.footprint_geojson, payload.line)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    project_id = b.project_id
    created: list[Building] = []
    for clean, bbox, area_m2 in pieces:
        nb = Building(
            project_id=project_id,
            footprint_geojson=clean,
            minx=bbox[0],
            miny=bbox[1],
            maxx=bbox[2],
            maxy=bbox[3],
            base_height=b.base_height,
            height=b.height,
            floors=b.floors,
            floor_height=b.floor_height,
            height_source=b.height_source,
            confidence=b.confidence,
            area_m2=area_m2,
            edit_status="edited",
            source_task_id=b.source_task_id,
            tile_key=b.tile_key,
            version=1,
        )
        db.add(nb)
        created.append(nb)

    db.delete(b)
    db.commit()
    for nb in created:
        db.refresh(nb)

    ws_manager.broadcast_from_thread(project_id, "buildings_updated", {"split_from": building_id})
    if rebake:
        task_runner.trigger_debounced_tiles3d_rebake(project_id)
    return [serialize_building(nb) for nb in created]


@router.post("/api/buildings/merge", response_model=BuildingOut)
def merge_buildings(
    payload: MergeBuildingsRequest,
    rebake: bool = Query(default=True),
    db: Session = Depends(get_db),
):
    targets = (
        db.query(Building)
        .filter(Building.project_id == payload.project_id, Building.id.in_(payload.building_ids))
        .all()
    )
    if len(targets) < 2:
        raise HTTPException(status_code=400, detail="至少需要选中 2 栋属于当前项目的建筑才能合并")

    try:
        clean, bbox, area_m2 = merge_polygons_4326([t.footprint_geojson for t in targets])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    total_area = sum(max(1.0, t.area_m2) for t in targets)
    weighted_h = sum(t.height * max(1.0, t.area_m2) for t in targets) / total_area
    min_base_h = min(t.base_height for t in targets)
    avg_conf = sum(t.confidence for t in targets) / len(targets)
    avg_fh = sum(t.floor_height for t in targets) / len(targets)
    h_source = "manual" if any(t.height_source == "manual" for t in targets) else (
        "ndsm" if any(t.height_source == "ndsm" for t in targets) else "default"
    )

    merged = Building(
        project_id=payload.project_id,
        footprint_geojson=clean,
        minx=bbox[0],
        miny=bbox[1],
        maxx=bbox[2],
        maxy=bbox[3],
        base_height=round(min_base_h, 2),
        height=round(weighted_h, 2),
        floors=max(1, int(round(weighted_h / max(1.0, avg_fh)))),
        floor_height=round(avg_fh, 2),
        height_source=h_source,
        confidence=round(avg_conf, 4),
        area_m2=area_m2,
        edit_status="edited",
        tile_key="tile_0",
        version=1,
    )
    db.add(merged)
    for t in targets:
        db.delete(t)
    db.commit()
    db.refresh(merged)

    ws_manager.broadcast_from_thread(payload.project_id, "buildings_updated", {"merged_id": merged.id})
    if rebake:
        task_runner.trigger_debounced_tiles3d_rebake(payload.project_id)
    return serialize_building(merged)


@router.post("/api/buildings/regularize", response_model=list[BuildingOut])
def regularize_buildings(
    payload: RegularizeBuildingsRequest,
    rebake: bool = Query(default=True),
    db: Session = Depends(get_db),
):
    targets = (
        db.query(Building)
        .filter(Building.project_id == payload.project_id, Building.id.in_(payload.building_ids))
        .order_by(Building.id.asc())
        .all()
    )
    if not targets:
        raise HTTPException(status_code=404, detail="No matching buildings found")

    reg_results = regularize_polygons_4326(
        [t.footprint_geojson for t in targets],
        parallel_threshold=payload.parallel_threshold,
        simplify_tolerance=payload.simplify_tolerance,
        allow_circles=payload.allow_circles,
    )

    for b, (clean, bbox, area_m2) in zip(targets, reg_results):
        b.footprint_geojson = clean
        b.minx, b.miny, b.maxx, b.maxy = bbox
        b.area_m2 = area_m2
        b.edit_status = "edited"
        b.version += 1

    db.commit()
    for b in targets:
        db.refresh(b)

    ws_manager.broadcast_from_thread(payload.project_id, "buildings_updated", {"regularized_count": len(targets)})
    if rebake:
        task_runner.trigger_debounced_tiles3d_rebake(payload.project_id)
    return [serialize_building(b) for b in targets]


@router.delete("/api/projects/{project_id}/buildings", response_model=ClearBuildingsResultOut)
def clear_project_buildings(
    project_id: int,
    scope: Literal["all", "ai_only"] = Query(default="all", description="all=清空全部建筑; ai_only=仅清空AI原始建筑保留人工精修"),
    clear_records: bool = Query(default=False, description="是否同时清空历史 AI 识别记录"),
    db: Session = Depends(get_db),
):
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    q = db.query(Building).filter(Building.project_id == project_id)
    if scope == "ai_only":
        q = q.filter(Building.edit_status == "ai_raw")
    deleted_buildings = int(q.delete(synchronize_session=False))

    deleted_records = 0
    if clear_records:
        deleted_records = int(
            db.query(TaskJob)
            .filter(TaskJob.project_id == project_id, TaskJob.task_type == "ai_infer")
            .delete(synchronize_session=False)
        )
    db.commit()

    # Synchronously update/clean 3D Tiles on disk and reclaim SQLite disk space
    bake_res = bake_project_tiles3d(project_id=project_id, use_base_height=True)
    reclaim_sqlite_space(vacuum=True)

    remaining = int(db.query(func.count(Building.id)).filter(Building.project_id == project_id).scalar() or 0)
    storage = compute_project_storage_stats(project_id, db)

    ws_manager.broadcast_from_thread(
        project_id,
        "buildings_updated",
        {"cleared_scope": scope, "deleted_buildings": deleted_buildings},
    )
    ws_manager.broadcast_from_thread(project_id, "tiles3d_ready", bake_res)

    return ClearBuildingsResultOut(
        project_id=project_id,
        scope=scope,
        deleted_buildings=deleted_buildings,
        deleted_records=deleted_records,
        remaining_buildings=remaining,
        tiles3d_ready=bool(bake_res.get("tileset_ready", False)),
        tiles3d_version=int(bake_res.get("tiles3d_version", project.tiles3d_version)),
        storage=storage,
    )
