from __future__ import annotations

import math
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pyproj
import rasterio
import shapely
from rasterio.enums import Resampling
from rasterio.features import geometry_mask
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds
from rasterio.windows import Window, from_bounds as window_from_bounds
from shapely.geometry import box as shapely_box, shape

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models.orm import Building, Project, RasterAsset
from app.services.raster_service import auto_utm_epsg


def _valid_mask(arr: np.ndarray, nodata: float | None) -> np.ndarray:
    m = np.isfinite(arr)
    if nodata is not None and not math.isnan(nodata):
        m &= ~np.isclose(arr, float(nodata), rtol=0.0, atol=1e-5)
    return m


def _read_clamped_window(
    dataset,
    bounds_in_ds_crs: tuple[float, float, float, float],
    pad_px: int = 2,
) -> tuple[np.ndarray, rasterio.Affine] | None:
    """Read band 1 inside a tight clamped window around bounds_in_ds_crs."""
    raw_win = window_from_bounds(*bounds_in_ds_crs, transform=dataset.transform)
    c0 = max(0, int(math.floor(raw_win.col_off)) - pad_px)
    r0 = max(0, int(math.floor(raw_win.row_off)) - pad_px)
    c1 = min(dataset.width, int(math.ceil(raw_win.col_off + raw_win.width)) + pad_px)
    r1 = min(dataset.height, int(math.ceil(raw_win.row_off + raw_win.height)) + pad_px)
    if c1 <= c0 or r1 <= r0:
        return None
    win = Window(c0, r0, c1 - c0, r1 - r0)
    data = dataset.read(1, window=win).astype(np.float64)
    return data, dataset.window_transform(win)


