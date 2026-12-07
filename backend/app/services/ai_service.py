from __future__ import annotations

import gc
import logging
import math
import threading
import time
from pathlib import Path
from typing import Any, Callable

import buildingregulariser
import geopandas as gpd
import numpy as np
import onnxruntime as ort
from PIL import Image
import pyproj
import rasterio
from rasterio.enums import Resampling
from rasterio.features import shapes
from rasterio.vrt import WarpedVRT
from rasterio.warp import calculate_default_transform, transform_bounds
from rasterio.windows import Window, from_bounds as window_from_bounds
from shapely.geometry import MultiPolygon, Polygon, box as shapely_box, mapping, shape
from shapely.validation import make_valid

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models.orm import Building, Project, RasterAsset
from app.services.geometry_service import polygon_to_geojson
from app.services.raster_service import auto_utm_epsg

logger = logging.getLogger(__name__)

IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)[:, None, None]
IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)[:, None, None]

MODEL_SPECS: dict[str, dict[str, Any]] = {
    "hotosm/dinov3s-buildings": {
        "dir_name": "hotosm__dinov3s-buildings",
        "filename": "model.onnx",
        "runtime": "onnx",
        "tile_size": 256,
        "stride": 192,
        "default_threshold": 0.4371,
        "supports_boundary_split": True,
        "label": "HOTOSM DINOv3-S/16 UperNet (默认主力)",
    },
    "giswqs/whu-building-unetplusplus-efficientnet-b4": {
        "dir_name": "giswqs__whu-building-unetplusplus-efficientnet-b4",
        "filename": "model.pth",
        "runtime": "pytorch",
        "tile_size": 512,
        "stride": 384,
        "default_threshold": 0.50,
        "supports_boundary_split": False,
        "label": "WHU UNet++ EfficientNet-B4 (轻量备选)",
    },
}

_MODEL_LOCK = threading.Lock()
_ONNX_SESSION_CACHE: dict[str, tuple[ort.InferenceSession, str]] = {}
_TORCH_MODEL_CACHE: dict[str, tuple[Any, Any]] = {}


def make_blend_window(size: int) -> np.ndarray:
    """2D raised cosine Hann window (clipped >= 0.05) for seamless overlap blending."""
    ramp = np.hanning(size + 2)[1:-1].astype(np.float32)
    w2d = np.outer(ramp, ramp)
    return np.clip(w2d, 0.05, 1.0)


def compute_grid(h: int, w: int, tile: int, stride: int) -> list[tuple[int, int]]:
    ys = list(range(0, max(1, h - tile + 1), stride))
    if ys[-1] + tile < h:
        ys.append(h - tile)
    xs = list(range(0, max(1, w - tile + 1), stride))
    if xs[-1] + tile < w:
        xs.append(w - tile)
    return [(y, x) for y in ys for x in xs]


def resolve_model_weight_path(model_id: str) -> Path:
    """Resolve model weights from local caches first (data/models & verification_output/hf_cache/models),
    downloading from Hugging Face Hub only if absent locally.
    """
    if model_id not in MODEL_SPECS:
        raise ValueError(f"Unsupported model_id '{model_id}'. Available: {list(MODEL_SPECS.keys())}")

    spec = MODEL_SPECS[model_id]
    settings = get_settings()

    for search_dir in settings.model_search_dirs:
        candidate = search_dir / spec["dir_name"] / spec["filename"]
        if candidate.exists() and candidate.stat().st_size > 0:
            logger.info("Reusing cached weights for %s at %s", model_id, candidate)
            return candidate

    # Fallback: download via huggingface_hub into data/models/<dir_name>/
    from huggingface_hub import hf_hub_download

    target_dir = settings.data_dir_path / "models" / spec["dir_name"]
    target_dir.mkdir(parents=True, exist_ok=True)
    downloaded = hf_hub_download(
        repo_id=model_id,
        filename=spec["filename"],
        local_dir=str(target_dir),
    )
    return Path(downloaded)


def _make_synthetic_sanity_input(tile_size: int = 256) -> np.ndarray:
    """Deterministic structured RGB test patch (checker + gradient) to catch CoreML degenerate zeros."""
    yy, xx = np.meshgrid(
        np.linspace(0.0, 1.0, tile_size, dtype=np.float32),
        np.linspace(0.0, 1.0, tile_size, dtype=np.float32),
        indexing="ij",
    )
    checker = (((np.floor(yy * 8) + np.floor(xx * 8)) % 2) * 0.6 + 0.2).astype(np.float32)
    rgb = np.stack([checker, xx * 0.8 + 0.1, yy * 0.8 + 0.1], axis=0)
    norm = (rgb - IMAGENET_MEAN) / IMAGENET_STD
    return norm[None]  # (1, 3, H, W)


