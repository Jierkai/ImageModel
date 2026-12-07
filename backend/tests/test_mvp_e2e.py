from __future__ import annotations

import io
import json
import struct
import zipfile
from pathlib import Path

import morecantile
import numpy as np
import pyproj
import rasterio
from PIL import Image
from rasterio.transform import from_bounds
from shapely.geometry import Polygon, mapping
from shapely.ops import transform as shapely_transform

from app.services.ai_service import MODEL_SPECS, infer_rgb_array, resolve_model_weight_path, run_project_ai_inference
from app.services.height_service import compute_project_ndsm_heights
from app.services.tiles3d_service import bake_project_tiles3d


def _create_synthetic_rgb_geotiff(path: Path) -> Path:
    """Create a small 256x256 EPSG:4326 RGB GeoTIFF near Wanhua (121.04E, 37.68N)."""
    w, h = 256, 256
    left, bottom, right, top = 121.040, 37.680, 121.045, 37.684
    tf = from_bounds(left, bottom, right, top, w, h)
    arr = np.zeros((3, h, w), dtype=np.uint8)
    arr[0] = 80
    arr[1] = 140
    arr[2] = 100
    # Bright white rectangular roof in center
    arr[:, 80:176, 90:166] = 220

    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=h,
        width=w,
        count=3,
        dtype="uint8",
        crs="EPSG:4326",
        transform=tf,
    ) as dst:
        dst.write(arr)
    return path


def _utm_rect_to_4326(x0: float, y0: float, x1: float, y1: float, utm_epsg: str = "EPSG:32651") -> dict:
    tf = pyproj.Transformer.from_crs(utm_epsg, "EPSG:4326", always_xy=True).transform
    poly = shapely_transform(tf, Polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]))
    return mapping(poly)


def test_health_and_project_raster_cog_and_xyz_tile(client, tmp_path: Path):
    # 1. Health check
    resp = client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["default_ai_model"] == "hotosm/dinov3s-buildings"

    # 2. Create project
    p_resp = client.post("/api/projects", json={"name": "测试园区", "description": "单测项目", "default_height": 9.0})
    assert p_resp.status_code == 201
    project = p_resp.json()
    pid = project["id"]

    # 3. Bind synthetic GeoTIFF + synchronous COG conversion
    tif_path = _create_synthetic_rgb_geotiff(tmp_path / "sample_rgb.tif")
    r_resp = client.post(
        f"/api/projects/{pid}/rasters/local",
        json={
            "file_path": str(tif_path),
            "asset_type": "satellite",
            "convert_to_cog": True,
            "sync": True,
        },
    )
    assert r_resp.status_code == 200
    raster = r_resp.json()["raster"]
    rid = raster["id"]
    assert raster["status"] == "ready"
    assert raster["cog_path"] is not None
    assert Path(raster["cog_path"]).exists()
    assert raster["width"] == 256 and raster["height"] == 256

    # 4. Inspect COG info endpoint
    info_resp = client.get(f"/api/rasters/{rid}/info")
    assert info_resp.status_code == 200
    assert info_resp.json()["using_cog"] is True

    # 5. Fetch real intersecting XYZ tile PNG
    tms = morecantile.tms.get("WebMercatorQuad")
    tile = tms.tile(121.0425, 37.682, 16)
    tile_resp = client.get(f"/api/rasters/{rid}/tiles/{tile.z}/{tile.x}/{tile.y}.png")
    assert tile_resp.status_code == 200
    assert tile_resp.headers["content-type"] == "image/png"
    img = Image.open(io.BytesIO(tile_resp.content))
    assert img.size == (256, 256)
    rgba = np.array(img)
    assert rgba[..., 3].max() == 255  # non-empty intersecting tile!

    # 6. Fetch out-of-bounds XYZ tile -> transparent PNG without error
    oob_tile = tms.tile(0.0, 0.0, 16)
    oob_resp = client.get(f"/api/rasters/{rid}/tiles/{oob_tile.z}/{oob_tile.x}/{oob_tile.y}.png")
    assert oob_resp.status_code == 200
    oob_rgba = np.array(Image.open(io.BytesIO(oob_resp.content)))
    assert oob_rgba[..., 3].max() == 0


