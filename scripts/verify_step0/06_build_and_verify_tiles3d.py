#!/usr/bin/env python3
"""Step 0.5: Minimal PoC for Cesium 3D Tiles 1.1 with watertight hole-aware extrusion,
local ENU + root transform matrix, white-model PBR materials, and
EXT_mesh_features + EXT_structural_metadata (building_id, height, height_source).
Includes full read-back structural & numerical validation of tile_0.glb and tileset.json.
"""

import json
import math
import struct
import time
from pathlib import Path

import geopandas as gpd
import mapbox_earcut as earcut
import numpy as np
import pygltflib
import pyproj
from shapely.geometry import Polygon, MultiPolygon
from shapely.geometry.polygon import orient


IN_GEOJSON = Path("/Volumes/Warehouse/Project/imageModel/verification_output/buildings_roi1.geojson")
OUT_DIR = Path("/Volumes/Warehouse/Project/imageModel/verification_output/tiles3d_poc")
OUT_DIR.mkdir(parents=True, exist_ok=True)


def compute_enu_to_ecef_matrix(lon_deg: float, lat_deg: float, h_m: float = 0.0):
    """Return 4x4 ENU->ECEF matrix (row-major numpy) + origin ECEF + basis vectors (E, N, U)."""
    tf = pyproj.Transformer.from_crs("EPSG:4979", "EPSG:4978", always_xy=True)
    x0, y0, z0 = tf.transform(lon_deg, lat_deg, h_m)
    origin = np.array([x0, y0, z0], dtype=np.float64)

    lon = math.radians(lon_deg)
    lat = math.radians(lat_deg)

    east = np.array([-math.sin(lon), math.cos(lon), 0.0], dtype=np.float64)
    north = np.array(
        [-math.sin(lat) * math.cos(lon), -math.sin(lat) * math.sin(lon), math.cos(lat)],
        dtype=np.float64,
    )
    up = np.array(
        [math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat)],
        dtype=np.float64,
    )

    mat = np.eye(4, dtype=np.float64)
    mat[:3, 0] = east
    mat[:3, 1] = north
    mat[:3, 2] = up
    mat[:3, 3] = origin
    return mat, origin, east, north, up, tf


def lonlat_to_enu(coords, origin, east, north, up, tf):
    """Convert iterable of (lon, lat) -> Nx2 array of (e, n) meters in local ENU."""
    lons = [c[0] for c in coords]
    lats = [c[1] for c in coords]
    hs = [0.0] * len(lons)
    xs, ys, zs = tf.transform(lons, lats, hs)
    pts = np.column_stack([xs, ys, zs]) - origin[None, :]
    e = pts @ east
    n = pts @ north
    return np.column_stack([e, n])


def clean_ring_2d(ring_xy: np.ndarray, tol: float = 1e-4) -> np.ndarray:
    """Remove closing duplicate vertex and consecutive near-duplicate vertices."""
    if len(ring_xy) >= 2 and np.linalg.norm(ring_xy[0] - ring_xy[-1]) < tol:
        ring_xy = ring_xy[:-1]
    cleaned = []
    for p in ring_xy:
        if not cleaned or np.linalg.norm(p - cleaned[-1]) >= tol:
            cleaned.append(p)
    if len(cleaned) >= 2 and np.linalg.norm(cleaned[0] - cleaned[-1]) < tol:
        cleaned.pop()
    return np.array(cleaned, dtype=np.float64)


