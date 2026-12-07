<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue';
import maplibregl, { GeoJSONSource, MapLayerMouseEvent } from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import {
  Check,
  Combine,
  Crop,
  Edit3,
  FolderOpen,
  Layers,
  Loader2,
  MousePointer2,
  Pentagon,
  Redo2,
  RotateCcw,
  Scissors,
  Sparkles,
  Square,
  Trash2,
  Undo2,
  Wand2,
} from 'lucide-vue-next';
import { api } from '../services/api';
import { useDataActions } from '../composables/useDataActions';
import { useWorkbenchStore } from '../stores/workbench';
import type { GeoJSONPolygon, SamPredictResponse, SamPromptPoint, ToolMode } from '../types';
import {
  buildVertexAndMidpointFeatures,
  clonePolygon,
  deletePolygonVertex,
  distanceMeters,
  insertPolygonVertex,
  makeRectPolygon,
  movePolygonVertex,
  polygonAreaMeters,
} from '../utils/geometry';

const store = useWorkbenchStore();
const { mountWanhua, submittingData } = useDataActions();

const EMPTY_FC = { type: 'FeatureCollection' as const, features: [] };

const TOOL_HINTS: Record<ToolMode, string> = {
  select: '点击选中建筑；按住 Shift 多选；选中后可切到「顶点编辑」或合并/规则化',
  sam_magic: 'SAM 2.1 智能魔棒：左键点击漏检厂房/储罐（右键点背景排除），Enter 确认入库，或开启「极速连点直出」',
  edit_vertices: '拖拽蓝色顶点调整轮廓；点击橙色边中点插点；右键顶点删除节点',
  draw_polygon: '左键逐点绘制多边形；双击或按 Enter 完成；按 Esc 取消',
  draw_rect: '点击矩形第一个角点，移动鼠标预览尺寸，再次点击完成新建建筑',
  draw_roi: '点击两个对角点框选 ROI 局部区域，随后点击顶部「AI 识别」秒级试跑',
  split_line: '先选中 1 栋粘连建筑，绘制穿过建筑的切分线，双击或按 Enter 执行拆分',
};

const containerRef = ref<HTMLDivElement | null>(null);
let map: maplibregl.Map | null = null;
let mapReady = false;
let resizeObserver: ResizeObserver | null = null;

// Transient interactive geometry state (non-reactive for silky 60fps mousemove)
let drawPts: Array<[number, number]> = [];
let hoverPt: [number, number] | null = null;
let dragVertex: {
  buildingId: number;
  ringIdx: number;
  vertIdx: number;
  draftPoly: GeoJSONPolygon;
} | null = null;

const cursorCoords = ref<[number, number] | null>(null);
const measureHint = ref('');

// SAM 2.1 interactive magic-wand state
const samPoints = ref<SamPromptPoint[]>([]);
const samPreview = ref<SamPredictResponse | null>(null);
const samLoading = ref(false);
const samRegularize = ref(true);
const samInstantCommit = ref(false);
const samCropBbox = ref<[number, number, number, number] | null>(null);
let samReqSeq = 0;

function syncSamOverlay() {
  if (!map || !mapReady) return;
  const zoneSrc = map.getSource('sam-zone') as GeoJSONSource | undefined;
  const prevSrc = map.getSource('sam-preview') as GeoJSONSource | undefined;
  const ptSrc = map.getSource('sam-points') as GeoJSONSource | undefined;
  if (!zoneSrc || !prevSrc || !ptSrc) return;

  if (store.toolMode !== 'sam_magic') {
    zoneSrc.setData(EMPTY_FC);
    prevSrc.setData(EMPTY_FC);
    ptSrc.setData(EMPTY_FC);
    return;
  }

  if (samCropBbox.value) {
    const [minx, miny, maxx, maxy] = samCropBbox.value;
    zoneSrc.setData({
      type: 'FeatureCollection',
      features: [
        {
          type: 'Feature',
          geometry: makeRectPolygon([minx, miny], [maxx, maxy]),
          properties: {},
        },
      ],
    } as unknown as GeoJSON.FeatureCollection);
  } else {
    zoneSrc.setData(EMPTY_FC);
  }

  if (samPreview.value) {
    const geom = samRegularize.value ? samPreview.value.footprint : samPreview.value.raw_footprint;
    prevSrc.setData({
      type: 'FeatureCollection',
      features: [{ type: 'Feature', geometry: geom, properties: {} }],
    } as unknown as GeoJSON.FeatureCollection);
  } else {
    prevSrc.setData(EMPTY_FC);
  }

  ptSrc.setData({
    type: 'FeatureCollection',
    features: samPoints.value.map((p, idx) => ({
      type: 'Feature',
      geometry: { type: 'Point', coordinates: [p.lng, p.lat] },
      properties: { label: p.label, idx },
    })),
  } as unknown as GeoJSON.FeatureCollection);
}

function clearSamDraft() {
  samReqSeq++;
  samPoints.value = [];
  samPreview.value = null;
  syncSamOverlay();
}

