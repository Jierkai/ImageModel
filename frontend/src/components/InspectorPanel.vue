<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import {
  Check,
  Combine,
  Crosshair,
  Edit3,
  MousePointerClick,
  Search,
  Sparkles,
  Trash2,
  X,
} from 'lucide-vue-next';
import { Empty } from 'ant-design-vue';
import { useWorkbenchStore } from '../stores/workbench';
import type { EditStatus, HeightSource } from '../types';
import { polygonBbox } from '../utils/geometry';

const store = useWorkbenchStore();

const SOURCE_META: Record<HeightSource, { label: string; tagClass: string; dotClass: string }> = {
  ndsm: { label: 'nDSM 实测', tagClass: 'src-tag--ndsm', dotClass: 'src-dot--ndsm' },
  default: { label: '默认兜底', tagClass: 'src-tag--default', dotClass: 'src-dot--default' },
  manual: { label: '人工精修', tagClass: 'src-tag--manual', dotClass: 'src-dot--manual' },
};

const EDIT_STATUS_LABEL: Record<EditStatus, string> = {
  ai_raw: 'AI 原始',
  edited: '已精修',
  verified: '已核验',
};

const simpleEmpty = Empty.PRESENTED_IMAGE_SIMPLE;

const tab = ref<'inspect' | 'list'>('inspect');
const searchId = ref('');
const sortBy = ref<'id' | 'height_desc' | 'area_desc'>('id');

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

const hasUnsavedChanges = computed(() => {
  const feat = store.selectedSingleFeature;
  if (!feat) return false;
  const p = feat.properties;
  return (
    Math.abs(heightInput.value - p.height) > 0.01 ||
    floorsInput.value !== p.floors ||
    Math.abs(floorHeightInput.value - p.floor_height) > 0.01 ||
    Math.abs(baseHeightInput.value - p.base_height) > 0.01
  );
});

const counts = computed(() => {
  const c = { all: store.buildings.features.length, ndsm: 0, default: 0, manual: 0 };
  for (const f of store.buildings.features) {
    const s = f.properties.height_source;
    if (s === 'ndsm' || s === 'default' || s === 'manual') c[s] += 1;
  }
  return c;
});