def extrude_building_to_gltf_arrays(
    poly_4326: Polygon,
    feature_idx: int,
    base_h: float,
    height: float,
    origin, east, north, up, tf,
):
    """Extrude a Polygon (with optional interior holes) into watertight glTF Y-up geometry.
    glTF Y-up convention for 3D Tiles 1.1: (x_gltf, y_gltf, z_gltf) = (e, u, -n).
    Returns separate (positions, normals, feature_ids, indices) for:
      - roof_and_bottom (horizontal caps)
      - walls (vertical facades)
    so roof & facade can have distinct white-model PBR materials.
    """
    poly_oriented = orient(poly_4326, sign=1.0)  # exterior CCW, holes CW

    ext_en = clean_ring_2d(lonlat_to_enu(poly_oriented.exterior.coords, origin, east, north, up, tf))
    if len(ext_en) < 3:
        return None

    holes_en = []
    for hole in poly_oriented.interiors:
        h_en = clean_ring_2d(lonlat_to_enu(hole.coords, origin, east, north, up, tf))
        if len(h_en) >= 3:
            holes_en.append(h_en)

    # Assemble flattened rings for mapbox-earcut
    all_rings = [ext_en] + holes_en
    verts_2d = np.vstack(all_rings)
    ring_ends = np.cumsum([len(r) for r in all_rings]).astype(np.uint32)
    tri_idx = earcut.triangulate_float64(verts_2d, ring_ends)
    if len(tri_idx) == 0:
        return None
    tris = tri_idx.reshape(-1, 3)

    # Compute triangle orientation on the exact float32 coordinates written to GLB
    # and discard degenerate zero-area sliver triangles introduced by earcut/float32 rounding.
    v32 = verts_2d.astype(np.float32)
    p0 = v32[tris[:, 0]]
    p1 = v32[tris[:, 1]]
    p2 = v32[tris[:, 2]]
    signed_area2 = (
        (p1[:, 0] - p0[:, 0]).astype(np.float64) * (p2[:, 1] - p0[:, 1]).astype(np.float64)
        - (p1[:, 1] - p0[:, 1]).astype(np.float64) * (p2[:, 0] - p0[:, 0]).astype(np.float64)
    )
    non_degen = np.abs(signed_area2) > 1e-5
    tris = tris[non_degen]
    signed_area2 = signed_area2[non_degen]
    if len(tris) == 0:
        return None
    flip = signed_area2 < 0
    if np.any(flip):
        tris[flip] = tris[flip][:, [0, 2, 1]]

    n_v = len(verts_2d)
    top_u = base_h + height
    bot_u = base_h

    # --- Caps (Roof + Watertight Bottom) ---
    roof_pos = np.column_stack([verts_2d[:, 0], np.full(n_v, top_u), -verts_2d[:, 1]]).astype(np.float32)
    roof_nrm = np.tile(np.array([0.0, 1.0, 0.0], dtype=np.float32), (n_v, 1))
    roof_tris = tris.astype(np.uint32)

    bot_pos = np.column_stack([verts_2d[:, 0], np.full(n_v, bot_u), -verts_2d[:, 1]]).astype(np.float32)
    bot_nrm = np.tile(np.array([0.0, -1.0, 0.0], dtype=np.float32), (n_v, 1))
    bot_tris = (tris[:, [0, 2, 1]] + n_v).astype(np.uint32)  # reversed winding -> -Y normal

    cap_pos = np.vstack([roof_pos, bot_pos])
    cap_nrm = np.vstack([roof_nrm, bot_nrm])
    cap_fid = np.full(len(cap_pos), float(feature_idx), dtype=np.float32)
    cap_idx = np.vstack([roof_tris, bot_tris]).reshape(-1)

    # --- Walls (Exterior CCW + Interior Holes CW) ---
    w_pos_list = []
    w_nrm_list = []
    w_idx_list = []
    v_cursor = 0

    for ring in all_rings:
        m = len(ring)
        for i in range(m):
            a = ring[i]
            b = ring[(i + 1) % m]
            de = b[0] - a[0]
            dn = b[1] - a[1]
            length = math.hypot(de, dn)
            if length < 1e-6:
                continue
            # Outward normal in ENU: (dn, -de)/L -> in glTF (e, u, -n): (dn/L, 0, de/L)
            nx = dn / length
            nz = de / length
            quad_pos = np.array([
                [a[0], bot_u, -a[1]],
                [b[0], bot_u, -b[1]],
                [b[0], top_u, -b[1]],
                [a[0], top_u, -a[1]],
            ], dtype=np.float32)
            quad_nrm = np.tile(np.array([nx, 0.0, nz], dtype=np.float32), (4, 1))
            quad_idx = np.array([
                v_cursor + 0, v_cursor + 1, v_cursor + 2,
                v_cursor + 0, v_cursor + 2, v_cursor + 3,
            ], dtype=np.uint32)
            w_pos_list.append(quad_pos)
            w_nrm_list.append(quad_nrm)
            w_idx_list.append(quad_idx)
            v_cursor += 4

    wall_pos = np.vstack(w_pos_list)
    wall_nrm = np.vstack(w_nrm_list)
    wall_fid = np.full(len(wall_pos), float(feature_idx), dtype=np.float32)
    wall_idx = np.concatenate(w_idx_list)

    return {
        "cap": (cap_pos, cap_nrm, cap_fid, cap_idx),
        "wall": (wall_pos, wall_nrm, wall_fid, wall_idx),
        "enu_bbox": (
            float(verts_2d[:, 0].min()), float(verts_2d[:, 1].min()), bot_u,
            float(verts_2d[:, 0].max()), float(verts_2d[:, 1].max()), top_u,
        ),
        "has_hole": len(holes_en) > 0,
    }