def test_ndsm_height_assignment_all_three_branches(client, tmp_path: Path):
    """Test DSM - DEM (nDSM) height assignment covering all 3 critical branches:
    1. Inside DSM & DEM coverage (with mismatched DEM grid aligned via WarpedVRT) -> P80 height + exterior DEM base_height + height_source='ndsm'
    2. Outside DSM/DEM coverage (or insufficient valid pixels < 30%) -> fallback default_height + height_source='default'
    3. Manually edited building (height_source='manual') -> protected and NOT overwritten!
    """
    p_resp = client.post("/api/projects", json={"name": "nDSM测试", "default_height": 9.5})
    assert p_resp.status_code == 201
    pid = p_resp.json()["id"]

    # Build synthetic DSM (0.5m/px, 200x200 -> 100m x 100m in EPSG:32651)
    x0, y0 = 328000.0, 4172000.0
    x1, y1 = x0 + 100.0, y0 + 100.0

    dsm = np.full((200, 200), 50.0, dtype=np.float32)
    # Building 1 footprint in UTM: [x0+20, y0+20] to [x0+40, y0+40] -> 20m x 20m
    # Row 0 is y1 (top), row 200 is y0 (bottom): y0+20..y0+40 corresponds to rows 120..160, cols 40..80
    dsm[120:160, 40:80] = 68.0  # 18.0m above ground (50.0m)
    # Add a small rooftop AC unit spike on 10% of pixels to verify P80 suppresses outliers
    dsm[125:130, 45:55] = 74.0

    # Building 2 footprint in UTM: [x0+60, y0+20] to [x0+80, y0+40] -> mostly NoData (<30% valid!)
    dsm[120:160, 120:160] = -9999.0
    dsm[130:136, 130:136] = 65.0  # tiny valid patch (< 5% of interior)

    dsm_path = tmp_path / "dsm_utm.tif"
    with rasterio.open(
        dsm_path,
        "w",
        driver="GTiff",
        height=200,
        width=200,
        count=1,
        dtype="float32",
        crs="EPSG:32651",
        transform=from_bounds(x0, y0, x1, y1, 200, 200),
        nodata=-9999.0,
    ) as dst:
        dst.write(dsm, 1)

    # Build DEM at DIFFERENT resolution (1.0m/px, 100x100) to explicitly test WarpedVRT virtual alignment!
    dem = np.full((100, 100), 50.0, dtype=np.float32)
    # Slightly lower ground (48.5m) right outside Building 1 so exterior DEM minimum is 48.5m
    dem[58:62, 18:22] = 48.5
    dem_path = tmp_path / "dem_utm_1m.tif"
    with rasterio.open(
        dem_path,
        "w",
        driver="GTiff",
        height=100,
        width=100,
        count=1,
        dtype="float32",
        crs="EPSG:32651",
        transform=from_bounds(x0, y0, x1, y1, 100, 100),
        nodata=-9999.0,
    ) as dst:
        dst.write(dem, 1)

    # Register DSM & DEM
    r1 = client.post(
        f"/api/projects/{pid}/rasters/local",
        json={"file_path": str(dsm_path), "asset_type": "dsm", "convert_to_cog": False},
    )
    r2 = client.post(
        f"/api/projects/{pid}/rasters/local",
        json={"file_path": str(dem_path), "asset_type": "dem", "convert_to_cog": False},
    )
    assert r1.status_code == 200 and r2.status_code == 200

    # Create 4 test buildings:
    # B1: inside DSM/DEM coverage -> should get ~18.0m, base_height ~48.5-50.0m, height_source='ndsm'
    b1 = client.post(
        "/api/buildings?rebake=false",
        json={
            "project_id": pid,
            "footprint": _utm_rect_to_4326(x0 + 20, y0 + 20, x0 + 40, y0 + 40),
            "height": 9.0,
            "height_source": "default",
        },
    ).json()

    # B2: inside DSM/DEM bounds, but <30% valid pixels -> should fallback to default_height (9.5m)
    b2 = client.post(
        "/api/buildings?rebake=false",
        json={
            "project_id": pid,
            "footprint": _utm_rect_to_4326(x0 + 60, y0 + 20, x0 + 80, y0 + 40),
            "height": 15.0,
            "height_source": "default",
        },
    ).json()

    # B3: completely OUTSIDE DSM/DEM coverage -> should fallback to default_height (9.5m)
    b3 = client.post(
        "/api/buildings?rebake=false",
        json={
            "project_id": pid,
            "footprint": _utm_rect_to_4326(x0 + 300, y0 + 300, x0 + 320, y0 + 320),
            "height": 15.0,
            "height_source": "default",
        },
    ).json()

    # B4: inside coverage, BUT manually edited -> MUST be protected when overwrite_manual=False!
    b4 = client.post(
        "/api/buildings?rebake=false",
        json={
            "project_id": pid,
            "footprint": _utm_rect_to_4326(x0 + 20, y0 + 20, x0 + 40, y0 + 40),
            "height": 27.5,
            "height_source": "manual",
        },
    ).json()

    res = compute_project_ndsm_heights(
        project_id=pid,
        default_height=9.5,
        inward_buffer_m=-0.8,
        min_valid_ratio=0.30,
        percentile=80.0,
        overwrite_manual=False,
        auto_bake_tiles3d=False,
    )
    assert res["updated_ndsm"] == 1
    assert res["fallback_default"] == 2
    assert res["skipped_manual"] == 1

    b1_after = client.get(f"/api/buildings/{b1['id']}").json()
    b2_after = client.get(f"/api/buildings/{b2['id']}").json()
    b3_after = client.get(f"/api/buildings/{b3['id']}").json()
    b4_after = client.get(f"/api/buildings/{b4['id']}").json()

    # Verify Branch 1 (P80 suppresses the 74m spike so height is ~18.0m, base_height picks up exterior 48.5m)
    assert b1_after["height_source"] == "ndsm"
    assert 17.5 <= b1_after["height"] <= 18.6
    assert 48.0 <= b1_after["base_height"] <= 50.0

    # Verify Branch 2 (low validity & out-of-coverage fallback to default 9.5m)
    assert b2_after["height_source"] == "default"
    assert b2_after["height"] == 9.5
    assert b3_after["height_source"] == "default"
    assert b3_after["height"] == 9.5

    # Verify Branch 3 (manual protection)
    assert b4_after["height_source"] == "manual"
    assert b4_after["height"] == 27.5


