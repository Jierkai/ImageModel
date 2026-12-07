<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue';
import * as Cesium from 'cesium';
import { Box, Crosshair, Eye, X } from 'lucide-vue-next';
import { useWorkbenchStore } from '../stores/workbench';
import { polygonCentroid } from '../utils/geometry';

type ColorMode = 'pbr_white' | 'height_source';

const store = useWorkbenchStore();

const containerRef = ref<HTMLDivElement | null>(null);
let viewer: Cesium.Viewer | null = null;
let tileset: Cesium.Cesium3DTileset | null = null;
let satLayer: Cesium.ImageryLayer | null = null;
let screenHandler: Cesium.ScreenSpaceEventHandler | null = null;
let resizeObserver: ResizeObserver | null = null;

// Dynamic 60fps editable building + Z-axis drag Gizmo entities
let dynamicEntities: {
  building: Cesium.Entity | null;
  stem: Cesium.Entity | null;
  handle: Cesium.Entity | null;
} = { building: null, stem: null, handle: null };

const gizmoState = {
  active: false,
  dragging: false,
  buildingId: -1,
  baseHeight: 0,
  liveHeight: 12,
  floorHeight: 3,
  centroid: [0, 0] as [number, number],
  dragStartY: 0,
  dragStartHeight: 12,
  metersPerPixel: 0.25,
};

const colorMode = ref<ColorMode>('pbr_white');
const colorOptions = [
  { value: 'pbr_white', label: '白模原色' },
  { value: 'height_source', label: '高度来源' },
];
const opacity = ref(0.96);
const liveHud = ref<{ id: number; height: number; floors: number; dragging: boolean } | null>(null);

function onColorModeChange(val: string | number) {
  colorMode.value = val as ColorMode;
}

function applyTilesetStyle(
  ts: Cesium.Cesium3DTileset | null,
  hideBuildingId: number | null,
  mode: ColorMode,
  alpha: number
) {
  if (!ts) return;
  const styleDef: Record<string, unknown> = {};
  if (hideBuildingId !== null) {
    styleDef.show = `\${building_id} !== ${hideBuildingId}`;
  }
  if (mode === 'height_source') {
    styleDef.color = {
      conditions: [
        ["${height_source} === 'ndsm'", `color('#22c55e', ${alpha})`],
        ["${height_source} === 'manual'", `color('#3b82f6', ${alpha})`],
        ['true', `color('#f59e0b', ${alpha})`],
      ],
    };
  } else if (alpha < 0.99) {
    styleDef.color = `color('white', ${alpha})`;
  }
  ts.style = Object.keys(styleDef).length > 0 ? new Cesium.Cesium3DTileStyle(styleDef) : undefined;
}

function clearDynamicGizmo() {
  if (!viewer || viewer.isDestroyed()) return;
  if (dynamicEntities.building) viewer.entities.remove(dynamicEntities.building);
  if (dynamicEntities.stem) viewer.entities.remove(dynamicEntities.stem);
  if (dynamicEntities.handle) viewer.entities.remove(dynamicEntities.handle);
  dynamicEntities = { building: null, stem: null, handle: null };
  gizmoState.active = false;
  gizmoState.dragging = false;
  liveHud.value = null;
}

function syncSatelliteImagery() {
  if (!viewer || viewer.isDestroyed()) return;
  if (satLayer) {
    viewer.imageryLayers.remove(satLayer, true);
    satLayer = null;
  }
  const sat = store.satelliteRaster;
  if (!sat?.tile_url) return;
  const b = sat.bounds_4326;
  const rect = b ? Cesium.Rectangle.fromDegrees(b[0], b[1], b[2], b[3]) : undefined;
  const provider = new Cesium.UrlTemplateImageryProvider({
    url: `${sat.tile_url}?src=${sat.cog_path ? 'cog' : 'raw'}`,
    rectangle: rect,
    maximumLevel: 20,
    tileWidth: 256,
    tileHeight: 256,
  });
  satLayer = viewer.imageryLayers.addImageryProvider(provider);
  if (rect && !tileset) {
    viewer.camera.flyTo({ destination: rect, duration: 0.8 });
  }
}