def pad4(b: bytes) -> bytes:
    rem = len(b) % 4
    return b if rem == 0 else b + b"\x00" * (4 - rem)


def build_tiles3d_poc():
    t0 = time.perf_counter()
    gdf = gpd.read_file(IN_GEOJSON)
    print(f"Loaded {len(gdf)} buildings from {IN_GEOJSON}")

    # Compute geographic center as ENU origin
    bounds = gdf.total_bounds  # minx, miny, maxx, maxy
    lon0 = float((bounds[0] + bounds[2]) / 2.0)
    lat0 = float((bounds[1] + bounds[3]) / 2.0)
    mat_enu_to_ecef, origin, east, north, up, tf = compute_enu_to_ecef_matrix(lon0, lat0, 0.0)

    cap_pos_all, cap_nrm_all, cap_fid_all, cap_idx_all = [], [], [], []
    wall_pos_all, wall_nrm_all, wall_fid_all, wall_idx_all = [], [], [], []
    cap_v_offset = 0
    wall_v_offset = 0

    meta_building_ids = []
    meta_heights = []
    meta_height_sources = []
    meta_areas = []

    enu_min = np.array([np.inf, np.inf, np.inf], dtype=np.float64)
    enu_max = np.array([-np.inf, -np.inf, -np.inf], dtype=np.float64)
    extruded_with_holes = 0

    for _, row in gdf.iterrows():
        geom = row.geometry
        if isinstance(geom, MultiPolygon):
            geom = max(geom.geoms, key=lambda g: g.area)
        if not isinstance(geom, Polygon):
            continue

        fidx = len(meta_building_ids)
        bid = int(row.get("building_id", fidx + 1))
        height = float(row.get("height", 12.0))
        h_source = str(row.get("height_source", "default"))
        area_m2 = float(row.get("area_m2", 0.0))

        res = extrude_building_to_gltf_arrays(
            geom, fidx, base_h=0.0, height=height,
            origin=origin, east=east, north=north, up=up, tf=tf,
        )
        if res is None:
            continue

        c_pos, c_nrm, c_fid, c_idx = res["cap"]
        w_pos, w_nrm, w_fid, w_idx = res["wall"]

        cap_pos_all.append(c_pos)
        cap_nrm_all.append(c_nrm)
        cap_fid_all.append(c_fid)
        cap_idx_all.append(c_idx + cap_v_offset)
        cap_v_offset += len(c_pos)

        wall_pos_all.append(w_pos)
        wall_nrm_all.append(w_nrm)
        wall_fid_all.append(w_fid)
        wall_idx_all.append(w_idx + wall_v_offset)
        wall_v_offset += len(w_pos)

        bb = res["enu_bbox"]
        enu_min = np.minimum(enu_min, [bb[0], bb[1], bb[2]])
        enu_max = np.maximum(enu_max, [bb[3], bb[4], bb[5]])
        if res["has_hole"]:
            extruded_with_holes += 1

        meta_building_ids.append(bid)
        meta_heights.append(height)
        meta_height_sources.append(h_source)
        meta_areas.append(area_m2)

    n_features = len(meta_building_ids)
    print(f"Extruded {n_features} buildings ({extruded_with_holes} with interior holes)")

    # Concatenate geometry arrays
    cap_pos = np.vstack(cap_pos_all).astype(np.float32)
    cap_nrm = np.vstack(cap_nrm_all).astype(np.float32)
    cap_fid = np.concatenate(cap_fid_all).astype(np.float32)
    cap_idx = np.concatenate(cap_idx_all).astype(np.uint32)

    wall_pos = np.vstack(wall_pos_all).astype(np.float32)
    wall_nrm = np.vstack(wall_nrm_all).astype(np.float32)
    wall_fid = np.concatenate(wall_fid_all).astype(np.float32)
    wall_idx = np.concatenate(wall_idx_all).astype(np.uint32)

    # Assemble binary buffer with 4-byte alignment for every bufferView
    blob = bytearray()
    buffer_views = []
    accessors = []

    def add_bv(raw_bytes: bytes, target=None) -> int:
        # Ensure 4-byte alignment
        while len(blob) % 4 != 0:
            blob.append(0)
        offset = len(blob)
        blob.extend(raw_bytes)
        bv = pygltflib.BufferView(
            buffer=0,
            byteOffset=offset,
            byteLength=len(raw_bytes),
            target=target,
        )
        idx = len(buffer_views)
        buffer_views.append(bv)
        return idx

    def add_accessor(arr: np.ndarray, comp_type: int, acc_type: str, target: int, include_minmax: bool = False) -> int:
        bv_idx = add_bv(arr.tobytes(), target=target)
        kwargs = {
            "bufferView": bv_idx,
            "componentType": comp_type,
            "count": int(len(arr)),
            "type": acc_type,
        }
        if include_minmax:
            if arr.ndim == 1:
                kwargs["min"] = [float(arr.min())]
                kwargs["max"] = [float(arr.max())]
            else:
                kwargs["min"] = [float(x) for x in arr.min(axis=0)]
                kwargs["max"] = [float(x) for x in arr.max(axis=0)]
        acc = pygltflib.Accessor(**kwargs)
        idx = len(accessors)
        accessors.append(acc)
        return idx

    # Geometry accessors: Primitive 0 (Roofs/Caps), Primitive 1 (Walls)
    cap_pos_acc = add_accessor(cap_pos, pygltflib.FLOAT, pygltflib.VEC3, pygltflib.ARRAY_BUFFER, include_minmax=True)
    cap_nrm_acc = add_accessor(cap_nrm, pygltflib.FLOAT, pygltflib.VEC3, pygltflib.ARRAY_BUFFER)
    cap_fid_acc = add_accessor(cap_fid, pygltflib.FLOAT, pygltflib.SCALAR, pygltflib.ARRAY_BUFFER, include_minmax=True)
    cap_idx_acc = add_accessor(cap_idx, pygltflib.UNSIGNED_INT, pygltflib.SCALAR, pygltflib.ELEMENT_ARRAY_BUFFER, include_minmax=True)

    wall_pos_acc = add_accessor(wall_pos, pygltflib.FLOAT, pygltflib.VEC3, pygltflib.ARRAY_BUFFER, include_minmax=True)
    wall_nrm_acc = add_accessor(wall_nrm, pygltflib.FLOAT, pygltflib.VEC3, pygltflib.ARRAY_BUFFER)
    wall_fid_acc = add_accessor(wall_fid, pygltflib.FLOAT, pygltflib.SCALAR, pygltflib.ARRAY_BUFFER, include_minmax=True)
    wall_idx_acc = add_accessor(wall_idx, pygltflib.UNSIGNED_INT, pygltflib.SCALAR, pygltflib.ELEMENT_ARRAY_BUFFER, include_minmax=True)

    # EXT_structural_metadata property table bufferViews (no target!)
    bv_bid = add_bv(np.array(meta_building_ids, dtype=np.int32).tobytes(), target=None)
    bv_height = add_bv(np.array(meta_heights, dtype=np.float32).tobytes(), target=None)
    bv_area = add_bv(np.array(meta_areas, dtype=np.float32).tobytes(), target=None)

    hs_bytes = bytearray()
    hs_offsets = [0]
    for s in meta_height_sources:
        enc = s.encode("utf-8")
        hs_bytes.extend(enc)
        hs_offsets.append(len(hs_bytes))
    bv_hs_values = add_bv(bytes(hs_bytes), target=None)
    bv_hs_offsets = add_bv(np.array(hs_offsets, dtype=np.uint32).tobytes(), target=None)

    # Pad final binary blob to 4 bytes
    while len(blob) % 4 != 0:
        blob.append(0)

    # White-model PBR Materials (Material 0: Roof off-white, Material 1: Facade architectural white-grey)
    materials = [
        pygltflib.Material(
            name="white_model_roof",
            pbrMetallicRoughness=pygltflib.PbrMetallicRoughness(
                baseColorFactor=[0.95, 0.96, 0.98, 1.0],
                metallicFactor=0.0,
                roughnessFactor=0.88,
            ),
            doubleSided=False,
        ),
        pygltflib.Material(
            name="white_model_facade",
            pbrMetallicRoughness=pygltflib.PbrMetallicRoughness(
                baseColorFactor=[0.87, 0.89, 0.92, 1.0],
                metallicFactor=0.0,
                roughnessFactor=0.82,
            ),
            doubleSided=False,
        ),
    ]

    mesh_features_ext = {
        "EXT_mesh_features": {
            "featureIds": [
                {
                    "featureCount": n_features,
                    "attribute": 0,
                    "propertyTable": 0,
                }
            ]
        }
    }

    prim_cap = pygltflib.Primitive(
        attributes=pygltflib.Attributes(
            POSITION=cap_pos_acc,
            NORMAL=cap_nrm_acc,
            _FEATURE_ID_0=cap_fid_acc,
        ),
        indices=cap_idx_acc,
        material=0,
        mode=pygltflib.TRIANGLES,
        extensions=mesh_features_ext,
    )
    prim_wall = pygltflib.Primitive(
        attributes=pygltflib.Attributes(
            POSITION=wall_pos_acc,
            NORMAL=wall_nrm_acc,
            _FEATURE_ID_0=wall_fid_acc,
        ),
        indices=wall_idx_acc,
        material=1,
        mode=pygltflib.TRIANGLES,
        extensions=mesh_features_ext,
    )

    structural_metadata_ext = {
        "EXT_structural_metadata": {
            "schema": {
                "id": "building_white_model_schema",
                "classes": {
                    "building": {
                        "name": "Building",
                        "properties": {
                            "building_id": {"type": "SCALAR", "componentType": "INT32"},
                            "height": {"type": "SCALAR", "componentType": "FLOAT32"},
                            "height_source": {"type": "STRING"},
                            "area_m2": {"type": "SCALAR", "componentType": "FLOAT32"},
                        },
                    }
                },
            },
            "propertyTables": [
                {
                    "name": "buildings",
                    "class": "building",
                    "count": n_features,
                    "properties": {
                        "building_id": {"values": bv_bid},
                        "height": {"values": bv_height},
                        "height_source": {
                            "values": bv_hs_values,
                            "stringOffsets": bv_hs_offsets,
                            "stringOffsetType": "UINT32",
                        },
                        "area_m2": {"values": bv_area},
                    },
                }
            ],
        }
    }

    gltf = pygltflib.GLTF2(
        asset=pygltflib.Asset(version="2.0", generator="imageModel-step0-poc"),
        extensionsUsed=["EXT_mesh_features", "EXT_structural_metadata"],
        extensions=structural_metadata_ext,
        scenes=[pygltflib.Scene(nodes=[0])],
        scene=0,
        nodes=[pygltflib.Node(mesh=0, name="buildings_tile_0")],
        meshes=[pygltflib.Mesh(name="buildings_mesh", primitives=[prim_cap, prim_wall])],
        materials=materials,
        accessors=accessors,
        bufferViews=buffer_views,
        buffers=[pygltflib.Buffer(byteLength=len(blob))],
    )
    gltf.set_binary_blob(bytes(blob))

    glb_path = OUT_DIR / "tile_0.glb"
    gltf.save_binary(str(glb_path))

    # Build 3D Tiles 1.1 tileset.json
    center = (enu_min + enu_max) / 2.0
    half = (enu_max - enu_min) / 2.0
    box = [
        round(float(center[0]), 4), round(float(center[1]), 4), round(float(center[2]), 4),
        round(float(half[0]), 4), 0.0, 0.0,
        0.0, round(float(half[1]), 4), 0.0,
        0.0, 0.0, round(float(half[2]), 4),
    ]
    # Column-major 16-element transform
    transform_col_major = [float(x) for x in mat_enu_to_ecef.T.reshape(-1)]
    diag = float(np.linalg.norm(enu_max - enu_min))

    tileset = {
        "asset": {
            "version": "1.1",
            "tilesetVersion": "0.1.0-poc",
        },
        "geometricError": round(diag, 2),
        "root": {
            "transform": transform_col_major,
            "boundingVolume": {
                "box": box,
            },
            "geometricError": 0.0,
            "refine": "REPLACE",
            "content": {
                "uri": "tile_0.glb",
            },
        },
    }
    tileset_path = OUT_DIR / "tileset.json"
    tileset_path.write_text(json.dumps(tileset, indent=2))
    elapsed = time.perf_counter() - t0
    print(f"Built 3D Tiles 1.1 PoC in {elapsed:.3f}s -> {tileset_path}, {glb_path}")
    return tileset_path, glb_path, elapsed, extruded_with_holes