async function runSamPredict(pts: SamPromptPoint[]) {
  if (!store.activeProjectId || pts.length === 0) {
    samPreview.value = null;
    syncSamOverlay();
    return;
  }
  const reqId = ++samReqSeq;
  samLoading.value = true;
  try {
    const res = await api.samPredict({
      project_id: store.activeProjectId,
      points: pts,
      regularize: true,
      allow_circles: true,
      fill_holes_max_m2: 60,
    });
    if (reqId !== samReqSeq) return; // stale response
    samPreview.value = res;
    samCropBbox.value = res.crop_bbox_4326;
    syncSamOverlay();
  } catch (err) {
    if (reqId !== samReqSeq) return;
    store.pushToast('error', `SAM 2.1 抠图失败: ${(err as Error).message}`);
  } finally {
    if (reqId === samReqSeq) samLoading.value = false;
  }
}

async function confirmSamPreview() {
  if (!samPreview.value) return;
  const res = samPreview.value;
  const geom = samRegularize.value ? res.footprint : res.raw_footprint;
  clearSamDraft();
  try {
    await store.createBuildingWithHistory(geom);
    store.pushToast(
      'success',
      `SAM 2.1 已入库 (${res.area_m2.toFixed(0)} m² · IoU ${res.iou_score.toFixed(2)} · ${res.total_ms.toFixed(0)}ms)`
    );
  } catch (err) {
    store.pushToast('error', `入库失败: ${(err as Error).message}`);
  }
}

async function handleSamInstantClick(pt: [number, number]) {
  if (!store.activeProjectId) return;
  const reqId = ++samReqSeq;
  samPoints.value = [{ lng: pt[0], lat: pt[1], label: 1 }];
  syncSamOverlay();
  samLoading.value = true;
  try {
    const res = await api.samPredict({
      project_id: store.activeProjectId,
      points: [{ lng: pt[0], lat: pt[1], label: 1 }],
      regularize: true,
      allow_circles: true,
      fill_holes_max_m2: 60,
    });
    if (reqId !== samReqSeq) return;
    samCropBbox.value = res.crop_bbox_4326;
    const geom = samRegularize.value ? res.footprint : res.raw_footprint;
    samPoints.value = [];
    samPreview.value = null;
    syncSamOverlay();
    await store.createBuildingWithHistory(geom);
    store.pushToast(
      'success',
      `SAM 2.1 极速入库 (${res.area_m2.toFixed(0)} m² · ${res.cache_hit ? `缓存命中 ${res.decoder_ms.toFixed(0)}ms` : `首次编码 ${res.total_ms.toFixed(0)}ms`})`
    );
  } catch (err) {
    if (reqId !== samReqSeq) return;
    samPoints.value = [];
    syncSamOverlay();
    store.pushToast('error', `SAM 2.1 抠图失败: ${(err as Error).message}`);
  } finally {
    if (reqId === samReqSeq) samLoading.value = false;
  }
}

function syncDraftOverlay() {
  if (!map || !mapReady) return;
  const src = map.getSource('draft-overlay') as GeoJSONSource | undefined;
  if (!src) return;

  const mode = store.toolMode;
  const features: Array<Record<string, unknown>> = [];

  if ((mode === 'draw_rect' || mode === 'draw_roi') && drawPts.length === 1 && hoverPt) {
    const rect = makeRectPolygon(drawPts[0], hoverPt);
    features.push({
      type: 'Feature',
      geometry: rect,
      properties: { kind: mode === 'draw_roi' ? 'roi' : 'draft_poly' },
    });
    const wM = distanceMeters(drawPts[0], [hoverPt[0], drawPts[0][1]]);
    const hM = distanceMeters(drawPts[0], [drawPts[0][0], hoverPt[1]]);
    const areaM2 = polygonAreaMeters(rect);
    measureHint.value = `${wM.toFixed(1)}m × ${hM.toFixed(1)}m (${areaM2.toFixed(0)} m²)`;
  } else if (mode === 'draw_polygon' && drawPts.length >= 1) {
    const all = hoverPt ? [...drawPts, hoverPt] : [...drawPts];
    if (all.length >= 3) {
      features.push({
        type: 'Feature',
        geometry: { type: 'Polygon', coordinates: [[...all, all[0]]] },
        properties: { kind: 'draft_poly' },
      });
    }
    if (all.length >= 2) {
      features.push({
        type: 'Feature',
        geometry: { type: 'LineString', coordinates: all },
        properties: { kind: 'draft_line' },
      });
      const segLen = distanceMeters(all[all.length - 2], all[all.length - 1]);
      measureHint.value = `当前边长 ${segLen.toFixed(1)}m · 顶点数 ${drawPts.length}`;
    }
  } else if (mode === 'split_line' && drawPts.length >= 1) {
    const all = hoverPt ? [...drawPts, hoverPt] : [...drawPts];
    if (all.length >= 2) {
      features.push({
        type: 'Feature',
        geometry: { type: 'LineString', coordinates: all },
        properties: { kind: 'split_blade' },
      });
    }
  } else {
    measureHint.value = '';
  }

  src.setData({ type: 'FeatureCollection', features } as unknown as GeoJSON.FeatureCollection);
}

