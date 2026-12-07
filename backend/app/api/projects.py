from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import SessionLocal, get_db
from app.core.storage import get_storage
from app.core.tasks import task_runner, ws_manager
from app.models.orm import Building, Project, RasterAsset
from app.models.schemas import (
    ImportGeoJSONRequest,
    LocalRasterBindRequest,
    ProjectCreate,
    ProjectSummaryOut,
    ProjectUpdate,
    RasterAssetOut,
)
from app.services.geometry_service import validate_and_measure_polygon
from app.services.raster_service import convert_to_cog, inspect_raster
from app.services.tiles3d_service import bake_project_tiles3d

router = APIRouter(prefix="/api/projects", tags=["projects"])


def serialize_raster(r: RasterAsset) -> RasterAssetOut:
    return RasterAssetOut(
        id=r.id,
        project_id=r.project_id,
        asset_type=r.asset_type,
        name=r.name,
        source_path=r.source_path,
        cog_path=r.cog_path,
        crs=r.crs,
        width=r.width,
        height=r.height,
        bands=r.bands,
        dtype=r.dtype,
        bounds_4326=r.bounds_4326_json,
        pixel_res_m=r.pixel_res_m_json,
        metadata=r.metadata_json,
        status=r.status,
        tile_url=f"/api/rasters/{r.id}/tiles/{{z}}/{{x}}/{{y}}.png",
        created_at=r.created_at,
    )


