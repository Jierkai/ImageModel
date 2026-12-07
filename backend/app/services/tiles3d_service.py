from __future__ import annotations

import json
import math
import time
import zipfile
from pathlib import Path
from typing import Any, Callable

import mapbox_earcut as earcut
import numpy as np
import pygltflib
import pyproj
from shapely.geometry import MultiPolygon, Polygon, shape
from shapely.geometry.polygon import orient
from shapely.validation import make_valid

from app.core.database import SessionLocal
from app.core.storage import get_storage
from app.models.orm import Building, Project


def compute_enu_to_ecef_matrix(lon_deg: float, lat_deg: float, h_m: float = 0.0):
    """Return 4x4 ENU->ECEF matrix (row-major numpy) + origin ECEF + basis vectors (E, N, U) + transformer."""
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


def lonlat_to_enu(coords, origin, east, north, up, tf) -> np.ndarray:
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
    origin,
    east,
    north,
    up,
    tf,
) -> dict[str, Any] | None:
    """Extrude a Polygon (with optional interior holes) into watertight glTF Y-up geometry.
    CRITICAL Cesium 3D Tiles 1.1 convention: glTF (x, y, z) = (e, u, -n) so Cesium's
    automatic glTF Y-up -> 3D Tiles Z-up rotation places buildings accurately in ENU.
    """
    if not poly_4326.is_valid:
        poly_4326 = make_valid(poly_4326)
        if isinstance(poly_4326, MultiPolygon):
            poly_4326 = max(poly_4326.geoms, key=lambda g: g.area)
        if not isinstance(poly_4326, Polygon):
            return None

    poly_oriented = orient(poly_4326, sign=1.0)  # exterior CCW, holes CW

    ext_en = clean_ring_2d(lonlat_to_enu(poly_oriented.exterior.coords, origin, east, north, up, tf))
    if len(ext_en) < 3:
        return None

    holes_en = []
    for hole in poly_oriented.interiors:
        h_en = clean_ring_2d(lonlat_to_enu(hole.coords, origin, east, north, up, tf))
        if len(h_en) >= 3:
            holes_en.append(h_en)

    all_rings = [ext_en] + holes_en
    verts_2d = np.vstack(all_rings)
    ring_ends = np.cumsum([len(r) for r in all_rings]).astype(np.uint32)
    tri_idx = earcut.triangulate_float64(verts_2d, ring_ends)
    if len(tri_idx) == 0:
        return None
    tris = tri_idx.reshape(-1, 3)

    # Filter degenerate zero-area sliver triangles on exact float32 GLB coordinates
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
    bot_u = float(base_h)
    top_u = float(base_h + max(0.5, height))

    # Horizontal caps (Roof + Watertight Bottom)
    roof_pos = np.column_stack([verts_2d[:, 0], np.full(n_v, top_u), -verts_2d[:, 1]]).astype(np.float32)
    roof_nrm = np.tile(np.array([0.0, 1.0, 0.0], dtype=np.float32), (n_v, 1))
    roof_tris = tris.astype(np.uint32)

    bot_pos = np.column_stack([verts_2d[:, 0], np.full(n_v, bot_u), -verts_2d[:, 1]]).astype(np.float32)
    bot_nrm = np.tile(np.array([0.0, -1.0, 0.0], dtype=np.float32), (n_v, 1))
    bot_tris = (tris[:, [0, 2, 1]] + n_v).astype(np.uint32)

    cap_pos = np.vstack([roof_pos, bot_pos])
    cap_nrm = np.vstack([roof_nrm, bot_nrm])
    cap_fid = np.full(len(cap_pos), float(feature_idx), dtype=np.float32)
    cap_idx = np.vstack([roof_tris, bot_tris]).reshape(-1)

    # Vertical facade walls (Exterior CCW + Interior Holes CW)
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
            # Outward normal in ENU: (dn, -de)/L -> glTF (e, u, -n): (dn/L, 0, de/L)
            nx = dn / length
            nz = de / length
            quad_pos = np.array(
                [
                    [a[0], bot_u, -a[1]],
                    [b[0], bot_u, -b[1]],
                    [b[0], top_u, -b[1]],
                    [a[0], top_u, -a[1]],
                ],
                dtype=np.float32,
            )
            quad_nrm = np.tile(np.array([nx, 0.0, nz], dtype=np.float32), (4, 1))
            quad_idx = np.array(
                [
                    v_cursor + 0,
                    v_cursor + 1,
                    v_cursor + 2,
                    v_cursor + 0,
                    v_cursor + 2,
                    v_cursor + 3,
                ],
                dtype=np.uint32,
            )
            w_pos_list.append(quad_pos)
            w_nrm_list.append(quad_nrm)
            w_idx_list.append(quad_idx)
            v_cursor += 4

    if not w_pos_list:
        return None

    wall_pos = np.vstack(w_pos_list)
    wall_nrm = np.vstack(w_nrm_list)
    wall_fid = np.full(len(wall_pos), float(feature_idx), dtype=np.float32)
    wall_idx = np.concatenate(w_idx_list)

    return {
        "cap": (cap_pos, cap_nrm, cap_fid, cap_idx),
        "wall": (wall_pos, wall_nrm, wall_fid, wall_idx),
        "enu_bbox": (
            float(verts_2d[:, 0].min()),
            float(verts_2d[:, 1].min()),
            bot_u,
            float(verts_2d[:, 0].max()),
            float(verts_2d[:, 1].max()),
            top_u,
        ),
        "has_hole": len(holes_en) > 0,
    }