def _is_output_non_degenerate(out: np.ndarray) -> bool:
    if out is None or out.size == 0 or not np.isfinite(out).all():
        return False
    ch0 = out[0, 0] if out.ndim == 4 else out[0]
    std = float(np.std(ch0))
    span = float(np.max(ch0) - np.min(ch0))
    return std > 1e-3 and span > 1e-2


def get_dinov3_onnx_session(model_id: str = "hotosm/dinov3s-buildings") -> tuple[ort.InferenceSession, str]:
    """Load or reuse DINOv3s ONNX session with Step 0 CoreML NeuralNetwork safeguard.
    CRITICAL: NEVER use CoreML MLProgram (causes all-zero logit collapse on DINOv3s!).
    Always enforce ModelFormat='NeuralNetwork', MLComputeUnits='ALL' and verify non-degeneracy,
    falling back to CPUExecutionProvider if any anomaly is detected.
    """
    with _MODEL_LOCK:
        if model_id in _ONNX_SESSION_CACHE:
            return _ONNX_SESSION_CACHE[model_id]

        onnx_path = resolve_model_weight_path(model_id)
        sanity_inp = _make_synthetic_sanity_input(256)
        available = ort.get_available_providers()

        if "CoreMLExecutionProvider" in available:
            try:
                sess_opt = ort.SessionOptions()
                sess_opt.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                providers = [
                    (
                        "CoreMLExecutionProvider",
                        {
                            "ModelFormat": "NeuralNetwork",
                            "MLComputeUnits": "ALL",
                        },
                    ),
                    "CPUExecutionProvider",
                ]
                sess = ort.InferenceSession(str(onnx_path), sess_options=sess_opt, providers=providers)
                input_name = sess.get_inputs()[0].name
                out = sess.run(None, {input_name: sanity_inp})[0]
                if _is_output_non_degenerate(out):
                    logger.info("Initialized %s with CoreML NeuralNetwork (ALL) — sanity check PASSED", model_id)
                    _ONNX_SESSION_CACHE[model_id] = (sess, "CoreML_NN_ALL")
                    return _ONNX_SESSION_CACHE[model_id]
                logger.warning(
                    "CoreML NeuralNetwork produced degenerate output for %s; falling back to CPUExecutionProvider",
                    model_id,
                )
                del sess
                gc.collect()
            except Exception as exc:
                logger.warning("CoreML NeuralNetwork init failed (%s); falling back to CPUExecutionProvider", exc)

        # Safe CPU fallback
        sess_opt = ort.SessionOptions()
        sess_opt.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        sess_opt.intra_op_num_threads = 6
        sess = ort.InferenceSession(str(onnx_path), sess_options=sess_opt, providers=["CPUExecutionProvider"])
        input_name = sess.get_inputs()[0].name
        out = sess.run(None, {input_name: sanity_inp})[0]
        if not _is_output_non_degenerate(out):
            raise RuntimeError(f"ONNX model {model_id} returned degenerate output even on CPUExecutionProvider")
        logger.info("Initialized %s with CPUExecutionProvider (6T)", model_id)
        _ONNX_SESSION_CACHE[model_id] = (sess, "CPU_6T")
        return _ONNX_SESSION_CACHE[model_id]


def get_whu_torch_model(model_id: str = "giswqs/whu-building-unetplusplus-efficientnet-b4"):
    """Load or reuse optional WHU UNet++ EfficientNet-B4 model on MPS/CUDA/CPU."""
    with _MODEL_LOCK:
        if model_id in _TORCH_MODEL_CACHE:
            return _TORCH_MODEL_CACHE[model_id]

        import segmentation_models_pytorch as smp
        import torch

        pth_path = resolve_model_weight_path(model_id)
        if torch.backends.mps.is_available():
            device = torch.device("mps")
        elif torch.cuda.is_available():
            device = torch.device("cuda")
        else:
            device = torch.device("cpu")

        model = smp.UnetPlusPlus(
            encoder_name="efficientnet-b4",
            encoder_weights=None,
            in_channels=3,
            classes=2,
        )
        state_dict = torch.load(pth_path, map_location="cpu", weights_only=False)
        model.load_state_dict(state_dict)
        model.to(device)
        model.eval()
        _TORCH_MODEL_CACHE[model_id] = (model, device)
        return _TORCH_MODEL_CACHE[model_id]


