from __future__ import annotations

import io
import math
import time
from pathlib import Path
from typing import Any, Callable

import morecantile
import numpy as np
import pyproj
import rasterio
from PIL import Image
from rasterio.enums import Resampling
from rasterio.transform import from_bounds
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds
from rio_cogeo.cogeo import cog_translate, cog_validate
from rio_cogeo.profiles import cog_profiles


TMS = morecantile.tms.get("WebMercatorQuad")

# Pre-encoded 256x256 fully transparent PNG for out-of-bounds XYZ tile requests
def _make_empty_png(size: int = 256) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (size, size), (0, 0, 0, 0)).save(buf, format="PNG")
    return buf.getvalue()


EMPTY_TILE_PNG = _make_empty_png(256)


def auto_utm_epsg(lon: float, lat: float) -> str:
    """Compute local WGS84 UTM EPSG code from geographic lon/lat."""
    zone = int(math.floor((lon + 180.0) / 6.0)) + 1
    zone = max(1, min(60, zone))
    return f"EPSG:{32600 + zone}" if lat >= 0.0 else f"EPSG:{32700 + zone}"


def inspect_raster(file_path: str | Path) -> dict[str, Any]:
    """Parse GeoTIFF metadata, WGS84 bounds, ground resolution in meters, and local UTM EPSG."""
    p = Path(file_path)
    if not p.exists():
        raise FileNotFoundError(f"Raster file not found: {p}")

    with rasterio.open(p) as src:
        crs = src.crs
        if crs is None:
            raise ValueError(f"Raster has no CRS metadata: {p}")
        crs_str = crs.to_string()
        w, h = src.width, src.height
        bands = src.count
        dtypes = list(src.dtypes)
        nodata = src.nodata
        compression = src.compression.name if src.compression else "None"
        is_tiled = bool(src.profile.get("tiled", False))
        overviews = {str(i): list(src.overviews(i)) for i in src.indexes}

        left, bottom, right, top = transform_bounds(crs, "EPSG:4326", *src.bounds, densify_pts=21)
        bounds_4326 = [float(left), float(bottom), float(right), float(top)]

        center_lon = (left + right) / 2.0
        center_lat = (bottom + top) / 2.0
        geod = pyproj.Geod(ellps="WGS84")
        _, _, width_m = geod.inv(left, center_lat, right, center_lat)
        _, _, height_m = geod.inv(center_lon, bottom, center_lon, top)
        px_x_m = abs(width_m) / max(1, w)
        px_y_m = abs(height_m) / max(1, h)
        utm_epsg = auto_utm_epsg(center_lon, center_lat)

        # Quick elevation min/max estimate for single-band DEM/DSM/nDSM rasters
        elev_stats: dict[str, float] | None = None
        if bands == 1 and dtypes[0] != "uint8":
            tw = min(512, w)
            th = max(1, int(round(h * (tw / max(1, w)))))
            thumb = src.read(1, out_shape=(th, tw), resampling=Resampling.bilinear).astype(np.float64)
            valid = np.isfinite(thumb)
            if nodata is not None and not np.isnan(nodata):
                valid &= thumb != float(nodata)
            if valid.any():
                vals = thumb[valid]
                elev_stats = {
                    "min": round(float(np.min(vals)), 3),
                    "max": round(float(np.max(vals)), 3),
                    "p2": round(float(np.percentile(vals, 2)), 3),
                    "p98": round(float(np.percentile(vals, 98)), 3),
                }

    size_bytes = p.stat().st_size
    return {
        "file_path": str(p.resolve()),
        "file_size_mb": round(size_bytes / (1024 * 1024), 2),
        "crs": crs_str,
        "width": int(w),
        "height": int(h),
        "bands": int(bands),
        "dtype": dtypes[0] if dtypes else "uint8",
        "dtypes": dtypes,
        "nodata": float(nodata) if nodata is not None and not np.isnan(nodata) else None,
        "compression": compression,
        "is_tiled": is_tiled,
        "overviews": overviews,
        "bounds_4326": bounds_4326,
        "center_4326": [round(center_lon, 6), round(center_lat, 6)],
        "utm_epsg": utm_epsg,
        "pixel_res_m": {
            "x_m": round(float(px_x_m), 4),
            "y_m": round(float(px_y_m), 4),
            "aspect_ratio": round(float(px_y_m / max(1e-6, px_x_m)), 4),
        },
        "ground_extent_m": {
            "width_m": round(float(abs(width_m)), 2),
            "height_m": round(float(abs(height_m)), 2),
            "area_km2": round(float(abs(width_m * height_m) / 1e6), 3),
        },
        "elevation_stats": elev_stats,
    }


