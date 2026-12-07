from __future__ import annotations

import logging
import math
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import buildingregulariser
import geopandas as gpd
import numpy as np
from PIL import Image
import pyproj
import rasterio
import shapely
import torch
from rasterio.enums import Resampling
from rasterio.features import shapes
from rasterio.vrt import WarpedVRT
from rasterio.warp import calculate_default_transform, transform_bounds
from rasterio.windows import Window
from shapely.geometry import MultiPolygon, Point, Polygon, shape
from shapely.validation import make_valid

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models.orm import Project, RasterAsset
from app.services.ai_service import fill_small_polygon_holes
from app.services.geometry_service import polygon_to_geojson
from app.services.raster_service import auto_utm_epsg

logger = logging.getLogger(__name__)

SAM2_MODEL_ID = "facebook/sam2.1-hiera-small"
SAM2_DIR_NAME = "facebook__sam2.1-hiera-small"
CROP_SIZE_PX = 1024  # 1024x1024 @ 0.5m/px = 512m x 512m cached instant-click zone
SAFE_MARGIN_PX = 110  # Prompt must stay >= 55m inside crop edges to reuse cached embeddings
MAX_EMBEDDING_CACHE = 6


@dataclass
class _EmbeddingCacheEntry:
    cache_key: str
    raster_id: int
    utm_crs: str
    win_transform: rasterio.Affine
    crop_w: int
    crop_h: int
    crop_bbox_4326: list[float]
    original_sizes: Any
    image_embeddings: Any
    device: str


_SAM_LOCK = threading.Lock()
_SAM_MODEL: Any = None
_SAM_PROCESSOR: Any = None
_SAM_DEVICE: str = "cpu"
_EMBED_CACHE: OrderedDict[str, _EmbeddingCacheEntry] = OrderedDict()


def find_local_sam2_dir() -> Path | None:
    settings = get_settings()
    for search_dir in settings.model_search_dirs:
        cand = search_dir / SAM2_DIR_NAME
        if (cand / "model.safetensors").exists() and (cand / "config.json").exists():
            return cand
    return None


def resolve_sam2_dir() -> Path:
    local = find_local_sam2_dir()
    if local is not None:
        return local
    from huggingface_hub import snapshot_download

    settings = get_settings()
    target = settings.data_dir_path / "models" / SAM2_DIR_NAME
    target.mkdir(parents=True, exist_ok=True)
    logger.info("Downloading %s into %s ...", SAM2_MODEL_ID, target)
    snapshot_download(
        repo_id=SAM2_MODEL_ID,
        local_dir=str(target),
        allow_patterns=["*.json", "*.safetensors", "*.yaml"],
    )
    return target


def get_sam2_status() -> dict[str, Any]:
    local = find_local_sam2_dir()
    device = _SAM_DEVICE if _SAM_MODEL is not None else ("mps" if torch.backends.mps.is_available() else "cpu")
    return {
        "available": True,
        "model_id": SAM2_MODEL_ID,
        "cached_locally": local is not None,
        "cached_path": str(local) if local is not None else None,
        "device": device,
        "cache_entries": len(_EMBED_CACHE),
    }


def _load_sam2():
    global _SAM_MODEL, _SAM_PROCESSOR, _SAM_DEVICE
    if _SAM_MODEL is not None and _SAM_PROCESSOR is not None:
        return _SAM_MODEL, _SAM_PROCESSOR, _SAM_DEVICE

    from transformers import Sam2Model, Sam2Processor

    model_dir = resolve_sam2_dir()
    processor = Sam2Processor.from_pretrained(str(model_dir))
    preferred = "mps" if torch.backends.mps.is_available() else "cpu"

    def _init_on(dev: str):
        m = Sam2Model.from_pretrained(str(model_dir)).to(dev).eval()
        # Lightweight sanity check to ensure MPS backend executes cleanly without NaN/op failure
        if dev == "mps":
            dummy = Image.new("RGB", (64, 64), (120, 130, 140))
            inp = processor(images=dummy, return_tensors="pt").to(dev)
            with torch.no_grad():
                emb = m.get_image_embeddings(inp["pixel_values"])
            if not torch.isfinite(emb[0]).all():
                raise RuntimeError("SAM2 MPS produced non-finite embeddings")
            torch.mps.synchronize()
        return m

    try:
        model = _init_on(preferred)
        device = preferred
    except Exception as exc:
        logger.warning("SAM2 init on %s failed (%s), falling back to CPU", preferred, exc)
        model = _init_on("cpu")
        device = "cpu"

    _SAM_MODEL = model
    _SAM_PROCESSOR = processor
    _SAM_DEVICE = device
    logger.info("Loaded SAM 2.1 (%s) on device=%s", SAM2_MODEL_ID, device)
    return _SAM_MODEL, _SAM_PROCESSOR, _SAM_DEVICE