def test_building_crud_split_merge_regularize_and_batch_height(client):
    pid = client.post("/api/projects", json={"name": "精修算子测试"}).json()["id"]

    # Create a 40m x 20m building in UTM -> EPSG:4326
    x0, y0 = 328000.0, 4172000.0
    b_resp = client.post(
        "/api/buildings?rebake=false",
        json={
            "project_id": pid,
            "footprint": _utm_rect_to_4326(x0, y0, x0 + 40.0, y0 + 20.0),
            "height": 12.0,
            "height_source": "default",
        },
    )
    assert b_resp.status_code == 201
    b = b_resp.json()
    assert 780.0 <= b["area_m2"] <= 820.0

    # 1. Split down the middle (x = x0 + 20)
    tf = pyproj.Transformer.from_crs("EPSG:32651", "EPSG:4326", always_xy=True).transform
    p_start = tf(x0 + 20.0, y0 - 5.0)
    p_end = tf(x0 + 20.0, y0 + 25.0)
    split_resp = client.post(
        f"/api/buildings/{b['id']}/split?rebake=false",
        json={"line": {"type": "LineString", "coordinates": [list(p_start), list(p_end)]}},
    )
    assert split_resp.status_code == 200
    pieces = split_resp.json()
    assert len(pieces) == 2
    assert all(380.0 <= p["area_m2"] <= 420.0 for p in pieces)

    # 2. Merge the 2 split pieces back into 1
    merge_resp = client.post(
        "/api/buildings/merge?rebake=false",
        json={"project_id": pid, "building_ids": [pieces[0]["id"], pieces[1]["id"]]},
    )
    assert merge_resp.status_code == 200
    merged = merge_resp.json()
    assert 780.0 <= merged["area_m2"] <= 820.0

    # 3. Create a jagged building and regularize it
    jagged_utm = Polygon([
        (x0 + 60, y0), (x0 + 70, y0 + 0.6), (x0 + 80, y0 - 0.3),
        (x0 + 80.4, y0 + 10), (x0 + 79.7, y0 + 20), (x0 + 60.2, y0 + 19.6), (x0 + 60, y0),
    ])
    jagged_4326 = mapping(shapely_transform(tf, jagged_utm))
    b_jag = client.post(
        "/api/buildings?rebake=false",
        json={"project_id": pid, "footprint": jagged_4326, "height": 9.0, "height_source": "default"},
    ).json()

    reg_resp = client.post(
        "/api/buildings/regularize?rebake=false",
        json={"project_id": pid, "building_ids": [b_jag["id"]]},
    )
    assert reg_resp.status_code == 200
    reg_b = reg_resp.json()[0]
    assert reg_b["edit_status"] == "edited"
    assert reg_b["area_m2"] > 350.0

    # 4. Batch height adjustment on default-source buildings (+3m)
    bh_resp = client.post(
        "/api/buildings/batch-height?rebake=false",
        json={
            "project_id": pid,
            "filter_height_source": "default",
            "mode": "delta",
            "value": 3.0,
            "mark_manual": True,
        },
    )
    assert bh_resp.status_code == 200
    assert bh_resp.json()["updated_count"] == 2
    b_jag_after = client.get(f"/api/buildings/{b_jag['id']}").json()
    assert b_jag_after["height"] == 12.0
    assert b_jag_after["height_source"] == "manual"