let tilesetLoadSeq = 0;
async function syncTileset() {
  if (!viewer || viewer.isDestroyed()) return;
  const seq = ++tilesetLoadSeq;

  if (!store.activeProject?.tiles3d_ready || !store.activeProject?.tiles3d_url) {
    if (tileset) {
      viewer.scene.primitives.remove(tileset);
      tileset = null;
    }
    return;
  }

  const url = `/api/exports/projects/${store.activeProject.id}/tiles3d/tileset.json?v=${store.tiles3dVersion}`;
  try {
    const hadPrev = Boolean(tileset);
    const nextTs = await Cesium.Cesium3DTileset.fromUrl(url, {
      skipLevelOfDetail: false,
    });
    if (seq !== tilesetLoadSeq || !viewer || viewer.isDestroyed()) return;

    applyTilesetStyle(
      nextTs,
      store.selectedSingleFeature ? store.selectedSingleFeature.properties.id : null,
      colorMode.value,
      opacity.value
    );

    viewer.scene.primitives.add(nextTs);
    if (tileset) {
      viewer.scene.primitives.remove(tileset);
    }
    tileset = nextTs;

    if (!hadPrev) {
      await viewer.zoomTo(
        nextTs,
        new Cesium.HeadingPitchRange(0.35, -0.65, Math.max(350, nextTs.boundingSphere.radius * 2.2))
      );
    }
  } catch (err) {
    console.warn('3D Tiles load skipped/failed:', err);
  }
}

function syncDynamicSelectionGizmo() {
  if (!viewer || viewer.isDestroyed()) return;
  clearDynamicGizmo();

  const feat = store.selectedSingleFeature;
  if (!feat) {
    applyTilesetStyle(tileset, null, colorMode.value, opacity.value);
    return;
  }

  const props = feat.properties;
  const coords = feat.geometry.coordinates;
  if (!coords.length || coords[0].length < 4) return;

  // 1. Hide ONLY selected building in static 3D Tileset
  applyTilesetStyle(tileset, props.id, colorMode.value, opacity.value);

  // 2. Hole-aware PolygonHierarchy
  const outerFlat = coords[0].flatMap(([lon, lat]) => [lon, lat]);
  const holes = coords
    .slice(1)
    .filter((ring) => ring.length >= 4)
    .map(
      (ring) =>
        new Cesium.PolygonHierarchy(
          Cesium.Cartesian3.fromDegreesArray(ring.flatMap(([lon, lat]) => [lon, lat]))
        )
    );
  const hierarchy = new Cesium.PolygonHierarchy(Cesium.Cartesian3.fromDegreesArray(outerFlat), holes);

  const centroid = polygonCentroid(feat.geometry);
  gizmoState.active = true;
  gizmoState.dragging = false;
  gizmoState.buildingId = props.id;
  gizmoState.baseHeight = props.base_height;
  gizmoState.liveHeight = props.height;
  gizmoState.floorHeight = Math.max(1.5, props.floor_height);
  gizmoState.centroid = centroid;

  liveHud.value = {
    id: props.id,
    height: props.height,
    floors: props.floors,
    dragging: false,
  };

  // 3. Dynamic 60fps extruded building entity
  const buildingEntity = viewer.entities.add({
    polygon: {
      hierarchy,
      height: props.base_height,
      extrudedHeight: new Cesium.CallbackProperty(
        () => gizmoState.baseHeight + gizmoState.liveHeight,
        false
      ),
      material: Cesium.Color.fromCssColorString('#38bdf8').withAlpha(0.82),
      outline: true,
      outlineColor: Cesium.Color.fromCssColorString('#e0f2fe'),
    },
  });

  // 4. Vertical Z-axis Gizmo stem
  const stemEntity = viewer.entities.add({
    polyline: {
      positions: new Cesium.CallbackProperty(
        () => [
          Cesium.Cartesian3.fromDegrees(
            gizmoState.centroid[0],
            gizmoState.centroid[1],
            gizmoState.baseHeight + gizmoState.liveHeight
          ),
          Cesium.Cartesian3.fromDegrees(
            gizmoState.centroid[0],
            gizmoState.centroid[1],
            gizmoState.baseHeight + gizmoState.liveHeight + 10
          ),
        ],
        false
      ),
      width: 3,
      material: Cesium.Color.fromCssColorString('#38bdf8'),
    },
  });

  // 5. Draggable Z-axis top handle + floating height/floor ruler label
  const handleEntity = viewer.entities.add({
    position: new Cesium.CallbackProperty(
      () =>
        Cesium.Cartesian3.fromDegrees(
          gizmoState.centroid[0],
          gizmoState.centroid[1],
          gizmoState.baseHeight + gizmoState.liveHeight + 10
        ),
      false
    ) as unknown as Cesium.PositionProperty,
    point: {
      pixelSize: 15,
      color: Cesium.Color.fromCssColorString('#0ea5e9'),
      outlineColor: Cesium.Color.WHITE,
      outlineWidth: 2.5,
      disableDepthTestDistance: Number.POSITIVE_INFINITY,
    },
    label: {
      text: new Cesium.CallbackProperty(
        () =>
          `↕ ${gizmoState.liveHeight.toFixed(1)} m (~${Math.max(1, Math.round(gizmoState.liveHeight / gizmoState.floorHeight))}层)`,
        false
      ),
      font: 'bold 13px monospace',
      fillColor: Cesium.Color.WHITE,
      showBackground: true,
      backgroundColor: Cesium.Color.fromCssColorString('#0f172a').withAlpha(0.88),
      pixelOffset: new Cesium.Cartesian2(0, -24),
      disableDepthTestDistance: Number.POSITIVE_INFINITY,
    },
  });

  dynamicEntities = {
    building: buildingEntity,
    stem: stemEntity,
    handle: handleEntity,
  };
}