function syncVertexHandles(overridePoly?: GeoJSONPolygon, overrideId?: number) {
  if (!map || !mapReady) return;
  const vSrc = map.getSource('edit-vertices') as GeoJSONSource | undefined;
  const mSrc = map.getSource('edit-midpoints') as GeoJSONSource | undefined;
  if (!vSrc || !mSrc) return;

  if (store.toolMode !== 'edit_vertices' || store.selectedIds.length !== 1) {
    vSrc.setData(EMPTY_FC);
    mSrc.setData(EMPTY_FC);
    return;
  }
  const targetId = overrideId ?? store.selectedIds[0];
  const target = store.buildings.features.find((f) => f.properties.id === targetId);
  if (!target) {
    vSrc.setData(EMPTY_FC);
    mSrc.setData(EMPTY_FC);
    return;
  }
  const featToRender = overridePoly ? { ...target, geometry: overridePoly } : target;
  const { verticesFC, midpointsFC } = buildVertexAndMidpointFeatures(featToRender);
  vSrc.setData(verticesFC as unknown as GeoJSON.FeatureCollection);
  mSrc.setData(midpointsFC as unknown as GeoJSON.FeatureCollection);
}

async function finishDrawing() {
  const mode = store.toolMode;
  const pts = [...drawPts];
  drawPts = [];
  hoverPt = null;
  syncDraftOverlay();

  if (mode === 'draw_polygon' && pts.length >= 3) {
    const ring = [...pts, pts[0]];
    try {
      await store.createBuildingWithHistory({ type: 'Polygon', coordinates: [ring] });
      store.toolMode = 'select';
    } catch (err) {
      store.pushToast('error', `新建建筑失败: ${(err as Error).message}`);
    }
  } else if (mode === 'split_line' && pts.length >= 2) {
    if (store.selectedIds.length !== 1) {
      store.pushToast('error', '请先选中 1 栋需要拆分的建筑');
      return;
    }
    await store.splitBuildingByLine(store.selectedIds[0], pts);
  }
}

function syncSatelliteLayer() {
  if (!map || !mapReady) return;
  if (map.getLayer('sat-raster-layer')) map.removeLayer('sat-raster-layer');
  if (map.getSource('sat-raster')) map.removeSource('sat-raster');

  const sat = store.satelliteRaster;
  if (!sat?.tile_url) return;
  const cacheKey = sat.cog_path ? 'cog' : 'raw';
  map.addSource('sat-raster', {
    type: 'raster',
    tiles: [`${sat.tile_url}?src=${cacheKey}`],
    tileSize: 256,
    bounds: sat.bounds_4326 ?? undefined,
  });
  map.addLayer(
    {
      id: 'sat-raster-layer',
      type: 'raster',
      source: 'sat-raster',
      paint: { 'raster-opacity': 1 },
    },
    'buildings-fill'
  );
}

function syncDsmLayer() {
  if (!map || !mapReady) return;
  if (map.getLayer('dsm-raster-layer')) map.removeLayer('dsm-raster-layer');
  if (map.getSource('dsm-raster')) map.removeSource('dsm-raster');

  const dsm = store.elevationOverlayRaster;
  if (!store.showDsmOverlay || !dsm?.tile_url) return;
  map.addSource('dsm-raster', {
    type: 'raster',
    tiles: [dsm.tile_url],
    tileSize: 256,
    bounds: dsm.bounds_4326 ?? undefined,
  });
  map.addLayer(
    {
      id: 'dsm-raster-layer',
      type: 'raster',
      source: 'dsm-raster',
      paint: { 'raster-opacity': 0.55 },
    },
    'buildings-fill'
  );
}

function syncBuildingsLayer() {
  if (!map || !mapReady) return;
  const src = map.getSource('buildings') as GeoJSONSource | undefined;
  if (src) {
    src.setData(store.buildings as unknown as GeoJSON.FeatureCollection);
  }
  const selFilter: maplibregl.FilterSpecification = [
    'in',
    ['get', 'id'],
    ['literal', store.selectedIds],
  ];
  if (map.getLayer('buildings-selected-fill')) {
    map.setFilter('buildings-selected-fill', selFilter);
    map.setFilter('buildings-selected-outline', selFilter);
  }
  syncVertexHandles();
}

function syncRoiLayer() {
  if (!map || !mapReady) return;
  const src = map.getSource('roi-box') as GeoJSONSource | undefined;
  if (!src) return;
  if (!store.roiBbox) {
    src.setData(EMPTY_FC);
  } else {
    const [minx, miny, maxx, maxy] = store.roiBbox;
    src.setData({
      type: 'FeatureCollection',
      features: [
        {
          type: 'Feature',
          geometry: makeRectPolygon([minx, miny], [maxx, maxy]),
          properties: {},
        },
      ],
    } as unknown as GeoJSON.FeatureCollection);
  }
}

function applyFlyTo() {
  const target = store.flyToTarget;
  if (!map || !target) return;
  const run = () => {
    if (!map) return;
    if (target.bbox) {
      const [minx, miny, maxx, maxy] = target.bbox;
      map.fitBounds(
        [
          [minx, miny],
          [maxx, maxy],
        ],
        { padding: 50, maxZoom: 18.5, duration: 550 }
      );
    } else if (target.center) {
      map.flyTo({ center: target.center, zoom: target.zoom ?? 17, duration: 550 });
    }
  };
  if (mapReady) run();
  else map.once('load', run);
}

