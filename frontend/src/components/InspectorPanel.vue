<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import {
  CheckCircle2,
  Crosshair,
  Layers,
  List,
  SlidersHorizontal,
  Sparkles,
  Trash2,
} from 'lucide-vue-next';
import { useWorkbenchStore } from '../stores/workbench';
import type { HeightSource } from '../types';
import { polygonBbox } from '../utils/geometry';

const store = useWorkbenchStore();

const SOURCE_META: Record<HeightSource, { label: string; colorClass: string; dotClass: string }> = {
  ndsm: {
    label: 'nDSM 实测',
    colorClass: 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40',
    dotClass: 'bg-emerald-400',
  },
  default: {
    label: '默认兜底',
    colorClass: 'bg-amber-500/20 text-amber-300 border-amber-500/40',
    dotClass: 'bg-amber-400',
  },
  manual: {
    label: '人工精修',
    colorClass: 'bg-blue-500/20 text-blue-300 border-blue-500/40',
    dotClass: 'bg-blue-400',
  },
};

const tab = ref<'inspect' | 'list'>('inspect');

// Local inputs synchronized with selectedSingleFeature
const heightInput = ref(9.0);
const floorsInput = ref(3);
const floorHeightInput = ref(3.0);
const baseHeightInput = ref(0.0);

// Batch controls
const batchSetValue = ref(12.0);
const batchScaleValue = ref(1.2);

watch(
  () => store.selectedSingleFeature,
  (feat) => {
    if (!feat) return;
    heightInput.value = feat.properties.height;
    floorsInput.value = feat.properties.floors;
    floorHeightInput.value = feat.properties.floor_height;
    baseHeightInput.value = feat.properties.base_height;
  },
  { immediate: true }
);

const counts = computed(() => {
  const c = { all: store.buildings.features.length, ndsm: 0, default: 0, manual: 0 };
  for (const f of store.buildings.features) {
    const s = f.properties.height_source;
    if (s === 'ndsm' || s === 'default' || s === 'manual') c[s] += 1;
  }
  return c;
});

const filteredList = computed(() => {
  if (store.heightFilter === 'all') return store.buildings.features;
  return store.buildings.features.filter((f) => f.properties.height_source === store.heightFilter);
});

const filterTabs = computed(() => [
  { key: 'all' as const, label: `全部 (${counts.value.all})` },
  { key: 'ndsm' as const, label: `nDSM (${counts.value.ndsm})` },
  { key: 'default' as const, label: `默认 (${counts.value.default})` },
  { key: 'manual' as const, label: `手动 (${counts.value.manual})` },
]);

const batchTargetIds = computed(() =>
  store.selectedIds.length > 0 ? store.selectedIds : undefined
);

function onHeightChange(rawVal: number) {
  const h = Math.max(1.5, rawVal);
  heightInput.value = h;
  floorsInput.value = Math.max(1, Math.round(h / Math.max(1.5, floorHeightInput.value)));
}

function onFloorsChange(rawVal: number) {
  const fl = Math.max(1, Math.round(rawVal));
  floorsInput.value = fl;
  heightInput.value = Number((fl * floorHeightInput.value).toFixed(2));
}

function onFloorHeightChange(rawVal: number) {
  const fh = Math.max(2.0, rawVal);
  floorHeightInput.value = fh;
  heightInput.value = Number((floorsInput.value * fh).toFixed(2));
}

async function commitSingleHeight() {
  const feat = store.selectedSingleFeature;
  if (!feat) return;
  await store.updateBuildingWithHistory(
    feat.properties.id,
    {
      height: Number(heightInput.value.toFixed(2)),
      floors: floorsInput.value,
      floor_height: Number(floorHeightInput.value.toFixed(2)),
      base_height: Number(baseHeightInput.value.toFixed(2)),
      height_source: 'manual',
    },
    `调整建筑 #${feat.properties.id} 高度为 ${heightInput.value.toFixed(1)}m`
  );
}

function handleSelectAllDefault() {
  const ids = store.buildings.features
    .filter((f) => f.properties.height_source === 'default')
    .map((f) => f.properties.id);
  store.setSelectedIds(ids);
}

function flyToFeature(id: number) {
  const f = store.buildings.features.find((x) => x.properties.id === id);
  if (!f) return;
  store.setSelectedIds([id]);
  store.requestFlyTo({ bbox: polygonBbox(f.geometry) });
}
</script>