function handleFlyToTileset() {
  if (!viewer || viewer.isDestroyed()) return;
  if (tileset) {
    void viewer.zoomTo(
      tileset,
      new Cesium.HeadingPitchRange(0.35, -0.65, Math.max(300, tileset.boundingSphere.radius * 2.0))
    );
  } else if (store.activeProject?.bounds) {
    const [minx, miny, maxx, maxy] = store.activeProject.bounds;
    viewer.camera.flyTo({ destination: Cesium.Rectangle.fromDegrees(minx, miny, maxx, maxy) });
  }
}

function handleKeyDown(e: KeyboardEvent) {
  if (e.key === 'Escape' && store.selectedIds.length > 0) {
    const tag = (e.target as HTMLElement | null)?.tagName;
    if (tag === 'INPUT' || tag === 'TEXTAREA') return;
    if (store.viewMode === '3d') {
      store.setSelectedIds([]);
    }
  }
}

onMounted(() => {
  if (!containerRef.value) return;

  viewer = new Cesium.Viewer(containerRef.value, {
    baseLayer: false,
    baseLayerPicker: false,
    geocoder: false,
    homeButton: false,
    sceneModePicker: false,
    navigationHelpButton: false,
    animation: false,
    timeline: false,
    fullscreenButton: false,
    infoBox: false,
    selectionIndicator: false,
    shadows: true,
    requestRenderMode: false,
  });

  viewer.scene.globe.baseColor = Cesium.Color.fromCssColorString('#0f172a');
  viewer.scene.backgroundColor = Cesium.Color.fromCssColorString('#0b101b');
  viewer.scene.globe.depthTestAgainstTerrain = false;

  viewer.imageryLayers.addImageryProvider(
    new Cesium.GridImageryProvider({
      cells: 8,
      color: Cesium.Color.fromCssColorString('#1e293b'),
      glowColor: Cesium.Color.fromCssColorString('#0f172a'),
      backgroundColor: Cesium.Color.fromCssColorString('#0b101b'),
    })
  );

  screenHandler = new Cesium.ScreenSpaceEventHandler(viewer.scene.canvas);

  screenHandler.setInputAction((movement: Cesium.ScreenSpaceEventHandler.PositionedEvent) => {
    if (!viewer) return;
    const picked = viewer.scene.pick(movement.position);
    if (!Cesium.defined(picked)) return;

    if (picked.id && picked.id === dynamicEntities.handle && gizmoState.active) {
      gizmoState.dragging = true;
      gizmoState.dragStartY = movement.position.y;
      gizmoState.dragStartHeight = gizmoState.liveHeight;

      const roofPos = Cesium.Cartesian3.fromDegrees(
        gizmoState.centroid[0],
        gizmoState.centroid[1],
        gizmoState.baseHeight + gizmoState.liveHeight
      );
      const dist = Cesium.Cartesian3.distance(viewer.camera.positionWC, roofPos);
      const frustum = viewer.camera.frustum as Cesium.PerspectiveFrustum;
      if (typeof frustum.getPixelDimensions === 'function') {
        const dims = frustum.getPixelDimensions(
          viewer.scene.drawingBufferWidth,
          viewer.scene.drawingBufferHeight,
          dist,
          viewer.resolutionScale,
          new Cesium.Cartesian2()
        );
        gizmoState.metersPerPixel = Math.max(0.03, Math.min(2.5, dims.y * 1.15));
      } else {
        gizmoState.metersPerPixel = Math.max(0.05, dist * 0.0012);
      }

      viewer.scene.screenSpaceCameraController.enableInputs = false;
      liveHud.value = {
        id: gizmoState.buildingId,
        height: gizmoState.liveHeight,
        floors: Math.max(1, Math.round(gizmoState.liveHeight / gizmoState.floorHeight)),
        dragging: true,
      };
    }
  }, Cesium.ScreenSpaceEventType.LEFT_DOWN);

  screenHandler.setInputAction((movement: Cesium.ScreenSpaceEventHandler.MotionEvent) => {
    if (!gizmoState.dragging) return;
    const dyPx = gizmoState.dragStartY - movement.endPosition.y;
    const nextH = Math.max(
      2.0,
      Math.min(400.0, gizmoState.dragStartHeight + dyPx * gizmoState.metersPerPixel)
    );
    gizmoState.liveHeight = Math.round(nextH * 10) / 10;
    liveHud.value = {
      id: gizmoState.buildingId,
      height: gizmoState.liveHeight,
      floors: Math.max(1, Math.round(gizmoState.liveHeight / gizmoState.floorHeight)),
      dragging: true,
    };
  }, Cesium.ScreenSpaceEventType.MOUSE_MOVE);

  screenHandler.setInputAction(async () => {
    if (!gizmoState.dragging || !viewer) return;
    gizmoState.dragging = false;
    viewer.scene.screenSpaceCameraController.enableInputs = true;

    const finalH = gizmoState.liveHeight;
    const bid = gizmoState.buildingId;
    liveHud.value = {
      id: bid,
      height: finalH,
      floors: Math.max(1, Math.round(finalH / gizmoState.floorHeight)),
      dragging: false,
    };

    if (Math.abs(finalH - gizmoState.dragStartHeight) >= 0.05) {
      try {
        await store.updateBuildingWithHistory(
          bid,
          {
            height: finalH,
            floors: Math.max(1, Math.round(finalH / gizmoState.floorHeight)),
            height_source: 'manual',
          },
          `3D 拖拽调节建筑 #${bid} 高度为 ${finalH.toFixed(1)}m`
        );
      } catch (err) {
        store.pushToast('error', `保存高度失败: ${(err as Error).message}`);
      }
    }
  }, Cesium.ScreenSpaceEventType.LEFT_UP);

  screenHandler.setInputAction((movement: Cesium.ScreenSpaceEventHandler.PositionedEvent) => {
    if (gizmoState.dragging || !viewer) return;
    const picked = viewer.scene.pick(movement.position);
    if (!Cesium.defined(picked)) {
      store.setSelectedIds([]);
      return;
    }
    if (picked.id && (picked.id === dynamicEntities.handle || picked.id === dynamicEntities.building)) {
      return;
    }
    if (picked instanceof Cesium.Cesium3DTileFeature) {
      const rawBid = picked.getProperty('building_id');
      if (rawBid !== undefined && rawBid !== null) {
        store.setSelectedIds([Number(rawBid)]);
      }
    }
  }, Cesium.ScreenSpaceEventType.LEFT_CLICK);

  resizeObserver = new ResizeObserver(() => {
    if (viewer && !viewer.isDestroyed()) viewer.resize();
  });
  resizeObserver.observe(containerRef.value);

  syncSatelliteImagery();
  void syncTileset();
  syncDynamicSelectionGizmo();
  window.addEventListener('keydown', handleKeyDown);
});

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeyDown);
  resizeObserver?.disconnect();
  screenHandler?.destroy();
  if (viewer && !viewer.isDestroyed()) {
    viewer.destroy();
  }
  viewer = null;
  tileset = null;
  satLayer = null;
});