def _pad_to_min_size(arr: np.ndarray, min_size: int) -> tuple[np.ndarray, int, int]:
    """Ensure (3, H, W) array is at least min_size x min_size using edge padding."""
    _, h, w = arr.shape
    pad_h = max(0, min_size - h)
    pad_w = max(0, min_size - w)
    if pad_h == 0 and pad_w == 0:
        return arr, h, w
    padded = np.pad(arr, ((0, 0), (0, pad_h), (0, pad_w)), mode="edge")
    return padded, h, w


def _resize_chw_uint8(rgb_chw: np.ndarray, scale: float) -> np.ndarray:
    """Resize (3, H, W) uint8 image by spatial scale factor (e.g. 0.5 -> 1.0m/px from 0.5m/px)."""
    _, h, w = rgb_chw.shape
    nh = max(64, int(round(h * scale)))
    nw = max(64, int(round(w * scale)))
    img = Image.fromarray(np.transpose(rgb_chw, (1, 2, 0)))
    resized = img.resize((nw, nh), Image.Resampling.BILINEAR)
    return np.transpose(np.asarray(resized, dtype=np.uint8), (2, 0, 1))


def _resize_hw_float32(arr_hw: np.ndarray, target_h: int, target_w: int) -> np.ndarray:
    img = Image.fromarray(arr_hw.astype(np.float32), mode="F")
    resized = img.resize((target_w, target_h), Image.Resampling.BILINEAR)
    return np.asarray(resized, dtype=np.float32)


