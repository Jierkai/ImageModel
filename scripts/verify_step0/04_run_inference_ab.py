#!/usr/bin/env python3
"""Step 0.3: Run sliding-window inference A/B benchmark on Apple Silicon M4.
- Model A: giswqs/whu-building-unetplusplus-efficientnet-b4 (PyTorch MPS, 512x512 stride 384)
- Model B: hotosm/dinov3s-buildings (ONNX Runtime CoreML + CPU benchmark, 256x256 stride 192)
Outputs georeferenced RGB and probability GeoTIFFs (EPSG:32651 @ 0.5m/px) + benchmark JSON.
"""

import gc
import json
import math
import os
import resource
import time
from pathlib import Path

import numpy as np
import onnxruntime as ort
import psutil
import rasterio
from rasterio.enums import Resampling
from rasterio.vrt import WarpedVRT
from rasterio.windows import Window
import segmentation_models_pytorch as smp
import torch


TIF_PATH = Path("/Volumes/Warehouse/Project/imageModel/wanhua.tif")
OUT_DIR = Path("/Volumes/Warehouse/Project/imageModel/verification_output")
MODELS_DIR = OUT_DIR / "hf_cache" / "models"

MODEL_A_PTH = MODELS_DIR / "giswqs__whu-building-unetplusplus-efficientnet-b4" / "model.pth"
MODEL_B_ONNX = MODELS_DIR / "hotosm__dinov3s-buildings" / "model.onnx"

# Selected ROIs in EPSG:32651 @ 0.5m/px pixel coordinates (x, y, w, h)
ROIS = {
    "roi1": {
        "label": "Mixed Industrial Workshops + Dense Town & Apartment Residential",
        "x": 7500, "y": 11100, "w": 1536, "h": 1536,
    },
    "roi2": {
        "label": "Wanhua Chemical Park Storage Tanks + Process Units",
        "x": 8200, "y": 4000, "w": 1536, "h": 1536,
    },
    "roi3_highrise": {
        "label": "Dense High-Rise Residential Community (Bonus Diagnostic)",
        "x": 4100, "y": 9200, "w": 1536, "h": 1536,
    },
}

IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)[:, None, None]
IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)[:, None, None]


def get_rss_mb() -> float:
    return psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)


def get_peak_rss_mb() -> float:
    # macOS ru_maxrss is in bytes
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024)


def make_blend_window(size: int) -> np.ndarray:
    """2D raised cosine window (clipped >= 0.05) for seamless overlap blending."""
    ramp = np.hanning(size + 2)[1:-1].astype(np.float32)
    w2d = np.outer(ramp, ramp)
    return np.clip(w2d, 0.05, 1.0)


def compute_grid(h: int, w: int, tile: int, stride: int):
    ys = list(range(0, max(1, h - tile + 1), stride))
    if ys[-1] + tile < h:
        ys.append(h - tile)
    xs = list(range(0, max(1, w - tile + 1), stride))
    if xs[-1] + tile < w:
        xs.append(w - tile)
    return [(y, x) for y in ys for x in xs]


def extract_rois():
    meta = json.loads((OUT_DIR / "wanhua_metadata.json").read_text())
    utm = meta["utm_32651_0p5m"]
    utm_transform = rasterio.Affine(*utm["transform"])
    roi_data = {}

    with rasterio.open(TIF_PATH) as src:
        with WarpedVRT(
            src,
            crs="EPSG:32651",
            transform=utm_transform,
            width=utm["width"],
            height=utm["height"],
            resampling=Resampling.bilinear,
        ) as vrt:
            for name, cfg in ROIS.items():
                win = Window(cfg["x"], cfg["y"], cfg["w"], cfg["h"])
                arr = vrt.read(window=win)  # (3, H, W) uint8
                win_transform = vrt.window_transform(win)
                out_tif = OUT_DIR / f"{name}_rgb.tif"
                with rasterio.open(
                    out_tif,
                    "w",
                    driver="GTiff",
                    height=cfg["h"],
                    width=cfg["w"],
                    count=3,
                    dtype="uint8",
                    crs="EPSG:32651",
                    transform=win_transform,
                    compress="DEFLATE",
                ) as dst:
                    dst.write(arr)
                roi_data[name] = {
                    "array": arr,
                    "transform": win_transform,
                    "rgb_path": str(out_tif),
                }
                print(f"Extracted {name}: shape={arr.shape} -> {out_tif}")

    return roi_data, utm