watch(() => [store.satelliteRaster?.id, store.satelliteRaster?.cog_path], syncSatelliteImagery);
watch(
  () => [store.activeProject?.id, store.activeProject?.tiles3d_ready, store.tiles3dVersion],
  () => {
    void syncTileset();
  }
);
watch(
  () => [
    store.selectedSingleFeature?.properties.id,
    store.selectedSingleFeature?.properties.version,
    store.selectedSingleFeature?.properties.height,
  ],
  syncDynamicSelectionGizmo
);
watch([colorMode, opacity], () => {
  applyTilesetStyle(
    tileset,
    store.selectedSingleFeature ? store.selectedSingleFeature.properties.id : null,
    colorMode.value,
    opacity.value
  );
});
watch(
  () => store.flyToTarget,
  (target) => {
    if (!viewer || viewer.isDestroyed() || !target?.bbox) return;
    const [minx, miny, maxx, maxy] = target.bbox;
    const pad = Math.max(0.0008, Math.max(maxx - minx, maxy - miny) * 1.4);
    viewer.camera.flyTo({
      destination: Cesium.Rectangle.fromDegrees(minx - pad, miny - pad, maxx + pad, maxy + pad),
      orientation: { heading: 0.25, pitch: Cesium.Math.toRadians(-48), roll: 0 },
      duration: 0.7,
    });
  }
);
</script>