const filteredList = computed(() => {
  let list = store.buildings.features;
  if (store.heightFilter !== 'all') {
    list = list.filter((f) => f.properties.height_source === store.heightFilter);
  }
  const q = searchId.value.trim().replace(/^#/, '');
  if (q) {
    list = list.filter((f) => String(f.properties.id).includes(q));
  }
  if (sortBy.value === 'height_desc') {
    return [...list].sort((a, b) => b.properties.height - a.properties.height);
  }
  if (sortBy.value === 'area_desc') {
    return [...list].sort((a, b) => b.properties.area_m2 - a.properties.area_m2);
  }
  return list;
});

const filterOptions = [
  { value: 'all', label: '全部' },
  { value: 'ndsm', label: '实测' },
  { value: 'default', label: '默认' },
  { value: 'manual', label: '手动' },
];

const sortOptions = [
  { value: 'id', label: '按编号' },
  { value: 'height_desc', label: '高度 ↓' },
  { value: 'area_desc', label: '面积 ↓' },
];

const tabOptions = computed(() => [
  { value: 'inspect', label: '属性与调高' },
  { value: 'list', label: `建筑列表 (${counts.value.all})` },
]);

const statCells = computed(() => [
  { key: 'ndsm' as HeightSource, label: 'nDSM 实测', value: counts.value.ndsm },
  { key: 'default' as HeightSource, label: '默认待核', value: counts.value.default },
  { key: 'manual' as HeightSource, label: '人工精修', value: counts.value.manual },
]);

const batchTargetIds = computed(() => (store.selectedIds.length > 0 ? store.selectedIds : undefined));
const batchScopeNote = computed(() =>
  store.selectedIds.length > 0
    ? `作用于已选 ${store.selectedIds.length} 栋`
    : '未选中时作用于全部默认高度建筑'
);

function onHeightChange(rawVal: number | string | null) {
  const h = Math.max(1.5, Number(rawVal ?? 0));
  heightInput.value = h;
  floorsInput.value = Math.max(1, Math.round(h / Math.max(1.5, floorHeightInput.value)));
}

function onFloorsChange(rawVal: number | string | null) {
  const fl = Math.max(1, Math.round(Number(rawVal ?? 1)));
  floorsInput.value = fl;
  heightInput.value = Number((fl * floorHeightInput.value).toFixed(2));
}

function onFloorHeightChange(rawVal: number | string | null) {
  const fh = Math.max(2.0, Number(rawVal ?? 2));
  floorHeightInput.value = fh;
  heightInput.value = Number((floorsInput.value * fh).toFixed(2));
}

function onHeightFilterChange(val: string | number) {
  store.heightFilter = val as HeightSource | 'all';
}

function jumpToVertexEdit() {
  if (store.viewMode === '3d') {
    store.viewMode = 'split';
  }
  store.toolMode = 'edit_vertices';
  const feat = store.selectedSingleFeature;
  if (feat) {
    store.requestFlyTo({ bbox: polygonBbox(feat.geometry) });
  }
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

function batchAdjust(mode: 'delta' | 'set' | 'scale', value: number) {
  void store.batchAdjustHeight({
    buildingIds: batchTargetIds.value,
    filterHeightSource: batchTargetIds.value ? undefined : 'default',
    mode,
    value,
  });
}

function flyToFeature(id: number) {
  const f = store.buildings.features.find((x) => x.properties.id === id);
  if (!f) return;
  store.setSelectedIds([id]);
  store.requestFlyTo({ bbox: polygonBbox(f.geometry) });
}
</script>

<template>
  <aside class="z-20 flex w-[320px] shrink-0 flex-col overflow-hidden border-l border-gis-border bg-gis-panel">
    <div class="shrink-0 border-b border-gis-border px-3 pb-2.5 pt-3">
      <a-segmented
        :value="tab"
        :options="tabOptions"
        block
        size="small"
        @change="(v: string | number) => (tab = v as 'inspect' | 'list')"
      />
    </div>

    <div class="min-h-0 flex-1 overflow-y-auto p-3">
      <template v-if="tab === 'inspect'">
        <!-- Height Source Summary KPI Bar -->
        <div class="mb-3 grid grid-cols-3 divide-x divide-gis-border overflow-hidden rounded-lg border border-gis-border bg-gis-bg text-center">
          <button
            v-for="c in statCells"
            :key="c.key"
            type="button"
            class="px-1 py-2 transition hover:bg-gis-surface/70"
            :title="`查看「${c.label}」建筑列表`"
            @click="
              store.heightFilter = c.key;
              tab = 'list';
            "
          >
            <div class="flex items-center justify-center gap-1 text-[11px] text-slate-400">
              <span :class="['src-dot', SOURCE_META[c.key].dotClass]" />
              <span>{{ c.label }}</span>
            </div>
            <div class="mt-0.5 text-base font-semibold tabular-nums text-slate-100">{{ c.value }}</div>
          </button>
        </div>

        <!-- Single Selected Building Inspector -->
        <section
          v-if="store.selectedSingleFeature"
          class="space-y-3 rounded-lg border border-gis-border bg-gis-surface/55 p-3"
        >
          <div class="flex items-center justify-between gap-2">
            <div class="flex min-w-0 flex-wrap items-center gap-1.5">
              <span class="text-sm font-semibold tabular-nums text-white">
                建筑 #{{ store.selectedSingleFeature.properties.id }}
              </span>
              <span :class="['src-tag', SOURCE_META[store.selectedSingleFeature.properties.height_source]?.tagClass]">
                {{ SOURCE_META[store.selectedSingleFeature.properties.height_source]?.label }}
              </span>
              <span class="meta-tag text-slate-400">
                {{ EDIT_STATUS_LABEL[store.selectedSingleFeature.properties.edit_status] ?? store.selectedSingleFeature.properties.edit_status }}
              </span>
            </div>
            <div class="flex shrink-0 items-center gap-0.5">
              <a-tooltip title="在地图上定位">
                <a-button
                  size="small"
                  type="text"
                  class="!h-6 !w-6 !p-0"
                  @click="store.requestFlyTo({ bbox: polygonBbox(store.selectedSingleFeature!.geometry) })"
                >
                  <template #icon><Crosshair class="h-3.5 w-3.5 text-sky-400" /></template>
                </a-button>
              </a-tooltip>
              <a-tooltip title="取消选择">
                <a-button
                  size="small"
                  type="text"
                  class="!h-6 !w-6 !p-0 text-slate-400 hover:!text-white"
                  @click="store.setSelectedIds([])"
                >
                  <template #icon><X class="h-3.5 w-3.5" /></template>
                </a-button>
              </a-tooltip>
            </div>
          </div>

          <dl class="m-0 grid grid-cols-2 gap-x-3 gap-y-1 rounded-md border border-gis-border/70 bg-gis-bg/75 px-2.5 py-2 text-[11px]">
            <dt class="text-slate-500">占地面积</dt>
            <dd class="m-0 text-right font-mono tabular-nums text-slate-200">
              {{ store.selectedSingleFeature.properties.area_m2.toFixed(1) }} m²
            </dd>
            <dt class="text-slate-500">AI 置信度</dt>
            <dd class="m-0 text-right font-mono tabular-nums text-slate-200">
              {{ (store.selectedSingleFeature.properties.confidence * 100).toFixed(0) }}%
            </dd>
          </dl>

          <div>
            <div class="mb-1 flex items-center justify-between">
              <span class="text-xs text-slate-300">建筑高度（m）</span>
              <a-input-number
                :value="heightInput"
                :min="1.5"
                :max="400"
                :step="0.5"
                size="small"
                class="!w-24"
                @update:value="onHeightChange"
                @press-enter="commitSingleHeight"
              />
            </div>
            <a-slider
              :value="Math.min(120, heightInput)"
              :min="3"
              :max="120"
              :step="0.5"
              :tooltip-open="false"
              class="!my-1"
              @change="(v: number | [number, number]) => onHeightChange(v as number)"
            />
          </div>

          <div class="grid grid-cols-2 gap-2">
            <div>
              <label class="mb-1 block text-[11px] text-slate-400">层数</label>
              <a-input-number
                :value="floorsInput"
                :min="1"
                :max="150"
                size="small"
                class="w-full"
                @update:value="onFloorsChange"
                @press-enter="commitSingleHeight"
              />
            </div>
            <div>
              <label class="mb-1 block text-[11px] text-slate-400">单层层高（m）</label>
              <a-input-number
                :value="floorHeightInput"
                :min="2"
                :max="12"
                :step="0.1"
                size="small"
                class="w-full"
                @update:value="onFloorHeightChange"
                @press-enter="commitSingleHeight"
              />
            </div>
          </div>

          <div class="flex items-center justify-between">
            <label class="text-[11px] text-slate-400">底面高程（m）</label>
            <a-input-number
              v-model:value="baseHeightInput"
              :step="0.5"
              size="small"
              class="!w-24"
              @press-enter="commitSingleHeight"
            />
          </div>

          <div class="flex gap-1.5 pt-1">
            <a-button type="primary" class="flex-1" @click="commitSingleHeight">
              <template #icon><Check class="h-3.5 w-3.5" /></template>
              <span>{{ hasUnsavedChanges ? '应用更改到 3D' : '应用并更新 3D' }}</span>
            </a-button>
            <a-tooltip title="2D 顶点级精修">
              <a-button @click="jumpToVertexEdit">
                <template #icon><Edit3 class="h-3.5 w-3.5 text-sky-400" /></template>
              </a-button>
            </a-tooltip>
            <a-tooltip title="直角规则化轮廓">
              <a-button @click="store.regularizeSelected()">
                <template #icon><Sparkles class="h-3.5 w-3.5 text-emerald-400" /></template>
              </a-button>
            </a-tooltip>
            <a-popconfirm
              title="删除这栋建筑？"
              ok-text="删除"
              cancel-text="取消"
              ok-type="danger"
              @confirm="store.deleteSelectedWithHistory()"
            >
              <a-button danger>
                <template #icon><Trash2 class="h-3.5 w-3.5" /></template>
              </a-button>
            </a-popconfirm>
          </div>
        </section>

        <!-- Multi-Selection Action Card -->
        <section
          v-else-if="store.selectedIds.length > 1"
          class="space-y-2.5 rounded-lg border border-sky-500/40 bg-sky-500/10 p-3 text-xs"
        >
          <div class="flex items-center justify-between">
            <span class="font-semibold text-sky-200">已选中 {{ store.selectedIds.length }} 栋建筑</span>
            <a-button type="text" size="small" class="!h-6 !px-1.5 !text-[11px] text-slate-300" @click="store.setSelectedIds([])">
              取消选择
            </a-button>
          </div>
          <p class="m-0 text-[11px] leading-relaxed text-slate-400">
            可直接执行合并、批量规则化，或使用下方批量调高统一调整高度。
          </p>
          <div class="grid grid-cols-3 gap-1.5">
            <a-button size="small" @click="store.mergeSelected()">
              <template #icon><Combine class="h-3.5 w-3.5" /></template>
              合并
            </a-button>
            <a-button size="small" @click="store.regularizeSelected()">
              <template #icon><Sparkles class="h-3.5 w-3.5 text-emerald-400" /></template>
              规则化
            </a-button>
            <a-popconfirm
              :title="`删除选中的 ${store.selectedIds.length} 栋建筑？`"
              ok-text="删除"
              cancel-text="取消"
              ok-type="danger"
              @confirm="store.deleteSelectedWithHistory()"
            >
              <a-button size="small" danger>
                <template #icon><Trash2 class="h-3.5 w-3.5" /></template>
                删除
              </a-button>
            </a-popconfirm>
          </div>
        </section>

        <!-- Calm Empty Selection Hint -->
        <section
          v-else
          class="rounded-lg border border-dashed border-gis-border bg-gis-bg/60 px-3.5 py-4 text-center"
        >
          <div class="mx-auto mb-2 flex h-8 w-8 items-center justify-center rounded-full bg-gis-surface text-slate-400">
            <MousePointerClick class="h-4 w-4" />
          </div>
          <div class="text-xs font-medium text-slate-200">未选中建筑</div>
          <p class="mt-1 mb-0 text-[11px] leading-relaxed text-slate-500">
            在 2D 地图点击多边形，或在 3D 视图点击白模选中单栋；按住 <kbd class="rounded border border-gis-border bg-gis-surface px-1 text-[10px] text-slate-300">Shift</kbd> 可多选。
          </p>
        </section>

        <!-- Batch Height Adjustment Card -->
        <section class="mt-3 space-y-2.5 rounded-lg border border-gis-border bg-gis-surface/40 p-3 text-xs">
          <div class="flex items-start justify-between gap-2">
            <span class="font-medium text-slate-200">批量调高</span>
            <span class="text-right text-[11px] text-slate-500">{{ batchScopeNote }}</span>
          </div>

          <a-button block :disabled="counts.default === 0" @click="handleSelectAllDefault">
            选中全部默认高度建筑（{{ counts.default }} 栋）
          </a-button>

          <div class="grid grid-cols-3 gap-1.5">
            <a-button
              v-for="delta in [-3, 3, 6]"
              :key="delta"
              class="font-mono tabular-nums"
              @click="batchAdjust('delta', delta)"
            >
              {{ delta > 0 ? `+${delta} m` : `${delta} m` }}
            </a-button>
          </div>

          <div class="flex gap-1.5">
            <a-input-number v-model:value="batchSetValue" :min="2" :max="300" :step="0.5" class="flex-1" />
            <a-button type="primary" @click="batchAdjust('set', batchSetValue)">统一设高</a-button>
          </div>

          <div class="flex gap-1.5">
            <a-input-number v-model:value="batchScaleValue" :min="0.2" :max="5" :step="0.1" class="flex-1" />
            <a-button @click="batchAdjust('scale', batchScaleValue)">按比例缩放</a-button>
          </div>
        </section>
      </template>

      <!-- Building List Tab -->
      <template v-else>
        <a-segmented
          :value="store.heightFilter"
          :options="filterOptions"
          block
          size="small"
          class="mb-2"
          @change="onHeightFilterChange"
        />

        <div class="mb-2.5 flex items-center gap-1.5">
          <a-input
            v-model:value="searchId"
            placeholder="搜索建筑 #ID"
            size="small"
            allow-clear
            class="flex-1"
          >
            <template #prefix><Search class="h-3 w-3 text-slate-500" /></template>
          </a-input>
          <a-select v-model:value="sortBy" :options="sortOptions" size="small" class="w-[92px] shrink-0" />
        </div>

        <a-empty
          v-if="filteredList.length === 0"
          :image="simpleEmpty"
          description="没有符合条件的建筑"
          class="!my-12"
        />

        <div v-else class="space-y-1">
          <button
            v-for="f in filteredList.slice(0, 300)"
            :key="f.properties.id"
            type="button"
            :class="[
              'flex w-full items-center justify-between rounded-md border px-2.5 py-2 text-left text-xs transition',
              store.selectedIds.includes(f.properties.id)
                ? 'border-sky-500 bg-sky-500/15 text-white'
                : 'border-gis-border bg-gis-bg/70 text-slate-300 hover:border-slate-500 hover:bg-gis-surface',
            ]"
            @click="flyToFeature(f.properties.id)"
          >
            <span class="flex items-center gap-2">
              <span :class="['src-dot', SOURCE_META[f.properties.height_source]?.dotClass ?? 'bg-slate-400']" />
              <span class="font-medium tabular-nums">#{{ f.properties.id }}</span>
              <span class="text-[11px] tabular-nums text-slate-400">{{ f.properties.area_m2.toFixed(0) }} m²</span>
            </span>
            <span class="font-mono text-[11px] tabular-nums text-sky-300">
              {{ f.properties.height.toFixed(1) }} m · {{ f.properties.floors }} 层
            </span>
          </button>
          <div v-if="filteredList.length > 300" class="py-1.5 text-center text-[11px] text-slate-500">
            仅展示前 300 栋，共 {{ filteredList.length }} 栋
          </div>
        </div>
      </template>
    </div>
  </aside>
</template>