def save_prob_tif(path: Path, arr: np.ndarray, transform: rasterio.Affine):
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=arr.shape[0],
        width=arr.shape[1],
        count=1,
        dtype="float32",
        crs="EPSG:32651",
        transform=transform,
        compress="DEFLATE",
    ) as dst:
        dst.write(arr.astype(np.float32), 1)


def run_model_a_mps(roi_data: dict, utm: dict) -> dict:
    print("\n" + "=" * 60)
    print("Model A: giswqs/whu-building-unetplusplus-efficientnet-b4")
    print("=" * 60)

    if not torch.backends.mps.is_available():
        raise RuntimeError("Apple Silicon MPS is not available in this execution environment")
    device = torch.device("mps")
    print(f"Device: {device}")

    rss_before = get_rss_mb()
    t0 = time.perf_counter()
    model = smp.UnetPlusPlus(
        encoder_name="efficientnet-b4",
        encoder_weights=None,
        in_channels=3,
        classes=2,
    )
    sd = torch.load(MODEL_A_PTH, map_location="cpu", weights_only=False)
    model.load_state_dict(sd)
    model.to(device)
    model.eval()
    if device.type == "mps":
        torch.mps.synchronize()
    load_sec = time.perf_counter() - t0
    print(f"Model load time: {load_sec:.3f}s (RSS={get_rss_mb():.1f} MB)")

    tile_size = 512
    stride = 384
    batch_size = 4
    blend = make_blend_window(tile_size)

    # Warmup
    with torch.no_grad():
        dummy = torch.zeros((batch_size, 3, tile_size, tile_size), device=device, dtype=torch.float32)
        _ = model(dummy)
        if device.type == "mps":
            torch.mps.synchronize()
    del dummy

    # Single tile benchmark (batch=1)
    with torch.no_grad():
        x1 = torch.randn((1, 3, tile_size, tile_size), device=device, dtype=torch.float32)
        if device.type == "mps":
            torch.mps.synchronize()
        t0 = time.perf_counter()
        for _ in range(5):
            _ = model(x1)
        if device.type == "mps":
            torch.mps.synchronize()
        single_tile_b1_ms = (time.perf_counter() - t0) / 5 * 1000.0
    del x1
    print(f"Single tile (batch=1, 512x512) latency: {single_tile_b1_ms:.2f} ms")

    results = {
        "model_id": "giswqs/whu-building-unetplusplus-efficientnet-b4",
        "device": str(device),
        "tile_size": tile_size,
        "stride": stride,
        "batch_size": batch_size,
        "normalization": "ImageNet (mean=[0.485,0.456,0.406], std=[0.229,0.224,0.225])",
        "load_sec": round(load_sec, 3),
        "single_tile_b1_ms": round(single_tile_b1_ms, 2),
        "rois": {},
    }

    total_tiles_run = 0
    total_infer_sec = 0.0
    peak_rss = get_rss_mb()

    for name, item in roi_data.items():
        arr = item["array"]  # (3, H, W)
        _, h, w = arr.shape
        coords = compute_grid(h, w, tile_size, stride)
        acc = np.zeros((h, w), dtype=np.float32)
        wsum = np.zeros((h, w), dtype=np.float32)

        t0 = time.perf_counter()
        with torch.no_grad():
            for i in range(0, len(coords), batch_size):
                batch_coords = coords[i : i + batch_size]
                imgs = []
                for y, x in batch_coords:
                    patch = arr[:, y : y + tile_size, x : x + tile_size].astype(np.float32) / 255.0
                    patch = (patch - IMAGENET_MEAN) / IMAGENET_STD
                    imgs.append(patch)
                inp = torch.from_numpy(np.stack(imgs, axis=0)).to(device)
                logits = model(inp)
                probs = torch.softmax(logits, dim=1)[:, 1].cpu().numpy()
                for (y, x), p in zip(batch_coords, probs):
                    acc[y : y + tile_size, x : x + tile_size] += p * blend
                    wsum[y : y + tile_size, x : x + tile_size] += blend
                peak_rss = max(peak_rss, get_rss_mb())
        if device.type == "mps":
            torch.mps.synchronize()
            torch.mps.empty_cache()
        dt = time.perf_counter() - t0

        prob = acc / np.maximum(wsum, 1e-6)
        prob_path = OUT_DIR / f"prob_modelA_{name}.tif"
        save_prob_tif(prob_path, prob, item["transform"])

        total_tiles_run += len(coords)
        total_infer_sec += dt
        stats = {
            "num_tiles": len(coords),
            "elapsed_sec": round(dt, 3),
            "ms_per_tile_batched": round(dt / len(coords) * 1000.0, 2),
            "prob_min": round(float(prob.min()), 4),
            "prob_max": round(float(prob.max()), 4),
            "prob_mean": round(float(prob.mean()), 4),
            "pct_gt_0p5": round(float((prob > 0.5).mean() * 100.0), 2),
            "prob_path": str(prob_path),
        }
        results["rois"][name] = stats
        print(f"  {name}: {len(coords)} tiles in {dt:.3f}s ({stats['ms_per_tile_batched']} ms/tile) | "
              f"prob=[{stats['prob_min']}, {stats['prob_max']}] mean={stats['prob_mean']} >0.5={stats['pct_gt_0p5']}%")

    avg_ms_per_tile = (total_infer_sec / total_tiles_run) * 1000.0
    full_tiles = len(compute_grid(utm["height"], utm["width"], tile_size, stride))
    full_est_sec = full_tiles * (avg_ms_per_tile / 1000.0)
    results["avg_ms_per_tile_batched"] = round(avg_ms_per_tile, 2)
    results["full_scene_utm_tiles"] = full_tiles
    results["full_scene_est_sec"] = round(full_est_sec, 1)
    results["full_scene_est_min"] = round(full_est_sec / 60.0, 2)
    results["rss_before_mb"] = round(rss_before, 1)
    results["peak_rss_mb"] = round(peak_rss, 1)
    print(f"Full scene ({utm['width']}x{utm['height']} @ 0.5m/px): {full_tiles} tiles -> est {full_est_sec:.1f}s ({full_est_sec/60:.2f} min)")

    del model, sd
    gc.collect()
    if device.type == "mps":
        torch.mps.empty_cache()
    return results