<template>
  <div class="relative h-full w-full overflow-hidden bg-gis-bg">
    <div ref="containerRef" class="h-full w-full" />

    <!-- View controls -->
    <div class="float-panel absolute right-3 top-3 z-10 flex items-center gap-2 p-1.5 text-xs">
      <a-segmented :value="colorMode" :options="colorOptions" size="small" @change="onColorModeChange" />
      <div class="h-4 w-px bg-gis-border" />
      <a-tooltip title="白模透明度">
        <div class="flex items-center gap-1.5 px-1">
          <Eye class="h-3.5 w-3.5 shrink-0 text-slate-400" />
          <a-slider v-model:value="opacity" :min="0.3" :max="1" :step="0.05" :tooltip-open="false" class="!my-0 !w-16" />
          <span class="w-8 text-right font-mono text-[11px] tabular-nums text-slate-400">{{ Math.round(opacity * 100) }}%</span>
        </div>
      </a-tooltip>
      <a-tooltip title="定位到建筑白模">
        <a-button size="small" type="text" class="!h-6 !w-6 !p-0" @click="handleFlyToTileset">
          <template #icon><Crosshair class="h-3.5 w-3.5 text-sky-400" /></template>
        </a-button>
      </a-tooltip>
    </div>

    <!-- Live drag height readout -->
    <div v-if="liveHud" class="float-panel absolute bottom-3 left-3 z-10 flex items-start gap-3 !border-sky-500/40 px-3 py-2 text-xs">
      <div>
        <div class="flex items-center gap-1.5 text-[11px] text-sky-400">
          <span :class="['h-1.5 w-1.5 rounded-full bg-sky-400', liveHud.dragging && 'animate-ping']" />
          <span>{{ liveHud.dragging ? '正在拖拽调高（松开自动保存）' : '拖动建筑顶面蓝色手柄实时调高' }}</span>
        </div>
        <div class="mt-0.5 font-mono text-sm font-semibold tabular-nums text-white">
          建筑 #{{ liveHud.id }} · {{ liveHud.height.toFixed(1) }} m · {{ liveHud.floors }} 层
        </div>
      </div>
      <a-tooltip title="取消选择">
        <a-button type="text" size="small" class="!h-5 !w-5 !p-0 text-slate-400 hover:!text-white" @click="store.setSelectedIds([])">
          <template #icon><X class="h-3.5 w-3.5" /></template>
        </a-button>
      </a-tooltip>
    </div>

    <!-- Empty state -->
    <div v-if="!store.activeProject?.tiles3d_ready" class="pointer-events-none absolute inset-0 z-10 flex items-center justify-center p-4">
      <div class="float-panel max-w-sm px-6 py-5 text-center">
        <div class="mx-auto mb-2.5 flex h-9 w-9 items-center justify-center rounded-lg bg-slate-800 text-sky-400 ring-1 ring-inset ring-slate-700">
          <Box class="h-4 w-4" />
        </div>
        <div class="text-sm font-semibold text-slate-100">还没有生成 3D 白模</div>
        <p class="mt-1 text-xs leading-relaxed text-slate-400">
          在「1 接入数据」中导入样例建筑，或运行一次「2 AI 识别」，系统会自动生成带 PBR 材质的 Cesium 3D Tiles 1.1 白模。
        </p>
      </div>
    </div>
  </div>
</template>