def _find_cached_crop(
    raster_id: int,
    utm_crs: str,
    utm_points: list[tuple[float, float]],
    utm_box: tuple[float, float, float, float] | None,
) -> _EmbeddingCacheEntry | None:
    """Return MRU cached crop if all prompt points/box lie safely inside its inner margin."""
    for key in reversed(list(_EMBED_CACHE.keys())):
        entry = _EMBED_CACHE[key]
        if entry.raster_id != raster_id or entry.utm_crs != utm_crs:
            continue
        inv = ~entry.win_transform
        margin_x = min(SAFE_MARGIN_PX, entry.crop_w // 5)
        margin_y = min(SAFE_MARGIN_PX, entry.crop_h // 5)

        ok = True
        for ux, uy in utm_points:
            px, py = inv @ (ux, uy)
            if not (margin_x <= px <= entry.crop_w - margin_x and margin_y <= py <= entry.crop_h - margin_y):
                ok = False
                break
        if ok and utm_box is not None:
            bx0, by0, bx1, by1 = utm_box
            c0, r0 = inv @ (bx0, by1)
            c1, r1 = inv @ (bx1, by0)
            if not (
                margin_x <= min(c0, c1)
                and max(c0, c1) <= entry.crop_w - margin_x
                and margin_y <= min(r0, r1)
                and max(r0, r1) <= entry.crop_h - margin_y
            ):
                ok = False
        if ok:
            _EMBED_CACHE.move_to_end(key)
            return entry
    return None


def _build_and_cache_crop(
    raster_id: int,
    raster_path: Path,
    utm_crs: str,
    center_utm: tuple[float, float],
    required_span_m: float,
    model: Any,
    processor: Any,
    device: str,
) -> tuple[_EmbeddingCacheEntry, float]:
    """Read a 1024x1024 (or wider if large box) UTM crop via WarpedVRT and compute SAM2 image embeddings."""
    t0 = time.perf_counter()
    res_m = 0.5
    if required_span_m > 380.0:
        res_m = min(1.5, required_span_m / 640.0)

    with rasterio.open(raster_path) as src:
        if src.crs is None:
            raise ValueError("Satellite raster has no CRS")
        utm_tf, utm_w, utm_h = calculate_default_transform(
            src.crs, utm_crs, src.width, src.height, *src.bounds, resolution=(res_m, res_m)
        )
        inv_full = ~utm_tf
        cx_px, cy_px = inv_full @ center_utm
        half = CROP_SIZE_PX // 2

        col_off = int(round(cx_px - half))
        row_off = int(round(cy_px - half))
        col_off = max(0, min(max(0, utm_w - CROP_SIZE_PX), col_off))
        row_off = max(0, min(max(0, utm_h - CROP_SIZE_PX), row_off))
        crop_w = min(CROP_SIZE_PX, utm_w - col_off)
        crop_h = min(CROP_SIZE_PX, utm_h - row_off)
        if crop_w < 32 or crop_h < 32:
            raise ValueError("点击位置超出卫星影像有效范围")

        win = Window(col_off, row_off, crop_w, crop_h)
        with WarpedVRT(
            src,
            crs=utm_crs,
            transform=utm_tf,
            width=utm_w,
            height=utm_h,
            resampling=Resampling.bilinear,
        ) as vrt:
            if src.count >= 3:
                rgb = vrt.read([1, 2, 3], window=win)
            else:
                b1 = vrt.read(1, window=win)
                rgb = np.stack([b1, b1, b1], axis=0)
            win_tf = vrt.window_transform(win)

    if rgb.dtype != np.uint8:
        rgb = np.clip(rgb.astype(np.float32), 0, 255).astype(np.uint8)

    pil_img = Image.fromarray(np.transpose(rgb, (1, 2, 0)))
    img_inputs = processor(images=pil_img, return_tensors="pt").to(device)
    with torch.no_grad():
        image_embeddings = model.get_image_embeddings(img_inputs["pixel_values"])
    if device == "mps":
        torch.mps.synchronize()

    # Compute WGS84 bounds of this cached instant-click zone
    left_u, top_u = win_tf @ (0, 0)
    right_u, bottom_u = win_tf @ (crop_w, crop_h)
    b4326 = list(transform_bounds(utm_crs, "EPSG:4326", left_u, bottom_u, right_u, top_u, densify_pts=11))

    cache_key = f"{raster_id}:{utm_crs}:{res_m:.3f}:{col_off}:{row_off}:{crop_w}:{crop_h}"
    entry = _EmbeddingCacheEntry(
        cache_key=cache_key,
        raster_id=raster_id,
        utm_crs=utm_crs,
        win_transform=win_tf,
        crop_w=crop_w,
        crop_h=crop_h,
        crop_bbox_4326=[float(v) for v in b4326],
        original_sizes=img_inputs["original_sizes"].cpu(),
        image_embeddings=image_embeddings,
        device=device,
    )
    _EMBED_CACHE[cache_key] = entry
    _EMBED_CACHE.move_to_end(cache_key)
    while len(_EMBED_CACHE) > MAX_EMBEDDING_CACHE:
        _EMBED_CACHE.popitem(last=False)

    encoder_ms = (time.perf_counter() - t0) * 1000.0
    return entry, encoder_ms


def _select_best_mask(
    masks_arr: np.ndarray,
    scores_arr: np.ndarray,
    pos_pixels: list[tuple[float, float]],
) -> tuple[np.ndarray, float]:
    """Choose best candidate mask from SAM2 multimask outputs (avoiding full-crop background leaks)."""
    h, w = masks_arr.shape[1], masks_arr.shape[2]
    total_px = float(h * w)

    ranked = np.argsort(scores_arr)[::-1]
    best_idx = int(ranked[0])

    for idx in ranked:
        m = masks_arr[idx] > 0.5
        cov = float(m.sum()) / total_px
        if cov <= 0.0001 or cov > 0.72:
            continue
        if pos_pixels:
            # Prefer a candidate that covers at least one positive click
            hits = sum(
                1
                for px, py in pos_pixels
                if 0 <= int(round(py)) < h and 0 <= int(round(px)) < w and m[int(round(py)), int(round(px))]
            )
            if hits > 0:
                best_idx = int(idx)
                break
        else:
            best_idx = int(idx)
            break

    return (masks_arr[best_idx] > 0.5).astype(np.uint8), float(scores_arr[best_idx])


def _extract_target_polygon_utm(
    mask_u8: np.ndarray,
    win_transform: rasterio.Affine,
    pos_utm_pts: list[tuple[float, float]],
    fill_holes_max_m2: float,
) -> Polygon:
    """Convert binary mask to clean UTM Polygon, keeping the connected component matching positive clicks."""
    candidates: list[Polygon] = []
    for geom_dict, val in shapes(mask_u8, mask=(mask_u8 == 1), transform=win_transform, connectivity=4):
        if val != 1:
            continue
        g = shape(geom_dict)
        if not g.is_valid:
            g = make_valid(g)
        parts = list(g.geoms) if isinstance(g, MultiPolygon) else ([g] if isinstance(g, Polygon) else [])
        for p in parts:
            if not p.is_empty and p.area >= 4.0:
                candidates.append(p)

    if not candidates:
        raise ValueError("SAM 2 未能在点击位置提取出有效建筑轮廓，请尝试点击屋顶中心区域")

    # Pick polygon containing positive prompt point(s), or nearest/largest if slightly on edge
    chosen: Polygon | None = None
    if pos_utm_pts:
        pts = [Point(ux, uy) for ux, uy in pos_utm_pts]
        hit_polys = [p for p in candidates if any(p.buffer(1.0).contains(pt) for pt in pts)]
        if hit_polys:
            chosen = max(hit_polys, key=lambda p: p.area)
        else:
            chosen = min(candidates, key=lambda p: min(p.distance(pt) for pt in pts))
    if chosen is None:
        chosen = max(candidates, key=lambda p: p.area)

    if fill_holes_max_m2 > 0:
        cleaned = fill_small_polygon_holes(chosen, fill_holes_max_m2)
        if isinstance(cleaned, MultiPolygon):
            cleaned = max(cleaned.geoms, key=lambda p: p.area)
        if isinstance(cleaned, Polygon) and not cleaned.is_empty:
            chosen = cleaned
    return chosen


def predict_sam2_building(
    project_id: int,
    points: list[dict[str, Any]],
    box: list[float] | None = None,
    raster_id: int | None = None,
    regularize: bool = True,
    allow_circles: bool = True,
    fill_holes_max_m2: float = 60.0,
    simplify_tolerance: float = 0.5,
    parallel_threshold: float = 1.0,
) -> dict[str, Any]:
    """Run interactive SAM 2.1 point/box segmentation on the project's satellite GeoTIFF.
    Uses a 512m x 512m UTM viewport embedding LRU cache so follow-up clicks finish in ~30-60ms.
    """
    t_all = time.perf_counter()
    if not points and not box:
        raise ValueError("至少需要提供 1 个提示点或 1 个框选范围")

    db = SessionLocal()
    try:
        project = db.get(Project, project_id)
        if not project:
            raise ValueError(f"Project {project_id} not found")
        if raster_id is not None:
            raster = db.get(RasterAsset, raster_id)
        else:
            raster = (
                db.query(RasterAsset)
                .filter(RasterAsset.project_id == project_id, RasterAsset.asset_type == "satellite")
                .order_by(RasterAsset.id.desc())
                .first()
            )
        if not raster:
            raise ValueError("当前项目尚未挂载卫星影像，请先挂载 GeoTIFF")

        raster_path = Path(raster.source_path)
        if not raster_path.exists() and raster.cog_path:
            raster_path = Path(raster.cog_path)
        if not raster_path.exists():
            raise FileNotFoundError(f"Satellite raster missing on disk: {raster_path}")
        resolved_raster_id = raster.id
    finally:
        db.close()

    # Determine UTM CRS around prompt centroid
    if points:
        cx_4326 = float(np.mean([p["lng"] for p in points]))
        cy_4326 = float(np.mean([p["lat"] for p in points]))
    else:
        assert box is not None
        cx_4326 = 0.5 * (box[0] + box[2])
        cy_4326 = 0.5 * (box[1] + box[3])

    utm_crs = auto_utm_epsg(cx_4326, cy_4326)
    tf_to_utm = pyproj.Transformer.from_crs("EPSG:4326", utm_crs, always_xy=True)
    tf_to_4326 = pyproj.Transformer.from_crs(utm_crs, "EPSG:4326", always_xy=True)

    utm_points: list[tuple[float, float]] = [tf_to_utm.transform(p["lng"], p["lat"]) for p in points]
    point_labels: list[int] = [int(p.get("label", 1)) for p in points]
    pos_utm_pts = [pt for pt, lbl in zip(utm_points, point_labels) if lbl == 1]

    utm_box: tuple[float, float, float, float] | None = None
    required_span_m = 200.0
    if box and len(box) == 4:
        bx0, by0, bx1, by1 = transform_bounds("EPSG:4326", utm_crs, *box, densify_pts=11)
        utm_box = (float(bx0), float(by0), float(bx1), float(by1))
        required_span_m = max(abs(bx1 - bx0), abs(by1 - by0))

    if utm_points:
        center_utm = (
            float(np.mean([p[0] for p in utm_points])),
            float(np.mean([p[1] for p in utm_points])),
        )
    else:
        assert utm_box is not None
        center_utm = (0.5 * (utm_box[0] + utm_box[2]), 0.5 * (utm_box[1] + utm_box[3]))

    with _SAM_LOCK:
        model, processor, device = _load_sam2()

        entry = _find_cached_crop(resolved_raster_id, utm_crs, utm_points, utm_box)
        if entry is not None:
            cache_hit = True
            encoder_ms = 0.0
        else:
            cache_hit = False
            entry, encoder_ms = _build_and_cache_crop(
                raster_id=resolved_raster_id,
                raster_path=raster_path,
                utm_crs=utm_crs,
                center_utm=center_utm,
                required_span_m=required_span_m,
                model=model,
                processor=processor,
                device=device,
            )

        inv_tf = ~entry.win_transform
        px_points: list[list[float]] = []
        pos_px_points: list[tuple[float, float]] = []
        for (ux, uy), lbl in zip(utm_points, point_labels):
            px, py = inv_tf @ (ux, uy)
            px = float(np.clip(px, 0.0, entry.crop_w - 1.0))
            py = float(np.clip(py, 0.0, entry.crop_h - 1.0))
            px_points.append([px, py])
            if lbl == 1:
                pos_px_points.append((px, py))

        px_box: list[float] | None = None
        if utm_box is not None:
            c0, r0 = inv_tf @ (utm_box[0], utm_box[3])
            c1, r1 = inv_tf @ (utm_box[2], utm_box[1])
            px_box = [
                float(np.clip(min(c0, c1), 0.0, entry.crop_w - 1.0)),
                float(np.clip(min(r0, r1), 0.0, entry.crop_h - 1.0)),
                float(np.clip(max(c0, c1), 0.0, entry.crop_w - 1.0)),
                float(np.clip(max(r0, r1), 0.0, entry.crop_h - 1.0)),
            ]

        t_dec = time.perf_counter()
        proc_kwargs: dict[str, Any] = {
            "original_sizes": entry.original_sizes.tolist(),
            "return_tensors": "pt",
        }
        if px_points:
            proc_kwargs["input_points"] = [[px_points]]
            proc_kwargs["input_labels"] = [[point_labels]]
        if px_box is not None:
            proc_kwargs["input_boxes"] = [[[px_box]]]

        prompt_inputs = processor(**proc_kwargs).to(device)
        forward_kwargs: dict[str, Any] = {
            "image_embeddings": entry.image_embeddings,
            "multimask_output": True,
        }
        if "input_points" in prompt_inputs:
            forward_kwargs["input_points"] = prompt_inputs["input_points"]
        if "input_labels" in prompt_inputs:
            forward_kwargs["input_labels"] = prompt_inputs["input_labels"]
        if "input_boxes" in prompt_inputs:
            forward_kwargs["input_boxes"] = prompt_inputs["input_boxes"]

        with torch.no_grad():
            outputs = model(**forward_kwargs)
        if device == "mps":
            torch.mps.synchronize()

        decoder_ms = (time.perf_counter() - t_dec) * 1000.0
        scores = outputs.iou_scores[0, 0].detach().cpu().numpy()
        masks_t = processor.post_process_masks(outputs.pred_masks.cpu(), entry.original_sizes)[0]
        masks_np = masks_t[0].numpy()  # (num_masks, H, W)

    best_mask_u8, best_iou = _select_best_mask(masks_np, scores, pos_px_points)
    raw_poly_utm = _extract_target_polygon_utm(
        mask_u8=best_mask_u8,
        win_transform=entry.win_transform,
        pos_utm_pts=pos_utm_pts,
        fill_holes_max_m2=fill_holes_max_m2,
    )
    # Gently smooth staircase pixel edges on raw contour
    raw_smooth_utm = raw_poly_utm.simplify(0.35, preserve_topology=True)
    if not raw_smooth_utm.is_valid or raw_smooth_utm.is_empty:
        raw_smooth_utm = raw_poly_utm

    reg_poly_utm = raw_smooth_utm
    if regularize:
        try:
            gdf = gpd.GeoDataFrame(geometry=[raw_poly_utm], crs=utm_crs)
            gdf_reg = buildingregulariser.regularize_geodataframe(
                gdf,
                parallel_threshold=parallel_threshold,
                simplify=True,
                simplify_tolerance=simplify_tolerance,
                allow_45_degree=True,
                allow_circles=allow_circles,
                circle_threshold=0.88,
                num_cores=1,
            )
            cand = gdf_reg.geometry.iloc[0]
            if cand is not None and not cand.is_empty:
                if not cand.is_valid:
                    cand = make_valid(cand)
                if isinstance(cand, MultiPolygon):
                    cand = max(cand.geoms, key=lambda p: p.area)
                if isinstance(cand, Polygon) and cand.area >= 4.0:
                    reg_poly_utm = cand
        except Exception as exc:
            logger.warning("SAM2 regularization fallback to simplified raw polygon: %s", exc)

    def _to_4326_poly(poly_utm: Polygon) -> Polygon:
        def _fn(coords: np.ndarray) -> np.ndarray:
            xs, ys = tf_to_4326.transform(coords[:, 0], coords[:, 1])
            return np.column_stack([xs, ys])

        out = shapely.transform(poly_utm, _fn)
        if not out.is_valid:
            out = make_valid(out)
            if isinstance(out, MultiPolygon):
                out = max(out.geoms, key=lambda p: p.area)
        return out

    final_utm = reg_poly_utm if regularize else raw_smooth_utm
    final_4326 = _to_4326_poly(final_utm)
    raw_4326 = _to_4326_poly(raw_smooth_utm)
    total_ms = (time.perf_counter() - t_all) * 1000.0

    return {
        "footprint": polygon_to_geojson(final_4326),
        "raw_footprint": polygon_to_geojson(raw_4326),
        "area_m2": round(float(final_utm.area), 2),
        "iou_score": round(float(best_iou), 4),
        "device": device,
        "cache_hit": cache_hit,
        "encoder_ms": round(encoder_ms, 1),
        "decoder_ms": round(decoder_ms, 1),
        "total_ms": round(total_ms, 1),
        "crop_bbox_4326": entry.crop_bbox_4326,
    }
