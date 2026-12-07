<script setup lang="ts">
import { computed, ref } from 'vue';
import { FolderPlus, History, Layers, Trash2 } from 'lucide-vue-next';
import { api } from '../services/api';
import { useWorkbenchStore } from '../stores/workbench';
import { useDataActions } from '../composables/useDataActions';
import PipelineStep from './PipelineStep.vue';
import NewProjectModal from './modals/NewProjectModal.vue';
import DataMountModal from './modals/DataMountModal.vue';
import AiInferenceModal from './modals/AiInferenceModal.vue';
import NdsmHeightModal from './modals/NdsmHeightModal.vue';
import RecordsModal from './modals/RecordsModal.vue';
import ClearResultsModal from './modals/ClearResultsModal.vue';

type ModalKey = 'none' | 'new_project' | 'data' | 'ai' | 'ndsm' | 'records' | 'clear_confirm';

const store = useWorkbenchStore();
const { mountWanhua } = useDataActions();

const modal = ref<ModalKey>('none');
const dataMenuOpen = ref(false);
const exportOpen = ref(false);

const projectOptions = computed(() =>
  store.projects.map((p) => ({ value: p.id, label: `${p.name}（${p.building_count} 栋）` }))
);

const buildingCount = computed(() => store.activeProject?.building_count ?? 0);
const hasElevation = computed(() => Boolean((store.dsmRaster && store.demRaster) || store.ndsmRaster));
const ndsmCount = computed(() => store.activeProject?.height_source_counts?.ndsm ?? 0);
const tilesReady = computed(() => Boolean(store.activeProject?.tiles3d_ready));

const activeStep = computed<1 | 2 | 3 | 4 | 5>(() => {
  if (!store.satelliteRaster) return 1;
  if (buildingCount.value === 0) return 2;
  if (hasElevation.value && ndsmCount.value === 0) return 3;
  if (!tilesReady.value) return 4;
  return 5;
});

const dataNote = computed(() => {
  const sat = Boolean(store.satelliteRaster);
  if (!sat) return '尚未接入';
  return hasElevation.value ? '影像与高程' : '已接影像';
});

const canMountSample = computed(
  () => !store.satelliteRaster && Boolean(store.health?.sample_satellite_available)
);

function onModalOpenChange(open: boolean) {
  if (!open) modal.value = 'none';
}

function onDataMenuClick({ key }: { key: string | number }) {
  dataMenuOpen.value = false;
  if (key === 'mount') modal.value = 'data';
  else if (key === 'sample') void mountWanhua();
}

function onProjectChange(val: unknown) {
  if (val) void store.selectProject(Number(val));
}

async function handleBakeTiles3D() {
  if (!store.activeProjectId || buildingCount.value === 0) return;
  try {
    await api.triggerBakeTiles3D(store.activeProjectId, true);
    await store.refreshTasks();
    store.pushToast('info', '正在重建 Cesium 3D Tiles 1.1');
  } catch (err) {
    store.pushToast('error', (err as Error).message);
  }
}
</script>

