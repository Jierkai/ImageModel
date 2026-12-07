from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.orm import RasterAsset
from app.services.raster_service import render_xyz_tile

router = APIRouter(prefix="/api/rasters", tags=["cog-tiles"])


@router.get("/{raster_id}/info")
def get_raster_info(raster_id: int, db: Session = Depends(get_db)):
    asset = db.get(RasterAsset, raster_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Raster asset not found")

    active_path = asset.cog_path if asset.cog_path and Path(asset.cog_path).exists() else asset.source_path
    return {
        "id": asset.id,
        "project_id": asset.project_id,
        "asset_type": asset.asset_type,
        "name": asset.name,
        "crs": asset.crs,
        "width": asset.width,
        "height": asset.height,
        "bands": asset.bands,
        "dtype": asset.dtype,
        "bounds_4326": asset.bounds_4326_json,
        "pixel_res_m": asset.pixel_res_m_json,
        "metadata": asset.metadata_json,
        "status": asset.status,
        "using_cog": bool(asset.cog_path and Path(asset.cog_path).exists()),
        "active_path": active_path,
        "tile_url": f"/api/rasters/{asset.id}/tiles/{{z}}/{{x}}/{{y}}.png",
        "minzoom": 10,
        "maxzoom": 20,
    }


@router.get("/{raster_id}/tiles/{z}/{x}/{y}.png")
def get_raster_xyz_tile(raster_id: int, z: int, x: int, y: int, db: Session = Depends(get_db)):
    """Dynamic COG XYZ tile endpoint (WebMercator EPSG:3857 RGBA PNG)."""
    if z < 0 or z > 22:
        raise HTTPException(status_code=400, detail="Zoom level out of range (0..22)")

    asset = db.get(RasterAsset, raster_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Raster asset not found")

    raster_path = asset.cog_path if asset.cog_path and Path(asset.cog_path).exists() else asset.source_path
    if not Path(raster_path).exists():
        raise HTTPException(status_code=404, detail="Raster file missing on disk")

    elev_range = (None, None)
    if asset.metadata_json and asset.metadata_json.get("elevation_stats"):
        es = asset.metadata_json["elevation_stats"]
        elev_range = (es.get("p2"), es.get("p98"))

    png_bytes = render_xyz_tile(
        raster_path=raster_path,
        z=z,
        x=x,
        y=y,
        asset_type=asset.asset_type,
        tile_size=256,
        elev_range=elev_range,
    )
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={
            "Cache-Control": "public, max-age=3600",
        },
    )