def verify_tiles3d_poc(tileset_path: Path, glb_path: Path, build_sec: float, extruded_with_holes: int):
    """Independently read back and validate tile_0.glb and tileset.json."""
    print("\n" + "=" * 60)
    print("Read-back Verification of 3D Tiles 1.1 PoC")
    print("=" * 60)

    issues = []

    # 1. Validate GLB binary header & chunks
    raw = glb_path.read_bytes()
    magic, version, total_len = struct.unpack_from("<III", raw, 0)
    if magic != 0x46546C67:
        issues.append(f"Invalid GLB magic: {hex(magic)}")
    if version != 2:
        issues.append(f"Unexpected GLB version: {version}")
    if total_len != len(raw):
        issues.append(f"GLB length mismatch: header={total_len}, file={len(raw)}")

    json_len, json_type = struct.unpack_from("<II", raw, 12)
    if json_type != 0x4E4F534A:
        issues.append("First GLB chunk is not JSON")
    json_chunk = json.loads(raw[20 : 20 + json_len].decode("utf-8"))

    bin_offset = 20 + json_len
    bin_len, bin_type = struct.unpack_from("<II", raw, bin_offset)
    if bin_type != 0x004E4942:
        issues.append("Second GLB chunk is not BIN")
    bin_data = raw[bin_offset + 8 : bin_offset + 8 + bin_len]

    # 2. Check extensions, materials, primitives, and decode vertex/normal/index arrays
    ext_used = json_chunk.get("extensionsUsed", [])
    for req in ["EXT_mesh_features", "EXT_structural_metadata"]:
        if req not in ext_used:
            issues.append(f"Missing required extension in extensionsUsed: {req}")

    materials = json_chunk.get("materials", [])
    if len(materials) < 1 or not all("pbrMetallicRoughness" in m for m in materials):
        issues.append("Missing pbrMetallicRoughness on materials")

    bvs = json_chunk["bufferViews"]
    accs = json_chunk["accessors"]
    # Verify 4-byte alignment on all bufferViews
    for i, bv in enumerate(bvs):
        if bv.get("byteOffset", 0) % 4 != 0:
            issues.append(f"bufferView[{i}] byteOffset not 4-byte aligned: {bv.get('byteOffset')}")

    total_vertices = 0
    total_triangles = 0
    all_positions_finite = True
    all_normals_unit = True
    feature_id_min, feature_id_max = np.inf, -np.inf

    for p_idx, prim in enumerate(json_chunk["meshes"][0]["primitives"]):
        attrs = prim["attributes"]
        for req_attr in ["POSITION", "NORMAL", "_FEATURE_ID_0"]:
            if req_attr not in attrs:
                issues.append(f"Primitive {p_idx} missing attribute {req_attr}")

        if "EXT_mesh_features" not in prim.get("extensions", {}):
            issues.append(f"Primitive {p_idx} missing EXT_mesh_features")

        # Decode POSITION
        a_pos = accs[attrs["POSITION"]]
        bv_pos = bvs[a_pos["bufferView"]]
        pos = np.frombuffer(bin_data, dtype=np.float32, count=a_pos["count"] * 3, offset=bv_pos["byteOffset"]).reshape(-1, 3)
        if not np.isfinite(pos).all():
            all_positions_finite = False
            issues.append(f"Primitive {p_idx} has NaN/Inf in POSITION")

        # Decode NORMAL
        a_nrm = accs[attrs["NORMAL"]]
        bv_nrm = bvs[a_nrm["bufferView"]]
        nrm = np.frombuffer(bin_data, dtype=np.float32, count=a_nrm["count"] * 3, offset=bv_nrm["byteOffset"]).reshape(-1, 3)
        if not np.isfinite(nrm).all():
            all_normals_unit = False
            issues.append(f"Primitive {p_idx} has NaN/Inf in NORMAL")
        else:
            norms = np.linalg.norm(nrm, axis=1)
            if not np.allclose(norms, 1.0, atol=1e-3):
                all_normals_unit = False
                issues.append(f"Primitive {p_idx} non-unit normals: min={norms.min():.4f}, max={norms.max():.4f}")

        # Decode _FEATURE_ID_0
        a_fid = accs[attrs["_FEATURE_ID_0"]]
        bv_fid = bvs[a_fid["bufferView"]]
        fid = np.frombuffer(bin_data, dtype=np.float32, count=a_fid["count"], offset=bv_fid["byteOffset"])
        feature_id_min = min(feature_id_min, float(fid.min()))
        feature_id_max = max(feature_id_max, float(fid.max()))

        # Decode indices
        a_ind = accs[prim["indices"]]
        bv_ind = bvs[a_ind["bufferView"]]
        ind = np.frombuffer(bin_data, dtype=np.uint32, count=a_ind["count"], offset=bv_ind["byteOffset"])
        if ind.max() >= len(pos):
            issues.append(f"Primitive {p_idx} index out of bounds: max={ind.max()} >= n_verts={len(pos)}")
        if len(ind) % 3 != 0:
            issues.append(f"Primitive {p_idx} index count not divisible by 3")

        # Verify triangle winding agrees with vertex normals!
        tri_verts = pos[ind.reshape(-1, 3)]
        e1 = tri_verts[:, 1] - tri_verts[:, 0]
        e2 = tri_verts[:, 2] - tri_verts[:, 0]
        face_nrm = np.cross(e1, e2)
        face_len = np.linalg.norm(face_nrm, axis=1)
        valid_tris = face_len > 1e-8
        v0_nrm = nrm[ind.reshape(-1, 3)[:, 0]]
        dots = np.sum((face_nrm[valid_tris] / face_len[valid_tris, None]) * v0_nrm[valid_tris], axis=1)
        flipped = int((dots < 0.9).sum())
        if flipped > 0:
            issues.append(f"Primitive {p_idx} has {flipped} triangles whose winding disagrees with outward normal")

        total_vertices += len(pos)
        total_triangles += len(ind) // 3

    # 3. Verify EXT_structural_metadata property table round-trip decoding
    sm = json_chunk.get("extensions", {}).get("EXT_structural_metadata", {})
    pt = sm["propertyTables"][0]
    n_meta = pt["count"]
    props = pt["properties"]

    bv_bid = bvs[props["building_id"]["values"]]
    bids = np.frombuffer(bin_data, dtype=np.int32, count=n_meta, offset=bv_bid["byteOffset"])

    bv_h = bvs[props["height"]["values"]]
    heights = np.frombuffer(bin_data, dtype=np.float32, count=n_meta, offset=bv_h["byteOffset"])

    bv_hs_v = bvs[props["height_source"]["values"]]
    bv_hs_o = bvs[props["height_source"]["stringOffsets"]]
    offsets = np.frombuffer(bin_data, dtype=np.uint32, count=n_meta + 1, offset=bv_hs_o["byteOffset"])
    hs_raw = bin_data[bv_hs_v["byteOffset"] : bv_hs_v["byteOffset"] + bv_hs_v["byteLength"]]
    decoded_sources = [hs_raw[offsets[i] : offsets[i + 1]].decode("utf-8") for i in range(n_meta)]

    if int(feature_id_max) >= n_meta or int(feature_id_min) < 0:
        issues.append(f"Feature ID range [{feature_id_min}, {feature_id_max}] out of property table [0, {n_meta-1}]")

    # 4. Validate tileset.json (boundingVolume, transform orthogonality & Earth radius)
    ts = json.loads(tileset_path.read_text())
    if ts.get("asset", {}).get("version") != "1.1":
        issues.append(f"tileset version != 1.1: {ts.get('asset')}")
    tf_arr = np.array(ts["root"]["transform"], dtype=np.float64).reshape(4, 4).T  # column-major -> row-major
    rot = tf_arr[:3, :3]
    ortho_err = float(np.max(np.abs(rot.T @ rot - np.eye(3))))
    det_rot = float(np.linalg.det(rot))
    origin_ecef = tf_arr[:3, 3]
    earth_r_m = float(np.linalg.norm(origin_ecef))

    if ortho_err > 1e-6 or abs(det_rot - 1.0) > 1e-6:
        issues.append(f"Transform rotation not orthonormal: ortho_err={ortho_err}, det={det_rot}")
    if not (6_350_000.0 <= earth_r_m <= 6_400_000.0):
        issues.append(f"Transform ECEF origin radius out of WGS84 range: {earth_r_m:.2f} m")

    box = ts["root"]["boundingVolume"]["box"]
    if len(box) != 12 or not np.isfinite(box).all():
        issues.append("Invalid boundingVolume.box")

    report = {
        "passed": len(issues) == 0,
        "issues": issues,
        "build_sec": round(build_sec, 3),
        "glb_size_kb": round(len(raw) / 1024.0, 2),
        "glb_version": version,
        "extensions_used": ext_used,
        "materials_count": len(materials),
        "material_names": [m.get("name") for m in materials],
        "primitives_count": len(json_chunk["meshes"][0]["primitives"]),
        "total_buildings": n_meta,
        "buildings_with_holes": extruded_with_holes,
        "total_vertices": total_vertices,
        "total_triangles": total_triangles,
        "all_positions_finite": all_positions_finite,
        "all_normals_unit_and_outward": all_normals_unit and len([x for x in issues if "winding" in x]) == 0,
        "feature_id_range": [int(feature_id_min), int(feature_id_max)],
        "metadata_sample_first3": [
            {
                "building_id": int(bids[i]),
                "height": float(heights[i]),
                "height_source": decoded_sources[i],
            }
            for i in range(min(3, n_meta))
        ],
        "tileset_version": ts["asset"]["version"],
        "transform_ortho_error": ortho_err,
        "transform_det": round(det_rot, 8),
        "transform_ecef_radius_m": round(earth_r_m, 2),
        "bounding_box": box,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    (OUT_DIR / "validation_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    if issues:
        raise RuntimeError(f"3D Tiles PoC validation FAILED: {issues}")
    print("\n3D Tiles 1.1 PoC Validation: ALL CHECKS PASSED!")


def main():
    ts_path, glb_path, dt, n_holes = build_tiles3d_poc()
    verify_tiles3d_poc(ts_path, glb_path, dt, n_holes)


if __name__ == "__main__":
    main()