<template>
  <header class="z-30 flex h-[52px] shrink-0 items-center justify-between gap-3 border-b border-gis-border bg-gis-panel px-3">
    <!-- Left: Brand + Project Switcher -->
    <div class="flex shrink-0 items-center gap-2">
      <div class="flex shrink-0 items-center gap-2 text-sm font-semibold tracking-tight text-slate-100">
        <span class="flex h-7 w-7 items-center justify-center rounded-md bg-sky-500/15 text-sky-400 ring-1 ring-inset ring-sky-500/30">
          <Layers class="h-4 w-4" />
        </span>
        <span class="hidden min-[1420px]:inline">Building3D Studio</span>
      </div>

      <div class="hidden h-5 w-px bg-gis-border min-[1420px]:block" />

      <a-select
        :value="store.activeProjectId ?? undefined"
        :options="projectOptions"
        show-search
        option-filter-prop="label"
        class="w-[196px] xl:w-[216px]"
        @change="onProjectChange"
      />

      <a-tooltip title="新建工程">
        <a-button size="small" @click="modal = 'new_project'">
          <template #icon><FolderPlus class="h-3.5 w-3.5" /></template>
        </a-button>
      </a-tooltip>
    </div>

    <!-- Center: 5-Step Guided GIS Pipeline -->
    <nav aria-label="建模作业流程" class="flex min-w-0 shrink-0 items-center">
      <ol class="m-0 flex list-none items-center p-0">
        <li class="flex items-center">
          <a-dropdown v-model:open="dataMenuOpen" trigger="click" placement="bottomLeft">
            <PipelineStep
              :index="1"
              label="接入数据"
              :note="dataNote"
              :done="Boolean(store.satelliteRaster)"
              :active="activeStep === 1"
              has-dropdown
            />
            <template #overlay>
              <a-menu class="min-w-[200px]" @click="onDataMenuClick">
                <a-menu-item key="mount">打开数据接入面板...</a-menu-item>
                <a-menu-item v-if="canMountSample" key="sample">一键挂载样例 wanhua.tif</a-menu-item>
              </a-menu>
            </template>
          </a-dropdown>
          <span :class="['mx-1 h-px w-2.5 xl:w-4', store.satelliteRaster ? 'bg-sky-500/50' : 'bg-gis-border']" />
        </li>

        <li class="flex items-center">
          <PipelineStep
            :index="2"
            label="AI 识别"
            :note="buildingCount > 0 ? `${buildingCount} 栋` : '尚未识别'"
            :done="buildingCount > 0"
            :active="activeStep === 2"
            :badge="store.roiBbox ? 'ROI' : undefined"
            @click="modal = 'ai'"
          />
          <span :class="['mx-1 h-px w-2.5 xl:w-4', buildingCount > 0 ? 'bg-sky-500/50' : 'bg-gis-border']" />
        </li>

        <li class="flex items-center">
          <PipelineStep
            :index="3"
            label="赋高"
            :note="ndsmCount > 0 ? `${ndsmCount} 栋实测` : hasElevation ? '可执行' : '缺高程'"
            :done="ndsmCount > 0"
            :active="activeStep === 3"
            @click="modal = 'ndsm'"
          />
          <span :class="['mx-1 h-px w-2.5 xl:w-4', ndsmCount > 0 ? 'bg-sky-500/50' : 'bg-gis-border']" />
        </li>

        <li class="flex items-center">
          <a-tooltip :title="buildingCount === 0 ? '请先识别或绘制至少 1 栋建筑' : '重建 Cesium 3D Tiles 1.1 白模'">
            <span>
              <PipelineStep
                :index="4"
                label="烘焙 3D"
                :note="tilesReady ? `v${store.activeProject?.tiles3d_version} 就绪` : '未生成'"
                :done="tilesReady"
                :active="activeStep === 4"
                :disabled="buildingCount === 0"
                @click="handleBakeTiles3D"
              />
            </span>
          </a-tooltip>
          <span :class="['mx-1 h-px w-2.5 xl:w-4', tilesReady ? 'bg-sky-500/50' : 'bg-gis-border']" />
        </li>

        <li class="flex items-center">
          <a-dropdown v-model:open="exportOpen" trigger="click" placement="bottomRight">
            <PipelineStep
              :index="5"
              label="导出"
              :note="tilesReady ? '可导出' : buildingCount > 0 ? '矢量可用' : '未就绪'"
              :done="tilesReady"
              :active="activeStep === 5"
              has-dropdown
            />
            <template #overlay>
              <a-menu v-if="store.activeProjectId" class="min-w-[260px]" @click="exportOpen = false">
                <a-menu-item key="tiles" :disabled="!tilesReady">
                  <a
                    :href="tilesReady ? api.getTiles3DZipUrl(store.activeProjectId) : undefined"
                    class="block py-0.5"
                    @click="if (!tilesReady) $event.preventDefault();"
                  >
                    <span class="block font-medium text-slate-100">Cesium 3D Tiles 1.1（.zip）</span>
                    <span class="block text-[11px] text-slate-500">tileset.json 与带 PBR 材质的 .glb</span>
                  </a>
                </a-menu-item>
                <a-menu-item key="geojson" :disabled="buildingCount === 0">
                  <a
                    :href="buildingCount > 0 ? api.getBuildingsGeoJSONExportUrl(store.activeProjectId) : undefined"
                    class="block py-0.5"
                    @click="if (buildingCount === 0) $event.preventDefault();"
                  >
                    <span class="block font-medium text-slate-100">建筑矢量 GeoJSON</span>
                    <span class="block text-[11px] text-slate-500">含高度、层数和高程来源属性</span>
                  </a>
                </a-menu-item>
              </a-menu>
            </template>
          </a-dropdown>
        </li>
      </ol>
    </nav>

    <!-- Right: History & Clear -->
    <div class="flex shrink-0 items-center gap-1.5">
      <a-tooltip title="查看历史 AI 识别记录与磁盘空间占用">
        <a-button size="small" @click="modal = 'records'">
          <template #icon><History class="h-3.5 w-3.5 text-cyan-400" /></template>
          <span class="hidden md:inline">识别记录</span>
        </a-button>
      </a-tooltip>
      <a-tooltip title="清空当前工程的分析结果并释放磁盘空间">
        <a-button size="small" danger :disabled="buildingCount === 0" @click="modal = 'clear_confirm'">
          <template #icon><Trash2 class="h-3.5 w-3.5" /></template>
          <span class="hidden lg:inline">清空结果</span>
        </a-button>
      </a-tooltip>
    </div>

    <NewProjectModal :open="modal === 'new_project'" @update:open="onModalOpenChange" />
    <DataMountModal :open="modal === 'data'" @update:open="onModalOpenChange" />
    <AiInferenceModal :open="modal === 'ai'" @update:open="onModalOpenChange" />
    <NdsmHeightModal :open="modal === 'ndsm'" @update:open="onModalOpenChange" />
    <RecordsModal :open="modal === 'records'" @update:open="onModalOpenChange" @clear="modal = 'clear_confirm'" />
    <ClearResultsModal :open="modal === 'clear_confirm'" @update:open="onModalOpenChange" />
  </header>
</template>