def test_tiles3d_with_courtyard_hole_metadata_and_zip_export(client):
    """Test 3D Tiles 1.1 generation (including a courtyard building with an interior hole),
    GLB binary & EXT_structural_metadata read-back, and offline ZIP & GeoJSON exports.
    """
    pid = client.post("/api/projects", json={"name": "3DTiles测试"}).json()["id"]
    tf = pyproj.Transformer.from_crs("EPSG:32651", "EPSG:4326", always_xy=True).transform
    x0, y0 = 328000.0, 4172000.0

    # Courtyard building with interior hole!
    outer = [(x0, y0), (x0 + 40, y0), (x0 + 40, y0 + 40), (x0, y0 + 40), (x0, y0)]
    hole = [(x0 + 12, y0 + 12), (x0 + 28, y0 + 12), (x0 + 28, y0 + 28), (x0 + 12, y0 + 28), (x0 + 12, y0 + 12)]
    courtyard_4326 = mapping(shapely_transform(tf, Polygon(outer, [hole])))

    b1 = client.post(
        "/api/buildings?rebake=false",
        json={"project_id": pid, "footprint": courtyard_4326, "height": 21.0, "base_height": 5.0, "height_source": "ndsm"},
    ).json()
    b2 = client.post(
        "/api/buildings?rebake=false",
        json={"project_id": pid, "footprint": _utm_rect_to_4326(x0 + 60, y0, x0 + 80, y0 + 25), "height": 12.0, "height_source": "default"},
    ).json()

    bake_res = bake_project_tiles3d(project_id=pid, use_base_height=True)
    assert bake_res["tileset_ready"] is True
    assert bake_res["building_count"] == 2
    assert bake_res["buildings_with_holes"] == 1

    # Verify HTTP serving of tileset.json & tile_0.glb
    ts_resp = client.get(f"/api/exports/projects/{pid}/tiles3d/tileset.json")
    assert ts_resp.status_code == 200
    ts = ts_resp.json()
    assert ts["asset"]["version"] == "1.1"
    assert len(ts["root"]["transform"]) == 16
    assert ts["root"]["content"]["uri"] == "tile_0.glb"

    glb_resp = client.get(f"/api/exports/projects/{pid}/tiles3d/tile_0.glb")
    assert glb_resp.status_code == 200
    raw = glb_resp.content
    magic, version, total_len = struct.unpack_from("<III", raw, 0)
    assert magic == 0x46546C67 and version == 2 and total_len == len(raw)

    json_len, _ = struct.unpack_from("<II", raw, 12)
    gltf_json = json.loads(raw[20 : 20 + json_len].decode("utf-8"))
    bin_offset = 20 + json_len
    bin_len, _ = struct.unpack_from("<II", raw, bin_offset)
    bin_data = raw[bin_offset + 8 : bin_offset + 8 + bin_len]

    # Verify PBR materials and extensions
    assert set(["EXT_mesh_features", "EXT_structural_metadata"]).issubset(set(gltf_json["extensionsUsed"]))
    mat_names = [m["name"] for m in gltf_json["materials"]]
    assert mat_names == ["white_model_roof", "white_model_facade"]

    # Round-trip decode EXT_structural_metadata property table
    bvs = gltf_json["bufferViews"]
    pt = gltf_json["extensions"]["EXT_structural_metadata"]["propertyTables"][0]
    assert pt["count"] == 2
    props = pt["properties"]
    bids = np.frombuffer(bin_data, dtype=np.int32, count=2, offset=bvs[props["building_id"]["values"]]["byteOffset"])
    heights = np.frombuffer(bin_data, dtype=np.float32, count=2, offset=bvs[props["height"]["values"]]["byteOffset"])
    offsets = np.frombuffer(bin_data, dtype=np.uint32, count=3, offset=bvs[props["height_source"]["stringOffsets"]]["byteOffset"])
    hs_bv = bvs[props["height_source"]["values"]]
    hs_raw = bin_data[hs_bv["byteOffset"] : hs_bv["byteOffset"] + hs_bv["byteLength"]]
    sources = [hs_raw[offsets[i] : offsets[i + 1]].decode("utf-8") for i in range(2)]

    assert list(bids) == [b1["id"], b2["id"]]
    assert np.allclose(heights, [21.0, 12.0], atol=1e-3)
    assert sources == ["ndsm", "default"]

    # Verify offline ZIP export
    zip_resp = client.get(f"/api/exports/projects/{pid}/3dtiles.zip")
    assert zip_resp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as zf:
        names = set(zf.namelist())
        assert "tileset.json" in names
        assert "tile_0.glb" in names

    # Verify GeoJSON export
    gj_resp = client.get(f"/api/exports/projects/{pid}/buildings.geojson")
    assert gj_resp.status_code == 200
    fc = gj_resp.json()
    assert fc["type"] == "FeatureCollection"
    assert len(fc["features"]) == 2


