#!/usr/bin/env python3
"""Verify numerical parity and speed of hotosm/dinov3s-buildings across ONNX Runtime
execution providers (CPU thread counts vs CoreML NeuralNetwork/MLProgram/CPUAndGPU).
"""

import time
from pathlib import Path
import numpy as np
import onnxruntime as ort
import rasterio

MODEL_B_ONNX = Path("/Volumes/Warehouse/Project/imageModel/verification_output/hf_cache/models/hotosm__dinov3s-buildings/model.onnx")
ROI1_RGB = Path("/Volumes/Warehouse/Project/imageModel/verification_output/roi1_rgb.tif")

MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)[:, None, None]
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)[:, None, None]


def main():
    with rasterio.open(ROI1_RGB) as src:
        arr = src.read()[:, 300:556, 300:556]  # 256x256 real building crop
    inp = ((arr.astype(np.float32) / 255.0) - MEAN) / STD
    inp = inp[None]  # (1, 3, 256, 256)

    # 1. CPU reference + thread tuning
    ref_out = None
    for n_threads in [0, 4, 6, 8, 10]:
        so = ort.SessionOptions()
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        if n_threads > 0:
            so.intra_op_num_threads = n_threads
        sess = ort.InferenceSession(str(MODEL_B_ONNX), sess_options=so, providers=["CPUExecutionProvider"])
        out = sess.run(None, {"image": inp})[0]
        if ref_out is None:
            ref_out = out
        t0 = time.perf_counter()
        for _ in range(5):
            out = sess.run(None, {"image": inp})[0]
        ms = (time.perf_counter() - t0) / 5 * 1000.0
        sig0 = 1.0 / (1.0 + np.exp(-np.clip(out[0, 0], -50, 50)))
        diff = float(np.max(np.abs(out - ref_out)))
        print(f"CPU (threads={n_threads:2d}): {ms:6.2f} ms/tile | ch0_mean={sig0.mean():.4f} >0.4371={(sig0>0.4371).mean()*100:.1f}% | max_diff={diff:.6f}")

    # 2. CoreML options parity check
    coreml_configs = [
        ("CoreML_NN_ALL", {"ModelFormat": "NeuralNetwork", "MLComputeUnits": "ALL"}),
        ("CoreML_NN_CPUAndGPU", {"ModelFormat": "NeuralNetwork", "MLComputeUnits": "CPUAndGPU"}),
        ("CoreML_MLProg_CPUAndGPU", {"ModelFormat": "MLProgram", "MLComputeUnits": "CPUAndGPU"}),
        ("CoreML_MLProg_CPUOnly", {"ModelFormat": "MLProgram", "MLComputeUnits": "CPUOnly"}),
    ]
    for name, opts in coreml_configs:
        try:
            so = ort.SessionOptions()
            so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            t0 = time.perf_counter()
            sess = ort.InferenceSession(
                str(MODEL_B_ONNX),
                sess_options=so,
                providers=[("CoreMLExecutionProvider", opts), "CPUExecutionProvider"],
            )
            load_s = time.perf_counter() - t0
            out = sess.run(None, {"image": inp})[0]
            t1 = time.perf_counter()
            for _ in range(5):
                out = sess.run(None, {"image": inp})[0]
            ms = (time.perf_counter() - t1) / 5 * 1000.0
            sig0 = 1.0 / (1.0 + np.exp(-np.clip(out[0, 0], -50, 50)))
            diff = float(np.max(np.abs(out - ref_out)))
            mean_diff = float(np.mean(np.abs(out - ref_out)))
            print(f"{name:24s}: load={load_s:5.2f}s | {ms:6.2f} ms/tile | ch0_mean={sig0.mean():.4f} >0.4371={(sig0>0.4371).mean()*100:.1f}% | max_diff={diff:.4f} mean_diff={mean_diff:.4f}")
        except Exception as e:
            print(f"{name:24s}: FAILED ({e})")


if __name__ == "__main__":
    main()
