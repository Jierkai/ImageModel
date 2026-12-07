#!/usr/bin/env python3
"""Step 0.4: Vectorize probability masks, apply buildingregulariser orthogonalization,
verify topology via shapely.make_valid, export GeoJSON (EPSG:4326), and generate
high-resolution visual comparison figures for manual visual inspection.
"""

import argparse
import json
import time
from pathlib import Path

import buildingregulariser
import geopandas as gpd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Polygon as MplPolygon
from matplotlib.collections import PatchCollection
import numpy as np
import rasterio
from rasterio.features import shapes
from shapely.geometry import shape, Polygon, MultiPolygon
from shapely.validation import make_valid


OUT_DIR = Path("/Volumes/Warehouse/Project/imageModel/verification_output")


def polygonize_and_regularize(
    prob_tif: Path,
    threshold: float,
    min_area_m2: float = 20.0,
    allow_circles: bool = True,
    simplify_tolerance: float = 0.5,
    parallel_threshold: float = 1.0,
) -> tuple[gpd.GeoDataFrame, dict]:
    """Extract polygons from probability GeoTIFF (UTM 32651), filter by area,
    regularize with buildingregulariser, and validate/repair topology.
    """
    t0 = time.perf_counter()
    with rasterio.open(prob_tif) as src:
        prob = src.read(1)
        transform = src.transform
        crs = src.crs

    mask = (prob >= threshold).astype(np.uint8)
    inv_transform = ~transform

    raw_polys = []
    raw_confs = []
    raw_vertex_count = 0

    for geom_dict, val in shapes(mask, mask=(mask == 1), transform=transform, connectivity=4):
        if val != 1:
            continue
        geom = shape(geom_dict)
        if not geom.is_valid:
            geom = make_valid(geom)
        if isinstance(geom, MultiPolygon):
            parts = list(geom.geoms)
        elif isinstance(geom, Polygon):
            parts = [geom]
        else:
            continue

        for p in parts:
            if p.area < min_area_m2:
                continue
            # Estimate mean confidence inside bbox masked by mask==1 (fast)
            minx, miny, maxx, maxy = p.bounds
            c0, r0 = inv_transform * (minx, maxy)
            c1, r1 = inv_transform * (maxx, miny)
            r0i, r1i = max(0, int(np.floor(r0))), min(prob.shape[0], int(np.ceil(r1)))
            c0i, c1i = max(0, int(np.floor(c0))), min(prob.shape[1], int(np.ceil(c1)))
            sub_p = prob[r0i:r1i, c0i:c1i]
            sub_m = mask[r0i:r1i, c0i:c1i] == 1
            conf = float(sub_p[sub_m].mean()) if sub_m.any() else float(threshold)
            raw_polys.append(p)
            raw_confs.append(round(conf, 4))
            raw_vertex_count += len(p.exterior.coords) + sum(len(r.coords) for r in p.interiors)

    t_poly = time.perf_counter() - t0

    if not raw_polys:
        empty_gdf = gpd.GeoDataFrame(
            columns=["building_id", "area_m2", "confidence", "height", "height_source", "has_hole", "geometry"],
            crs=crs,
        )
        return empty_gdf, {
            "raw_count": 0,
            "reg_count": 0,
            "valid_before_repair": 0,
            "invalid_before_repair": 0,
            "valid_after_repair": 0,
            "invalid_after_repair": 0,
        }

    gdf_raw = gpd.GeoDataFrame(
        {"confidence": raw_confs, "geometry": raw_polys},
        crs=crs,
    )

    t1 = time.perf_counter()
    gdf_reg = buildingregulariser.regularize_geodataframe(
        gdf_raw,
        parallel_threshold=parallel_threshold,
        simplify=True,
        simplify_tolerance=simplify_tolerance,
        allow_45_degree=True,
        allow_circles=allow_circles,
        circle_threshold=0.9,
        num_cores=1,
    )
    t_reg = time.perf_counter() - t1

    # Topology check BEFORE make_valid
    valid_before = int(gdf_reg.geometry.is_valid.sum())
    invalid_before = int((~gdf_reg.geometry.is_valid).sum())

    # Repair with shapely.make_valid and unpack any MultiPolygon/GeometryCollection
    final_rows = []
    bid = 1
    reg_vertex_count = 0
    for idx, row in gdf_reg.iterrows():
        g = row.geometry
        if g is None or g.is_empty:
            continue
        if not g.is_valid:
            g = make_valid(g)
        # Extract Polygon parts
        polys = []
        if isinstance(g, Polygon):
            polys = [g]
        elif isinstance(g, MultiPolygon):
            polys = list(g.geoms)
        elif hasattr(g, "geoms"):
            for sub in g.geoms:
                if isinstance(sub, Polygon):
                    polys.append(sub)
                elif isinstance(sub, MultiPolygon):
                    polys.extend(list(sub.geoms))

        for p in polys:
            if p.is_empty or p.area < min_area_m2:
                continue
            if not p.is_valid:
                p = make_valid(p)
                if not isinstance(p, Polygon):
                    continue
            n_holes = len(p.interiors)
            reg_vertex_count += len(p.exterior.coords) + sum(len(r.coords) for r in p.interiors)
            final_rows.append({
                "building_id": bid,
                "area_m2": round(float(p.area), 2),
                "confidence": float(row["confidence"]),
                "height": 12.0,
                "height_source": "default",
                "has_hole": n_holes > 0,
                "hole_count": n_holes,
                "geometry": p,
            })
            bid += 1

    gdf_final = gpd.GeoDataFrame(final_rows, crs=crs)
    valid_after = int(gdf_final.geometry.is_valid.sum()) if len(gdf_final) else 0
    invalid_after = int((~gdf_final.geometry.is_valid).sum()) if len(gdf_final) else 0

    areas = gdf_final["area_m2"].values if len(gdf_final) else np.array([0.0])
    stats = {
        "threshold": threshold,
        "min_area_m2": min_area_m2,
        "raw_count": len(raw_polys),
        "reg_count_final": len(gdf_final),
        "buildings_with_holes": int(gdf_final["has_hole"].sum()) if len(gdf_final) else 0,
        "total_holes": int(gdf_final["hole_count"].sum()) if len(gdf_final) else 0,
        "valid_before_repair": valid_before,
        "invalid_before_repair": invalid_before,
        "valid_rate_before_pct": round(valid_before / max(1, len(gdf_reg)) * 100.0, 2),
        "valid_after_repair": valid_after,
        "invalid_after_repair": invalid_after,
        "valid_rate_after_pct": round(valid_after / max(1, len(gdf_final)) * 100.0, 2),
        "raw_vertices": raw_vertex_count,
        "reg_vertices": reg_vertex_count,
        "vertex_reduction_pct": round((1.0 - reg_vertex_count / max(1, raw_vertex_count)) * 100.0, 2),
        "area_min_m2": round(float(areas.min()), 2),
        "area_median_m2": round(float(np.median(areas)), 2),
        "area_max_m2": round(float(areas.max()), 2),
        "area_total_m2": round(float(areas.sum()), 2),
        "polygonize_sec": round(t_poly, 3),
        "regularize_sec": round(t_reg, 3),
    }
    return gdf_final, stats