def test_ai_service_real_dinov3s_inference(client, tmp_path: Path):
    """End-to-end verification of hotosm/dinov3s-buildings (CoreML NeuralNetwork safeguard)
    reusing local Step 0 cached weights on a real crop from verification_output/roi1_rgb.tif.
    """
    model_id = "hotosm/dinov3s-buildings"
    weight_path = resolve_model_weight_path(model_id)
    assert weight_path.exists()

    roi1_path = Path("/Volumes/Warehouse/Project/imageModel/verification_output/roi1_rgb.tif")
    assert roi1_path.exists(), "Expected Step 0 roi1_rgb.tif to exist for real AI inference test"

    # Extract a fast 384x384 sub-crop (only 4 overlapping 256x256 tiles -> runs in ~0.5s!)
    crop_tif = tmp_path / "mini_roi1.tif"
    with rasterio.open(roi1_path) as src:
        win = rasterio.windows.Window(200, 200, 384, 384)
        arr = src.read(window=win)
        win_tf = src.window_transform(win)
        with rasterio.open(
            crop_tif,
            "w",
            driver="GTiff",
            height=384,
            width=384,
            count=3,
            dtype="uint8",
            crs=src.crs,
            transform=win_tf,
        ) as dst:
            dst.write(arr)

    # 1. Verify raw array inference returns non-degenerate mask + boundary channels
    prob, bndry, meta = infer_rgb_array(arr, model_id=model_id)
    assert prob.shape == (384, 384)
    assert bndry is not None and bndry.shape == (384, 384)
    assert float(prob.max()) > 0.7  # real buildings present in roi1!
    assert float(prob.min()) < 0.2
    assert meta["provider"] in ("CoreML_NN_ALL", "CPU_6T")

    # 2. Full DB + vectorize + regularize + 3D Tiles bake pipeline via run_project_ai_inference
    pid = client.post("/api/projects", json={"name": "AI推理端到端测试"}).json()["id"]
    client.post(
        f"/api/projects/{pid}/rasters/local",
        json={"file_path": str(crop_tif), "asset_type": "satellite", "convert_to_cog": False},
    )
    res = run_project_ai_inference(
        project_id=pid,
        model_id=model_id,
        threshold=MODEL_SPECS[model_id]["default_threshold"],
        use_boundary_split=True,
        min_area_m2=20.0,
        auto_bake_tiles3d=True,
    )
    assert res["detected_count"] > 0
    assert res["tiles3d"] is not None and res["tiles3d"]["tileset_ready"] is True

    fc = client.get(f"/api/projects/{pid}/buildings/geojson").json()
    assert len(fc["features"]) == res["detected_count"]