function handleKeyDown(e: KeyboardEvent) {
  const tag = (e.target as HTMLElement | null)?.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;

  if (store.toolMode === 'sam_magic') {
    if (e.key === 'Enter' && samPreview.value) {
      e.preventDefault();
      void confirmSamPreview();
      return;
    }
    if (e.key === 'Backspace' && samPoints.value.length > 0) {
      e.preventDefault();
      const next = samPoints.value.slice(0, -1);
      samPoints.value = next;
      if (next.length === 0) {
        clearSamDraft();
      } else {
        syncSamOverlay();
        void runSamPredict(next);
      }
      return;
    }
    if (e.key === 'Escape') {
      if (samPoints.value.length > 0 || samPreview.value) {
        clearSamDraft();
      } else {
        store.toolMode = 'select';
      }
      return;
    }
  }

  if (e.key === 'Escape') {
    drawPts = [];
    hoverPt = null;
    syncDraftOverlay();
    store.toolMode = 'select';
  } else if (e.key === 'Enter' && drawPts.length >= 2) {
    void finishDrawing();
  }
}

onMounted(() => {
  if (!containerRef.value) return;

  map = new maplibregl.Map({
    container: containerRef.value,
    style: {
      version: 8,
      sources: {},
      layers: [
        {
          id: 'bg-dark',
          type: 'background',
          paint: { 'background-color': '#0b101b' },
        },
      ],
    },
    center: [121.045, 37.69],
    zoom: 13,
    maxZoom: 21,
    doubleClickZoom: false,
  });

  map.addControl(new maplibregl.NavigationControl({ showCompass: true }), 'bottom-right');
  map.addControl(new maplibregl.ScaleControl({ unit: 'metric' }), 'bottom-right');

  map.on('load', () => {
    if (!map) return;
    mapReady = true;

    map.addSource('buildings', { type: 'geojson', data: EMPTY_FC });
    map.addLayer({
      id: 'buildings-fill',
      type: 'fill',
      source: 'buildings',
      paint: {
        'fill-color': [
          'match',
          ['get', 'height_source'],
          'ndsm',
          '#22c55e',
          'manual',
          '#3b82f6',
          '#f59e0b',
        ],
        'fill-opacity': 0.28,
      },
    });
    map.addLayer({
      id: 'buildings-outline',
      type: 'line',
      source: 'buildings',
      paint: {
        'line-color': [
          'match',
          ['get', 'height_source'],
          'ndsm',
          '#4ade80',
          'manual',
          '#60a5fa',
          '#fbbf24',
        ],
        'line-width': 1.8,
      },
    });
    map.addLayer({
      id: 'buildings-selected-fill',
      type: 'fill',
      source: 'buildings',
      filter: ['in', ['get', 'id'], ['literal', []]],
      paint: { 'fill-color': '#38bdf8', 'fill-opacity': 0.35 },
    });
    map.addLayer({
      id: 'buildings-selected-outline',
      type: 'line',
      source: 'buildings',
      filter: ['in', ['get', 'id'], ['literal', []]],
      paint: { 'line-color': '#38bdf8', 'line-width': 3 },
    });

    map.addSource('roi-box', { type: 'geojson', data: EMPTY_FC });
    map.addLayer({
      id: 'roi-fill',
      type: 'fill',
      source: 'roi-box',
      paint: { 'fill-color': '#06b6d4', 'fill-opacity': 0.1 },
    });
    map.addLayer({
      id: 'roi-line',
      type: 'line',
      source: 'roi-box',
      paint: { 'line-color': '#22d3ee', 'line-width': 2.2, 'line-dasharray': [4, 2] },
    });

    map.addSource('draft-overlay', { type: 'geojson', data: EMPTY_FC });
    map.addLayer({
      id: 'draft-fill',
      type: 'fill',
      source: 'draft-overlay',
      filter: ['==', ['geometry-type'], 'Polygon'],
      paint: { 'fill-color': '#38bdf8', 'fill-opacity': 0.22 },
    });
    map.addLayer({
      id: 'draft-line',
      type: 'line',
      source: 'draft-overlay',
      paint: {
        'line-color': ['match', ['get', 'kind'], 'split_blade', '#f43f5e', '#38bdf8'],
        'line-width': 2.5,
        'line-dasharray': [3, 2],
      },
    });

    map.addSource('edit-midpoints', { type: 'geojson', data: EMPTY_FC });
    map.addLayer({
      id: 'edit-midpoints-circle',
      type: 'circle',
      source: 'edit-midpoints',
      paint: {
        'circle-radius': 4.5,
        'circle-color': '#f59e0b',
        'circle-opacity': 0.85,
        'circle-stroke-color': '#0f172a',
        'circle-stroke-width': 1.5,
      },
    });

    map.addSource('edit-vertices', { type: 'geojson', data: EMPTY_FC });
    map.addLayer({
      id: 'edit-vertices-circle',
      type: 'circle',
      source: 'edit-vertices',
      paint: {
        'circle-radius': 6,
        'circle-color': '#38bdf8',
        'circle-stroke-color': '#ffffff',
        'circle-stroke-width': 2,
      },
    });

    // SAM 2.1 interactive magic-wand overlays
    map.addSource('sam-zone', { type: 'geojson', data: EMPTY_FC });
    map.addLayer({
      id: 'sam-zone-line',
      type: 'line',
      source: 'sam-zone',
      paint: {
        'line-color': '#14b8a6',
        'line-width': 1.2,
        'line-opacity': 0.55,
        'line-dasharray': [6, 4],
      },
    });

    map.addSource('sam-preview', { type: 'geojson', data: EMPTY_FC });
    map.addLayer({
      id: 'sam-preview-fill',
      type: 'fill',
      source: 'sam-preview',
      paint: { 'fill-color': '#06b6d4', 'fill-opacity': 0.38 },
    });
    map.addLayer({
      id: 'sam-preview-line',
      type: 'line',
      source: 'sam-preview',
      paint: { 'line-color': '#22d3ee', 'line-width': 2.8 },
    });

    map.addSource('sam-points', { type: 'geojson', data: EMPTY_FC });
    map.addLayer({
      id: 'sam-points-circle',
      type: 'circle',
      source: 'sam-points',
      paint: {
        'circle-radius': 6,
        'circle-color': ['match', ['get', 'label'], 1, '#22c55e', '#f43f5e'],
        'circle-stroke-color': '#ffffff',
        'circle-stroke-width': 2,
      },
    });

    syncSatelliteLayer();
    syncDsmLayer();
    syncBuildingsLayer();
    syncRoiLayer();
    syncSamOverlay();
    if (store.activeProject?.bounds) {
      const [minx, miny, maxx, maxy] = store.activeProject.bounds;
      map.fitBounds(
        [
          [minx, miny],
          [maxx, maxy],
        ],
        { padding: 40, duration: 0 }
      );
    }
  });

  // Mousemove: cursor readout, vertex dragging, draft preview
  map.on('mousemove', (e) => {
    const pt: [number, number] = [e.lngLat.lng, e.lngLat.lat];
    cursorCoords.value = pt;

    if (dragVertex && map) {
      const nextPoly = movePolygonVertex(dragVertex.draftPoly, dragVertex.ringIdx, dragVertex.vertIdx, pt);
      dragVertex.draftPoly = nextPoly;
      const bSrc = map.getSource('buildings') as GeoJSONSource | undefined;
      if (bSrc) {
        const updatedFC = {
          type: 'FeatureCollection',
          features: store.buildings.features.map((f) =>
            f.properties.id === dragVertex!.buildingId ? { ...f, geometry: nextPoly } : f
          ),
        };
        bSrc.setData(updatedFC as unknown as GeoJSON.FeatureCollection);
      }
      syncVertexHandles(nextPoly, dragVertex.buildingId);
      return;
    }

    if (drawPts.length > 0) {
      hoverPt = pt;
      syncDraftOverlay();
    }
  });

  // Start dragging a vertex
  map.on('mousedown', 'edit-vertices-circle', (e: MapLayerMouseEvent) => {
    if (store.toolMode !== 'edit_vertices' || e.originalEvent.button !== 0 || !map) return;
    const feat = e.features?.[0];
    if (!feat?.properties) return;
    const buildingId = Number(feat.properties.buildingId);
    const ringIdx = Number(feat.properties.ringIdx);
    const vertIdx = Number(feat.properties.vertIdx);
    const target = store.buildings.features.find((f) => f.properties.id === buildingId);
    if (!target) return;
    e.preventDefault();
    map.dragPan.disable();
    dragVertex = {
      buildingId,
      ringIdx,
      vertIdx,
      draftPoly: clonePolygon(target.geometry),
    };
  });

  // Finish dragging vertex -> commit with Undo/Redo
  map.on('mouseup', async () => {
    if (!dragVertex || !map) return;
    const drag = dragVertex;
    dragVertex = null;
    map.dragPan.enable();
    try {
      await store.updateBuildingWithHistory(
        drag.buildingId,
        { footprint: drag.draftPoly },
        `拖动修改建筑 #${drag.buildingId} 顶点`
      );
    } catch (err) {
      store.pushToast('error', `保存顶点失败: ${(err as Error).message}`);
    }
  });

  // Right-click vertex to delete
  map.on('contextmenu', 'edit-vertices-circle', async (e: MapLayerMouseEvent) => {
    if (store.toolMode !== 'edit_vertices') return;
    e.preventDefault();
    const feat = e.features?.[0];
    if (!feat?.properties) return;
    const buildingId = Number(feat.properties.buildingId);
    const ringIdx = Number(feat.properties.ringIdx);
    const vertIdx = Number(feat.properties.vertIdx);
    const target = store.buildings.features.find((f) => f.properties.id === buildingId);
    if (!target) return;
    const nextPoly = deletePolygonVertex(target.geometry, ringIdx, vertIdx);
    if (!nextPoly) {
      store.pushToast('error', '多边形至少需要保留 3 个顶点');
      return;
    }
    await store.updateBuildingWithHistory(
      buildingId,
      { footprint: nextPoly },
      `删除建筑 #${buildingId} 顶点`
    );
  });

  // Click edge midpoint to insert vertex
  map.on('click', 'edit-midpoints-circle', async (e: MapLayerMouseEvent) => {
    if (store.toolMode !== 'edit_vertices') return;
    const feat = e.features?.[0];
    if (!feat?.properties) return;
    const buildingId = Number(feat.properties.buildingId);
    const ringIdx = Number(feat.properties.ringIdx);
    const afterVertIdx = Number(feat.properties.afterVertIdx);
    const target = store.buildings.features.find((f) => f.properties.id === buildingId);
    if (!target) return;
    const pt: [number, number] = [e.lngLat.lng, e.lngLat.lat];
    const nextPoly = insertPolygonVertex(target.geometry, ringIdx, afterVertIdx, pt);
    await store.updateBuildingWithHistory(
      buildingId,
      { footprint: nextPoly },
      `建筑 #${buildingId} 边中点插点`
    );
  });

  // Right-click map for SAM 2.1 negative background exclusion prompt
  map.on('contextmenu', (e) => {
    if (store.toolMode !== 'sam_magic' || samInstantCommit.value) return;
    if (samPoints.value.length === 0) return;
    e.preventDefault();
    const next: SamPromptPoint[] = [...samPoints.value, { lng: e.lngLat.lng, lat: e.lngLat.lat, label: 0 }];
    samPoints.value = next;
    syncSamOverlay();
    void runSamPredict(next);
  });

  // Map clicks for select / SAM 2.1 / rect / ROI / polygon / split line
  map.on('click', async (e) => {
    if (!map) return;
    const mode = store.toolMode;
    const pt: [number, number] = [e.lngLat.lng, e.lngLat.lat];

    if (mode === 'sam_magic') {
      if (!store.satelliteRaster) {
        store.pushToast('error', '请先挂载卫星影像再使用 SAM 2.1 一键点抠');
        return;
      }
      if (samInstantCommit.value) {
        await handleSamInstantClick(pt);
      } else {
        const next: SamPromptPoint[] = [...samPoints.value, { lng: pt[0], lat: pt[1], label: 1 }];
        samPoints.value = next;
        syncSamOverlay();
        await runSamPredict(next);
      }
      return;
    }

    if (mode === 'select' || mode === 'edit_vertices') {
      const handleHits = map.queryRenderedFeatures(e.point, {
        layers: ['edit-vertices-circle', 'edit-midpoints-circle'].filter((id) =>
          Boolean(map?.getLayer(id))
        ),
      });
      if (handleHits.length > 0) return;

      const hits = map.queryRenderedFeatures(e.point, { layers: ['buildings-fill'] });
      if (hits.length > 0 && hits[0].properties?.id !== undefined) {
        store.toggleSelectId(Number(hits[0].properties.id), Boolean(e.originalEvent.shiftKey));
      } else if (!e.originalEvent.shiftKey) {
        store.setSelectedIds([]);
      }
      return;
    }

    if (mode === 'draw_roi') {
      if (drawPts.length === 0) {
        drawPts = [pt];
        hoverPt = pt;
        syncDraftOverlay();
      } else {
        const a = drawPts[0];
        const bbox: [number, number, number, number] = [
          Math.min(a[0], pt[0]),
          Math.min(a[1], pt[1]),
          Math.max(a[0], pt[0]),
          Math.max(a[1], pt[1]),
        ];
        drawPts = [];
        hoverPt = null;
        syncDraftOverlay();
        store.roiBbox = bbox;
        store.toolMode = 'select';
        store.pushToast('success', '已框选 ROI 区域，可点击顶部「AI 识别」快速推理');
      }
      return;
    }

    if (mode === 'draw_rect') {
      if (drawPts.length === 0) {
        drawPts = [pt];
        hoverPt = pt;
        syncDraftOverlay();
      } else {
        const rect = makeRectPolygon(drawPts[0], pt);
        drawPts = [];
        hoverPt = null;
        syncDraftOverlay();
        try {
          await store.createBuildingWithHistory(rect);
          store.toolMode = 'select';
        } catch (err) {
          store.pushToast('error', `新建矩形建筑失败: ${(err as Error).message}`);
        }
      }
      return;
    }

    if (mode === 'draw_polygon' || mode === 'split_line') {
      drawPts = [...drawPts, pt];
      hoverPt = pt;
      syncDraftOverlay();
    }
  });

  map.on('dblclick', (e) => {
    const mode = store.toolMode;
    if (mode === 'draw_polygon' || mode === 'split_line') {
      e.preventDefault();
      if (drawPts.length > 2) {
        drawPts = drawPts.slice(0, -1);
      }
      void finishDrawing();
    }
  });

  resizeObserver = new ResizeObserver(() => {
    map?.resize();
  });
  resizeObserver.observe(containerRef.value);
  window.addEventListener('keydown', handleKeyDown);
});

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeyDown);
  resizeObserver?.disconnect();
  mapReady = false;
  map?.remove();
  map = null;
});

