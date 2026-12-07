from __future__ import annotations

from typing import Any

import buildingregulariser
import geopandas as gpd
import numpy as np
import pyproj
import shapely
from shapely.geometry import LineString, MultiPolygon, Polygon, mapping, shape
from shapely.ops import split as shapely_split, unary_union
from shapely.validation import make_valid

from app.services.raster_service import auto_utm_epsg


def _reproject_geom(geom, src_crs: str, dst_crs: str):
    tf = pyproj.Transformer.from_crs(src_crs, dst_crs, always_xy=True)

    def _fn(coords: np.ndarray) -> np.ndarray:
        xs, ys = tf.transform(coords[:, 0], coords[:, 1])
        return np.column_stack([xs, ys])

    return shapely.transform(geom, _fn)


def _round_coords(coords, ndigits: int = 7):
    return [[round(float(x), ndigits), round(float(y), ndigits)] for x, y in coords]


def polygon_to_geojson(poly: Polygon, ndigits: int = 7) -> dict[str, Any]:
    rings = [_round_coords(poly.exterior.coords, ndigits)]
    for interior in poly.interiors:
        rings.append(_round_coords(interior.coords, ndigits))
    return {"type": "Polygon", "coordinates": rings}


def _extract_primary_polygon(geom) -> Polygon:
    if geom is None or geom.is_empty:
        raise ValueError("Geometry is empty")
    if not geom.is_valid:
        geom = make_valid(geom)
    if isinstance(geom, Polygon):
        return geom
    if isinstance(geom, MultiPolygon):
        polys = [g for g in geom.geoms if not g.is_empty and g.area > 0]
        if not polys:
            raise ValueError("MultiPolygon contains no valid polygon area")
        return max(polys, key=lambda g: g.area)
    if hasattr(geom, "geoms"):
        polys = [g for g in geom.geoms if isinstance(g, Polygon) and not g.is_empty and g.area > 0]
        if polys:
            return max(polys, key=lambda g: g.area)
    raise ValueError(f"Expected Polygon geometry, got {geom.geom_type}")


def validate_and_measure_polygon(geom_dict: dict[str, Any]) -> tuple[dict[str, Any], list[float], float]:
    """Validate & repair a GeoJSON Polygon (EPSG:4326), returning (clean_geojson, bbox, area_m2)."""
    geom = shape(geom_dict)
    poly = _extract_primary_polygon(geom)
    if len(poly.exterior.coords) < 4:
        raise ValueError("Polygon exterior must have at least 3 distinct vertices")

    minx, miny, maxx, maxy = poly.bounds
    lon_c = (minx + maxx) / 2.0
    lat_c = (miny + maxy) / 2.0
    utm_epsg = auto_utm_epsg(lon_c, lat_c)
    poly_utm = _reproject_geom(poly, "EPSG:4326", utm_epsg)
    area_m2 = round(float(poly_utm.area), 2)
    if area_m2 <= 0.1:
        raise ValueError("Polygon area is too small (<= 0.1 m²)")

    clean = polygon_to_geojson(poly)
    bbox = [float(minx), float(miny), float(maxx), float(maxy)]
    return clean, bbox, area_m2


def regularize_polygons_4326(
    geom_dicts: list[dict[str, Any]],
    parallel_threshold: float = 1.0,
    simplify_tolerance: float = 0.5,
    allow_circles: bool = True,
) -> list[tuple[dict[str, Any], list[float], float]]:
    """Orthogonally regularize one or more EPSG:4326 building polygons in local UTM meters."""
    if not geom_dicts:
        return []

    polys_4326 = [_extract_primary_polygon(shape(g)) for g in geom_dicts]
    lon_c = sum((p.bounds[0] + p.bounds[2]) / 2.0 for p in polys_4326) / len(polys_4326)
    lat_c = sum((p.bounds[1] + p.bounds[3]) / 2.0 for p in polys_4326) / len(polys_4326)
    utm_epsg = auto_utm_epsg(lon_c, lat_c)

    gdf_4326 = gpd.GeoDataFrame({"idx": list(range(len(polys_4326))), "geometry": polys_4326}, crs="EPSG:4326")
    gdf_utm = gdf_4326.to_crs(utm_epsg)

    gdf_reg_utm = buildingregulariser.regularize_geodataframe(
        gdf_utm,
        parallel_threshold=parallel_threshold,
        simplify=True,
        simplify_tolerance=simplify_tolerance,
        allow_45_degree=True,
        allow_circles=allow_circles,
        circle_threshold=0.9,
        num_cores=1,
    )

    gdf_reg_4326 = gdf_reg_utm.to_crs("EPSG:4326")
    results: list[tuple[dict[str, Any], list[float], float]] = []
    for orig_poly, reg_geom in zip(polys_4326, gdf_reg_4326.geometry):
        try:
            clean, bbox, area_m2 = validate_and_measure_polygon(mapping(reg_geom))
        except Exception:
            clean, bbox, area_m2 = validate_and_measure_polygon(mapping(orig_poly))
        results.append((clean, bbox, area_m2))
    return results