def test_industrial_multiscale_hole_fill_and_ndsm_assist(client, tmp_path: Path):
    """Verify Upgrade 1:
    - fill_small_polygon_holes fills small roof skylight holes (<60m2) while keeping large courtyards (>=60m2).
    - multi_scale=True runs both 0.5m and 1.0m passes.
    - use_ndsm_assist=True rescues gray-zone elevated roofs and suppresses flat ground false positives.
    """
    from app.services.ai_service import _apply_ndsm_probability_assist, fill_small_polygon_holes

    # 1. Roof hole filtering unit check
    outer = [(0, 0), (50, 0), (50, 50), (0, 50), (0, 0)]
    small_skylight = [(5, 5), (10, 5), (10, 10), (5, 10), (5, 5)]  # 25 m2 (< 60 -> should fill)
    big_courtyard = [(20, 20), (35, 20), (35, 35), (20, 35), (20, 20)]  # 225 m2 (>= 60 -> keep!)
    poly = Polygon(outer, [small_skylight, big_courtyard])
    cleaned = fill_small_polygon_holes(poly, max_hole_area_m2=60.0)
    assert len(cleaned.interiors) == 1
    assert abs(Polygon(cleaned.interiors[0]).area - 225.0) < 1e-6

    # 2. Multi-scale inference check on real mini crop
    roi1_path = Path("/Volumes/Warehouse/Project/imageModel/verification_output/roi1_rgb.tif")
    with rasterio.open(roi1_path) as src:
        win = rasterio.windows.Window(200, 200, 384, 384)
        arr = src.read(window=win)
        win_tf = src.window_transform(win)
        utm_crs = src.crs.to_string()

    prob_ms, bndry_ms, meta_ms = infer_rgb_array(arr, model_id="hotosm/dinov3s-buildings", multi_scale=True)
    assert meta_ms["multi_scale"] is True
    assert meta_ms["num_tiles"] >= 5  # 4 tiles @ 0.5m + 1 tile @ 1.0m
    assert prob_ms.shape == (384, 384) and bndry_ms is not None

    # 3. nDSM assist check: synthetic nDSM where left half is elevated (12m), right half is flat (0.3m)
    ndsm_tif = tmp_path / "synth_ndsm.tif"
    ndsm_data = np.full((384, 384), 0.3, dtype=np.float32)
    ndsm_data[:, :192] = 12.0
    with rasterio.open(
        ndsm_tif,
        "w",
        driver="GTiff",
        height=384,
        width=384,
        count=1,
        dtype="float32",
        crs=utm_crs,
        transform=win_tf,
        nodata=-9999.0,
    ) as dst:
        dst.write(ndsm_data, 1)

    pid = client.post("/api/projects", json={"name": "nDSM辅助精滤测试"}).json()["id"]
    client.post(
        f"/api/projects/{pid}/rasters/local",
        json={"file_path": str(ndsm_tif), "asset_type": "ndsm", "convert_to_cog": False},
    )

    test_prob = np.full((384, 384), 0.32, dtype=np.float32)  # gray zone below 0.4371
    test_prob[:, 250:] = 0.60  # flat concrete false positive on right
    refined, applied = _apply_ndsm_probability_assist(pid, test_prob, win_tf, utm_crs, threshold=0.4371)
    assert applied is True
    assert float(refined[100, 100]) > 0.50  # elevated gray zone boosted above threshold!
    assert float(refined[100, 300]) < 0.35  # flat ground false positive suppressed below threshold!