def convert_to_cog(
    src_path: str | Path,
    dst_path: str | Path,
    asset_type: str = "satellite",
    progress_cb: Callable[[float, str], None] | None = None,
) -> dict[str, Any]:
    """Convert a GeoTIFF into a Cloud Optimized GeoTIFF (COG) with 5 overview levels.
    - Satellite 3-band uint8 RGB -> JPEG Q85 YCbCr (Step 0 validated: 2.7s & 15x compression on 420MB)
    - DSM / DEM / nDSM / non-uint8 -> Lossless DEFLATE preserving exact elevation precision
    """
    src_p = Path(src_path)
    dst_p = Path(dst_path)
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = dst_p.with_suffix(".tmp.tif")

    if progress_cb:
        progress_cb(10.0, f"解析影像元数据: {src_p.name}")

    with rasterio.open(src_p) as src:
        is_rgb_u8 = src.count == 3 and src.dtypes[0] == "uint8"
        is_float = "float" in src.dtypes[0]
        min_dim = min(src.width, src.height)

    # Calculate safe overview_level (avoid errors on tiny test rasters)
    max_ov = max(1, int(math.floor(math.log2(max(2, min_dim / 64)))))
    overview_level = min(5, max_ov) if min_dim >= 256 else 1

    if asset_type == "satellite" and is_rgb_u8:
        profile = cog_profiles.get("jpeg")
        profile.update({"quality": 85, "num_threads": "all_cpus"})
        ov_resampling = "bilinear"
        codec_used = "jpeg_q85"
    else:
        profile = cog_profiles.get("deflate")
        profile.update({"predictor": 3 if is_float else 2, "num_threads": "all_cpus"})
        ov_resampling = "average" if asset_type in ("dsm", "dem", "ndsm") else "bilinear"
        codec_used = "deflate_lossless"

    if progress_cb:
        progress_cb(30.0, f"正在构建 COG 金字塔 ({codec_used}, {overview_level} 级概览)...")

    t0 = time.perf_counter()
    try:
        cog_translate(
            str(src_p),
            str(tmp_p),
            profile,
            overview_level=overview_level,
            overview_resampling=ov_resampling,
            quiet=True,
            config={"GDAL_NUM_THREADS": "ALL_CPUS", "GDAL_TIFF_OVR_BLOCKSIZE": "256"},
        )
        tmp_p.replace(dst_p)
    except Exception:
        tmp_p.unlink(missing_ok=True)
        raise

    dt = time.perf_counter() - t0
    is_valid, errors, _warnings = cog_validate(str(dst_p), quiet=True)
    size_mb = dst_p.stat().st_size / (1024 * 1024)

    if progress_cb:
        progress_cb(95.0, f"COG 构建完成 ({size_mb:.2f} MB, {dt:.2f}s)")

    return {
        "cog_path": str(dst_p.resolve()),
        "codec": codec_used,
        "overview_level": overview_level,
        "elapsed_sec": round(dt, 3),
        "size_mb": round(size_mb, 2),
        "cog_valid": bool(is_valid),
        "validation_errors": errors,
        "summary_message": f"COG 转换完成 ({size_mb:.1f} MB, {dt:.1f}s)",
    }


