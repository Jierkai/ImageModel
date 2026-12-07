#!/usr/bin/env python3
"""Step 0.3a: Inspect and download open-source building extraction models from Hugging Face
into verification_output/hf_cache so subsequent inference runs offline inside sandbox.
"""

import json
import os
import sys
import time
from pathlib import Path

CACHE_DIR = Path("/Volumes/Warehouse/Project/imageModel/verification_output/hf_cache")
CACHE_DIR.mkdir(parents=True, exist_ok=True)
os.environ["HF_HOME"] = str(CACHE_DIR)
os.environ["HUGGINGFACE_HUB_CACHE"] = str(CACHE_DIR / "hub")

from huggingface_hub import HfApi, snapshot_download


CANDIDATES = [
    "giswqs/whu-building-unetplusplus-efficientnet-b4",
    "hotosm/dinov3s-buildings",
    "geobase/building-footprint-segmentation",
    "harshinde/spacenet-models",
    "giswqs/geoai",
]


def select_endpoint():
    """Check if direct Hugging Face works fast; otherwise fall back to hf-mirror.com."""
    if os.environ.get("HF_ENDPOINT"):
        print(f"Using preset HF_ENDPOINT={os.environ['HF_ENDPOINT']}")
        return os.environ["HF_ENDPOINT"]

    for ep in ["https://huggingface.co", "https://hf-mirror.com"]:
        try:
            api = HfApi(endpoint=ep)
            t0 = time.perf_counter()
            info = api.model_info("giswqs/whu-building-unetplusplus-efficientnet-b4", timeout=10)
            dt = time.perf_counter() - t0
            print(f"Endpoint {ep} reachable ({dt:.2f}s), repo id={info.id}")
            os.environ["HF_ENDPOINT"] = ep
            return ep
        except Exception as e:
            print(f"Endpoint {ep} failed: {e}")
    raise RuntimeError("Neither huggingface.co nor hf-mirror.com is reachable")


def inspect_repo(api: HfApi, repo_id: str) -> dict:
    res = {"repo_id": repo_id}
    try:
        info = api.model_info(repo_id, files_metadata=True)
        res["exists"] = True
        res["gated"] = bool(getattr(info, "gated", False))
        res["private"] = bool(getattr(info, "private", False))
        res["pipeline_tag"] = getattr(info, "pipeline_tag", None)
        res["library_name"] = getattr(info, "library_name", None)
        res["tags"] = getattr(info, "tags", [])
        files = []
        total_bytes = 0
        for s in info.siblings or []:
            sz = s.size or 0
            total_bytes += sz
            files.append({"name": s.rfilename, "size_mb": round(sz / (1024 * 1024), 2)})
        res["files"] = files
        res["total_size_mb"] = round(total_bytes / (1024 * 1024), 2)
    except Exception as e:
        res["exists"] = False
        res["error"] = str(e)
    return res


def main():
    endpoint = select_endpoint()
    api = HfApi(endpoint=endpoint)

    report = {"endpoint": endpoint, "inspected": {}, "downloaded": {}}

    print("\n" + "=" * 60)
    print("Inspecting candidate Hugging Face repositories")
    print("=" * 60)
    for repo_id in CANDIDATES:
        info = inspect_repo(api, repo_id)
        report["inspected"][repo_id] = info
        print(f"\n[{repo_id}]")
        if not info.get("exists"):
            print(f"  ERROR: {info.get('error')}")
            continue
        print(f"  gated={info['gated']} library={info['library_name']} total={info['total_size_mb']} MB")
        for f in info["files"][:25]:
            print(f"    - {f['name']} ({f['size_mb']} MB)")
        if len(info["files"]) > 25:
            print(f"    ... ({len(info['files']) - 25} more files)")

    # Also search giswqs building models in case there are other WHU/building models
    print("\n" + "=" * 60)
    print("Searching additional giswqs/hotosm building models")
    print("=" * 60)
    extra_models = []
    for author in ["giswqs", "hotosm"]:
        try:
            for m in api.list_models(author=author, search="building", limit=10):
                extra_models.append({"id": m.id, "gated": getattr(m, "gated", False), "downloads": getattr(m, "downloads", 0)})
                print(f"  {m.id} (gated={getattr(m, 'gated', False)}, downloads={getattr(m, 'downloads', 0)})")
        except Exception as e:
            print(f"  Search {author} failed: {e}")
    report["extra_search"] = extra_models

    # Download Model A: giswqs/whu-building-unetplusplus-efficientnet-b4
    to_download = []
    for repo_id in [
        "giswqs/whu-building-unetplusplus-efficientnet-b4",
        "hotosm/dinov3s-buildings",
        "geobase/building-footprint-segmentation",
    ]:
        info = report["inspected"].get(repo_id, {})
        if info.get("exists") and not info.get("gated"):
            # Only auto-download if <= 1500 MB
            if info.get("total_size_mb", 0) <= 1500:
                to_download.append(repo_id)
            else:
                print(f"Skipping full snapshot of {repo_id} (too large: {info['total_size_mb']} MB)")

    # If hotosm/dinov3s-buildings is gated or missing, also consider harshinde/spacenet-models
    hotosm_ok = "hotosm/dinov3s-buildings" in to_download
    if not hotosm_ok:
        sp = report["inspected"].get("harshinde/spacenet-models", {})
        if sp.get("exists") and not sp.get("gated") and sp.get("total_size_mb", 0) <= 1500:
            to_download.append("harshinde/spacenet-models")

    print("\n" + "=" * 60)
    print(f"Downloading models: {to_download}")
    print("=" * 60)
    for repo_id in to_download:
        t0 = time.perf_counter()
        local_dir = CACHE_DIR / "models" / repo_id.replace("/", "__")
        try:
            path = snapshot_download(
                repo_id=repo_id,
                local_dir=str(local_dir),
                endpoint=endpoint,
                ignore_patterns=["*.mp4", "*.gif", "*.zip"],
            )
            dt = time.perf_counter() - t0
            print(f"  Downloaded {repo_id} -> {path} ({dt:.2f}s)")
            report["downloaded"][repo_id] = {"local_dir": str(local_dir), "elapsed_sec": round(dt, 2), "status": "ok"}
        except Exception as e:
            print(f"  Download failed for {repo_id}: {e}")
            report["downloaded"][repo_id] = {"status": "failed", "error": str(e)}

    out_json = Path("/Volumes/Warehouse/Project/imageModel/verification_output/hf_models_manifest.json")
    out_json.write_text(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"\nSaved manifest: {out_json}")


if __name__ == "__main__":
    main()
