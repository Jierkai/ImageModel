from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, Response
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.storage import get_storage
from app.models.orm import Project
from app.services.tiles3d_service import create_tiles3d_zip, export_project_geojson

router = APIRouter(prefix="/api/exports", tags=["exports"])

_ALLOWED_TILE_FILES = {
    "tileset.json": "application/json",
    "tile_0.glb": "model/gltf-binary",
}


@router.get("/projects/{project_id}/tiles3d/{filename}")
def serve_project_tiles3d_file(project_id: int, filename: str):
    """Serve Cesium 3D Tiles 1.1 tileset.json and .glb files."""
    if filename not in _ALLOWED_TILE_FILES and not filename.endswith(".glb"):
        raise HTTPException(status_code=400, detail="Unsupported 3D Tiles filename")
    safe_name = Path(filename).name
    storage = get_storage()
    file_path = storage.get_path(f"tiles3d/project_{project_id}/{safe_name}")
    if not file_path.exists():
        raise HTTPException(status_code=404, detail=f"3D Tiles artifact not found: {safe_name}")

    media_type = _ALLOWED_TILE_FILES.get(safe_name, "model/gltf-binary")
    return FileResponse(
        path=str(file_path),
        media_type=media_type,
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


@router.get("/projects/{project_id}/3dtiles.zip")
def download_tiles3d_zip(project_id: int, db: Session = Depends(get_db)):
    """Download offline Cesium 3D Tiles 1.1 deployment package (.zip)."""
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    try:
        zip_path = create_tiles3d_zip(project_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return FileResponse(
        path=str(zip_path),
        media_type="application/zip",
        filename=f"project_{project_id}_3dtiles_v{project.tiles3d_version}.zip",
    )


@router.get("/projects/{project_id}/buildings.geojson")
def download_buildings_geojson(project_id: int, db: Session = Depends(get_db)):
    """Download all project buildings as GeoJSON FeatureCollection with height & source metadata."""
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    fc = export_project_geojson(project_id)
    content = json.dumps(fc, ensure_ascii=False, indent=2).encode("utf-8")
    return Response(
        content=content,
        media_type="application/geo+json",
        headers={
            "Content-Disposition": f'attachment; filename="project_{project_id}_buildings.geojson"',
        },
    )