// Reactive watches syncing Pinia state to MapLibre layers
watch(() => [store.satelliteRaster?.id, store.satelliteRaster?.cog_path], syncSatelliteLayer);
watch(() => [store.showDsmOverlay, store.elevationOverlayRaster?.id], syncDsmLayer);
watch(() => [store.buildings, store.selectedIds, store.toolMode], syncBuildingsLayer, { deep: false });
watch(() => store.roiBbox, syncRoiLayer);
watch(() => store.flyToTarget, applyFlyTo);

watch(
  () => store.toolMode,
  (mode) => {
    drawPts = [];
    hoverPt = null;
    syncDraftOverlay();
    syncVertexHandles();
    if (mode !== 'sam_magic') {
      clearSamDraft();
    } else {
      syncSamOverlay();
    }
    if (map) {
      map.getCanvas().style.cursor = mode === 'select' || mode === 'edit_vertices' ? '' : 'crosshair';
    }
  }
);

watch(samRegularize, syncSamOverlay);
watch(
  () => store.activeProjectId,
  () => {
    samCropBbox.value = null;
    clearSamDraft();
  }
);

const toolItems: Array<{ mode: ToolMode; title: string }> = [
  { mode: 'select', title: '选择 / Shift多选' },
  { mode: 'sam_magic', title: 'SAM 2.1 智能魔棒一键点抠（专治园区漏检储罐/厂房）' },
  { mode: 'edit_vertices', title: '顶点级精修 (拖拽/插点/删点)' },
  { mode: 'draw_polygon', title: '绘制自由多边形建筑' },
  { mode: 'draw_rect', title: '绘制矩形建筑' },
  { mode: 'draw_roi', title: '框选局部 AI 识别 ROI' },
  { mode: 'split_line', title: '划线拆分粘连建筑 (Split)' },
];
</script>