def _extend_line(line: LineString, extend_m: float) -> LineString:
    coords = list(line.coords)
    if len(coords) < 2:
        return line
    x0, y0 = coords[0][:2]
    x1, y1 = coords[1][:2]
    dx0, dy0 = x0 - x1, y0 - y1
    len0 = (dx0 * dx0 + dy0 * dy0) ** 0.5
    if len0 > 1e-6:
        coords[0] = (x0 + dx0 / len0 * extend_m, y0 + dy0 / len0 * extend_m)

    xn, yn = coords[-1][:2]
    xp, yp = coords[-2][:2]
    dxn, dyn = xn - xp, yn - yp
    lenn = (dxn * dxn + dyn * dyn) ** 0.5
    if lenn > 1e-6:
        coords[-1] = (xn + dxn / lenn * extend_m, yn + dyn / lenn * extend_m)
    return LineString(coords)


def split_polygon_4326(
    poly_dict: dict[str, Any],
    line_dict: dict[str, Any],
    min_piece_area_m2: float = 2.0,
) -> list[tuple[dict[str, Any], list[float], float]]:
    """Split a building polygon using a GeoJSON LineString in local UTM space."""
    poly = _extract_primary_polygon(shape(poly_dict))
    line_geom = shape(line_dict)
    if not isinstance(line_geom, LineString) or len(line_geom.coords) < 2:
        raise ValueError("Split blade must be a LineString with at least 2 points")

    minx, miny, maxx, maxy = poly.bounds
    utm_epsg = auto_utm_epsg((minx + maxx) / 2.0, (miny + maxy) / 2.0)

    poly_utm = make_valid(_reproject_geom(poly, "EPSG:4326", utm_epsg))
    line_utm = _reproject_geom(line_geom, "EPSG:4326", utm_epsg)

    def _do_split(blade: LineString) -> list[Polygon]:
        res = shapely_split(poly_utm, blade)
        parts = []
        for g in res.geoms:
            if isinstance(g, Polygon) and g.area >= min_piece_area_m2:
                parts.append(make_valid(g))
            elif isinstance(g, MultiPolygon):
                for sub in g.geoms:
                    if sub.area >= min_piece_area_m2:
                        parts.append(make_valid(sub))
        return [p for p in parts if isinstance(p, Polygon) and p.area >= min_piece_area_m2]

    pieces_utm = _do_split(line_utm)
    if len(pieces_utm) < 2:
        # Try gently extending line endpoints to help slightly short user-drawn blades
        pieces_utm = _do_split(_extend_line(line_utm, 2.0))

    if len(pieces_utm) < 2:
        raise ValueError("拆分线段未完整穿过该建筑多边形，请确保线段两端超出建筑边界")

    out: list[tuple[dict[str, Any], list[float], float]] = []
    for piece_u in pieces_utm:
        piece_4326 = _reproject_geom(piece_u, utm_epsg, "EPSG:4326")
        out.append(validate_and_measure_polygon(mapping(piece_4326)))
    return out


def merge_polygons_4326(poly_dicts: list[dict[str, Any]]) -> tuple[dict[str, Any], list[float], float]:
    """Merge multiple building polygons into one via Shapely unary_union in local UTM space."""
    if len(poly_dicts) < 2:
        raise ValueError("At least 2 buildings are required for merge")

    polys = [_extract_primary_polygon(shape(g)) for g in poly_dicts]
    lon_c = sum((p.bounds[0] + p.bounds[2]) / 2.0 for p in polys) / len(polys)
    lat_c = sum((p.bounds[1] + p.bounds[3]) / 2.0 for p in polys) / len(polys)
    utm_epsg = auto_utm_epsg(lon_c, lat_c)

    polys_utm = [make_valid(_reproject_geom(p, "EPSG:4326", utm_epsg)) for p in polys]
    merged = make_valid(unary_union(polys_utm))

    # If nearly-touching adjacent buildings have a tiny <= 0.5m gap, bridge the seam cleanly
    if isinstance(merged, MultiPolygon):
        bridged = make_valid(merged.buffer(0.35, join_style=2).buffer(-0.35, join_style=2))
        if isinstance(bridged, Polygon) and not bridged.is_empty:
            merged = bridged

    if not isinstance(merged, Polygon):
        raise ValueError("选中的建筑互不相邻（间距大于 0.7m），无法合并为单个多边形")

    merged_4326 = _reproject_geom(merged, utm_epsg, "EPSG:4326")
    return validate_and_measure_polygon(mapping(merged_4326))