def test_sam2_interactive_click_and_cache_hit(client):
    """Verify Upgrade 2: SAM 2.1 Hiera Small click-to-segment on real wanhua.tif floating-roof tanks,
    including viewport embedding LRU cache hit (<200ms) on second click.
    """
    wanhua_path = Path("/Volumes/Warehouse/Project/imageModel/wanhua.tif")
    assert wanhua_path.exists()

    st = client.get("/api/sam/status")
    assert st.status_code == 200
    st_json = st.json()
    assert st_json["available"] is True
    assert st_json["cached_locally"] is True

    pid = client.post("/api/projects", json={"name": "SAM2魔棒测试"}).json()["id"]
    client.post(
        f"/api/projects/{pid}/rasters/local",
        json={"file_path": str(wanhua_path), "asset_type": "satellite", "convert_to_cog": False},
    )

    # Convert our verified open floating-roof tank pixel centers in roi2 UTM back to EPSG:4326
    with rasterio.open(wanhua_path) as src:
        utm_crs = "EPSG:32651"
        utm_tf, _, _ = rasterio.warp.calculate_default_transform(
            src.crs, utm_crs, src.width, src.height, *src.bounds, resolution=(0.5, 0.5)
        )
    tf_to_4326 = pyproj.Transformer.from_crs(utm_crs, "EPSG:4326", always_xy=True)
    # Two adjacent open floating-roof tanks in Wanhua tank farm (x=8700+620, y=4000+420) & (x=8700+880, y=4000+420)
    t1_lng, t1_lat = tf_to_4326.transform(*(utm_tf @ (8700 + 620, 4000 + 420)))
    t2_lng, t2_lat = tf_to_4326.transform(*(utm_tf @ (8700 + 880, 4000 + 420)))

    # Click 1: computes 512m x 512m viewport embedding
    r1 = client.post(
        "/api/sam/predict",
        json={
            "project_id": pid,
            "points": [{"lng": t1_lng, "lat": t1_lat, "label": 1}],
            "regularize": True,
            "allow_circles": True,
        },
    )
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["footprint"]["type"] == "Polygon"
    assert d1["raw_footprint"]["type"] == "Polygon"
    assert d1["area_m2"] > 1000.0  # large storage tank (~3000 m2)
    assert d1["iou_score"] > 0.70
    assert len(d1["crop_bbox_4326"]) == 4

    # Click 2: adjacent tank inside same cached 512m x 512m crop -> MUST hit embedding cache!
    r2 = client.post(
        "/api/sam/predict",
        json={
            "project_id": pid,
            "points": [{"lng": t2_lng, "lat": t2_lat, "label": 1}],
            "regularize": True,
            "allow_circles": True,
        },
    )
    assert r2.status_code == 200, r2.text
    d2 = r2.json()
    assert d2["cache_hit"] is True
    assert d2["encoder_ms"] == 0.0
    assert d2["decoder_ms"] < 500.0
    assert d2["area_m2"] > 2000.0
    assert d2["iou_score"] > 0.75