def draw_polygons_on_ax(ax, gdf_utm: gpd.GeoDataFrame, transform: rasterio.Affine, edgecolor="red", linewidth=1.2, fill_alpha=0.18):
    inv = ~transform
    for geom in gdf_utm.geometry:
        if not isinstance(geom, Polygon):
            continue
        ext_px = [inv * (x, y) for x, y in geom.exterior.coords]
        xs, ys = zip(*ext_px)
        ax.plot(xs, ys, color=edgecolor, linewidth=linewidth)
        ax.fill(xs, ys, color=edgecolor, alpha=fill_alpha)
        for hole in geom.interiors:
            h_px = [inv * (x, y) for x, y in hole.coords]
            hxs, hys = zip(*h_px)
            ax.plot(hxs, hys, color="cyan", linewidth=linewidth)


def render_three_panel(rgb_tif: Path, prob_tif: Path, gdf_utm: gpd.GeoDataFrame, threshold: float, title: str, out_png: Path):
    with rasterio.open(rgb_tif) as src:
        rgb = np.transpose(src.read(), (1, 2, 0))
        transform = src.transform
    with rasterio.open(prob_tif) as src:
        prob = src.read(1)

    fig, axes = plt.subplots(1, 3, figsize=(21, 7.5), dpi=130)

    # Panel 1: Original RGB
    axes[0].imshow(rgb)
    axes[0].set_title("1. Original UTM 0.5m/px RGB", fontsize=12)

    # Panel 2: AI raw probability heatmap overlay
    axes[1].imshow(rgb)
    masked_prob = np.ma.masked_where(prob < 0.15, prob)
    axes[1].imshow(masked_prob, cmap="inferno", vmin=0.15, vmax=1.0, alpha=0.62)
    axes[1].contour(prob, levels=[threshold], colors=["lime"], linewidths=0.8)
    axes[1].set_title(f"2. AI Raw Probability Overlay (contour={threshold})", fontsize=12)

    # Panel 3: Regularized red vector footprints overlay
    axes[2].imshow(rgb)
    draw_polygons_on_ax(axes[2], gdf_utm, transform, edgecolor="#ff1e1e", linewidth=1.15, fill_alpha=0.18)
    holes_n = int(gdf_utm["has_hole"].sum()) if len(gdf_utm) else 0
    axes[2].set_title(
        f"3. Regularized Footprints (N={len(gdf_utm)}, holes={holes_n})",
        fontsize=12,
    )

    for ax in axes:
        ax.set_xlim(0, rgb.shape[1])
        ax.set_ylim(rgb.shape[0], 0)
        ax.axis("off")

    fig.suptitle(title, fontsize=14, fontweight="bold")
    plt.tight_layout()
    fig.savefig(out_png, dpi=130)
    plt.close(fig)
    print(f"Saved 3-panel comparison: {out_png}")