def _run_onnx_sliding_window(
    sess: ort.InferenceSession,
    input_name: str,
    rgb_chw: np.ndarray,
    tile_size: int,
    stride: int,
    use_tta: bool = False,
    progress_cb: Callable[[float, str], None] | None = None,
    pct_start: float = 12.0,
    pct_end: float = 75.0,
    scale_label: str = "0.5m",
    provider_used: str = "",
) -> tuple[np.ndarray, np.ndarray, int]:
    arr, orig_h, orig_w = _pad_to_min_size(rgb_chw, tile_size)
    _, h, w = arr.shape
    coords = compute_grid(h, w, tile_size, stride)
    total_tiles = len(coords)
    blend = make_blend_window(tile_size)

    acc_mask = np.zeros((h, w), dtype=np.float32)
    acc_bndry = np.zeros((h, w), dtype=np.float32)
    wsum = np.zeros((h, w), dtype=np.float32)

    for idx, (y, x) in enumerate(coords):
        patch = arr[:, y : y + tile_size, x : x + tile_size].astype(np.float32) / 255.0
        patch = (patch - IMAGENET_MEAN) / IMAGENET_STD

        if not use_tta:
            logits = sess.run(None, {input_name: patch[None]})[0][0]  # (3, H, W)
            sig = 1.0 / (1.0 + np.exp(-np.clip(logits, -50.0, 50.0)))
            m_p, b_p = sig[0], sig[1]
        else:
            views = [
                (patch, lambda a: a),
                (patch[:, :, ::-1].copy(), lambda a: a[:, :, ::-1]),
                (patch[:, ::-1, :].copy(), lambda a: a[:, ::-1, :]),
                (patch[:, ::-1, ::-1].copy(), lambda a: a[:, ::-1, ::-1]),
            ]
            ms, bs = [], []
            for vp, inv in views:
                lg = sess.run(None, {input_name: vp[None]})[0][0]
                sg = inv(1.0 / (1.0 + np.exp(-np.clip(lg, -50.0, 50.0))))
                ms.append(sg[0])
                bs.append(sg[1])
            m_p = np.mean(ms, axis=0)
            b_p = np.mean(bs, axis=0)

        acc_mask[y : y + tile_size, x : x + tile_size] += m_p * blend
        acc_bndry[y : y + tile_size, x : x + tile_size] += b_p * blend
        wsum[y : y + tile_size, x : x + tile_size] += blend

        if progress_cb and ((idx + 1) % max(1, total_tiles // 20) == 0 or idx + 1 == total_tiles):
            pct = pct_start + (pct_end - pct_start) * ((idx + 1) / total_tiles)
            progress_cb(pct, f"AI 滑窗推理 [{scale_label}] ({idx + 1}/{total_tiles} tiles, {provider_used})")

    prob = (acc_mask / np.maximum(wsum, 1e-6))[:orig_h, :orig_w]
    bndry = (acc_bndry / np.maximum(wsum, 1e-6))[:orig_h, :orig_w]
    return prob, bndry, total_tiles


def infer_rgb_array(
    rgb_chw: np.ndarray,
    model_id: str = "hotosm/dinov3s-buildings",
    multi_scale: bool = True,
    use_tta: bool = False,
    progress_cb: Callable[[float, str], None] | None = None,
) -> tuple[np.ndarray, np.ndarray | None, dict[str, Any]]:
    """Run sliding-window inference on a (3, H, W) uint8 RGB array (at 0.5m/px).
    When multi_scale=True on DINOv3s, runs both 0.5m/px (128m FOV) and 1.0m/px (256m FOV)
    and fuses via verified MS-2 industrial formula: max(0.55*p05 + 0.45*p10, 0.90*p10).
    Returns (prob_hw, boundary_hw_or_None, meta_dict).
    """
    spec = MODEL_SPECS[model_id]
    tile_size = int(spec["tile_size"])
    stride = int(spec["stride"])
    _, orig_h, orig_w = rgb_chw.shape

    t0 = time.perf_counter()

    if spec["runtime"] == "onnx":
        sess, provider_used = get_dinov3_onnx_session(model_id)
        input_name = sess.get_inputs()[0].name
        run_coarse = bool(multi_scale and max(orig_h, orig_w) >= tile_size)

        prob_05, bndry_05, tiles_05 = _run_onnx_sliding_window(
            sess=sess,
            input_name=input_name,
            rgb_chw=rgb_chw,
            tile_size=tile_size,
            stride=stride,
            use_tta=use_tta,
            progress_cb=progress_cb,
            pct_start=12.0,
            pct_end=58.0 if run_coarse else 75.0,
            scale_label="0.5m 精尺度",
            provider_used=provider_used,
        )

        total_tiles = tiles_05
        if run_coarse:
            rgb_10 = _resize_chw_uint8(rgb_chw, 0.5)
            prob_10_s, bndry_10_s, tiles_10 = _run_onnx_sliding_window(
                sess=sess,
                input_name=input_name,
                rgb_chw=rgb_10,
                tile_size=tile_size,
                stride=stride,
                use_tta=use_tta,
                progress_cb=progress_cb,
                pct_start=58.0,
                pct_end=75.0,
                scale_label="1.0m 园区广视野",
                provider_used=provider_used,
            )
            total_tiles += tiles_10
            prob_10 = _resize_hw_float32(prob_10_s, orig_h, orig_w)
            bndry_10 = _resize_hw_float32(bndry_10_s, orig_h, orig_w)
            # Empirically verified on Wanhua industrial park: dramatically boosts recall on
            # large factories, warehouses, dome silos, and storage tanks while keeping crisp boundaries.
            prob = np.maximum(0.55 * prob_05 + 0.45 * prob_10, 0.90 * prob_10)
            bndry = 0.70 * bndry_05 + 0.30 * bndry_10
        else:
            prob, bndry = prob_05, bndry_05

        dt = time.perf_counter() - t0
        return prob, bndry, {
            "provider": provider_used,
            "num_tiles": total_tiles,
            "multi_scale": run_coarse,
            "use_tta": use_tta,
            "infer_sec": round(dt, 3),
            "ms_per_tile": round(dt / max(1, total_tiles) * 1000.0, 2),
        }

    # PyTorch MPS / CUDA / CPU path (WHU UNet++ EfficientNet-B4)
    import torch

    model, device = get_whu_torch_model(model_id)
    batch_size = 4

    def _run_torch_scale(arr_in: np.ndarray, pct_s: float, pct_e: float, label: str) -> tuple[np.ndarray, int]:
        arr_p, oh, ow = _pad_to_min_size(arr_in, tile_size)
        _, hh, ww = arr_p.shape
        cds = compute_grid(hh, ww, tile_size, stride)
        nt = len(cds)
        bld = make_blend_window(tile_size)
        acc = np.zeros((hh, ww), dtype=np.float32)
        ws = np.zeros((hh, ww), dtype=np.float32)
        with torch.no_grad():
            for i in range(0, nt, batch_size):
                bcoords = cds[i : i + batch_size]
                imgs = []
                for y, x in bcoords:
                    patch = arr_p[:, y : y + tile_size, x : x + tile_size].astype(np.float32) / 255.0
                    imgs.append((patch - IMAGENET_MEAN) / IMAGENET_STD)
                inp = torch.from_numpy(np.stack(imgs, axis=0)).to(device)
                probs = torch.softmax(model(inp), dim=1)[:, 1].cpu().numpy()
                if use_tta:
                    inp_hf = torch.flip(inp, dims=[3])
                    probs_hf = torch.flip(torch.softmax(model(inp_hf), dim=1)[:, 1], dims=[2]).cpu().numpy()
                    probs = 0.5 * (probs + probs_hf)
                for (y, x), p in zip(bcoords, probs):
                    acc[y : y + tile_size, x : x + tile_size] += p * bld
                    ws[y : y + tile_size, x : x + tile_size] += bld
                if progress_cb:
                    done = min(nt, i + len(bcoords))
                    pct = pct_s + (pct_e - pct_s) * (done / nt)
                    progress_cb(pct, f"AI 滑窗推理 [{label}] ({done}/{nt} tiles, {device})")
        return (acc / np.maximum(ws, 1e-6))[:oh, :ow], nt

    run_coarse = bool(multi_scale and max(orig_h, orig_w) >= tile_size)
    prob_05, tiles_05 = _run_torch_scale(rgb_chw, 12.0, 58.0 if run_coarse else 75.0, "0.5m 精尺度")
    total_tiles = tiles_05
    if run_coarse:
        rgb_10 = _resize_chw_uint8(rgb_chw, 0.5)
        prob_10_s, tiles_10 = _run_torch_scale(rgb_10, 58.0, 75.0, "1.0m 广视野")
        total_tiles += tiles_10
        prob_10 = _resize_hw_float32(prob_10_s, orig_h, orig_w)
        prob = np.maximum(0.55 * prob_05 + 0.45 * prob_10, 0.90 * prob_10)
    else:
        prob = prob_05

    if device.type == "mps":
        torch.mps.synchronize()
        torch.mps.empty_cache()

    dt = time.perf_counter() - t0
    return prob, None, {
        "provider": str(device),
        "num_tiles": total_tiles,
        "multi_scale": run_coarse,
        "use_tta": use_tta,
        "infer_sec": round(dt, 3),
        "ms_per_tile": round(dt / max(1, total_tiles) * 1000.0, 2),
    }


def fill_small_polygon_holes(poly: Polygon, max_hole_area_m2: float) -> Polygon:
    """Drop interior holes smaller than max_hole_area_m2 (e.g. roof skylights/vents on industrial halls)
    while preserving genuine large courtyards. Expects polygon in metric (UTM) CRS.
    """
    if max_hole_area_m2 <= 0 or not poly.interiors:
        return poly
    kept_interiors = []
    for ring in poly.interiors:
        hole_poly = Polygon(ring)
        if hole_poly.area >= max_hole_area_m2:
            kept_interiors.append(ring)
    if len(kept_interiors) == len(poly.interiors):
        return poly
    cleaned = Polygon(poly.exterior, kept_interiors)
    return cleaned if cleaned.is_valid else make_valid(cleaned)


def _apply_ndsm_probability_assist(
    project_id: int,
    prob: np.ndarray,
    win_transform: rasterio.Affine,
    utm_crs: str,
    threshold: float,
) -> tuple[np.ndarray, bool]:
    """Optional elevation-assisted probability refinement using project's nDSM or (DSM - DEM).
    - Boosts gray-zone roofs (0.20 <= p < thr & nDSM >= 3.0m) to rescue flat industrial halls/floating tanks.
    - Suppresses flat ground false positives (nDSM < 1.2m).
    Returns (refined_prob, applied_flag).
    """
    db = SessionLocal()
    try:
        ndsm_asset = (
            db.query(RasterAsset)
            .filter(RasterAsset.project_id == project_id, RasterAsset.asset_type == "ndsm")
            .order_by(RasterAsset.id.desc())
            .first()
        )
        dsm_asset = (
            db.query(RasterAsset)
            .filter(RasterAsset.project_id == project_id, RasterAsset.asset_type == "dsm")
            .order_by(RasterAsset.id.desc())
            .first()
        )
        dem_asset = (
            db.query(RasterAsset)
            .filter(RasterAsset.project_id == project_id, RasterAsset.asset_type == "dem")
            .order_by(RasterAsset.id.desc())
            .first()
        )
    finally:
        db.close()

    h, w = prob.shape
    ndsm_arr: np.ndarray | None = None
    valid_mask: np.ndarray | None = None

    def _read_aligned(path: Path) -> tuple[np.ndarray, np.ndarray]:
        with rasterio.open(path) as src:
            nodata = src.nodata
            with WarpedVRT(
                src,
                crs=utm_crs,
                transform=win_transform,
                width=w,
                height=h,
                resampling=Resampling.bilinear,
                nodata=nodata,
            ) as vrt:
                arr = vrt.read(1).astype(np.float32)
        m = np.isfinite(arr)
        if nodata is not None and not math.isnan(float(nodata)):
            m &= ~np.isclose(arr, float(nodata), rtol=0.0, atol=1e-4)
        return arr, m

    if ndsm_asset and Path(ndsm_asset.source_path).exists():
        ndsm_arr, valid_mask = _read_aligned(Path(ndsm_asset.source_path))
    elif dsm_asset and dem_asset and Path(dsm_asset.source_path).exists() and Path(dem_asset.source_path).exists():
        dsm_a, dsm_m = _read_aligned(Path(dsm_asset.source_path))
        dem_a, dem_m = _read_aligned(Path(dem_asset.source_path))
        ndsm_arr = dsm_a - dem_a
        valid_mask = dsm_m & dem_m

    if ndsm_arr is None or valid_mask is None or not valid_mask.any():
        return prob, False

    refined = prob.copy()
    # Rescue gray-zone elevated structures (flat gray roofs, open floating-roof tanks, etc.)
    boost_mask = valid_mask & (ndsm_arr >= 3.0) & (refined >= 0.20) & (refined < threshold)
    refined[boost_mask] = np.clip(refined[boost_mask] + 0.22, 0.0, 1.0)
    # Suppress low flat concrete/pavement false positives
    suppress_mask = valid_mask & (ndsm_arr < 1.2)
    refined[suppress_mask] = refined[suppress_mask] * 0.45
    return refined, True


def vectorize_and_regularize_mask(
    prob: np.ndarray,
    transform: rasterio.Affine,
    utm_crs: str,
    threshold: float,
    bndry: np.ndarray | None = None,
    use_boundary_split: bool = False,
    min_area_m2: float = 20.0,
    fill_holes_max_m2: float = 60.0,
    allow_circles: bool = True,
    simplify_tolerance: float = 0.5,
    parallel_threshold: float = 1.0,
) -> list[dict[str, Any]]:
    """Vectorize UTM probability map into regularized, topologically valid EPSG:4326 building records."""
    if use_boundary_split and bndry is not None:
        effective_score = prob - 0.8 * bndry
        mask = (effective_score >= threshold).astype(np.uint8)
    else:
        mask = (prob >= threshold).astype(np.uint8)

    inv_transform = ~transform
    raw_polys: list[Polygon] = []
    raw_confs: list[float] = []

    for geom_dict, val in shapes(mask, mask=(mask == 1), transform=transform, connectivity=4):
        if val != 1:
            continue
        geom = shape(geom_dict)
        if not geom.is_valid:
            geom = make_valid(geom)
        parts = list(geom.geoms) if isinstance(geom, MultiPolygon) else ([geom] if isinstance(geom, Polygon) else [])
        for p in parts:
            if fill_holes_max_m2 > 0:
                p = fill_small_polygon_holes(p, fill_holes_max_m2)
                if isinstance(p, MultiPolygon):
                    p = max(p.geoms, key=lambda g: g.area)
                if not isinstance(p, Polygon):
                    continue
            if p.area < min_area_m2:
                continue
            minx, miny, maxx, maxy = p.bounds
            c0, r0 = inv_transform @ (minx, maxy)
            c1, r1 = inv_transform @ (maxx, miny)
            r0i, r1i = max(0, int(np.floor(r0))), min(prob.shape[0], int(np.ceil(r1)))
            c0i, c1i = max(0, int(np.floor(c0))), min(prob.shape[1], int(np.ceil(c1)))
            sub_p = prob[r0i:r1i, c0i:c1i]
            sub_m = mask[r0i:r1i, c0i:c1i] == 1
            conf = float(sub_p[sub_m].mean()) if sub_m.any() else float(threshold)
            raw_polys.append(p)
            raw_confs.append(round(conf, 4))

    if not raw_polys:
        return []

    gdf_raw = gpd.GeoDataFrame({"confidence": raw_confs, "geometry": raw_polys}, crs=utm_crs)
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

    clean_utm_rows: list[dict[str, Any]] = []
    for _, row in gdf_reg.iterrows():
        g = row.geometry
        if g is None or g.is_empty:
            continue
        if not g.is_valid:
            g = make_valid(g)
        polys: list[Polygon] = []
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
            clean_utm_rows.append(
                {
                    "area_m2": round(float(p.area), 2),
                    "confidence": float(row["confidence"]),
                    "geometry": p,
                }
            )

    if not clean_utm_rows:
        return []

    gdf_utm = gpd.GeoDataFrame(clean_utm_rows, crs=utm_crs)
    gdf_4326 = gdf_utm.to_crs("EPSG:4326")

    records: list[dict[str, Any]] = []
    for _, row in gdf_4326.iterrows():
        poly = row.geometry
        if not isinstance(poly, Polygon) or poly.is_empty:
            continue
        if not poly.is_valid:
            poly = make_valid(poly)
            if isinstance(poly, MultiPolygon):
                poly = max(poly.geoms, key=lambda g: g.area)
            if not isinstance(poly, Polygon):
                continue
        minx, miny, maxx, maxy = poly.bounds
        records.append(
            {
                "footprint": polygon_to_geojson(poly),
                "bbox": [float(minx), float(miny), float(maxx), float(maxy)],
                "area_m2": float(row["area_m2"]),
                "confidence": float(row["confidence"]),
            }
        )
    return records


def run_project_ai_inference(
    project_id: int,
    raster_id: int | None = None,
    model_id: str | None = None,
    roi_bbox: list[float] | None = None,
    threshold: float | None = None,
    min_area_m2: float = 20.0,
    multi_scale: bool = True,
    use_tta: bool = False,
    fill_holes_max_m2: float = 60.0,
    use_ndsm_assist: bool = False,
    use_boundary_split: bool = False,
    allow_circles: bool = True,
    simplify_tolerance: float = 0.5,
    parallel_threshold: float = 1.0,
    replace_existing: bool = True,
    preserve_manual: bool = True,
    auto_bake_tiles3d: bool = True,
    source_task_id: str | None = None,
    progress_cb: Callable[[float, str], None] | None = None,
) -> dict[str, Any]:
    """Full end-to-end AI building extraction pipeline:
    EPSG:4326/any CRS -> WarpedVRT isometric UTM (0.5m/px) -> sliding-window inference
    -> optional boundary split -> buildingregulariser -> make_valid -> EPSG:4326 -> DB + 3D Tiles.
    """
    settings = get_settings()
    chosen_model = model_id or settings.DEFAULT_AI_MODEL
    if chosen_model not in MODEL_SPECS:
        raise ValueError(f"Unsupported model: {chosen_model}")
    spec = MODEL_SPECS[chosen_model]
    thr = float(threshold) if threshold is not None else float(spec["default_threshold"])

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
            raise ValueError("当前项目尚未挂载卫星影像，请先挂载或上传 GeoTIFF")

        # Prefer lossless source GeoTIFF for AI inference; fallback to COG if source moved
        raster_path = Path(raster.source_path)
        if not raster_path.exists() and raster.cog_path:
            raster_path = Path(raster.cog_path)
        if not raster_path.exists():
            raise FileNotFoundError(f"Satellite raster not found on disk: {raster_path}")

        default_h = float(project.default_height or settings.DEFAULT_BUILDING_HEIGHT)
        default_fh = float(settings.DEFAULT_FLOOR_HEIGHT)
    finally:
        db.close()

    t_all = time.perf_counter()
    if progress_cb:
        progress_cb(5.0, "正在将影像重投影至当地等比 UTM 米制网格 (0.5m/px)...")

    with rasterio.open(raster_path) as src:
        if src.crs is None:
            raise ValueError("Raster has no CRS")
        left4326, bottom4326, right4326, top4326 = transform_bounds(src.crs, "EPSG:4326", *src.bounds, densify_pts=21)
        utm_crs = auto_utm_epsg((left4326 + right4326) / 2.0, (bottom4326 + top4326) / 2.0)

        utm_transform, utm_w, utm_h = calculate_default_transform(
            src.crs, utm_crs, src.width, src.height, *src.bounds, resolution=(0.5, 0.5)
        )

        with WarpedVRT(
            src,
            crs=utm_crs,
            transform=utm_transform,
            width=utm_w,
            height=utm_h,
            resampling=Resampling.bilinear,
        ) as vrt:
            if roi_bbox and len(roi_bbox) == 4:
                roi_utm = transform_bounds("EPSG:4326", utm_crs, *roi_bbox, densify_pts=21)
                raw_win = window_from_bounds(*roi_utm, transform=vrt.transform)
                col_off = max(0, int(math.floor(raw_win.col_off)))
                row_off = max(0, int(math.floor(raw_win.row_off)))
                col_end = min(utm_w, int(math.ceil(raw_win.col_off + raw_win.width)))
                row_end = min(utm_h, int(math.ceil(raw_win.row_off + raw_win.height)))
                if col_end <= col_off or row_end <= row_off:
                    raise ValueError("所选 ROI 区域与卫星影像范围无交集")
                win = Window(col_off, row_off, col_end - col_off, row_end - row_off)
            else:
                win = Window(0, 0, utm_w, utm_h)

            if src.count >= 3:
                rgb = vrt.read([1, 2, 3], window=win)
            else:
                b1 = vrt.read(1, window=win)
                rgb = np.stack([b1, b1, b1], axis=0)

            if rgb.dtype != np.uint8:
                rgb = np.clip(rgb.astype(np.float32), 0, 255).astype(np.uint8)
            win_transform = vrt.window_transform(win)

    if progress_cb:
        ms_tag = "双尺度 0.5m+1.0m" if multi_scale else "单尺度 0.5m"
        progress_cb(12.0, f"已读取 UTM 0.5m 切片 {rgb.shape[2]}×{rgb.shape[1]} px ({utm_crs})，开始 {ms_tag} 推理...")

    prob, bndry, infer_meta = infer_rgb_array(
        rgb,
        model_id=chosen_model,
        multi_scale=multi_scale,
        use_tta=use_tta,
        progress_cb=progress_cb,
    )

    ndsm_assisted = False
    if use_ndsm_assist:
        if progress_cb:
            progress_cb(76.0, "正在叠加 nDSM 高程辅助精滤（提升灰区厂房召回、抑制平地误检）...")
        prob, ndsm_assisted = _apply_ndsm_probability_assist(
            project_id=project_id,
            prob=prob,
            win_transform=win_transform,
            utm_crs=utm_crs,
            threshold=thr,
        )

    if progress_cb:
        progress_cb(78.0, "正在矢量化、屋顶假孔洞过滤与建筑直角规则化...")

    records = vectorize_and_regularize_mask(
        prob=prob,
        transform=win_transform,
        utm_crs=utm_crs,
        threshold=thr,
        bndry=bndry,
        use_boundary_split=use_boundary_split,
        min_area_m2=min_area_m2,
        fill_holes_max_m2=fill_holes_max_m2,
        allow_circles=allow_circles,
        simplify_tolerance=simplify_tolerance,
        parallel_threshold=parallel_threshold,
    )

    if progress_cb:
        progress_cb(88.0, f"识别到 {len(records)} 栋建筑，正在写入数据库...")

    db_save = SessionLocal()
    removed_count = 0
    try:
        if replace_existing:
            q = db_save.query(Building).filter(Building.project_id == project_id)
            if preserve_manual:
                q = q.filter(Building.edit_status == "ai_raw")
            if roi_bbox and len(roi_bbox) == 4:
                rminx, rminy, rmaxx, rmaxy = roi_bbox
                q = q.filter(
                    Building.maxx >= rminx,
                    Building.minx <= rmaxx,
                    Building.maxy >= rminy,
                    Building.miny <= rmaxy,
                )
            removed_count = q.delete(synchronize_session=False)

        floors_default = max(1, int(round(default_h / default_fh)))
        new_objs = [
            Building(
                project_id=project_id,
                footprint_geojson=rec["footprint"],
                minx=rec["bbox"][0],
                miny=rec["bbox"][1],
                maxx=rec["bbox"][2],
                maxy=rec["bbox"][3],
                base_height=0.0,
                height=default_h,
                floors=floors_default,
                floor_height=default_fh,
                height_source="default",
                confidence=rec["confidence"],
                area_m2=rec["area_m2"],
                edit_status="ai_raw",
                source_task_id=source_task_id,
                tile_key="tile_0",
                version=1,
            )
            for rec in records
        ]
        db_save.add_all(new_objs)
        db_save.commit()
    finally:
        db_save.close()

    tiles3d_result: dict[str, Any] | None = None
    if auto_bake_tiles3d and (len(records) > 0 or removed_count > 0):
        if progress_cb:
            progress_cb(93.0, "正在自动更新 3D Tiles 1.1 白模...")
        from app.services.tiles3d_service import bake_project_tiles3d

        tiles3d_result = bake_project_tiles3d(project_id=project_id, use_base_height=True)

    elapsed = time.perf_counter() - t_all
    mode_tags = [
        "0.5m+1.0m多尺度" if infer_meta.get("multi_scale") else "0.5m单尺度",
    ]
    if use_tta:
        mode_tags.append("TTA")
    if ndsm_assisted:
        mode_tags.append("nDSM辅助")
    mode_str = "/".join(mode_tags)
    return {
        "project_id": project_id,
        "model_id": chosen_model,
        "provider": infer_meta["provider"],
        "utm_crs": utm_crs,
        "window_px": [int(rgb.shape[2]), int(rgb.shape[1])],
        "num_tiles": infer_meta["num_tiles"],
        "multi_scale": infer_meta.get("multi_scale", False),
        "use_tta": use_tta,
        "fill_holes_max_m2": fill_holes_max_m2,
        "ndsm_assisted": ndsm_assisted,
        "threshold": thr,
        "use_boundary_split": use_boundary_split,
        "detected_count": len(records),
        "removed_count": removed_count,
        "infer_sec": infer_meta["infer_sec"],
        "total_sec": round(elapsed, 3),
        "tiles3d": tiles3d_result,
        "summary_message": f"AI 识别完成（{mode_str}）：新增 {len(records)} 栋建筑（{elapsed:.1f}s, {infer_meta['provider']}）",
    }
