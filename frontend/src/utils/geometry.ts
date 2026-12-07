import { area as turfArea, bbox as turfBbox, centroid as turfCentroid, distance as turfDistance, point as turfPoint, polygon as turfPolygon } from '@turf/turf';
import type { BuildingFeature, GeoJSONPolygon } from '../types';

export function clonePolygon(poly: GeoJSONPolygon): GeoJSONPolygon {
  return {
    type: 'Polygon',
    coordinates: poly.coordinates.map((ring) => ring.map((pt) => [pt[0], pt[1]])),
  };
}

export function polygonBbox(poly: GeoJSONPolygon): [number, number, number, number] {
  const b = turfBbox(turfPolygon(poly.coordinates));
  return [b[0], b[1], b[2], b[3]];
}

export function polygonCentroid(poly: GeoJSONPolygon): [number, number] {
  const c = turfCentroid(turfPolygon(poly.coordinates)).geometry.coordinates;
  return [c[0], c[1]];
}

export function polygonAreaMeters(poly: GeoJSONPolygon): number {
  return turfArea(turfPolygon(poly.coordinates));
}

export function makeRectPolygon(a: [number, number], b: [number, number]): GeoJSONPolygon {
  const minx = Math.min(a[0], b[0]);
  const maxx = Math.max(a[0], b[0]);
  const miny = Math.min(a[1], b[1]);
  const maxy = Math.max(a[1], b[1]);
  return {
    type: 'Polygon',
    coordinates: [
      [
        [minx, miny],
        [maxx, miny],
        [maxx, maxy],
        [minx, maxy],
        [minx, miny],
      ],
    ],
  };
}

export function distanceMeters(a: [number, number], b: [number, number]): number {
  return turfDistance(turfPoint(a), turfPoint(b), { units: 'meters' });
}

/** Update vertex at (ringIdx, vertIdx), keeping ring closure synchronized. */
export function movePolygonVertex(
  poly: GeoJSONPolygon,
  ringIdx: number,
  vertIdx: number,
  nextLngLat: [number, number]
): GeoJSONPolygon {
  const copy = clonePolygon(poly);
  const ring = copy.coordinates[ringIdx];
  if (!ring || ring.length < 4) return copy;
  const openLen = ring.length - 1;
  const idx = ((vertIdx % openLen) + openLen) % openLen;
  ring[idx] = [nextLngLat[0], nextLngLat[1]];
  if (idx === 0) {
    ring[openLen] = [nextLngLat[0], nextLngLat[1]];
  }
  return copy;
}

/** Insert a new vertex after afterVertIdx in ringIdx. */
export function insertPolygonVertex(
  poly: GeoJSONPolygon,
  ringIdx: number,
  afterVertIdx: number,
  pt: [number, number]
): GeoJSONPolygon {
  const copy = clonePolygon(poly);
  const ring = copy.coordinates[ringIdx];
  if (!ring || ring.length < 4) return copy;
  ring.splice(afterVertIdx + 1, 0, [pt[0], pt[1]]);
  ring[ring.length - 1] = [ring[0][0], ring[0][1]];
  return copy;
}

/** Delete vertex at vertIdx from ringIdx (preserving >= 3 distinct vertices). */
export function deletePolygonVertex(
  poly: GeoJSONPolygon,
  ringIdx: number,
  vertIdx: number
): GeoJSONPolygon | null {
  const copy = clonePolygon(poly);
  const ring = copy.coordinates[ringIdx];
  if (!ring || ring.length <= 4) {
    return null;
  }
  const openLen = ring.length - 1;
  const idx = ((vertIdx % openLen) + openLen) % openLen;
  ring.splice(idx, 1);
  ring[ring.length - 1] = [ring[0][0], ring[0][1]];
  return copy;
}

export function buildVertexAndMidpointFeatures(feature: BuildingFeature) {
  const vertices: Array<{
    type: 'Feature';
    geometry: { type: 'Point'; coordinates: [number, number] };
    properties: { ringIdx: number; vertIdx: number; buildingId: number };
  }> = [];
  const midpoints: Array<{
    type: 'Feature';
    geometry: { type: 'Point'; coordinates: [number, number] };
    properties: { ringIdx: number; afterVertIdx: number; buildingId: number };
  }> = [];

  feature.geometry.coordinates.forEach((ring, ringIdx) => {
    const openLen = Math.max(0, ring.length - 1);
    for (let i = 0; i < openLen; i++) {
      const curr = ring[i];
      const next = ring[(i + 1) % openLen];
      vertices.push({
        type: 'Feature',
        geometry: { type: 'Point', coordinates: [curr[0], curr[1]] },
        properties: { ringIdx, vertIdx: i, buildingId: feature.properties.id },
      });
      midpoints.push({
        type: 'Feature',
        geometry: {
          type: 'Point',
          coordinates: [(curr[0] + next[0]) / 2, (curr[1] + next[1]) / 2],
        },
        properties: { ringIdx, afterVertIdx: i, buildingId: feature.properties.id },
      });
    }
  });

  return {
    verticesFC: { type: 'FeatureCollection' as const, features: vertices },
    midpointsFC: { type: 'FeatureCollection' as const, features: midpoints },
  };
}