def build_tiles3d_from_records(
    records: list[dict[str, Any]],
    out_dir: Path,
    tileset_version: str = "1.0.0",
    use_base_height: bool = True,
    progress_cb: Callable[[float, str], None] | None = None,
) -> dict[str, Any]:
    """Build Cesium 3D Tiles 1.1 (tileset.json + tile_0.glb) from building feature records."""
    t0 = time.perf_counter()
    out_dir.mkdir(parents=True, exist_ok=True)
    glb_path = out_dir / "tile_0.glb"
    tileset_path = out_dir / "tileset.json"

    if not records:
        glb_path.unlink(missing_ok=True)
        tileset_path.unlink(missing_ok=True)
        return {
            "building_count": 0,
            "buildings_with_holes": 0,
            "glb_size_kb": 0.0,
            "elapsed_sec": round(time.perf_counter() - t0, 3),
            "tileset_ready": False,
            "summary_message": "当前项目无建筑，已清空 3D Tiles",
        }

    # Compute geographic center as local ENU origin
    minxs, minys, maxxs, maxys = [], [], [], []
    parsed_polys: list[tuple[dict[str, Any], Polygon]] = []
    for rec in records:
        geom = shape(rec["footprint"])
        if isinstance(geom, MultiPolygon):
            geom = max(geom.geoms, key=lambda g: g.area)
        if not isinstance(geom, Polygon) or geom.is_empty:
            continue
        b = geom.bounds
        minxs.append(b[0])
        minys.append(b[1])
        maxxs.append(b[2])
        maxys.append(b[3])
        parsed_polys.append((rec, geom))

    if not parsed_polys:
        return {
            "building_count": 0,
            "buildings_with_holes": 0,
            "glb_size_kb": 0.0,
            "elapsed_sec": round(time.perf_counter() - t0, 3),
            "tileset_ready": False,
            "summary_message": "无有效多边形可用于 3D Tiles 烘焙",
        }

    lon0 = float((min(minxs) + max(maxxs)) / 2.0)
    lat0 = float((min(minys) + max(maxys)) / 2.0)
    mat_enu_to_ecef, origin, east, north, up, tf = compute_enu_to_ecef_matrix(lon0, lat0, 0.0)

    cap_pos_all, cap_nrm_all, cap_fid_all, cap_idx_all = [], [], [], []
    wall_pos_all, wall_nrm_all, wall_fid_all, wall_idx_all = [], [], [], []
    cap_v_offset = 0
    wall_v_offset = 0

    meta_building_ids: list[int] = []
    meta_heights: list[float] = []
    meta_height_sources: list[str] = []
    meta_areas: list[float] = []

    enu_min = np.array([np.inf, np.inf, np.inf], dtype=np.float64)
    enu_max = np.array([-np.inf, -np.inf, -np.inf], dtype=np.float64)
    extruded_with_holes = 0

    total = len(parsed_polys)
    for idx, (rec, geom) in enumerate(parsed_polys):
        fidx = len(meta_building_ids)
        bid = int(rec["id"])
        height = float(rec.get("height", 9.0))
        base_h = float(rec.get("base_height", 0.0)) if use_base_height else 0.0
        h_source = str(rec.get("height_source", "default"))
        area_m2 = float(rec.get("area_m2", 0.0))

        res = extrude_building_to_gltf_arrays(
            geom,
            fidx,
            base_h=base_h,
            height=height,
            origin=origin,
            east=east,
            north=north,
            up=up,
            tf=tf,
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

        if progress_cb and ((idx + 1) % max(1, total // 15) == 0 or idx + 1 == total):
            progress_cb(10.0 + 65.0 * ((idx + 1) / total), f"正在挤出建筑白模 ({idx + 1}/{total})...")

    n_features = len(meta_building_ids)
    if n_features == 0:
        return {
            "building_count": 0,
            "buildings_with_holes": 0,
            "glb_size_kb": 0.0,
            "elapsed_sec": round(time.perf_counter() - t0, 3),
            "tileset_ready": False,
            "summary_message": "所有建筑几何挤出失败",
        }

    cap_pos = np.vstack(cap_pos_all).astype(np.float32)
    cap_nrm = np.vstack(cap_nrm_all).astype(np.float32)
    cap_fid = np.concatenate(cap_fid_all).astype(np.float32)
    cap_idx = np.concatenate(cap_idx_all).astype(np.uint32)

    wall_pos = np.vstack(wall_pos_all).astype(np.float32)
    wall_nrm = np.vstack(wall_nrm_all).astype(np.float32)
    wall_fid = np.concatenate(wall_fid_all).astype(np.float32)
    wall_idx = np.concatenate(wall_idx_all).astype(np.uint32)

    blob = bytearray()
    buffer_views: list[pygltflib.BufferView] = []
    accessors: list[pygltflib.Accessor] = []

    def add_bv(raw_bytes: bytes, target=None) -> int:
        while len(blob) % 4 != 0:
            blob.append(0)
        offset = len(blob)
        blob.extend(raw_bytes)
        bv = pygltflib.BufferView(buffer=0, byteOffset=offset, byteLength=len(raw_bytes), target=target)
        idx_bv = len(buffer_views)
        buffer_views.append(bv)
        return idx_bv

    def add_accessor(arr: np.ndarray, comp_type: int, acc_type: str, target: int, include_minmax: bool = False) -> int:
        bv_idx = add_bv(arr.tobytes(), target=target)
        kwargs: dict[str, Any] = {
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
        idx_acc = len(accessors)
        accessors.append(acc)
        return idx_acc

    cap_pos_acc = add_accessor(cap_pos, pygltflib.FLOAT, pygltflib.VEC3, pygltflib.ARRAY_BUFFER, include_minmax=True)
    cap_nrm_acc = add_accessor(cap_nrm, pygltflib.FLOAT, pygltflib.VEC3, pygltflib.ARRAY_BUFFER)
    cap_fid_acc = add_accessor(cap_fid, pygltflib.FLOAT, pygltflib.SCALAR, pygltflib.ARRAY_BUFFER, include_minmax=True)
    cap_idx_acc = add_accessor(cap_idx, pygltflib.UNSIGNED_INT, pygltflib.SCALAR, pygltflib.ELEMENT_ARRAY_BUFFER, include_minmax=True)

    wall_pos_acc = add_accessor(wall_pos, pygltflib.FLOAT, pygltflib.VEC3, pygltflib.ARRAY_BUFFER, include_minmax=True)
    wall_nrm_acc = add_accessor(wall_nrm, pygltflib.FLOAT, pygltflib.VEC3, pygltflib.ARRAY_BUFFER)
    wall_fid_acc = add_accessor(wall_fid, pygltflib.FLOAT, pygltflib.SCALAR, pygltflib.ARRAY_BUFFER, include_minmax=True)
    wall_idx_acc = add_accessor(wall_idx, pygltflib.UNSIGNED_INT, pygltflib.SCALAR, pygltflib.ELEMENT_ARRAY_BUFFER, include_minmax=True)

    # EXT_structural_metadata property table bufferViews (target=None per spec)
    bv_bid = add_bv(np.array(meta_building_ids, dtype=np.int32).tobytes(), target=None)
    bv_height = add_bv(np.array(meta_heights, dtype=np.float32).tobytes(), target=None)
    bv_area = add_bv(np.array(meta_areas, dtype=np.float32).tobytes(), target=None)

    hs_bytes = bytearray()
    hs_offsets = [0]
    for s in meta_height_sources:
        hs_bytes.extend(s.encode("utf-8"))
        hs_offsets.append(len(hs_bytes))
    bv_hs_values = add_bv(bytes(hs_bytes), target=None)
    bv_hs_offsets = add_bv(np.array(hs_offsets, dtype=np.uint32).tobytes(), target=None)

    while len(blob) % 4 != 0:
        blob.append(0)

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
        attributes=pygltflib.Attributes(POSITION=cap_pos_acc, NORMAL=cap_nrm_acc, _FEATURE_ID_0=cap_fid_acc),
        indices=cap_idx_acc,
        material=0,
        mode=pygltflib.TRIANGLES,
        extensions=mesh_features_ext,
    )
    prim_wall = pygltflib.Primitive(
        attributes=pygltflib.Attributes(POSITION=wall_pos_acc, NORMAL=wall_nrm_acc, _FEATURE_ID_0=wall_fid_acc),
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
        asset=pygltflib.Asset(version="2.0", generator="building-3dtiles-platform-mvp"),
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

    if progress_cb:
        progress_cb(85.0, "正在写入 GLB 与 tileset.json...")

    # Atomic writes to avoid partial reads during hot-reload in Cesium
    tmp_glb = out_dir / "tile_0.glb.tmp"
    gltf.save_binary(str(tmp_glb))
    tmp_glb.replace(glb_path)

    center = (enu_min + enu_max) / 2.0
    half = np.maximum((enu_max - enu_min) / 2.0, 0.5)
    box = [
        round(float(center[0]), 4), round(float(center[1]), 4), round(float(center[2]), 4),
        round(float(half[0]), 4), 0.0, 0.0,
        0.0, round(float(half[1]), 4), 0.0,
        0.0, 0.0, round(float(half[2]), 4),
    ]
    transform_col_major = [float(x) for x in mat_enu_to_ecef.T.reshape(-1)]
    diag = float(np.linalg.norm(enu_max - enu_min))

    tileset = {
        "asset": {
            "version": "1.1",
            "tilesetVersion": tileset_version,
        },
        "geometricError": round(max(10.0, diag), 2),
        "root": {
            "transform": transform_col_major,
            "boundingVolume": {"box": box},
            "geometricError": 0.0,
            "refine": "REPLACE",
            "content": {"uri": "tile_0.glb"},
        },
    }
    tmp_ts = out_dir / "tileset.json.tmp"
    tmp_ts.write_text(json.dumps(tileset, indent=2), encoding="utf-8")
    tmp_ts.replace(tileset_path)

    dt = time.perf_counter() - t0
    glb_kb = glb_path.stat().st_size / 1024.0
    return {
        "building_count": n_features,
        "buildings_with_holes": extruded_with_holes,
        "total_vertices": int(len(cap_pos) + len(wall_pos)),
        "total_triangles": int((len(cap_idx) + len(wall_idx)) // 3),
        "glb_size_kb": round(glb_kb, 2),
        "elapsed_sec": round(dt, 3),
        "tileset_ready": True,
        "tileset_path": str(tileset_path),
        "glb_path": str(glb_path),
        "summary_message": f"3D Tiles 1.1 烘焙完成：{n_features} 栋白模（{glb_kb:.1f} KB, {dt:.2f}s）",
    }


def clean_project_tiles3d_files(project_id: int) -> int:
    """Remove generated 3D Tiles (.glb / tileset.json) and stale export ZIP for a project to reclaim disk space.
    Returns total reclaimed bytes.
    """
    storage = get_storage()
    reclaimed = 0
    tiles_dir = storage.get_path(f"tiles3d/project_{project_id}")
    if tiles_dir.exists():
        for fname in ("tile_0.glb", "tileset.json", "tile_0.glb.tmp", "tileset.json.tmp"):
            fp = tiles_dir / fname
            if fp.exists():
                try:
                    reclaimed += fp.stat().st_size
                    fp.unlink()
                except OSError:
                    pass
    zip_path = storage.get_path(f"exports/project_{project_id}_3dtiles.zip")
    if zip_path.exists():
        try:
            reclaimed += zip_path.stat().st_size
            zip_path.unlink()
        except OSError:
            pass
    return reclaimed


def bake_project_tiles3d(
    project_id: int,
    use_base_height: bool = True,
    progress_cb: Callable[[float, str], None] | None = None,
) -> dict[str, Any]:
    """Read all buildings for a project and bake Cesium 3D Tiles 1.1 into data/tiles3d/project_{id}/."""
    storage = get_storage()
    out_dir = storage.ensure_dir(f"tiles3d/project_{project_id}")

    db = SessionLocal()
    try:
        project = db.get(Project, project_id)
        if not project:
            raise ValueError(f"Project {project_id} not found")

        buildings = db.query(Building).filter(Building.project_id == project_id).order_by(Building.id.asc()).all()
        records = [
            {
                "id": b.id,
                "footprint": b.footprint_geojson,
                "base_height": b.base_height,
                "height": b.height,
                "height_source": b.height_source,
                "area_m2": b.area_m2,
            }
            for b in buildings
        ]
        next_version = int(project.tiles3d_version) + 1
    finally:
        db.close()

    # Always remove stale export ZIP so old bloated archives never linger on disk
    stale_zip = storage.get_path(f"exports/project_{project_id}_3dtiles.zip")
    if stale_zip.exists():
        try:
            stale_zip.unlink()
        except OSError:
            pass

    if not records:
        reclaimed = clean_project_tiles3d_files(project_id)
        db_empty = SessionLocal()
        try:
            project = db_empty.get(Project, project_id)
            if project:
                project.tiles3d_version = next_version
                project.tiles3d_ready = False
                db_empty.commit()
        finally:
            db_empty.close()
        return {
            "project_id": project_id,
            "building_count": 0,
            "buildings_with_holes": 0,
            "glb_size_kb": 0.0,
            "reclaimed_kb": round(reclaimed / 1024.0, 2),
            "elapsed_sec": 0.0,
            "tileset_ready": False,
            "tiles3d_version": next_version,
            "tiles3d_url": None,
            "summary_message": "当前项目暂无建筑，已清理旧 3D Tiles 文件释放磁盘空间",
        }

    res = build_tiles3d_from_records(
        records=records,
        out_dir=out_dir,
        tileset_version=f"v{next_version}",
        use_base_height=use_base_height,
        progress_cb=progress_cb,
    )

    if not res.get("tileset_ready"):
        clean_project_tiles3d_files(project_id)

    db_up = SessionLocal()
    try:
        project = db_up.get(Project, project_id)
        if project:
            project.tiles3d_version = next_version
            project.tiles3d_ready = bool(res["tileset_ready"])
            db_up.commit()
    finally:
        db_up.close()

    res["project_id"] = project_id
    res["tiles3d_version"] = next_version
    res["tiles3d_url"] = (
        f"/api/exports/projects/{project_id}/tiles3d/tileset.json?v={next_version}"
        if res.get("tileset_ready")
        else None
    )
    return res


def create_tiles3d_zip(project_id: int) -> Path:
    """Package project's 3D Tiles 1.1 directory into a self-contained Cesium deployment ZIP."""
    storage = get_storage()
    tiles_dir = storage.get_path(f"tiles3d/project_{project_id}")
    tileset_path = tiles_dir / "tileset.json"
    glb_path = tiles_dir / "tile_0.glb"

    if not tileset_path.exists() or not glb_path.exists():
        # Auto-bake if buildings exist
        res = bake_project_tiles3d(project_id=project_id, use_base_height=True)
        if not res.get("tileset_ready"):
            raise ValueError("当前项目暂无建筑，无法导出 3D Tiles 压缩包")

    exports_dir = storage.ensure_dir("exports")
    zip_path = exports_dir / f"project_{project_id}_3dtiles.zip"
    tmp_zip = zip_path.with_suffix(".zip.tmp")

    readme_snippet = (
        "Cesium 3D Tiles 1.1 White-Model Package\n"
        "=======================================\n"
        "Files:\n"
        "  - tileset.json (3D Tiles 1.1 root manifest, ENU->ECEF transform)\n"
        "  - tile_0.glb   (glTF 2.0 with PBR white_model_roof/facade + EXT_mesh_features + EXT_structural_metadata)\n\n"
        "Usage in CesiumJS (>= 1.115):\n"
        "  const tileset = await Cesium.Cesium3DTileset.fromUrl('./tileset.json');\n"
        "  viewer.scene.primitives.add(tileset);\n"
        "  await viewer.zoomTo(tileset);\n"
    )

    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(tileset_path, arcname="tileset.json")
        zf.write(glb_path, arcname="tile_0.glb")
        zf.writestr("README_CESIUM.txt", readme_snippet)

    tmp_zip.replace(zip_path)
    return zip_path


def export_project_geojson(project_id: int) -> dict[str, Any]:
    """Export all project buildings as a GeoJSON FeatureCollection with height & source metadata."""
    db = SessionLocal()
    try:
        buildings = db.query(Building).filter(Building.project_id == project_id).order_by(Building.id.asc()).all()
        features = [
            {
                "type": "Feature",
                "id": b.id,
                "geometry": b.footprint_geojson,
                "properties": {
                    "id": b.id,
                    "building_id": b.id,
                    "base_height": b.base_height,
                    "height": b.height,
                    "floors": b.floors,
                    "floor_height": b.floor_height,
                    "height_source": b.height_source,
                    "confidence": b.confidence,
                    "area_m2": b.area_m2,
                    "edit_status": b.edit_status,
                    "tile_key": b.tile_key,
                    "version": b.version,
                },
            }
            for b in buildings
        ]
        return {
            "type": "FeatureCollection",
            "features": features,
        }
    finally:
        db.close()
