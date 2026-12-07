#!/usr/bin/env python3
"""Step 0.2: Deep inspection of wanhua.tif, overview thumbnail generation,
EPSG:4326 -> EPSG:32651 (0.5m/px) WarpedVRT verification, and COG conversion benchmark.
"""

import json
import math
import os
import time
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pyproj
import rasterio
from rasterio.enums import Resampling
from rasterio.vrt import WarpedVRT
from rasterio.warp import calculate_default_transform
from rio_cogeo.cogeo import cog_translate, cog_validate
from rio_cogeo.profiles import cog_profiles


TIF_PATH = Path("/Volumes/Warehouse/Project/imageModel/wanhua.tif")
OUT_DIR = Path("/Volumes/Warehouse/Project/imageModel/verification_output")
OUT_DIR.mkdir(parents=True, exist_ok=True)


def main():
    print("=" * 60)
    print(f"Inspecting: {TIF_PATH}")
    print("=" * 60)

    file_size_bytes = TIF_PATH.stat().st_size
    file_size_mb = file_size_bytes / (1024 * 1024)

    with rasterio.open(TIF_PATH) as src:
        crs_str = str(src.crs)
        w, h = src.width, src.height
        count = src.count
        dtypes = list(src.dtypes)
        bounds = src.bounds
        res = src.res
        transform = src.transform
        compression = src.compression.name if src.compression else "None"
        is_tiled = src.is_tiled
        block_shapes = list(src.block_shapes)
        overviews = {i: src.overviews(i) for i in src.indexes}
        nodata = src.nodata
        photometric = src.profile.get("photometric", "unknown")
        interleave = src.profile.get("interleave", "unknown")
        colorinterp = [ci.name for ci in src.colorinterp]

        # Calculate physical ground size & pixel size in meters using geodesic distance
        geod = pyproj.Geod(ellps="WGS84")
        center_lon = (bounds.left + bounds.right) / 2.0
        center_lat = (bounds.bottom + bounds.top) / 2.0
        _, _, width_m = geod.inv(bounds.left, center_lat, bounds.right, center_lat)
        _, _, height_m = geod.inv(center_lon, bounds.bottom, center_lon, bounds.top)
        px_x_m = width_m / w
        px_y_m = height_m / h

        # Sample statistics on downsampled overview
        target_w = 1200
        scale = target_w / w
        target_h = int(round(h * scale))
        t0 = time.perf_counter()
        thumb = src.read(
            out_shape=(count, target_h, target_w),
            resampling=Resampling.bilinear,
        )
        t_thumb = time.perf_counter() - t0

        band_stats = []
        for i in range(count):
            b = thumb[i]
            band_stats.append({
                "band": i + 1,
                "min": int(b.min()),
                "max": int(b.max()),
                "mean": round(float(b.mean()), 2),
                "p2": round(float(np.percentile(b, 2)), 2),
                "p98": round(float(np.percentile(b, 98)), 2),
                "zero_pct": round(float((b == 0).mean() * 100), 2),
            })

        # Calculate EPSG:32651 (UTM 51N) 0.5m x 0.5m grid parameters
        dst_crs = "EPSG:32651"
        utm_transform, utm_w, utm_h = calculate_default_transform(
            src.crs, dst_crs, w, h, *bounds, resolution=(0.5, 0.5)
        )

        # Verify WarpedVRT read speed on a 2048x2048 UTM center crop
        t0 = time.perf_counter()
        with WarpedVRT(
            src,
            crs=dst_crs,
            transform=utm_transform,
            width=utm_w,
            height=utm_h,
            resampling=Resampling.bilinear,
        ) as vrt:
            cw, ch = 2048, 2048
            cx, cy = (utm_w - cw) // 2, (utm_h - ch) // 2
            crop = vrt.read(window=rasterio.windows.Window(cx, cy, cw, ch))
            t_vrt_crop = time.perf_counter() - t0
            vrt_bounds = vrt.bounds

    meta = {
        "file_path": str(TIF_PATH),
        "file_size_bytes": file_size_bytes,
        "file_size_mb": round(file_size_mb, 2),
        "crs": crs_str,
        "width": w,
        "height": h,
        "total_pixels": w * h,
        "bands": count,
        "dtypes": dtypes,
        "colorinterp": colorinterp,
        "bounds_4326": {
            "left": bounds.left,
            "bottom": bounds.bottom,
            "right": bounds.right,
            "top": bounds.top,
        },
        "pixel_res_deg": {"x": res[0], "y": res[1]},
        "ground_extent_m": {
            "width_m": round(width_m, 2),
            "height_m": round(height_m, 2),
            "area_km2": round(width_m * height_m / 1e6, 2),
        },
        "pixel_res_m_at_center": {
            "x_m": round(px_x_m, 4),
            "y_m": round(px_y_m, 4),
            "aspect_ratio_y_over_x": round(px_y_m / px_x_m, 4),
        },
        "compression": compression,
        "is_tiled": is_tiled,
        "block_shapes": block_shapes,
        "overviews": overviews,
        "nodata": nodata,
        "photometric": photometric,
        "interleave": interleave,
        "band_stats_overview": band_stats,
        "utm_32651_0p5m": {
            "width": utm_w,
            "height": utm_h,
            "total_pixels": utm_w * utm_h,
            "bounds": {
                "left": round(vrt_bounds.left, 2),
                "bottom": round(vrt_bounds.bottom, 2),
                "right": round(vrt_bounds.right, 2),
                "top": round(vrt_bounds.top, 2),
            },
            "transform": list(utm_transform)[:6],
            "vrt_2048x2048_crop_sec": round(t_vrt_crop, 3),
            "crop_shape": list(crop.shape),
        },
        "thumb_read_sec": round(t_thumb, 3),
    }

    print(json.dumps(meta, indent=2, ensure_ascii=False))

    # Save overview.png WITH UTM pixel grid overlay so we can visually pick exact ROIs
    rgb_thumb = np.transpose(thumb[:3], (1, 2, 0))
    fig, ax = plt.subplots(figsize=(14, 12), dpi=120)
    # Extent in UTM 0.5m pixel coords (approx) and source pixel coords
    # Let's render in UTM 0.5m space directly so grid coordinates match exact UTM 0.5m ROI windows!
    utm_thumb_w = 1200
    utm_thumb_h = int(round(utm_h * (utm_thumb_w / utm_w)))
    with rasterio.open(TIF_PATH) as src:
        with WarpedVRT(
            src,
            crs=dst_crs,
            transform=utm_transform,
            width=utm_w,
            height=utm_h,
            resampling=Resampling.bilinear,
        ) as vrt:
            utm_thumb = vrt.read(
                out_shape=(3, utm_thumb_h, utm_thumb_w),
                resampling=Resampling.bilinear,
            )
    utm_rgb = np.transpose(utm_thumb, (1, 2, 0))

    # Save clean overview.png (UTM 0.5m grid coordinates overlaid lightly)
    ax.imshow(utm_rgb, extent=[0, utm_w, utm_h, 0])
    # Draw grid every 1000 UTM pixels (= 500m)
    xticks = np.arange(0, utm_w + 1, 1000)
    yticks = np.arange(0, utm_h + 1, 1000)
    ax.set_xticks(xticks)
    ax.set_yticks(yticks)
    ax.grid(color="yellow", linestyle="--", linewidth=0.6, alpha=0.6)
    ax.set_xlabel("UTM 32651 X (pixels @ 0.5m/px)")
    ax.set_ylabel("UTM 32651 Y (pixels @ 0.5m/px)")
    ax.set_title(
        f"wanhua.tif Overview (Reprojected EPSG:32651 @ 0.5m/px: {utm_w}x{utm_h} px | "
        f"Src 4326: {w}x{h} px, {width_m/1000:.2f}km x {height_m/1000:.2f}km)",
        fontsize=11,
    )
    plt.tight_layout()
    overview_path = OUT_DIR / "overview.png"
    fig.savefig(overview_path, dpi=120)
    plt.close(fig)
    print(f"\nSaved overview thumbnail: {overview_path}")

    # Benchmark full-scene COG conversion (DEFLATE lossless and WEBP/JPEG lossy) in /tmp
    cog_results = {}
    for name, profile_name, extra_opts in [
        ("deflate_lossless", "deflate", {"predictor": 2, "num_threads": "all_cpus"}),
        ("jpeg_q85_ycbcr", "jpeg", {"quality": 85, "num_threads": "all_cpus"}),
        ("webp_q85", "webp", {"quality": 85, "num_threads": "all_cpus"}),
    ]:
        out_cog = Path(f"/tmp/wanhua_cog_{name}.tif")
        if out_cog.exists():
            out_cog.unlink()
        prof = cog_profiles.get(profile_name)
        prof.update(extra_opts)
        t0 = time.perf_counter()
        try:
            cog_translate(
                str(TIF_PATH),
                str(out_cog),
                prof,
                overview_level=5,
                overview_resampling="bilinear",
                quiet=True,
                config={"GDAL_NUM_THREADS": "ALL_CPUS", "GDAL_TIFF_OVR_BLOCKSIZE": "256"},
            )
            dt = time.perf_counter() - t0
            is_valid, errors, warnings = cog_validate(str(out_cog), quiet=True)
            size_mb = out_cog.stat().st_size / (1024 * 1024)
            cog_results[name] = {
                "elapsed_sec": round(dt, 2),
                "output_size_mb": round(size_mb, 2),
                "compression_ratio": round(file_size_mb / size_mb, 2),
                "cog_valid": is_valid,
                "errors": errors,
            }
            out_cog.unlink()  # clean up /tmp
        except Exception as e:
            cog_results[name] = {"error": str(e)}

    meta["cog_benchmark_full_scene"] = cog_results
    print("\n" + "=" * 60)
    print("Full-scene COG Conversion Benchmark")
    print("=" * 60)
    print(json.dumps(cog_results, indent=2, ensure_ascii=False))

    meta_out = OUT_DIR / "wanhua_metadata.json"
    meta_out.write_text(json.dumps(meta, indent=2, ensure_ascii=False))
    print(f"\nSaved metadata JSON: {meta_out}")


if __name__ == "__main__":
    main()