def run_model_b_onnx(roi_data: dict, utm: dict) -> dict:
    print("\n" + "=" * 60)
    print("Model B: hotosm/dinov3s-buildings (ONNX Runtime)")
    print("=" * 60)

    tile_size = 256
    stride = 192
    blend = make_blend_window(tile_size)

    # Benchmark CPU FP32 reference vs CoreML NeuralNetwork (with strict numerical parity check!)
    # Note: CoreML MLProgram silently corrupts DINOv3s logits (verified in 04b_debug_modelb_providers.py).
    sample_arr = roi_data["roi1"]["array"][:, 300:556, 300:556]
    sample_inp = (((sample_arr.astype(np.float32) / 255.0) - IMAGENET_MEAN) / IMAGENET_STD)[None]

    provider_bench = {}
    cpu_ref_out = None
    for prov_name, prov_list, n_threads in [
        ("CPU_6T", ["CPUExecutionProvider"], 6),
        ("CoreML_NN_ALL", [("CoreMLExecutionProvider", {"ModelFormat": "NeuralNetwork", "MLComputeUnits": "ALL"}), "CPUExecutionProvider"], 0),
        ("CoreML_NN_CPUAndGPU", [("CoreMLExecutionProvider", {"ModelFormat": "NeuralNetwork", "MLComputeUnits": "CPUAndGPU"}), "CPUExecutionProvider"], 0),
    ]:
        try:
            t0 = time.perf_counter()
            sess_opt = ort.SessionOptions()
            sess_opt.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            if n_threads > 0:
                sess_opt.intra_op_num_threads = n_threads
            sess = ort.InferenceSession(str(MODEL_B_ONNX), sess_options=sess_opt, providers=prov_list)
            load_s = time.perf_counter() - t0
            out0 = sess.run(None, {"image": sample_inp})[0]
            if cpu_ref_out is None:
                cpu_ref_out = out0
            t1 = time.perf_counter()
            for _ in range(5):
                out = sess.run(None, {"image": sample_inp})[0]
            per_tile_ms = (time.perf_counter() - t1) / 5 * 1000.0
            finite = bool(np.isfinite(out).all())
            mean_diff = float(np.mean(np.abs(out - cpu_ref_out))) if finite else float("inf")
            parity_ok = finite and mean_diff < 0.02
            provider_bench[prov_name] = {
                "active_providers": sess.get_providers(),
                "load_sec": round(load_s, 3),
                "single_tile_ms": round(per_tile_ms, 2),
                "finite": finite,
                "mean_abs_diff_vs_cpu": round(mean_diff, 5),
                "parity_ok": parity_ok,
            }
            print(f"  Provider [{prov_name:19s}]: load={load_s:.2f}s, single_tile={per_tile_ms:.2f} ms, "
                  f"mean_diff={mean_diff:.5f}, parity_ok={parity_ok}")
            del sess
            gc.collect()
        except Exception as e:
            provider_bench[prov_name] = {"error": str(e)}
            print(f"  Provider [{prov_name}] failed: {e}")

    # Pick fastest parity-verified provider
    best_prov = "CPU_6T"
    chosen_providers = ["CPUExecutionProvider"]
    chosen_threads = 6
    for cand_name, cand_provs in [
        ("CoreML_NN_ALL", [("CoreMLExecutionProvider", {"ModelFormat": "NeuralNetwork", "MLComputeUnits": "ALL"}), "CPUExecutionProvider"]),
        ("CoreML_NN_CPUAndGPU", [("CoreMLExecutionProvider", {"ModelFormat": "NeuralNetwork", "MLComputeUnits": "CPUAndGPU"}), "CPUExecutionProvider"]),
    ]:
        info = provider_bench.get(cand_name, {})
        if info.get("parity_ok") and info["single_tile_ms"] < provider_bench[best_prov]["single_tile_ms"]:
            best_prov = cand_name
            chosen_providers = cand_provs
            chosen_threads = 0

    print(f"Selected fastest parity-verified provider for ROI inference: {best_prov}")
    rss_before = get_rss_mb()
    t0 = time.perf_counter()
    sess_opt = ort.SessionOptions()
    sess_opt.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    if chosen_threads > 0:
        sess_opt.intra_op_num_threads = chosen_threads
    sess = ort.InferenceSession(str(MODEL_B_ONNX), sess_options=sess_opt, providers=chosen_providers)
    load_sec = time.perf_counter() - t0
    # Warmup
    _ = sess.run(None, {"image": sample_inp})

    results = {
        "model_id": "hotosm/dinov3s-buildings",
        "format": "model.onnx (self-contained DINOv3 ViT-S/16 + UperNet, 3-ch output: mask/boundary/distance)",
        "selected_provider": best_prov,
        "provider_benchmark": provider_bench,
        "tile_size": tile_size,
        "stride": stride,
        "batch_size": 1,
        "default_threshold": 0.4371,
        "normalization": "ImageNet (mean=[0.485,0.456,0.406], std=[0.229,0.224,0.225])",
        "load_sec": round(load_sec, 3),
        "single_tile_b1_ms": provider_bench[best_prov]["single_tile_ms"],
        "rois": {},
    }

    total_tiles_run = 0
    total_infer_sec = 0.0
    peak_rss = get_rss_mb()

    for name, item in roi_data.items():
        arr = item["array"]
        _, h, w = arr.shape
        coords = compute_grid(h, w, tile_size, stride)
        acc_mask = np.zeros((h, w), dtype=np.float32)
        acc_bndry = np.zeros((h, w), dtype=np.float32)
        wsum = np.zeros((h, w), dtype=np.float32)

        t0 = time.perf_counter()
        for y, x in coords:
            patch = arr[:, y : y + tile_size, x : x + tile_size].astype(np.float32) / 255.0
            patch = (patch - IMAGENET_MEAN) / IMAGENET_STD
            logits = sess.run(None, {"image": patch[None]})[0][0]  # (3, 256, 256)
            sig = 1.0 / (1.0 + np.exp(-np.clip(logits, -50.0, 50.0)))
            acc_mask[y : y + tile_size, x : x + tile_size] += sig[0] * blend
            acc_bndry[y : y + tile_size, x : x + tile_size] += sig[1] * blend
            wsum[y : y + tile_size, x : x + tile_size] += blend
            peak_rss = max(peak_rss, get_rss_mb())
        dt = time.perf_counter() - t0

        prob = acc_mask / np.maximum(wsum, 1e-6)
        bndry = acc_bndry / np.maximum(wsum, 1e-6)
        prob_path = OUT_DIR / f"prob_modelB_{name}.tif"
        bndry_path = OUT_DIR / f"bndry_modelB_{name}.tif"
        save_prob_tif(prob_path, prob, item["transform"])
        save_prob_tif(bndry_path, bndry, item["transform"])

        total_tiles_run += len(coords)
        total_infer_sec += dt
        stats = {
            "num_tiles": len(coords),
            "elapsed_sec": round(dt, 3),
            "ms_per_tile": round(dt / len(coords) * 1000.0, 2),
            "prob_min": round(float(prob.min()), 4),
            "prob_max": round(float(prob.max()), 4),
            "prob_mean": round(float(prob.mean()), 4),
            "pct_gt_0p4371": round(float((prob > 0.4371).mean() * 100.0), 2),
            "pct_gt_0p5": round(float((prob > 0.5).mean() * 100.0), 2),
            "prob_path": str(prob_path),
            "bndry_path": str(bndry_path),
        }
        results["rois"][name] = stats
        print(f"  {name}: {len(coords)} tiles in {dt:.3f}s ({stats['ms_per_tile']} ms/tile) | "
              f"prob=[{stats['prob_min']}, {stats['prob_max']}] mean={stats['prob_mean']} "
              f">0.4371={stats['pct_gt_0p4371']}% >0.5={stats['pct_gt_0p5']}%")

    avg_ms_per_tile = (total_infer_sec / total_tiles_run) * 1000.0
    full_tiles = len(compute_grid(utm["height"], utm["width"], tile_size, stride))
    full_est_sec = full_tiles * (avg_ms_per_tile / 1000.0)
    results["avg_ms_per_tile"] = round(avg_ms_per_tile, 2)
    results["full_scene_utm_tiles"] = full_tiles
    results["full_scene_est_sec"] = round(full_est_sec, 1)
    results["full_scene_est_min"] = round(full_est_sec / 60.0, 2)
    results["rss_before_mb"] = round(rss_before, 1)
    results["peak_rss_mb"] = round(peak_rss, 1)
    print(f"Full scene ({utm['width']}x{utm['height']} @ 0.5m/px): {full_tiles} tiles -> est {full_est_sec:.1f}s ({full_est_sec/60:.2f} min)")

    del sess
    gc.collect()
    return results


def main():
    roi_data, utm = extract_rois()
    res_a = run_model_a_mps(roi_data, utm)
    res_b = run_model_b_onnx(roi_data, utm)

    summary = {
        "rois": ROIS,
        "utm_scene_shape": {"width": utm["width"], "height": utm["height"]},
        "process_peak_rss_mb": round(get_peak_rss_mb(), 1),
        "model_a": res_a,
        "model_b": res_b,
    }
    out_json = OUT_DIR / "inference_ab_benchmark.json"
    out_json.write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"\nSaved AB benchmark report: {out_json}")
    print(f"Overall process peak RSS: {summary['process_peak_rss_mb']} MB")


if __name__ == "__main__":
    main()
