#!/usr/bin/env python3
"""Step 0.1: Verify Python environment, key package versions, and Apple Silicon MPS."""

import platform
import sys
import time
import importlib


PACKAGES = [
    "torch",
    "torchvision",
    "segmentation_models_pytorch",
    "timm",
    "transformers",
    "huggingface_hub",
    "safetensors",
    "rasterio",
    "rio_cogeo",
    "pyproj",
    "shapely",
    "geopandas",
    "buildingregulariser",
    "PIL",
    "matplotlib",
    "numpy",
    "scipy",
    "psutil",
    "mapbox_earcut",
    "pygltflib",
    "onnxruntime",
]


def main():
    print("=" * 60)
    print("Python & System Info")
    print("=" * 60)
    print(f"Python:   {sys.version}")
    print(f"Platform: {platform.platform()}")
    print(f"Machine:  {platform.machine()}")

    print("\n" + "=" * 60)
    print("Installed Package Versions")
    print("=" * 60)
    for pkg in PACKAGES:
        try:
            mod = importlib.import_module(pkg)
            ver = getattr(mod, "__version__", "installed (no __version__)")
            print(f"  {pkg:30s} : {ver}")
        except Exception as e:
            print(f"  {pkg:30s} : FAILED ({e})")

    print("\n" + "=" * 60)
    print("PyTorch Apple Silicon MPS Verification")
    print("=" * 60)
    import torch

    mps_built = torch.backends.mps.is_built()
    mps_avail = torch.backends.mps.is_available()
    print(f"  MPS built:     {mps_built}")
    print(f"  MPS available: {mps_avail}")

    if mps_avail:
        device = torch.device("mps")
        # Basic matmul test
        a = torch.randn((1024, 1024), device=device, dtype=torch.float32)
        b = torch.randn((1024, 1024), device=device, dtype=torch.float32)
        torch.mps.synchronize()
        t0 = time.perf_counter()
        for _ in range(10):
            c = a @ b
        torch.mps.synchronize()
        dt = (time.perf_counter() - t0) / 10 * 1000
        print(f"  Matmul 1024x1024 fp32 avg: {dt:.2f} ms, mean={c.mean().item():.4f}, finite={torch.isfinite(c).all().item()}")

        # Conv2d sanity test (512x512 RGB)
        conv = torch.nn.Conv2d(3, 32, kernel_size=3, padding=1).to(device)
        x = torch.randn((1, 3, 512, 512), device=device)
        torch.mps.synchronize()
        t0 = time.perf_counter()
        with torch.no_grad():
            for _ in range(10):
                y = conv(x)
        torch.mps.synchronize()
        dt_conv = (time.perf_counter() - t0) / 10 * 1000
        print(f"  Conv2d (1,3,512,512)->32 avg: {dt_conv:.2f} ms, shape={tuple(y.shape)}, finite={torch.isfinite(y).all().item()}")

        # Clean up MPS cache
        del a, b, c, conv, x, y
        torch.mps.empty_cache()
        print("  MPS sanity check: PASSED")
    else:
        print("  MPS sanity check: UNAVAILABLE")


if __name__ == "__main__":
    main()