def build_project_summary(db: Session, project: Project) -> ProjectSummaryOut:
    rasters = (
        db.query(RasterAsset)
        .filter(RasterAsset.project_id == project.id)
        .order_by(RasterAsset.id.asc())
        .all()
    )
    rows = (
        db.query(Building.height_source, func.count(Building.id))
        .filter(Building.project_id == project.id)
        .group_by(Building.height_source)
        .all()
    )
    counts = {src: int(cnt) for src, cnt in rows}
    total_buildings = sum(counts.values())

    tiles3d_url = (
        f"/api/exports/projects/{project.id}/tiles3d/tileset.json?v={project.tiles3d_version}"
        if project.tiles3d_ready
        else None
    )

    return ProjectSummaryOut(
        id=project.id,
        name=project.name,
        description=project.description,
        crs=project.crs,
        bounds=project.bounds_json,
        default_height=project.default_height,
        tiles3d_version=project.tiles3d_version,
        tiles3d_ready=project.tiles3d_ready,
        tiles3d_url=tiles3d_url,
        building_count=total_buildings,
        height_source_counts=counts,
        rasters=[serialize_raster(r) for r in rasters],
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


@router.get("", response_model=list[ProjectSummaryOut])
def list_projects(db: Session = Depends(get_db)):
    projects = db.query(Project).order_by(Project.updated_at.desc(), Project.id.desc()).all()
    return [build_project_summary(db, p) for p in projects]


@router.post("", response_model=ProjectSummaryOut, status_code=201)
def create_project(payload: ProjectCreate, db: Session = Depends(get_db)):
    project = Project(
        name=payload.name.strip(),
        description=payload.description.strip(),
        default_height=payload.default_height,
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    return build_project_summary(db, project)


@router.get("/{project_id}", response_model=ProjectSummaryOut)
def get_project(project_id: int, db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return build_project_summary(db, project)


@router.patch("/{project_id}", response_model=ProjectSummaryOut)
def update_project(project_id: int, payload: ProjectUpdate, db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if payload.name is not None:
        project.name = payload.name.strip()
    if payload.description is not None:
        project.description = payload.description.strip()
    if payload.default_height is not None:
        project.default_height = payload.default_height
    db.commit()
    db.refresh(project)
    return build_project_summary(db, project)


@router.delete("/{project_id}", status_code=204)
def delete_project(project_id: int, db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    db.delete(project)
    db.commit()
    storage = get_storage()
    storage.delete(f"raw/project_{project_id}")
    storage.delete(f"cog/project_{project_id}")
    storage.delete(f"tiles3d/project_{project_id}")
    return None


def _register_raster_and_maybe_cog(
    db: Session,
    project: Project,
    src_path: Path,
    asset_type: str,
    name: str,
    do_cog: bool,
    sync: bool,
) -> dict[str, Any]:
    meta = inspect_raster(src_path)

    asset = RasterAsset(
        project_id=project.id,
        asset_type=asset_type,
        name=name,
        source_path=str(src_path.resolve()),
        cog_path=None,
        crs=meta["crs"],
        width=meta["width"],
        height=meta["height"],
        bands=meta["bands"],
        dtype=meta["dtype"],
        bounds_4326_json=meta["bounds_4326"],
        pixel_res_m_json=meta["pixel_res_m"],
        metadata_json=meta,
        status="processing" if do_cog else "ready",
    )
    db.add(asset)

    # Update project bounds when mounting satellite imagery (or if project has no bounds yet)
    if asset_type == "satellite" or not project.bounds_json:
        project.bounds_json = meta["bounds_4326"]

    db.commit()
    db.refresh(asset)

    task_id: str | None = None
    if do_cog:
        storage = get_storage()
        cog_rel = f"cog/project_{project.id}/{asset_type}_{asset.id}_{src_path.stem}_cog.tif"
        cog_abs = storage.get_path(cog_rel)

        def _cog_job(progress_cb):
            res = convert_to_cog(src_path, cog_abs, asset_type=asset_type, progress_cb=progress_cb)
            db_inner = SessionLocal()
            try:
                rec = db_inner.get(RasterAsset, asset.id)
                if rec:
                    rec.cog_path = res["cog_path"]
                    rec.status = "ready"
                    db_inner.commit()
            finally:
                db_inner.close()
            res["raster_id"] = asset.id
            res["asset_type"] = asset_type
            return res

        job = task_runner.submit(
            project_id=project.id,
            task_type="cog_convert",
            fn=_cog_job,
            params={
                "raster_id": asset.id,
                "asset_type": asset_type,
                "source_path": str(src_path.resolve()),
                "cog_path": str(cog_abs),
            },
            done_event_type="raster_ready",
            sync=sync,
        )
        task_id = job.id
        if sync:
            db.refresh(asset)

    return {
        "raster": serialize_raster(asset).model_dump(mode="json"),
        "task_id": task_id,
    }


@router.post("/{project_id}/rasters/local")
def bind_local_raster(project_id: int, payload: LocalRasterBindRequest, db: Session = Depends(get_db)):
    """Bind a local GeoTIFF file path directly without duplicating large imagery on disk."""
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    src_path = Path(payload.file_path).expanduser()
    if not src_path.is_absolute():
        src_path = (get_settings().repo_root / src_path).resolve()
    if not src_path.exists():
        raise HTTPException(status_code=404, detail=f"本地影像文件不存在: {src_path}")

    try:
        return _register_raster_and_maybe_cog(
            db=db,
            project=project,
            src_path=src_path,
            asset_type=payload.asset_type,
            name=payload.name or src_path.name,
            do_cog=payload.convert_to_cog,
            sync=payload.sync,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"影像解析失败: {exc}") from exc


@router.post("/{project_id}/rasters/upload")
def upload_raster(
    project_id: int,
    file: UploadFile = File(...),
    asset_type: str = Form("satellite"),
    convert_to_cog_flag: bool = Form(True),
    db: Session = Depends(get_db),
):
    """Upload a GeoTIFF (satellite / dsm / dem / ndsm) via HTTP multipart and optionally convert to COG."""
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if asset_type not in ("satellite", "dsm", "dem", "ndsm"):
        raise HTTPException(status_code=400, detail="asset_type must be satellite | dsm | dem | ndsm")

    safe_name = Path(file.filename or "upload.tif").name
    storage = get_storage()
    rel_key = f"raw/project_{project_id}/{asset_type}_{uuid.uuid4().hex[:8]}_{safe_name}"
    saved_path = storage.save_stream(rel_key, file.file)

    try:
        return _register_raster_and_maybe_cog(
            db=db,
            project=project,
            src_path=saved_path,
            asset_type=asset_type,
            name=safe_name,
            do_cog=convert_to_cog_flag,
            sync=False,
        )
    except Exception as exc:
        saved_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"上传的 GeoTIFF 解析失败: {exc}") from exc


@router.delete("/{project_id}/rasters/{raster_id}", status_code=204)
def delete_raster(project_id: int, raster_id: int, db: Session = Depends(get_db)):
    asset = (
        db.query(RasterAsset)
        .filter(RasterAsset.id == raster_id, RasterAsset.project_id == project_id)
        .first()
    )
    if not asset:
        raise HTTPException(status_code=404, detail="Raster asset not found")
    cog_p = Path(asset.cog_path) if asset.cog_path else None
    db.delete(asset)
    db.commit()
    if cog_p and cog_p.exists() and str(get_storage().root) in str(cog_p.resolve()):
        cog_p.unlink(missing_ok=True)
    return None


@router.post("/{project_id}/import-geojson")
def import_buildings_geojson(project_id: int, payload: ImportGeoJSONRequest, db: Session = Depends(get_db)):
    """Import a GeoJSON FeatureCollection (from local file path or JSON payload) into the project."""
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    if payload.geojson is not None:
        fc = payload.geojson
    elif payload.file_path:
        p = Path(payload.file_path).expanduser()
        if not p.is_absolute():
            p = (get_settings().repo_root / p).resolve()
        if not p.exists():
            raise HTTPException(status_code=404, detail=f"GeoJSON file not found: {p}")
        fc = json.loads(p.read_text(encoding="utf-8"))
    else:
        raise HTTPException(status_code=400, detail="Provide either file_path or geojson")

    features = fc.get("features", [])
    if not isinstance(features, list):
        raise HTTPException(status_code=400, detail="Invalid GeoJSON FeatureCollection")

    if payload.replace_existing:
        db.query(Building).filter(Building.project_id == project_id).delete(synchronize_session=False)

    def_h = float(payload.default_height or project.default_height or 9.0)
    def_fh = get_settings().DEFAULT_FLOOR_HEIGHT
    imported = 0
    all_minx, all_miny, all_maxx, all_maxy = [], [], [], []

    for feat in features:
        geom = feat.get("geometry")
        if not geom:
            continue
        props = feat.get("properties") or {}
        try:
            clean, bbox, area_m2 = validate_and_measure_polygon(geom)
        except Exception:
            continue

        h = float(props.get("height", def_h))
        if h <= 0.5:
            h = def_h
        base_h = float(props.get("base_height", 0.0))
        h_src = str(props.get("height_source", "default"))
        if h_src not in ("ndsm", "default", "manual"):
            h_src = "default"
        fh = float(props.get("floor_height", def_fh))
        floors = int(props.get("floors", max(1, round(h / max(1.0, fh)))))
        conf = float(props.get("confidence", 1.0))

        b = Building(
            project_id=project_id,
            footprint_geojson=clean,
            minx=bbox[0],
            miny=bbox[1],
            maxx=bbox[2],
            maxy=bbox[3],
            base_height=base_h,
            height=round(h, 2),
            floors=floors,
            floor_height=fh,
            height_source=h_src,
            confidence=round(conf, 4),
            area_m2=area_m2,
            edit_status="ai_raw",
            tile_key="tile_0",
            version=1,
        )
        db.add(b)
        imported += 1
        all_minx.append(bbox[0])
        all_miny.append(bbox[1])
        all_maxx.append(bbox[2])
        all_maxy.append(bbox[3])

    if not project.bounds_json and all_minx:
        project.bounds_json = [min(all_minx), min(all_miny), max(all_maxx), max(all_maxy)]

    db.commit()

    tiles3d_res = None
    if payload.bake_tiles3d and imported > 0:
        tiles3d_res = bake_project_tiles3d(project_id=project_id, use_base_height=True)
        ws_manager.broadcast_from_thread(project_id, "tiles3d_ready", tiles3d_res)

    ws_manager.broadcast_from_thread(project_id, "buildings_updated", {"imported": imported})
    return {
        "project_id": project_id,
        "imported_count": imported,
        "tiles3d": tiles3d_res,
    }