<template>
  <div class="relative h-full w-full overflow-hidden bg-gis-bg">
    <div ref="containerRef" class="h-full w-full" />

    <!-- Left tool rail: editing tools, selection actions, history -->
    <div class="float-panel absolute left-3 top-3 z-10 flex flex-col gap-0.5 p-1">
      <a-tooltip v-for="t in toolItems" :key="t.mode" :title="t.title" placement="right">
        <a-button
          :type="store.toolMode === t.mode ? 'primary' : 'text'"
          size="small"
          class="!h-8 !w-8 !p-0"
          @click="store.toolMode = t.mode"
        >
          <template #icon>
            <MousePointer2 v-if="t.mode === 'select'" class="h-4 w-4" />
            <Wand2 v-else-if="t.mode === 'sam_magic'" :class="['h-4 w-4', store.toolMode !== 'sam_magic' && 'text-cyan-300']" />
            <Edit3 v-else-if="t.mode === 'edit_vertices'" class="h-4 w-4" />
            <Pentagon v-else-if="t.mode === 'draw_polygon'" class="h-4 w-4" />
            <Square v-else-if="t.mode === 'draw_rect'" class="h-4 w-4" />
            <Crop v-else-if="t.mode === 'draw_roi'" class="h-4 w-4" />
            <Scissors v-else class="h-4 w-4" />
          </template>
        </a-button>
      </a-tooltip>

      <div class="my-1 h-px bg-gis-border" />

      <a-tooltip title="合并选中的建筑" placement="right">
        <a-button type="text" size="small" class="!h-8 !w-8 !p-0" :disabled="store.selectedIds.length < 2" @click="store.mergeSelected()">
          <template #icon><Combine class="h-4 w-4" /></template>
        </a-button>
      </a-tooltip>
      <a-tooltip title="直角规则化轮廓" placement="right">
        <a-button type="text" size="small" class="!h-8 !w-8 !p-0" :disabled="store.selectedIds.length === 0" @click="store.regularizeSelected()">
          <template #icon><Sparkles class="h-4 w-4 text-emerald-400" /></template>
        </a-button>
      </a-tooltip>
      <a-tooltip title="删除选中的建筑" placement="right">
        <a-button type="text" size="small" class="!h-8 !w-8 !p-0" :disabled="store.selectedIds.length === 0" @click="store.deleteSelectedWithHistory()">
          <template #icon><Trash2 class="h-4 w-4 text-red-400" /></template>
        </a-button>
      </a-tooltip>

      <div class="my-1 h-px bg-gis-border" />

      <a-tooltip title="撤销（Cmd/Ctrl + Z）" placement="right">
        <a-button type="text" size="small" class="!h-8 !w-8 !p-0" :disabled="store.undoStack.length === 0" @click="store.undo()">
          <template #icon><Undo2 class="h-4 w-4" /></template>
        </a-button>
      </a-tooltip>
      <a-tooltip title="重做（Cmd/Ctrl + Shift + Z）" placement="right">
        <a-button type="text" size="small" class="!h-8 !w-8 !p-0" :disabled="store.redoStack.length === 0" @click="store.redo()">
          <template #icon><Redo2 class="h-4 w-4" /></template>
        </a-button>
      </a-tooltip>

      <template v-if="store.elevationOverlayRaster">
        <div class="my-1 h-px bg-gis-border" />
        <a-tooltip title="切换 DSM / nDSM 高程叠层" placement="right">
          <a-button
            :type="store.showDsmOverlay ? 'primary' : 'text'"
            size="small"
            class="!h-8 !w-8 !p-0"
            @click="store.showDsmOverlay = !store.showDsmOverlay"
          >
            <template #icon><Layers :class="['h-4 w-4', !store.showDsmOverlay && 'text-amber-400']" /></template>
          </a-button>
        </a-tooltip>
      </template>
    </div>

    <!-- Tool hint or live measurement (adapts cleanly to 2D vs split mode without overlapping top switcher) -->
    <div
      :class="[
        'float-panel pointer-events-none absolute z-10 flex items-center gap-2 rounded-full px-3.5 py-1 text-[11px] text-slate-200',
        store.viewMode === 'split'
          ? 'left-[58px] top-3 max-w-[calc(100%-210px)]'
          : 'left-1/2 top-[52px] max-w-[68%] -translate-x-1/2',
      ]"
    >
      <span
        :class="[
          'h-1.5 w-1.5 shrink-0 rounded-full',
          store.toolMode === 'sam_magic' ? 'bg-cyan-400' : 'bg-sky-400',
        ]"
      />
      <span class="truncate">{{ measureHint || TOOL_HINTS[store.toolMode] }}</span>
    </div>

    <!-- 2D Empty State Onboarding -->
    <div
      v-if="!store.satelliteRaster"
      class="pointer-events-none absolute inset-0 z-10 flex items-center justify-center p-4"
    >
      <div class="float-panel pointer-events-auto max-w-sm px-6 py-5 text-center">
        <div class="mx-auto mb-2.5 flex h-9 w-9 items-center justify-center rounded-lg bg-sky-500/15 text-sky-400 ring-1 ring-inset ring-sky-500/30">
          <FolderOpen class="h-4 w-4" />
        </div>
        <div class="text-sm font-semibold text-slate-100">尚未接入卫星影像</div>
        <p class="mt-1 text-xs leading-relaxed text-slate-400">
          在顶部步骤「1 接入数据」中挂载本机 GeoTIFF 或上传影像，系统会自动生成 COG 金字塔并支持 AI 识别与 2D 精修。
        </p>
        <div v-if="store.health?.sample_satellite_available" class="mt-3.5 flex justify-center">
          <a-button type="primary" size="small" :loading="submittingData" @click="mountWanhua">
            <template #icon><FolderOpen class="h-3.5 w-3.5" /></template>
            一键挂载样例 wanhua.tif
          </a-button>
        </div>
      </div>
    </div>

    <!-- SAM 2.1 floating control bar (stacked cleanly above bottom legend) -->
    <div
      v-if="store.toolMode === 'sam_magic'"
      class="float-panel absolute bottom-12 left-1/2 z-20 flex w-max max-w-[calc(100%-24px)] -translate-x-1/2 flex-wrap items-center justify-center gap-3 !border-cyan-500/40 px-3.5 py-2 text-xs"
    >
      <span class="flex items-center gap-1.5 font-medium text-cyan-300">
        <Loader2 v-if="samLoading" class="h-3.5 w-3.5 animate-spin" />
        <Wand2 v-else class="h-3.5 w-3.5" />
        SAM 2.1 魔棒
      </span>

      <div class="h-4 w-px bg-gis-border" />

      <a-checkbox v-model:checked="samInstantCommit" class="!text-slate-200">极速连点直出</a-checkbox>
      <a-checkbox v-model:checked="samRegularize" class="!text-slate-200">直角 / 圆罐规则化</a-checkbox>

      <template v-if="samPreview">
        <div class="h-4 w-px bg-gis-border" />
        <span class="font-mono text-[11px] tabular-nums text-cyan-200">
          {{ samPreview.area_m2.toFixed(0) }} m²，IoU {{ samPreview.iou_score.toFixed(2) }}，
          {{ samPreview.cache_hit ? `缓存 ${samPreview.decoder_ms.toFixed(0)}ms` : `${samPreview.total_ms.toFixed(0)}ms` }}
        </span>
        <a-button type="primary" size="small" @click="confirmSamPreview">
          <template #icon><Check class="h-3.5 w-3.5" /></template>
          确认入库（Enter）
        </a-button>
        <a-button size="small" @click="clearSamDraft">
          <template #icon><RotateCcw class="h-3.5 w-3.5" /></template>
          重选
        </a-button>
      </template>
      <span v-else-if="!samLoading" class="text-[11px] text-slate-400">
        {{ samInstantCommit ? '点击漏检的储罐或厂房，即刻抠图入库' : '左键点目标，右键点背景排除，Backspace 撤回上一个点' }}
      </span>
    </div>

    <!-- Legend & cursor coordinates -->
    <div class="float-panel absolute bottom-3 left-3 z-10 flex items-center gap-3 px-2.5 py-1.5 text-[11px]">
      <span class="flex items-center gap-1.5 text-slate-300"><span class="src-dot src-dot--ndsm" />nDSM 实测</span>
      <span class="flex items-center gap-1.5 text-slate-300"><span class="src-dot src-dot--default" />默认待核</span>
      <span class="flex items-center gap-1.5 text-slate-300"><span class="src-dot src-dot--manual" />人工精修</span>
      <span v-if="cursorCoords" class="border-l border-gis-border pl-2 font-mono tabular-nums text-slate-400">
        {{ cursorCoords[1].toFixed(5) }}°N，{{ cursorCoords[0].toFixed(5) }}°E
      </span>
    </div>
  </div>
</template>