def render_ab_overview(roi_names: list[str], out_png: Path):
    """Side-by-side comparison of RGB vs Model A vs Model B across all ROIs."""
    n = len(roi_names)
    fig, axes = plt.subplots(n, 3, figsize=(18, 6 * n), dpi=110)
    if n == 1:
        axes = axes[None, :]

    for row_idx, name in enumerate(roi_names):
        with rasterio.open(OUT_DIR / f"{name}_rgb.tif") as src:
            rgb = np.transpose(src.read(), (1, 2, 0))
        with rasterio.open(OUT_DIR / f"prob_modelA_{name}.tif") as src:
            pa = src.read(1)
        with rasterio.open(OUT_DIR / f"prob_modelB_{name}.tif") as src:
            pb = src.read(1)

        axes[row_idx, 0].imshow(rgb)
        axes[row_idx, 0].set_title(f"{name}: Original RGB", fontsize=11)

        axes[row_idx, 1].imshow(rgb)
        axes[row_idx, 1].imshow(np.ma.masked_where(pa < 0.5, pa), cmap="autumn", vmin=0.5, vmax=1.0, alpha=0.58)
        axes[row_idx, 1].set_title(f"{name}: Model A (WHU UNet++) >0.5 ({(pa>0.5).mean()*100:.1f}%)", fontsize=11)

        axes[row_idx, 2].imshow(rgb)
        axes[row_idx, 2].imshow(np.ma.masked_where(pb < 0.4371, pb), cmap="autumn", vmin=0.4371, vmax=1.0, alpha=0.58)
        axes[row_idx, 2].set_title(f"{name}: Model B (HOTOSM DINOv3s) >0.4371 ({(pb>0.4371).mean()*100:.1f}%)", fontsize=11)

        for c in range(3):
            axes[row_idx, c].axis("off")

    fig.suptitle("Model A (WHU UNet++ EfficientNet-B4) vs Model B (HOTOSM DINOv3-S/16 UperNet)", fontsize=14, fontweight="bold")
    plt.tight_layout()
    fig.savefig(out_png, dpi=110)
    plt.close(fig)
    print(f"Saved A/B comparison grid: {out_png}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--winner", choices=["modelA", "modelB"], default="modelB")
    args = parser.parse_args()

    roi_names = ["roi1", "roi2", "roi3_highrise"]
    render_ab_overview(roi_names, OUT_DIR / "ab_model_comparison.png")

    all_stats = {"winner_model": args.winner, "models": {"modelA": {}, "modelB": {}}}

    for model_key, thr in [("modelA", 0.50), ("modelB", 0.4371)]:
        print("\n" + "=" * 60)
        print(f"Vectorizing + Regularizing {model_key} (threshold={thr})")
        print("=" * 60)
        for name in roi_names:
            prob_tif = OUT_DIR / f"prob_{model_key}_{name}.tif"
            rgb_tif = OUT_DIR / f"{name}_rgb.tif"
            gdf_utm, stats = polygonize_and_regularize(
                prob_tif,
                threshold=thr,
                min_area_m2=20.0,
                allow_circles=True,
                simplify_tolerance=0.5,
                parallel_threshold=1.0,
            )
            all_stats["models"][model_key][name] = stats
            print(f"  [{model_key} | {name}] raw={stats['raw_count']} -> final={stats['reg_count_final']} "
                  f"| holes={stats['buildings_with_holes']} "
                  f"| valid_before={stats['valid_before_repair']}/{stats['valid_before_repair']+stats['invalid_before_repair']} ({stats['valid_rate_before_pct']}%) "
                  f"| valid_after={stats['valid_after_repair']}/{stats['reg_count_final']} (invalid={stats['invalid_after_repair']}) "
                  f"| vertices -{stats['vertex_reduction_pct']}% | area_total={stats['area_total_m2']} m2")

            if model_key == args.winner:
                # Reproject to EPSG:4326 and export GeoJSON
                gdf_4326 = gdf_utm.to_crs("EPSG:4326")
                geojson_path = OUT_DIR / f"buildings_{name}.geojson"
                gdf_4326.to_file(geojson_path, driver="GeoJSON")
                print(f"    -> Exported GeoJSON: {geojson_path}")

                # Render 3-panel visual comparison
                model_label = "HOTOSM DINOv3-S/16 UperNet" if model_key == "modelB" else "WHU UNet++ EfficientNet-B4"
                render_three_panel(
                    rgb_tif,
                    prob_tif,
                    gdf_utm,
                    threshold=thr,
                    title=f"{name.upper()} — {model_label} | Regularized Building Footprints",
                    out_png=OUT_DIR / f"compare_{name}.png",
                )

    stats_path = OUT_DIR / "vectorization_stats.json"
    stats_path.write_text(json.dumps(all_stats, indent=2, ensure_ascii=False))
    print(f"\nSaved vectorization & regularization stats: {stats_path}")


if __name__ == "__main__":
    main()