def test_recognition_records_delete_and_clear_with_disk_cleanup(client, tmp_path: Path):
    """Verify:
    1. Buildings produced by AI inference are linked to source_task_id.
    2. GET /recognition-records returns live counts & real disk usage stats.
    3. DELETE /recognition-records/{task_id} deletes only that run's buildings and rebakes 3D Tiles.
    4. DELETE /projects/{pid}/buildings?scope=ai_only preserves manual buildings.
    5. DELETE /projects/{pid}/buildings?scope=all&clear_records=true cleans tile_0.glb, tileset.json, and ZIP on disk.
    """
    from app.core.database import SessionLocal
    from app.core.storage import get_storage
    from app.models.orm import Building, TaskJob

    pid = client.post("/api/projects", json={"name": "识别记录与清空测试"}).json()["id"]
    x0, y0 = 328000.0, 4172000.0

    # Create 2 synthetic AI task records + linked buildings, plus 1 manual building
    t1_id = "task-run-001"
    t2_id = "task-run-002"
    db = SessionLocal()
    try:
        db.add_all(
            [
                TaskJob(
                    id=t1_id,
                    project_id=pid,
                    task_type="ai_infer",
                    status="succeeded",
                    progress=100.0,
                    message="Run 1 done",
                    params_json={"model_id": "hotosm/dinov3s-buildings", "multi_scale": True, "roi_bbox": [121.01, 37.68, 121.02, 37.69]},
                    result_json={"detected_count": 2, "multi_scale": True, "total_sec": 3.2},
                ),
                TaskJob(
                    id=t2_id,
                    project_id=pid,
                    task_type="ai_infer",
                    status="succeeded",
                    progress=100.0,
                    message="Run 2 done",
                    params_json={"model_id": "hotosm/dinov3s-buildings", "multi_scale": False},
                    result_json={"detected_count": 1, "multi_scale": False, "total_sec": 1.8},
                ),
            ]
        )
        for idx, (tid, dx) in enumerate([(t1_id, 0), (t1_id, 40), (t2_id, 80)]):
            fp = _utm_rect_to_4326(x0 + dx, y0, x0 + dx + 20, y0 + 20)
            coords = fp["coordinates"][0]
            xs = [c[0] for c in coords]
            ys = [c[1] for c in coords]
            db.add(
                Building(
                    project_id=pid,
                    footprint_geojson=fp,
                    minx=min(xs),
                    miny=min(ys),
                    maxx=max(xs),
                    maxy=max(ys),
                    base_height=0.0,
                    height=12.0,
                    floors=4,
                    floor_height=3.0,
                    height_source="default",
                    confidence=0.9,
                    area_m2=400.0,
                    edit_status="ai_raw",
                    source_task_id=tid,
                )
            )
        db.commit()
    finally:
        db.close()

    # Add 1 manual building (untracked source_task_id=None, edit_status='edited')
    manual_b = client.post(
        "/api/buildings?rebake=false",
        json={"project_id": pid, "footprint": _utm_rect_to_4326(x0 + 130, y0, x0 + 150, y0 + 20), "height": 18.0},
    ).json()
    assert manual_b["edit_status"] == "edited"

    # Bake 3D Tiles and create ZIP so disk files exist
    bake_project_tiles3d(project_id=pid)
    zip_resp = client.get(f"/api/exports/projects/{pid}/3dtiles.zip")
    assert zip_resp.status_code == 200
    storage = get_storage()
    assert storage.get_path(f"tiles3d/project_{pid}/tile_0.glb").exists()
    assert storage.get_path(f"exports/project_{pid}_3dtiles.zip").exists()

    # 1. List recognition records & disk stats
    rec_resp = client.get(f"/api/projects/{pid}/recognition-records")
    assert rec_resp.status_code == 200
    rec_data = rec_resp.json()
    assert len(rec_data["records"]) == 2
    by_id = {r["id"]: r for r in rec_data["records"]}
    assert by_id[t1_id]["current_building_count"] == 2
    assert by_id[t2_id]["current_building_count"] == 1
    assert rec_data["storage"]["total_buildings"] == 4
    assert rec_data["storage"]["untracked_buildings"] == 1
    assert rec_data["storage"]["tiles3d_size_mb"] >= 0.0

    # 2. Delete only Run 1's results
    del1 = client.delete(f"/api/projects/{pid}/recognition-records/{t1_id}")
    assert del1.status_code == 200
    d1 = del1.json()
    assert d1["deleted_buildings"] == 2
    assert d1["remaining_buildings"] == 2
    assert d1["tiles3d_ready"] is True
    # Stale export ZIP should be removed automatically
    assert not storage.get_path(f"exports/project_{pid}_3dtiles.zip").exists()

    # 3. Clear ai_only -> removes Run 2's 1 AI building, keeps manual building!
    clr_ai = client.delete(f"/api/projects/{pid}/buildings?scope=ai_only")
    assert clr_ai.status_code == 200
    c_ai = clr_ai.json()
    assert c_ai["deleted_buildings"] == 1
    assert c_ai["remaining_buildings"] == 1
    assert c_ai["tiles3d_ready"] is True

    # 4. Clear all + clear_records=true -> 0 buildings, tileset.json & tile_0.glb deleted on disk!
    clr_all = client.delete(f"/api/projects/{pid}/buildings?scope=all&clear_records=true")
    assert clr_all.status_code == 200
    c_all = clr_all.json()
    assert c_all["deleted_buildings"] == 1
    assert c_all["deleted_records"] == 1
    assert c_all["remaining_buildings"] == 0
    assert c_all["tiles3d_ready"] is False
    assert c_all["storage"]["tiles3d_size_mb"] == 0.0
    assert not storage.get_path(f"tiles3d/project_{pid}/tile_0.glb").exists()
    assert not storage.get_path(f"tiles3d/project_{pid}/tileset.json").exists()