def compute_project_ndsm_heights(
    project_id: int,
    dsm_raster_id: int | None = None,
    dem_raster_id: int | None = None,
    ndsm_raster_id: int | None = None,
    default_height: float | None = None,
    inward_buffer_m: float = -0.8,
    min_valid_ratio: float = 0.30,
    percentile: float = 80.0,
    overwrite_manual: bool = False,
    min_height_m: float = 2.0,
    max_height_m: float = 400.0,
    auto_bake_tiles3d: bool = True,
    progress_cb: Callable[[float, str], None] | None = None,
) -> dict[str, Any]:
    """Compute initial building heights from DSM - DEM (nDSM) or direct nDSM raster.
    Pipeline (strictly following architecture Section 5.2):
      1. Virtually align DEM onto DSM grid via rasterio WarpedVRT (zero extra disk cost).
      2. Protect buildings with height_source == 'manual' unless overwrite_manual=True.
      3. Check spatial overlap against both DSM and DEM footprints.
      4. Project building to local UTM, apply inward negative buffer (-0.8m) to avoid eave shift.
      5. Verify valid non-NoData pixel ratio >= 30% inside buffered polygon.
      6. Take P80 percentile of (DSM - DEM) as building height, and exterior DEM minimum as base_height.
      7. Uncovered or low-validity buildings fall back to default_height with height_source='default'.
    """
    t0 = time.perf_counter()
    settings = get_settings()

    db = SessionLocal()
    try:
        project = db.get(Project, project_id)
        if not project:
            raise ValueError(f"Project {project_id} not found")

        def_h = float(default_height if default_height is not None else (project.default_height or settings.DEFAULT_BUILDING_HEIGHT))

        def _resolve_asset(rid: int | None, asset_type: str) -> RasterAsset | None:
            if rid is not None:
                return db.get(RasterAsset, rid)
            return (
                db.query(RasterAsset)
                .filter(RasterAsset.project_id == project_id, RasterAsset.asset_type == asset_type)
                .order_by(RasterAsset.id.desc())
                .first()
            )

        ndsm_asset = _resolve_asset(ndsm_raster_id, "ndsm") if ndsm_raster_id is not None else None
        dsm_asset = _resolve_asset(dsm_raster_id, "dsm")
        dem_asset = _resolve_asset(dem_raster_id, "dem")

        if ndsm_asset is None and dsm_asset is None and dem_asset is None:
            ndsm_asset = _resolve_asset(None, "ndsm")

        use_direct_ndsm = ndsm_asset is not None and (dsm_raster_id is None and dem_raster_id is None)

        if use_direct_ndsm:
            primary_path = Path(ndsm_asset.source_path)
            dem_path = Path(dem_asset.source_path) if dem_asset and Path(dem_asset.source_path).exists() else None
            if not primary_path.exists():
                raise FileNotFoundError(f"nDSM raster not found: {primary_path}")
        else:
            if not dsm_asset or not dem_asset:
                raise ValueError("需要同时挂载 DSM 与 DEM 影像（或直接挂载 nDSM 影像）才能执行自动赋高")
            primary_path = Path(dsm_asset.source_path)
            dem_path = Path(dem_asset.source_path)
            if not primary_path.exists():
                raise FileNotFoundError(f"DSM raster not found: {primary_path}")
            if not dem_path.exists():
                raise FileNotFoundError(f"DEM raster not found: {dem_path}")

        buildings = db.query(Building).filter(Building.project_id == project_id).order_by(Building.id.asc()).all()
        total_buildings = len(buildings)

        if total_buildings == 0:
            return {
                "project_id": project_id,
                "total_processed": 0,
                "updated_ndsm": 0,
                "fallback_default": 0,
                "skipped_manual": 0,
                "elapsed_sec": 0.0,
                "summary_message": "当前项目暂无建筑可赋高",
            }

        if progress_cb:
            progress_cb(5.0, f"正在对齐高程网格并处理 {total_buildings} 栋建筑...")

        updated_ndsm = 0
        fallback_default = 0
        skipped_manual = 0

        with ExitStack() as stack:
            primary_src = stack.enter_context(rasterio.open(primary_path))
            if primary_src.crs is None:
                raise ValueError(f"Primary elevation raster has no CRS: {primary_path}")
            primary_crs = primary_src.crs
            primary_nodata = primary_src.nodata
            primary_bounds_4326 = shapely_box(*transform_bounds(primary_crs, "EPSG:4326", *primary_src.bounds, densify_pts=21))

            dem_aligned_vrt = None
            dem_bounds_4326 = None
            dem_nodata = None

            if dem_path is not None:
                dem_src = stack.enter_context(rasterio.open(dem_path))
                if dem_src.crs is None:
                    raise ValueError(f"DEM raster has no CRS: {dem_path}")
                dem_nodata = dem_src.nodata
                dem_bounds_4326 = shapely_box(*transform_bounds(dem_src.crs, "EPSG:4326", *dem_src.bounds, densify_pts=21))
                # Virtually align DEM onto DSM/nDSM's exact grid without writing temporary files
                dem_aligned_vrt = stack.enter_context(
                    WarpedVRT(
                        dem_src,
                        crs=primary_crs,
                        transform=primary_src.transform,
                        width=primary_src.width,
                        height=primary_src.height,
                        resampling=Resampling.bilinear,
                        nodata=dem_nodata,
                    )
                )

            # Cached transformers by UTM EPSG
            tf_cache: dict[tuple[str, str], Any] = {}

            def _reproj(geom, src_crs: str, dst_crs: str):
                key = (src_crs, dst_crs)
                if key not in tf_cache:
                    tf_cache[key] = pyproj.Transformer.from_crs(src_crs, dst_crs, always_xy=True)
                tf = tf_cache[key]

                def _fn(coords: np.ndarray) -> np.ndarray:
                    xs, ys = tf.transform(coords[:, 0], coords[:, 1])
                    return np.column_stack([xs, ys])

                return shapely.transform(geom, _fn)

            primary_crs_str = primary_crs.to_string()

            for idx, b in enumerate(buildings):
                if b.height_source == "manual" and not overwrite_manual:
                    skipped_manual += 1
                    continue

                poly_4326 = shape(b.footprint_geojson)
                # 1. Coverage check against both DSM and DEM footprints
                covered = poly_4326.intersects(primary_bounds_4326)
                if not use_direct_ndsm and dem_bounds_4326 is not None:
                    covered = covered and poly_4326.intersects(dem_bounds_4326)

                if not covered:
                    b.height = round(def_h, 2)
                    b.height_source = "default"
                    b.floors = max(1, int(round(b.height / max(1.0, b.floor_height))))
                    b.version += 1
                    fallback_default += 1
                    continue

                # 2. Local UTM inward buffer (-0.8m) to avoid roof eave overhang errors
                minx, miny, maxx, maxy = poly_4326.bounds
                utm_epsg = auto_utm_epsg((minx + maxx) / 2.0, (miny + maxy) / 2.0)
                poly_utm = _reproj(poly_4326, "EPSG:4326", utm_epsg)

                sample_utm = poly_utm.buffer(inward_buffer_m) if inward_buffer_m < 0 else poly_utm
                if sample_utm.is_empty or sample_utm.area < 0.25:
                    sample_utm = poly_utm  # tiny/narrow building fallback to unbuffered interior

                # Transform buffered sampling polygon and exterior ring into primary raster CRS
                sample_ds = _reproj(sample_utm, utm_epsg, primary_crs_str)
                ring_utm = poly_utm.buffer(2.0).difference(poly_utm)
                ring_ds = _reproj(ring_utm, utm_epsg, primary_crs_str) if not ring_utm.is_empty else None

                # Read tight window covering both interior and exterior ring
                read_bounds = ring_ds.bounds if ring_ds is not None and not ring_ds.is_empty else sample_ds.bounds
                win_primary = _read_clamped_window(primary_src, read_bounds, pad_px=2)
                if win_primary is None:
                    b.height = round(def_h, 2)
                    b.height_source = "default"
                    b.floors = max(1, int(round(b.height / max(1.0, b.floor_height))))
                    b.version += 1
                    fallback_default += 1
                    continue

                arr_primary, win_tf = win_primary
                inside_mask = ~geometry_mask([sample_ds], out_shape=arr_primary.shape, transform=win_tf, all_touched=True)
                total_inside = int(inside_mask.sum())

                if total_inside == 0:
                    b.height = round(def_h, 2)
                    b.height_source = "default"
                    b.floors = max(1, int(round(b.height / max(1.0, b.floor_height))))
                    b.version += 1
                    fallback_default += 1
                    continue

                valid_primary = _valid_mask(arr_primary, primary_nodata)

                if use_direct_ndsm:
                    valid_both = inside_mask & valid_primary
                    ndsm_arr = arr_primary
                    arr_dem = None
                    if dem_aligned_vrt is not None:
                        win_dem = _read_clamped_window(dem_aligned_vrt, read_bounds, pad_px=2)
                        if win_dem is not None and win_dem[0].shape == arr_primary.shape:
                            arr_dem = win_dem[0]
                else:
                    win_dem = _read_clamped_window(dem_aligned_vrt, read_bounds, pad_px=2)
                    if win_dem is None or win_dem[0].shape != arr_primary.shape:
                        b.height = round(def_h, 2)
                        b.height_source = "default"
                        b.floors = max(1, int(round(b.height / max(1.0, b.floor_height))))
                        b.version += 1
                        fallback_default += 1
                        continue
                    arr_dem = win_dem[0]
                    valid_dem = _valid_mask(arr_dem, dem_nodata)
                    valid_both = inside_mask & valid_primary & valid_dem
                    ndsm_arr = arr_primary - arr_dem

                valid_ratio = float(valid_both.sum()) / float(total_inside)
                if valid_ratio < min_valid_ratio:
                    b.height = round(def_h, 2)
                    b.height_source = "default"
                    b.floors = max(1, int(round(b.height / max(1.0, b.floor_height))))
                    b.version += 1
                    fallback_default += 1
                    continue

                ndsm_vals = ndsm_arr[valid_both]
                raw_h = float(np.percentile(ndsm_vals, percentile))
                if not math.isfinite(raw_h) or raw_h <= 0.5:
                    b.height = round(def_h, 2)
                    b.height_source = "default"
                    b.floors = max(1, int(round(b.height / max(1.0, b.floor_height))))
                    b.version += 1
                    fallback_default += 1
                    continue

                final_h = round(max(min_height_m, min(max_height_m, raw_h)), 2)

                # Base height from exterior DEM minimum (ground elevation around perimeter)
                base_h = b.base_height
                if arr_dem is not None:
                    valid_dem_all = _valid_mask(arr_dem, dem_nodata)
                    ring_vals = np.array([], dtype=np.float64)
                    if ring_ds is not None and not ring_ds.is_empty:
                        ring_mask = ~geometry_mask([ring_ds], out_shape=arr_dem.shape, transform=win_tf, all_touched=True)
                        ring_valid = ring_mask & valid_dem_all
                        if ring_valid.any():
                            ring_vals = arr_dem[ring_valid]
                    if ring_vals.size > 0:
                        base_h = round(float(np.min(ring_vals)), 2)
                    elif (inside_mask & valid_dem_all).any():
                        base_h = round(float(np.min(arr_dem[inside_mask & valid_dem_all])), 2)

                b.height = final_h
                b.base_height = base_h
                b.height_source = "ndsm"
                b.floors = max(1, int(round(final_h / max(1.0, b.floor_height))))
                b.version += 1
                updated_ndsm += 1

                if progress_cb and ((idx + 1) % max(1, total_buildings // 20) == 0 or idx + 1 == total_buildings):
                    pct = 10.0 + 75.0 * ((idx + 1) / total_buildings)
                    progress_cb(pct, f"nDSM 赋高中 ({idx + 1}/{total_buildings})...")

        db.commit()
    finally:
        db.close()

    tiles3d_result: dict[str, Any] | None = None
    if auto_bake_tiles3d and total_buildings > 0:
        if progress_cb:
            progress_cb(90.0, "正在重新烘焙 3D Tiles 1.1 白模...")
        from app.services.tiles3d_service import bake_project_tiles3d

        tiles3d_result = bake_project_tiles3d(project_id=project_id, use_base_height=True)

    dt = time.perf_counter() - t0
    return {
        "project_id": project_id,
        "total_processed": total_buildings,
        "updated_ndsm": updated_ndsm,
        "fallback_default": fallback_default,
        "skipped_manual": skipped_manual,
        "percentile": percentile,
        "inward_buffer_m": inward_buffer_m,
        "min_valid_ratio": min_valid_ratio,
        "elapsed_sec": round(dt, 3),
        "tiles3d": tiles3d_result,
        "summary_message": (
            f"nDSM 赋高完成：实测 {updated_ndsm} 栋，默认兜底 {fallback_default} 栋，"
            f"保留手动 {skipped_manual} 栋（{dt:.2f}s）"
        ),
    }