<template>
  <aside class="w-[310px] bg-gis-panel border-l border-gis-border flex flex-col shrink-0 z-20 overflow-hidden">
    <!-- Tabs -->
    <div class="flex border-b border-gis-border text-xs font-medium shrink-0">
      <button
        :class="[
          'flex-1 py-2.5 flex items-center justify-center gap-1.5 border-b-2 transition',
          tab === 'inspect'
            ? 'border-sky-500 text-sky-400 bg-gis-surface/40'
            : 'border-transparent text-slate-400 hover:text-slate-200',
        ]"
        @click="tab = 'inspect'"
      >
        <SlidersHorizontal class="w-3.5 h-3.5" />
        <span>属性与调高</span>
      </button>
      <button
        :class="[
          'flex-1 py-2.5 flex items-center justify-center gap-1.5 border-b-2 transition',
          tab === 'list'
            ? 'border-sky-500 text-sky-400 bg-gis-surface/40'
            : 'border-transparent text-slate-400 hover:text-slate-200',
        ]"
        @click="tab = 'list'"
      >
        <List class="w-3.5 h-3.5" />
        <span>建筑列表 ({{ counts.all }})</span>
      </button>
    </div>

    <!-- Content -->
    <div class="flex-1 overflow-y-auto p-3 space-y-4">
      <template v-if="tab === 'inspect'">
        <!-- Summary chips -->
        <div class="grid grid-cols-3 gap-1.5 text-center">
          <div class="bg-gis-bg border border-gis-border rounded p-1.5">
            <div class="text-[10px] text-emerald-400">nDSM实测</div>
            <div class="text-sm font-semibold text-slate-100">{{ counts.ndsm }}</div>
          </div>
          <div class="bg-gis-bg border border-gis-border rounded p-1.5">
            <div class="text-[10px] text-amber-400">默认待核</div>
            <div class="text-sm font-semibold text-slate-100">{{ counts.default }}</div>
          </div>
          <div class="bg-gis-bg border border-gis-border rounded p-1.5">
            <div class="text-[10px] text-blue-400">人工精修</div>
            <div class="text-sm font-semibold text-slate-100">{{ counts.manual }}</div>
          </div>
        </div>

        <!-- Single Building Inspector -->
        <div
          v-if="store.selectedSingleFeature"
          class="bg-gis-surface/60 border border-gis-border rounded-lg p-3 space-y-3"
        >
          <div class="flex items-center justify-between">
            <div class="flex items-center gap-2">
              <span class="text-sm font-bold text-white">
                建筑 #{{ store.selectedSingleFeature.properties.id }}
              </span>
              <span
                :class="[
                  'text-[10px] px-1.5 py-0.5 rounded border',
                  SOURCE_META[store.selectedSingleFeature.properties.height_source]?.colorClass ?? '',
                ]"
              >
                {{
                  SOURCE_META[store.selectedSingleFeature.properties.height_source]?.label ??
                  store.selectedSingleFeature.properties.height_source
                }}
              </span>
            </div>
            <button
              title="定位到此建筑"
              class="p-1 rounded bg-gis-bg hover:bg-slate-700 text-sky-400"
              @click="store.requestFlyTo({ bbox: polygonBbox(store.selectedSingleFeature.geometry) })"
            >
              <Crosshair class="w-3.5 h-3.5" />
            </button>
          </div>

          <div class="grid grid-cols-2 gap-2 text-[11px] bg-gis-bg/70 rounded p-2">
            <div>
              <span class="text-slate-500">占地面积: </span>
              <span class="text-slate-200 font-mono">
                {{ store.selectedSingleFeature.properties.area_m2.toFixed(1) }} m²
              </span>
            </div>
            <div>
              <span class="text-slate-500">AI置信度: </span>
              <span class="text-slate-200 font-mono">
                {{ (store.selectedSingleFeature.properties.confidence * 100).toFixed(0) }}%
              </span>
            </div>
          </div>

          <!-- Exact height + slider -->
          <div class="space-y-1.5">
            <div class="flex items-center justify-between text-xs">
              <span class="text-slate-300">建筑高度 (m)</span>
              <input
                type="number"
                step="0.5"
                min="1.5"
                max="400"
                :value="heightInput"
                class="w-20 bg-gis-bg border border-gis-border rounded px-2 py-1 text-right font-mono text-sky-300 focus:border-sky-500 outline-none"
                @input="onHeightChange(Number(($event.target as HTMLInputElement).value))"
              />
            </div>
            <input
              type="range"
              min="3"
              max="120"
              step="0.5"
              :value="Math.min(120, heightInput)"
              class="w-full accent-sky-500"
              @input="onHeightChange(Number(($event.target as HTMLInputElement).value))"
            />
          </div>

          <!-- Coupled Floors x Floor Height -->
          <div class="grid grid-cols-2 gap-2 text-xs">
            <div>
              <label class="block text-[11px] text-slate-400 mb-1">层数 (Floors)</label>
              <input
                type="number"
                min="1"
                max="150"
                :value="floorsInput"
                class="w-full bg-gis-bg border border-gis-border rounded px-2 py-1 font-mono text-slate-100 outline-none focus:border-sky-500"
                @input="onFloorsChange(Number(($event.target as HTMLInputElement).value))"
              />
            </div>
            <div>
              <label class="block text-[11px] text-slate-400 mb-1">单层层高 (m)</label>
              <input
                type="number"
                step="0.1"
                min="2.0"
                max="12.0"
                :value="floorHeightInput"
                class="w-full bg-gis-bg border border-gis-border rounded px-2 py-1 font-mono text-slate-100 outline-none focus:border-sky-500"
                @input="onFloorHeightChange(Number(($event.target as HTMLInputElement).value))"
              />
            </div>
          </div>

          <!-- Base elevation -->
          <div class="flex items-center justify-between text-xs">
            <span class="text-slate-400">底面高程 base_height (m)</span>
            <input
              v-model.number="baseHeightInput"
              type="number"
              step="0.5"
              class="w-24 bg-gis-bg border border-gis-border rounded px-2 py-1 text-right font-mono text-slate-200 outline-none focus:border-sky-500"
            />
          </div>

          <div class="flex gap-2 pt-1">
            <button
              class="flex-1 flex items-center justify-center gap-1 py-1.5 rounded bg-sky-600 hover:bg-sky-500 text-white text-xs font-medium"
              @click="commitSingleHeight"
            >
              <CheckCircle2 class="w-3.5 h-3.5" />
              <span>应用并更新 3D</span>
            </button>
            <button
              title="直角规则化"
              class="p-1.5 rounded bg-gis-bg hover:bg-slate-700 border border-gis-border text-emerald-400"
              @click="store.regularizeSelected()"
            >
              <Sparkles class="w-3.5 h-3.5" />
            </button>
            <button
              title="删除建筑"
              class="p-1.5 rounded bg-gis-bg hover:bg-red-950/60 border border-gis-border text-red-400"
              @click="store.deleteSelectedWithHistory()"
            >
              <Trash2 class="w-3.5 h-3.5" />
            </button>
          </div>
        </div>

        <div
          v-else
          class="bg-gis-bg/60 border border-dashed border-gis-border rounded-lg p-3 text-xs text-slate-400 space-y-1"
        >
          <div v-if="store.selectedIds.length > 1" class="text-sky-300 font-medium">
            已多选 {{ store.selectedIds.length }} 栋建筑，可使用下方批量调高或 2D 工具栏合并/规则化。
          </div>
          <template v-else>
            <div class="text-slate-300 font-medium">未选中单栋建筑</div>
            <div>• 在 2D 地图点击多边形或 3D 视图点击白模选中</div>
            <div>• 在 3D 视图选中后可拖动顶面蓝色 Z 轴手柄 60fps 调高</div>
          </template>
        </div>

        <!-- Batch Height Section -->
        <div class="bg-gis-surface/40 border border-gis-border rounded-lg p-3 space-y-2.5 text-xs">
          <div class="flex items-center justify-between">
            <span class="font-semibold text-slate-200 flex items-center gap-1.5">
              <Layers class="w-3.5 h-3.5 text-amber-400" />
              批量高度校核工具
            </span>
            <span class="text-[11px] text-slate-400">
              {{ store.selectedIds.length > 0 ? `作用于已选 ${store.selectedIds.length} 栋` : '作用于默认高度建筑' }}
            </span>
          </div>

          <button
            :disabled="counts.default === 0"
            class="w-full py-1.5 px-2.5 rounded bg-amber-600/20 hover:bg-amber-600/35 border border-amber-500/40 text-amber-300 font-medium transition disabled:opacity-40"
            @click="handleSelectAllDefault"
          >
            一键选中全部默认高度建筑 ({{ counts.default }} 栋)
          </button>

          <div class="grid grid-cols-3 gap-1.5">
            <button
              v-for="delta in [-3, 3, 6]"
              :key="delta"
              class="py-1.5 rounded bg-gis-bg hover:bg-slate-700 border border-gis-border text-slate-200 font-mono"
              @click="
                store.batchAdjustHeight({
                  buildingIds: batchTargetIds,
                  filterHeightSource: batchTargetIds ? undefined : 'default',
                  mode: 'delta',
                  value: delta,
                })
              "
            >
              {{ delta > 0 ? `+${delta}m` : `${delta}m` }}
            </button>
          </div>

          <div class="flex gap-1.5">
            <input
              v-model.number="batchSetValue"
              type="number"
              step="0.5"
              min="2"
              max="300"
              class="flex-1 bg-gis-bg border border-gis-border rounded px-2 py-1 font-mono text-slate-100"
            />
            <button
              class="px-3 py-1 rounded bg-sky-600 hover:bg-sky-500 text-white"
              @click="
                store.batchAdjustHeight({
                  buildingIds: batchTargetIds,
                  filterHeightSource: batchTargetIds ? undefined : 'default',
                  mode: 'set',
                  value: batchSetValue,
                })
              "
            >
              统一设高
            </button>
          </div>

          <div class="flex gap-1.5">
            <input
              v-model.number="batchScaleValue"
              type="number"
              step="0.1"
              min="0.2"
              max="5"
              class="flex-1 bg-gis-bg border border-gis-border rounded px-2 py-1 font-mono text-slate-100"
            />
            <button
              class="px-3 py-1 rounded bg-gis-surface hover:bg-slate-700 border border-gis-border text-slate-200"
              @click="
                store.batchAdjustHeight({
                  buildingIds: batchTargetIds,
                  filterHeightSource: batchTargetIds ? undefined : 'default',
                  mode: 'scale',
                  value: batchScaleValue,
                })
              "
            >
              按比例缩放
            </button>
          </div>
        </div>
      </template>

      <!-- Building List Tab -->
      <div v-else class="space-y-2.5">
        <div class="flex gap-1 text-[11px]">
          <button
            v-for="ft in filterTabs"
            :key="ft.key"
            :class="[
              'flex-1 py-1 rounded border transition',
              store.heightFilter === ft.key
                ? 'bg-sky-600/30 border-sky-500 text-sky-300'
                : 'bg-gis-bg border-gis-border text-slate-400 hover:text-slate-200',
            ]"
            @click="store.heightFilter = ft.key"
          >
            {{ ft.label }}
          </button>
        </div>

        <div v-if="filteredList.length === 0" class="text-xs text-slate-500 text-center py-8">
          暂无匹配建筑
        </div>
        <div v-else class="space-y-1">
          <button
            v-for="f in filteredList.slice(0, 300)"
            :key="f.properties.id"
            :class="[
              'w-full text-left px-2.5 py-2 rounded border text-xs flex items-center justify-between transition',
              store.selectedIds.includes(f.properties.id)
                ? 'bg-sky-900/40 border-sky-500 text-white'
                : 'bg-gis-bg/70 border-gis-border text-slate-300 hover:bg-gis-surface',
            ]"
            @click="flyToFeature(f.properties.id)"
          >
            <div class="flex items-center gap-2">
              <span
                :class="[
                  'w-2 h-2 rounded-full',
                  SOURCE_META[f.properties.height_source]?.dotClass ?? 'bg-slate-400',
                ]"
              />
              <span class="font-mono font-medium">#{{ f.properties.id }}</span>
              <span class="text-[11px] text-slate-400">{{ f.properties.area_m2.toFixed(0) }} m²</span>
            </div>
            <div class="font-mono text-sky-300">
              {{ f.properties.height.toFixed(1) }}m · {{ f.properties.floors }}F
            </div>
          </button>
          <div v-if="filteredList.length > 300" class="text-[11px] text-slate-500 text-center py-1">
            仅展示前 300 栋（共 {{ filteredList.length }} 栋）
          </div>
        </div>
      </div>
    </div>
  </aside>
</template>