def _colorize_elevation(arr: np.ndarray, mask: np.ndarray, vmin: float | None, vmax: float | None) -> np.ndarray:
    """Render single-band elevation array into RGBA terrain preview tile."""
    valid = (mask > 0) & np.isfinite(arr)
    rgba = np.zeros((arr.shape[0], arr.shape[1], 4), dtype=np.uint8)
    if not valid.any():
        return rgba

    lo = float(vmin) if vmin is not None else float(np.percentile(arr[valid], 2))
    hi = float(vmax) if vmax is not None else float(np.percentile(arr[valid], 98))
    if hi <= lo:
        hi = lo + 1.0

    norm = np.clip((arr - lo) / (hi - lo), 0.0, 1.0)
    # Clean blue -> cyan -> green -> yellow -> red elevation ramp
    r = np.clip(np.interp(norm, [0.0, 0.25, 0.5, 0.75, 1.0], [32, 34, 74, 245, 239]), 0, 255).astype(np.uint8)
    g = np.clip(np.interp(norm, [0.0, 0.25, 0.5, 0.75, 1.0], [64, 180, 222, 185, 68]), 0, 255).astype(np.uint8)
    b = np.clip(np.interp(norm, [0.0, 0.25, 0.5, 0.75, 1.0], [160, 212, 128, 66, 68]), 0, 255).astype(np.uint8)

    rgba[..., 0] = r
    rgba[..., 1] = g
    rgba[..., 2] = b
    rgba[..., 3] = np.where(valid, 210, 0).astype(np.uint8)
    return rgba


def render_xyz_tile(
    raster_path: str | Path,
    z: int,
    x: int,
    y: int,
    asset_type: str = "satellite",
    tile_size: int = 256,
    elev_range: tuple[float | None, float | None] = (None, None),
) -> bytes:
    """Render a standard WebMercator (EPSG:3857) XYZ PNG tile directly from a GeoTIFF/COG."""
    p = Path(raster_path)
    if not p.exists():
        return EMPTY_TILE_PNG

    # WebMercator bounds for tile (x, y, z)
    xy_bounds = TMS.xy_bounds(morecantile.Tile(x=x, y=y, z=z))
    t_left, t_bottom, t_right, t_top = xy_bounds.left, xy_bounds.bottom, xy_bounds.right, xy_bounds.top

    with rasterio.open(p) as src:
        if src.crs is None:
            return EMPTY_TILE_PNG

        # Fast rejection if tile does not intersect dataset bounds in EPSG:3857
        r_left, r_bottom, r_right, r_top = transform_bounds(src.crs, "EPSG:3857", *src.bounds, densify_pts=11)
        if t_right <= r_left or t_left >= r_right or t_top <= r_bottom or t_bottom >= r_top:
            return EMPTY_TILE_PNG

        dst_transform = from_bounds(t_left, t_bottom, t_right, t_top, tile_size, tile_size)
        with WarpedVRT(
            src,
            crs="EPSG:3857",
            transform=dst_transform,
            width=tile_size,
            height=tile_size,
            resampling=Resampling.bilinear,
        ) as vrt:
            if asset_type in ("dsm", "dem", "ndsm") or (src.count == 1 and src.dtypes[0] != "uint8"):
                band1 = vrt.read(1).astype(np.float32)
                mask = vrt.read_masks(1)
                rgba = _colorize_elevation(band1, mask, elev_range[0], elev_range[1])
            else:
                if src.count >= 3:
                    rgb = vrt.read([1, 2, 3])
                else:
                    b1 = vrt.read(1)
                    rgb = np.stack([b1, b1, b1], axis=0)
                mask = vrt.read_masks(1)

                if rgb.dtype != np.uint8:
                    rgb_f = rgb.astype(np.float32)
                    max_v = float(np.percentile(rgb_f[mask > 0], 99)) if (mask > 0).any() else 255.0
                    scale = 255.0 / max(1.0, max_v)
                    rgb = np.clip(rgb_f * scale, 0, 255).astype(np.uint8)

                rgba = np.empty((tile_size, tile_size, 4), dtype=np.uint8)
                rgba[..., :3] = np.transpose(rgb, (1, 2, 0))
                rgba[..., 3] = mask

    if not np.any(rgba[..., 3]):
        return EMPTY_TILE_PNG

    buf = io.BytesIO()
    Image.fromarray(rgba, mode="RGBA").save(buf, format="PNG", compress_level=1)
    return buf.getvalue()
