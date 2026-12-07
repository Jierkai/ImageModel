<script setup lang="ts">
import { ref } from 'vue';
import {
  Box,
  Cpu,
  Crosshair,
  Download,
  FolderPlus,
  HardDrive,
  History,
  Layers,
  Map as MapIcon,
  Mountain,
  Plus,
  RefreshCw,
  Sparkles,
  SplitSquareHorizontal,
  Trash2,
  Upload,
  X,
} from 'lucide-vue-next';
import { api } from '../services/api';
import { useWorkbenchStore } from '../stores/workbench';
import type { AssetType, ProjectStorageStats, RecognitionRecord, ViewMode } from '../types';

const store = useWorkbenchStore();

const modal = ref<'none' | 'new_project' | 'data' | 'ai' | 'ndsm' | 'records' | 'clear_confirm'>('none');
const exportOpen = ref(false);

// Recognition records & disk management state
const recordsLoading = ref(false);
const recognitionRecords = ref<RecognitionRecord[]>([]);
const storageStats = ref<ProjectStorageStats | null>(null);
const recordIncludeEdited = ref(true);
const deletingRecordId = ref<string | null>(null);

// Clear results modal state
const clearScope = ref<'all' | 'ai_only'>('all');
const clearHistoryLogs = ref(false);
const clearingResults = ref(false);

// New project form
const newProjName = ref('');
const newProjDefH = ref(9.0);

// Data mount form
const localPath = ref('');
const localAssetType = ref<AssetType>('satellite');
const uploadAssetType = ref<AssetType>('dsm');
const submittingData = ref(false);
const fileInputRef = ref<HTMLInputElement | null>(null);

// AI form
const aiModelId = ref('hotosm/dinov3s-buildings');
const aiScope = ref<'roi' | 'full'>('roi');
const aiPreset = ref<'industrial' | 'urban' | 'custom'>('industrial');
const aiThreshold = ref(0.4371);
const aiMinArea = ref(20);
const aiMultiScale = ref(true);
const aiUseTta = ref(false);
const aiFillHolesMax = ref(60);
const aiUseNdsmAssist = ref(false);
const aiBoundarySplit = ref(false);
const aiAllowCircles = ref(true);
const aiReplace = ref(true);

function applyAIPreset(preset: 'industrial' | 'urban') {
  aiPreset.value = preset;
  if (preset === 'industrial') {
    aiMultiScale.value = true;
    aiUseTta.value = false;
    aiFillHolesMax.value = 60;
    aiAllowCircles.value = true;
    aiBoundarySplit.value = false;
    aiMinArea.value = 25;
    aiThreshold.value = 0.4371;
  } else {
    aiMultiScale.value = false;
    aiUseTta.value = false;
    aiFillHolesMax.value = 20;
    aiAllowCircles.value = false;
    aiBoundarySplit.value = true;
    aiMinArea.value = 18;
    aiThreshold.value = 0.4371;
  }
}

// nDSM form
const ndsmDefaultH = ref(9.0);
const ndsmPercentile = ref(80);
const ndsmBuffer = ref(-0.8);
const ndsmMinValid = ref(0.3);
const ndsmOverwriteManual = ref(false);

const viewItems: Array<{ mode: ViewMode; label: string }> = [
  { mode: '2d', label: '2D 精修' },
  { mode: 'split', label: '双屏联动' },
  { mode: '3d', label: '3D 白模' },
];

function handleProjectChange(e: Event) {
  const val = Number((e.target as HTMLSelectElement).value);
  if (val) void store.selectProject(val);
}

function handleModelChange() {
  const m = store.models.find((x) => x.id === aiModelId.value);
  if (m) aiThreshold.value = m.default_threshold;
}

async function handleMountWanhua() {
  if (!store.activeProjectId || !store.health?.sample_satellite_path) return;
  submittingData.value = true;
  try {
    await api.bindLocalRaster(store.activeProjectId, {
      file_path: store.health.sample_satellite_path,
      asset_type: 'satellite',
      name: 'wanhua.tif',
      convert_to_cog: true,
    });
    await Promise.all([store.refreshProject(), store.refreshTasks()]);
    store.pushToast('success', '已挂载 wanhua.tif，正在后台构建 COG 金字塔（约 3 秒）');
  } catch (err) {
    store.pushToast('error', `挂载失败: ${(err as Error).message}`);
  } finally {
    submittingData.value = false;
  }
}

async function handleImportSampleBuildings() {
  if (!store.activeProjectId || !store.health?.sample_buildings_path) return;
  submittingData.value = true;
  try {
    const res = await api.importGeoJSON(store.activeProjectId, {
      file_path: store.health.sample_buildings_path,
      replace_existing: false,
      bake_tiles3d: true,
    });
    await Promise.all([store.refreshProject(), store.refreshBuildings()]);
    store.pushToast('success', `已导入 Step 0 实测样例 ${res.imported_count} 栋建筑并生成 3D Tiles`);
    modal.value = 'none';
  } catch (err) {
    store.pushToast('error', `导入失败: ${(err as Error).message}`);
  } finally {
    submittingData.value = false;
  }
}

async function handleBindLocalPath() {
  if (!store.activeProjectId || !localPath.value.trim()) return;
  submittingData.value = true;
  try {
    await api.bindLocalRaster(store.activeProjectId, {
      file_path: localPath.value.trim(),
      asset_type: localAssetType.value,
      convert_to_cog: true,
    });
    localPath.value = '';
    await Promise.all([store.refreshProject(), store.refreshTasks()]);
    store.pushToast('success', `已挂载本地 ${localAssetType.value.toUpperCase()} 影像`);
  } catch (err) {
    store.pushToast('error', (err as Error).message);
  } finally {
    submittingData.value = false;
  }
}

async function handleUploadFile(e: Event) {
  const input = e.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file || !store.activeProjectId) return;
  submittingData.value = true;
  try {
    await api.uploadRaster(store.activeProjectId, file, uploadAssetType.value, true);
    await Promise.all([store.refreshProject(), store.refreshTasks()]);
    store.pushToast('success', `已上传 ${file.name} (${uploadAssetType.value.toUpperCase()})`);
  } catch (err) {
    store.pushToast('error', (err as Error).message);
  } finally {
    submittingData.value = false;
    if (fileInputRef.value) fileInputRef.value.value = '';
  }
}

async function handleDeleteRaster(rasterId: number) {
  if (!store.activeProjectId) return;
  await api.deleteRaster(store.activeProjectId, rasterId);
  await store.refreshProject();
}

function openAIModal() {
  aiScope.value = store.roiBbox ? 'roi' : 'full';
  modal.value = 'ai';
}

function openNDSMModal() {
  ndsmDefaultH.value = store.activeProject?.default_height ?? 9.0;
  modal.value = 'ndsm';
}

async function handleRunAI() {
  if (!store.activeProjectId) return;
  if (aiScope.value === 'roi' && !store.roiBbox) {
    store.pushToast('error', '尚未框选 ROI 区域，请在 2D 工具栏点击「框选 ROI」或切换为「整景影像」');
    return;
  }
  try {
    await api.triggerAIInference({
      project_id: store.activeProjectId,
      model_id: aiModelId.value,
      roi_bbox: aiScope.value === 'roi' ? store.roiBbox : null,
      threshold: aiThreshold.value,
      min_area_m2: aiMinArea.value,
      multi_scale: aiMultiScale.value,
      use_tta: aiUseTta.value,
      fill_holes_max_m2: aiFillHolesMax.value,
      use_ndsm_assist: aiUseNdsmAssist.value,
      use_boundary_split: aiBoundarySplit.value,
      allow_circles: aiAllowCircles.value,
      replace_existing: aiReplace.value,
      preserve_manual: true,
      auto_bake_tiles3d: true,
    });
    await store.refreshTasks();
    modal.value = 'none';
    store.pushToast('info', 'AI 建筑提取任务已启动，请在底部任务栏查看实时进度');
  } catch (err) {
    store.pushToast('error', (err as Error).message);
  }
}

async function handleRunNDSM() {
  if (!store.activeProjectId) return;
  try {
    await api.triggerNDSMHeight({
      project_id: store.activeProjectId,
      default_height: ndsmDefaultH.value,
      percentile: ndsmPercentile.value,
      inward_buffer_m: ndsmBuffer.value,
      min_valid_ratio: ndsmMinValid.value,
      overwrite_manual: ndsmOverwriteManual.value,
      auto_bake_tiles3d: true,
    });
    await store.refreshTasks();
    modal.value = 'none';
    store.pushToast('info', 'DSM-DEM (nDSM) 赋高任务已提交');
  } catch (err) {
    store.pushToast('error', (err as Error).message);
  }
}

async function handleBakeTiles3D() {
  if (!store.activeProjectId) return;
  try {
    await api.triggerBakeTiles3D(store.activeProjectId, true);
    await store.refreshTasks();
    store.pushToast('info', '正在烘焙 Cesium 3D Tiles 1.1...');
  } catch (err) {
    store.pushToast('error', (err as Error).message);
  }
}

async function handleCreateProjectSubmit() {
  if (!newProjName.value.trim()) return;
  await store.createProject(newProjName.value.trim(), newProjDefH.value);
  newProjName.value = '';
  modal.value = 'none';
}

async function fetchRecognitionRecords() {
  if (!store.activeProjectId) return;
  recordsLoading.value = true;
  try {
    const res = await api.listRecognitionRecords(store.activeProjectId);
    recognitionRecords.value = res.records;
    storageStats.value = res.storage;
  } catch (err) {
    store.pushToast('error', `获取识别记录失败: ${(err as Error).message}`);
  } finally {
    recordsLoading.value = false;
  }
}

async function openRecordsModal() {
  modal.value = 'records';
  await fetchRecognitionRecords();
}

function openClearModal() {
  clearScope.value = 'all';
  clearHistoryLogs.value = false;
  modal.value = 'clear_confirm';
}

function flyToRecordRoi(rec: RecognitionRecord) {
  if (!rec.roi_bbox) return;
  store.roiBbox = rec.roi_bbox;
  store.requestFlyTo({ bbox: rec.roi_bbox });
  modal.value = 'none';
}

async function handleDeleteRecord(rec: RecognitionRecord) {
  deletingRecordId.value = rec.id;
  try {
    const res = await store.deleteRecognitionRecord(rec.id, {
      include_edited: recordIncludeEdited.value,
      delete_record: true,
    });
    if (res) {
      recognitionRecords.value = recognitionRecords.value.filter((r) => r.id !== rec.id);
      storageStats.value = res.storage;
    }
  } finally {
    deletingRecordId.value = null;
  }
}

async function handleConfirmClear() {
  clearingResults.value = true;
  try {
    const res = await store.clearProjectBuildings({
      scope: clearScope.value,
      clear_records: clearHistoryLogs.value,
    });
    if (res) {
      storageStats.value = res.storage;
      if (clearHistoryLogs.value) recognitionRecords.value = [];
      modal.value = 'none';
    }
  } finally {
    clearingResults.value = false;
  }
}

function formatRecordTime(iso: string): string {
  try {
    const d = new Date(iso);
    return d.toLocaleString('zh-CN', {
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
    });
  } catch {
    return iso;
  }
}
</script>

<template>
  <header class="h-12 bg-gis-panel border-b border-gis-border px-3 flex items-center justify-between gap-2 shrink-0 z-30">
    <!-- Left: Brand & Project Switcher -->
    <div class="flex items-center gap-2.5 min-w-0">
      <div class="flex items-center gap-1.5 font-semibold text-sm tracking-tight text-sky-400 shrink-0">
        <Layers class="w-4 h-4" />
        <span class="hidden xl:inline">Building3D Studio</span>
      </div>

      <div class="h-5 w-px bg-gis-border" />

      <select
        :value="store.activeProjectId ?? ''"
        class="bg-gis-surface border border-gis-border text-xs text-slate-100 rounded px-2 py-1.5 max-w-[190px] focus:outline-none focus:border-sky-500"
        @change="handleProjectChange"
      >
        <option v-for="p in store.projects" :key="p.id" :value="p.id">
          {{ p.name }} ({{ p.building_count }})
        </option>
      </select>

      <button
        title="新建工程"
        class="p-1.5 rounded bg-gis-surface hover:bg-slate-700 border border-gis-border text-slate-300 hover:text-white transition"
        @click="modal = 'new_project'"
      >
        <FolderPlus class="w-3.5 h-3.5" />
      </button>

      <button
        class="flex items-center gap-1.5 px-2.5 py-1.5 rounded bg-gis-surface hover:bg-slate-700 border border-gis-border text-xs text-slate-200 transition"
        @click="modal = 'data'"
      >
        <Upload class="w-3.5 h-3.5 text-sky-400" />
        <span>数据接入</span>
        <span class="text-[10px] px-1 rounded bg-slate-800 text-slate-400">
          {{ store.satelliteRaster ? '影像✓' : '无影像' }}
          {{ store.dsmRaster && store.demRaster ? ' · 高程✓' : store.ndsmRaster ? ' · nDSM✓' : '' }}
        </span>
      </button>

      <button
        v-if="!store.satelliteRaster && store.health?.sample_satellite_available"
        :disabled="submittingData"
        class="hidden md:flex items-center gap-1 px-2.5 py-1.5 rounded bg-sky-600/20 hover:bg-sky-600/35 border border-sky-500/40 text-xs text-sky-300 transition"
        @click="handleMountWanhua"
      >
        <Plus class="w-3.5 h-3.5" />
        <span>一键挂载 wanhua.tif</span>
      </button>
    </div>

    <!-- Center: View Switcher -->
    <div class="flex items-center bg-gis-bg p-0.5 rounded-md border border-gis-border shrink-0">
      <button
        v-for="it in viewItems"
        :key="it.mode"
        :class="[
          'flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium transition',
          store.viewMode === it.mode
            ? 'bg-sky-600 text-white shadow-sm'
            : 'text-slate-400 hover:text-slate-200',
        ]"
        @click="store.viewMode = it.mode"
      >
        <MapIcon v-if="it.mode === '2d'" class="w-3.5 h-3.5" />
        <SplitSquareHorizontal v-else-if="it.mode === 'split'" class="w-3.5 h-3.5" />
        <Box v-else class="w-3.5 h-3.5" />
        <span>{{ it.label }}</span>
      </button>
    </div>

    <!-- Right: Pipeline Actions & Export -->
    <div class="flex items-center gap-1.5 shrink-0">
      <button
        class="flex items-center gap-1.5 px-2.5 py-1.5 rounded bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-medium transition shadow-sm"
        @click="openAIModal"
      >
        <Sparkles class="w-3.5 h-3.5" />
        <span>AI 识别</span>
        <span v-if="store.roiBbox" class="text-[10px] bg-emerald-800/80 px-1 rounded">ROI</span>
      </button>

      <button
        title="查看历史 AI 识别记录、按批次删除分析结果与查看磁盘占用"
        class="flex items-center gap-1 px-2.5 py-1.5 rounded bg-gis-surface hover:bg-slate-700 border border-gis-border text-xs text-slate-200 transition"
        @click="openRecordsModal"
      >
        <History class="w-3.5 h-3.5 text-cyan-400" />
        <span class="hidden md:inline">识别记录</span>
      </button>

      <button
        :disabled="(store.activeProject?.building_count ?? 0) === 0"
        title="清空当前工程分析结果并释放 3D Tiles 与数据库磁盘空间"
        class="flex items-center gap-1 px-2 py-1.5 rounded bg-red-950/40 hover:bg-red-900/60 border border-red-800/50 text-xs text-red-300 disabled:opacity-35 transition"
        @click="openClearModal"
      >
        <Trash2 class="w-3.5 h-3.5" />
        <span class="hidden xl:inline">清空结果</span>
      </button>

      <button
        class="flex items-center gap-1.5 px-2.5 py-1.5 rounded bg-amber-600/90 hover:bg-amber-500 text-white text-xs font-medium transition"
        @click="openNDSMModal"
      >
        <Mountain class="w-3.5 h-3.5" />
        <span>DSM-DEM 赋高</span>
      </button>

      <button
        title="重建 Cesium 3D Tiles 1.1"
        class="flex items-center gap-1 px-2.5 py-1.5 rounded bg-gis-surface hover:bg-slate-700 border border-gis-border text-xs text-slate-200 transition"
        @click="handleBakeTiles3D"
      >
        <RefreshCw class="w-3.5 h-3.5 text-sky-400" />
        <span class="hidden lg:inline">烘焙 3D</span>
      </button>

      <div class="relative">
        <button
          class="flex items-center gap-1 px-2.5 py-1.5 rounded bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-medium transition"
          @click="exportOpen = !exportOpen"
        >
          <Download class="w-3.5 h-3.5" />
          <span>导出</span>
        </button>

        <div
          v-if="exportOpen && store.activeProjectId"
          class="absolute right-0 mt-1 w-56 bg-gis-panel border border-gis-border rounded-lg shadow-xl py-1 z-50"
          @mouseleave="exportOpen = false"
        >
          <a
            :href="api.getTiles3DZipUrl(store.activeProjectId)"
            class="block px-3 py-2 text-xs text-slate-200 hover:bg-gis-surface"
            @click="exportOpen = false"
          >
            <div class="font-medium text-sky-400">Cesium 3D Tiles 1.1 (.zip)</div>
            <div class="text-[11px] text-slate-400">含 tileset.json + PBR 材质 .glb</div>
          </a>
          <a
            :href="api.getBuildingsGeoJSONExportUrl(store.activeProjectId)"
            class="block px-3 py-2 text-xs text-slate-200 hover:bg-gis-surface border-t border-gis-border"
            @click="exportOpen = false"
          >
            <div class="font-medium text-emerald-400">建筑矢量 GeoJSON</div>
            <div class="text-[11px] text-slate-400">含高度、层数、高程来源属性</div>
          </a>
        </div>
      </div>
    </div>
  </header>

  <!-- Modals -->
  <div
    v-if="modal !== 'none'"
    class="fixed inset-0 bg-black/65 backdrop-blur-sm flex items-center justify-center z-50 p-4"
  >
    <div
      :class="[
        'bg-gis-panel border border-gis-border rounded-xl shadow-2xl w-full overflow-hidden',
        modal === 'records' ? 'max-w-2xl' : 'max-w-lg',
      ]"
    >
      <div class="px-4 py-3 border-b border-gis-border flex items-center justify-between">
        <h3 class="text-sm font-semibold text-slate-100">
          <template v-if="modal === 'new_project'">新建工程项目</template>
          <template v-else-if="modal === 'data'">影像与 DSM/DEM 高程数据接入</template>
          <template v-else-if="modal === 'ai'">AI 建筑轮廓自动识别配置</template>
          <template v-else-if="modal === 'ndsm'">DSM - DEM (nDSM) 自动初始赋高</template>
          <template v-else-if="modal === 'records'">AI 识别记录与磁盘空间管理</template>
          <template v-else-if="modal === 'clear_confirm'">清空当前分析结果</template>
        </h3>
        <button class="text-slate-400 hover:text-white" @click="modal = 'none'">
          <X class="w-4 h-4" />
        </button>
      </div>

      <!-- New Project Modal -->
      <form v-if="modal === 'new_project'" class="p-4 space-y-3" @submit.prevent="handleCreateProjectSubmit">
        <div>
          <label class="block text-xs text-slate-400 mb-1">项目名称</label>
          <input
            v-model="newProjName"
            required
            placeholder="如：烟台万华园区白模工程"
            class="w-full bg-gis-bg border border-gis-border rounded px-3 py-2 text-xs text-white focus:border-sky-500 outline-none"
          />
        </div>
        <div>
          <label class="block text-xs text-slate-400 mb-1">默认兜底高度 (m)</label>
          <input
            v-model.number="newProjDefH"
            type="number"
            step="0.5"
            min="2"
            max="200"
            class="w-full bg-gis-bg border border-gis-border rounded px-3 py-2 text-xs text-white focus:border-sky-500 outline-none"
          />
        </div>
        <div class="flex justify-end gap-2 pt-2">
          <button
            type="button"
            class="px-3 py-1.5 text-xs rounded bg-gis-surface text-slate-300"
            @click="modal = 'none'"
          >
            取消
          </button>
          <button
            type="submit"
            class="px-4 py-1.5 text-xs rounded bg-sky-600 hover:bg-sky-500 text-white font-medium"
          >
            创建工程
          </button>
        </div>
      </form>

      <!-- Data Mount Modal -->
      <div v-else-if="modal === 'data'" class="p-4 space-y-4 max-h-[80vh] overflow-y-auto">
        <div class="bg-sky-950/30 border border-sky-800/40 rounded-lg p-3 space-y-2">
          <div class="text-xs font-medium text-sky-300">快速本地样例接入（零拷贝直挂）</div>
          <div class="flex flex-wrap gap-2">
            <button
              v-if="store.health?.sample_satellite_available"
              :disabled="submittingData"
              class="px-3 py-1.5 rounded bg-sky-600 hover:bg-sky-500 text-xs text-white font-medium disabled:opacity-50"
              @click="handleMountWanhua"
            >
              挂载样例 wanhua.tif (420MB)
            </button>
            <button
              v-if="store.health?.sample_buildings_available"
              :disabled="submittingData"
              class="px-3 py-1.5 rounded bg-emerald-600 hover:bg-emerald-500 text-xs text-white font-medium disabled:opacity-50"
              @click="handleImportSampleBuildings"
            >
              导入 Step 0 验证建筑样例 (ROI 1)
            </button>
          </div>
        </div>

        <form class="space-y-2" @submit.prevent="handleBindLocalPath">
          <div class="text-xs font-medium text-slate-200">绑定本机 GeoTIFF 路径（推荐大文件）</div>
          <div class="flex gap-2">
            <select
              v-model="localAssetType"
              class="bg-gis-bg border border-gis-border rounded px-2 py-1.5 text-xs text-slate-100"
            >
              <option value="satellite">卫星影像 (RGB)</option>
              <option value="dsm">DSM 数字表面模型</option>
              <option value="dem">DEM 数字高程模型</option>
              <option value="ndsm">nDSM 归一化高度</option>
            </select>
            <input
              v-model="localPath"
              placeholder="/绝对路径/your_file.tif"
              class="flex-1 bg-gis-bg border border-gis-border rounded px-2.5 py-1.5 text-xs text-white outline-none focus:border-sky-500"
            />
            <button
              type="submit"
              :disabled="submittingData || !localPath.trim()"
              class="px-3 py-1.5 rounded bg-sky-600 hover:bg-sky-500 text-xs text-white disabled:opacity-50"
            >
              挂载
            </button>
          </div>
        </form>

        <div class="space-y-2 border-t border-gis-border pt-3">
          <div class="text-xs font-medium text-slate-200">或直接上传 GeoTIFF 文件</div>
          <div class="flex items-center gap-2">
            <select
              v-model="uploadAssetType"
              class="bg-gis-bg border border-gis-border rounded px-2 py-1.5 text-xs text-slate-100"
            >
              <option value="satellite">卫星影像 (RGB)</option>
              <option value="dsm">DSM</option>
              <option value="dem">DEM</option>
              <option value="ndsm">nDSM</option>
            </select>
            <input
              ref="fileInputRef"
              type="file"
              accept=".tif,.tiff"
              :disabled="submittingData"
              class="text-xs text-slate-300 file:mr-2 file:px-3 file:py-1 file:rounded file:border-0 file:bg-gis-surface file:text-sky-300 hover:file:bg-slate-700"
              @change="handleUploadFile"
            />
          </div>
        </div>

        <div class="space-y-2 border-t border-gis-border pt-3">
          <div class="text-xs font-medium text-slate-300">
            已挂载数据资产 ({{ store.activeProject?.rasters.length ?? 0 }})
          </div>
          <div v-if="(store.activeProject?.rasters ?? []).length === 0" class="text-xs text-slate-500">
            暂无已挂载影像或高程文件
          </div>
          <div v-else class="space-y-1.5">
            <div
              v-for="r in store.activeProject?.rasters"
              :key="r.id"
              class="flex items-center justify-between bg-gis-bg border border-gis-border rounded px-2.5 py-2 text-xs"
            >
              <div class="min-w-0">
                <div class="flex items-center gap-1.5">
                  <span class="uppercase text-[10px] px-1.5 py-0.5 rounded bg-sky-900/60 text-sky-300 font-semibold">
                    {{ r.asset_type }}
                  </span>
                  <span class="truncate font-medium text-slate-200">{{ r.name }}</span>
                  <span class="text-[10px] text-emerald-400">
                    {{ r.cog_path ? 'COG就绪' : r.status }}
                  </span>
                </div>
                <div class="text-[11px] text-slate-500 mt-0.5">
                  {{ r.width }}×{{ r.height }} · {{ r.crs }} · {{ r.pixel_res_m?.x_m ?? '?' }}m/px
                </div>
              </div>
              <button
                class="text-slate-500 hover:text-red-400 p-1"
                title="移除"
                @click="handleDeleteRaster(r.id)"
              >
                <X class="w-3.5 h-3.5" />
              </button>
            </div>
          </div>
        </div>
      </div>

      <!-- AI Inference Modal -->
      <div v-else-if="modal === 'ai'" class="p-4 space-y-3 text-xs max-h-[82vh] overflow-y-auto">
        <!-- Scene Preset Selector -->
        <div class="bg-emerald-950/25 border border-emerald-800/40 rounded-lg p-2.5 space-y-1.5">
          <div class="text-[11px] font-medium text-emerald-300">场景推理预设（无需训练，直接优化园区大厂房/储罐召回）</div>
          <div class="grid grid-cols-2 gap-2">
            <button
              type="button"
              :class="[
                'px-2.5 py-1.5 rounded text-left border transition',
                aiPreset === 'industrial'
                  ? 'bg-emerald-600/30 border-emerald-400 text-emerald-200'
                  : 'bg-gis-bg border-gis-border text-slate-300 hover:border-slate-500',
              ]"
              @click="applyAIPreset('industrial')"
            >
              <div class="font-medium">工业园区增强（推荐）</div>
              <div class="text-[10px] text-slate-400">0.5m+1.0m 双尺度 · 滤假孔洞 · 保圆罐</div>
            </button>
            <button
              type="button"
              :class="[
                'px-2.5 py-1.5 rounded text-left border transition',
                aiPreset === 'urban'
                  ? 'bg-sky-600/30 border-sky-400 text-sky-200'
                  : 'bg-gis-bg border-gis-border text-slate-300 hover:border-slate-500',
              ]"
              @click="applyAIPreset('urban')"
            >
              <div class="font-medium">密集城区 / 住宅</div>
              <div class="text-[10px] text-slate-400">0.5m 精尺度 · 边界拆分粘连楼栋</div>
            </button>
          </div>
        </div>

        <div>
          <label class="text-slate-400 mb-1 flex items-center gap-1">
            <Cpu class="w-3.5 h-3.5 text-emerald-400" />
            AI 建筑分割模型（自动重投影等比 UTM 0.5m/px）
          </label>
          <select
            v-model="aiModelId"
            class="w-full bg-gis-bg border border-gis-border rounded px-2.5 py-2 text-slate-100"
            @change="handleModelChange"
          >
            <option v-for="m in store.models" :key="m.id" :value="m.id">
              {{ m.label }} {{ m.cached_locally ? '（本地权重已缓存）' : '' }}
            </option>
          </select>
        </div>

        <div class="grid grid-cols-3 gap-2.5">
          <div>
            <label class="block text-slate-400 mb-1">识别范围</label>
            <select
              v-model="aiScope"
              class="w-full bg-gis-bg border border-gis-border rounded px-2 py-1.5 text-slate-100"
            >
              <option value="roi">ROI 框选区域</option>
              <option value="full">整景影像</option>
            </select>
          </div>
          <div>
            <label class="block text-slate-400 mb-1">最小建筑 (m²)</label>
            <input
              v-model.number="aiMinArea"
              type="number"
              min="5"
              max="500"
              class="w-full bg-gis-bg border border-gis-border rounded px-2 py-1.5 text-slate-100"
              @input="aiPreset = 'custom'"
            />
          </div>
          <div>
            <label class="block text-slate-400 mb-1" title="填充厂房屋顶小天窗/设备产生的假孔洞，保留大中庭">
              填假孔洞 (&lt;m²)
            </label>
            <input
              v-model.number="aiFillHolesMax"
              type="number"
              min="0"
              max="1000"
              step="10"
              class="w-full bg-gis-bg border border-gis-border rounded px-2 py-1.5 text-slate-100"
              @input="aiPreset = 'custom'"
            />
          </div>
        </div>

        <div
          v-if="aiScope === 'roi'"
          class="bg-gis-bg border border-gis-border rounded px-3 py-2 flex items-center justify-between"
        >
          <template v-if="store.roiBbox">
            <span class="text-sky-300 font-mono text-[11px]">
              ROI: [{{ store.roiBbox.map((v) => v.toFixed(4)).join(', ') }}]
            </span>
            <button class="text-slate-400 hover:text-red-400 text-[11px]" @click="store.roiBbox = null">
              清除
            </button>
          </template>
          <span v-else class="text-amber-400">
            尚未绘制 ROI：请先在 2D 左侧工具栏点「框选 ROI」拉框，或改选「整景影像」
          </span>
        </div>

        <div>
          <div class="flex justify-between text-slate-400 mb-1">
            <span>建筑概率阈值 (Threshold)</span>
            <span class="font-mono text-sky-300">{{ aiThreshold.toFixed(4) }}</span>
          </div>
          <input
            v-model.number="aiThreshold"
            type="range"
            min="0.15"
            max="0.85"
            step="0.01"
            class="w-full accent-emerald-500"
            @input="aiPreset = 'custom'"
          />
        </div>

        <div class="space-y-1.5 pt-1">
          <label class="flex items-center gap-2 text-slate-200 cursor-pointer">
            <input
              v-model="aiMultiScale"
              type="checkbox"
              class="accent-emerald-500"
              @change="aiPreset = 'custom'"
            />
            <span>
              多尺度广视野融合 (0.5m + 1.0m，视野扩至 256m，大幅提升园区大厂房/储罐召回，仅增 ~22% 耗时)
            </span>
          </label>
          <label class="flex items-center gap-2 text-slate-200 cursor-pointer">
            <input
              v-model="aiUseTta"
              type="checkbox"
              class="accent-emerald-500"
              @change="aiPreset = 'custom'"
            />
            <span>四向翻转增强 (TTA，屋顶边界更平滑，推理耗时约 ×3)</span>
          </label>
          <label
            :class="[
              'flex items-center gap-2 cursor-pointer',
              (store.dsmRaster && store.demRaster) || store.ndsmRaster
                ? 'text-amber-200'
                : 'text-slate-500',
            ]"
          >
            <input
              v-model="aiUseNdsmAssist"
              type="checkbox"
              :disabled="!((store.dsmRaster && store.demRaster) || store.ndsmRaster)"
              class="accent-amber-500"
            />
            <span>
              叠加 nDSM 高程辅助精滤（灰区高大厂房提权召回 + 抑制平地水泥误检{{
                (store.dsmRaster && store.demRaster) || store.ndsmRaster ? '' : '，需先挂载 DSM/DEM'
              }}）
            </span>
          </label>
          <label
            v-if="aiModelId === 'hotosm/dinov3s-buildings'"
            class="flex items-center gap-2 text-slate-200 cursor-pointer"
          >
            <input
              v-model="aiBoundarySplit"
              type="checkbox"
              class="accent-emerald-500"
              @change="aiPreset = 'custom'"
            />
            <span>启用边界通道拆分相邻粘连建筑 (prob - 0.8 × boundary)</span>
          </label>
          <label class="flex items-center gap-2 text-slate-200 cursor-pointer">
            <input
              v-model="aiAllowCircles"
              type="checkbox"
              class="accent-emerald-500"
              @change="aiPreset = 'custom'"
            />
            <span>规则化时保留圆形储罐/料仓 (allow_circles=True)</span>
          </label>
          <label class="flex items-center gap-2 text-slate-200 cursor-pointer">
            <input v-model="aiReplace" type="checkbox" class="accent-emerald-500" />
            <span>重新识别自动覆盖同区域旧的 AI 原始建筑（默认开启，防反复识别叠加膨胀；自动保留人工精修与 SAM 补绘）</span>
          </label>
        </div>

        <div class="flex justify-end gap-2 pt-2 border-t border-gis-border">
          <button class="px-3 py-1.5 rounded bg-gis-surface text-slate-300" @click="modal = 'none'">
            取消
          </button>
          <button
            class="px-4 py-1.5 rounded bg-emerald-600 hover:bg-emerald-500 text-white font-medium"
            @click="handleRunAI"
          >
            开始识别
          </button>
        </div>
      </div>

      <!-- nDSM Height Modal -->
      <div v-else-if="modal === 'ndsm'" class="p-4 space-y-3 text-xs">
        <div class="bg-gis-bg border border-gis-border rounded p-2.5 space-y-1">
          <div class="flex justify-between">
            <span class="text-slate-400">DSM 数字表面模型:</span>
            <span :class="store.dsmRaster ? 'text-emerald-400' : 'text-amber-400'">
              {{ store.dsmRaster ? store.dsmRaster.name : '未挂载' }}
            </span>
          </div>
          <div class="flex justify-between">
            <span class="text-slate-400">DEM 数字高程模型:</span>
            <span :class="store.demRaster ? 'text-emerald-400' : 'text-amber-400'">
              {{ store.demRaster ? store.demRaster.name : '未挂载' }}
            </span>
          </div>
          <div v-if="store.ndsmRaster" class="flex justify-between">
            <span class="text-slate-400">直挂 nDSM:</span>
            <span class="text-emerald-400">{{ store.ndsmRaster.name }}</span>
          </div>
        </div>

        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="block text-slate-400 mb-1">未覆盖默认兜底高度 (m)</label>
            <input
              v-model.number="ndsmDefaultH"
              type="number"
              step="0.5"
              min="2"
              max="200"
              class="w-full bg-gis-bg border border-gis-border rounded px-2.5 py-1.5 text-slate-100"
            />
          </div>
          <div>
            <label class="block text-slate-400 mb-1">高度统计分位数 (P80)</label>
            <input
              v-model.number="ndsmPercentile"
              type="number"
              min="50"
              max="99"
              class="w-full bg-gis-bg border border-gis-border rounded px-2.5 py-1.5 text-slate-100"
            />
          </div>
          <div>
            <label class="block text-slate-400 mb-1">屋檐内缩缓冲 (m)</label>
            <input
              v-model.number="ndsmBuffer"
              type="number"
              step="0.1"
              max="0"
              min="-5"
              class="w-full bg-gis-bg border border-gis-border rounded px-2.5 py-1.5 text-slate-100"
            />
          </div>
          <div>
            <label class="block text-slate-400 mb-1">有效像素最低占比</label>
            <input
              v-model.number="ndsmMinValid"
              type="number"
              step="0.05"
              min="0.05"
              max="1"
              class="w-full bg-gis-bg border border-gis-border rounded px-2.5 py-1.5 text-slate-100"
            />
          </div>
        </div>

        <label class="flex items-center gap-2 text-slate-200 cursor-pointer pt-1">
          <input v-model="ndsmOverwriteManual" type="checkbox" class="accent-amber-500" />
          <span>覆盖已人工精修高度（默认关闭，保护 manual 建筑）</span>
        </label>

        <div class="flex justify-end gap-2 pt-2 border-t border-gis-border">
          <button class="px-3 py-1.5 rounded bg-gis-surface text-slate-300" @click="modal = 'none'">
            取消
          </button>
          <button
            :disabled="!((store.dsmRaster && store.demRaster) || store.ndsmRaster)"
            class="px-4 py-1.5 rounded bg-amber-600 hover:bg-amber-500 text-white font-medium disabled:opacity-40"
            @click="handleRunNDSM"
          >
            执行 nDSM 赋高
          </button>
        </div>
      </div>

      <!-- Recognition Records & Storage Management Modal -->
      <div v-else-if="modal === 'records'" class="p-4 space-y-3 text-xs max-h-[82vh] flex flex-col">
        <!-- Real-time Disk Usage Banner -->
        <div v-if="storageStats" class="bg-gis-bg border border-gis-border rounded-lg p-3 space-y-2 shrink-0">
          <div class="flex items-center justify-between">
            <div class="flex items-center gap-1.5 font-medium text-slate-200">
              <HardDrive class="w-3.5 h-3.5 text-cyan-400" />
              <span>当前工程磁盘占用与成果统计</span>
            </div>
            <span class="font-mono text-cyan-300 font-semibold">
              总计 {{ storageStats.total_disk_mb.toFixed(2) }} MB
            </span>
          </div>

          <div class="grid grid-cols-4 gap-2 text-[11px]">
            <div class="bg-gis-panel rounded px-2 py-1.5 border border-gis-border/70">
              <div class="text-slate-500">数据库 (app.db)</div>
              <div class="font-mono text-slate-100 font-medium">{{ storageStats.db_size_mb.toFixed(2) }} MB</div>
            </div>
            <div class="bg-gis-panel rounded px-2 py-1.5 border border-gis-border/70">
              <div class="text-slate-500">3D Tiles 白模</div>
              <div class="font-mono text-sky-300 font-medium">{{ storageStats.tiles3d_size_mb.toFixed(2) }} MB</div>
            </div>
            <div class="bg-gis-panel rounded px-2 py-1.5 border border-gis-border/70">
              <div class="text-slate-500">导出 ZIP 缓存</div>
              <div class="font-mono text-slate-200 font-medium">{{ storageStats.exports_size_mb.toFixed(2) }} MB</div>
            </div>
            <div class="bg-gis-panel rounded px-2 py-1.5 border border-gis-border/70">
              <div class="text-slate-500">COG 影像金字塔</div>
              <div class="font-mono text-emerald-300 font-medium">{{ storageStats.cog_size_mb.toFixed(2) }} MB</div>
            </div>
          </div>

          <div class="flex flex-wrap items-center justify-between gap-2 pt-1 text-[11px] text-slate-400">
            <span>
              当前建筑共 <strong class="text-slate-100">{{ storageStats.total_buildings }}</strong> 栋（AI 原始
              {{ storageStats.ai_raw_buildings }} · 人工精修/SAM {{ storageStats.edited_buildings }}
              <template v-if="storageStats.untracked_buildings > 0">
                · 历史未关联批次/手工 <strong class="text-amber-300">{{ storageStats.untracked_buildings }}</strong>
              </template>）
            </span>
            <label class="flex items-center gap-1.5 text-slate-300 cursor-pointer">
              <input v-model="recordIncludeEdited" type="checkbox" class="accent-red-500" />
              <span>删批次时含已编辑建筑</span>
            </label>
          </div>
        </div>

        <!-- Records List -->
        <div class="flex-1 overflow-y-auto space-y-2 min-h-[160px] pr-0.5">
          <div v-if="recordsLoading" class="py-10 text-center text-slate-400">
            正在加载识别记录...
          </div>
          <div
            v-else-if="recognitionRecords.length === 0"
            class="py-10 text-center text-slate-500 bg-gis-bg/50 border border-dashed border-gis-border rounded-lg"
          >
            当前工程暂无 AI 识别记录。若存在旧版或手工导入建筑，可直接点击左下角「清空当前分析结果」。
          </div>
          <div
            v-for="rec in recognitionRecords"
            :key="rec.id"
            class="bg-gis-bg border border-gis-border rounded-lg p-3 space-y-2 hover:border-slate-600 transition"
          >
            <div class="flex items-start justify-between gap-2">
              <div class="min-w-0 space-y-1">
                <div class="flex flex-wrap items-center gap-1.5">
                  <span
                    :class="[
                      'w-2 h-2 rounded-full shrink-0',
                      rec.status === 'succeeded'
                        ? 'bg-emerald-400'
                        : rec.status === 'failed'
                          ? 'bg-red-400'
                          : 'bg-sky-400 animate-pulse',
                    ]"
                  />
                  <span class="font-mono text-[11px] text-slate-300">{{ formatRecordTime(rec.created_at) }}</span>
                  <span class="px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 text-[10px]">
                    {{ rec.model_id.split('/').pop() || rec.model_id }}
                  </span>
                  <span class="px-1.5 py-0.5 rounded bg-emerald-950/60 text-emerald-300 text-[10px]">
                    {{ rec.multi_scale ? '0.5+1.0m 双尺度' : '0.5m 单尺度' }}
                  </span>
                  <span v-if="rec.use_tta" class="px-1.5 py-0.5 rounded bg-purple-950/60 text-purple-300 text-[10px]">
                    TTA
                  </span>
                  <span
                    v-if="rec.use_boundary_split"
                    class="px-1.5 py-0.5 rounded bg-amber-950/60 text-amber-300 text-[10px]"
                  >
                    边界拆分
                  </span>
                  <span class="px-1.5 py-0.5 rounded bg-cyan-950/60 text-cyan-300 text-[10px]">
                    {{ rec.roi_bbox ? 'ROI 局部' : '整景影像' }}
                  </span>
                </div>

                <div class="text-[11px] text-slate-400 flex flex-wrap items-center gap-x-3 gap-y-0.5">
                  <span>本次产出: <strong class="text-slate-200">{{ rec.detected_count }}</strong> 栋</span>
                  <span>
                    当前留存:
                    <strong :class="rec.current_building_count > 0 ? 'text-emerald-300' : 'text-slate-500'">
                      {{ rec.current_building_count }}
                    </strong>
                    栋
                  </span>
                  <span v-if="rec.total_area_m2 > 0">
                    留存面积: <strong class="text-slate-200">{{ rec.total_area_m2.toFixed(0) }} m²</strong>
                  </span>
                  <span v-if="rec.total_sec != null">耗时: {{ rec.total_sec.toFixed(1) }}s</span>
                  <span v-if="rec.manual_edited_count > 0" class="text-amber-400">
                    （含 {{ rec.manual_edited_count }} 栋人工精修）
                  </span>
                </div>

                <div v-if="rec.status === 'failed'" class="text-[11px] text-red-400 truncate">
                  {{ rec.message }}
                </div>
              </div>

              <div class="flex items-center gap-1.5 shrink-0">
                <button
                  v-if="rec.roi_bbox"
                  title="定位并高亮该次识别的 ROI 区域"
                  class="flex items-center gap-1 px-2 py-1 rounded bg-gis-surface hover:bg-slate-700 border border-gis-border text-sky-300 text-[11px] transition"
                  @click="flyToRecordRoi(rec)"
                >
                  <Crosshair class="w-3 h-3" />
                  <span>定位</span>
                </button>
                <button
                  :disabled="deletingRecordId === rec.id"
                  title="删除该次识别产生的建筑结果并自动重烘焙/清理 3D Tiles 释放空间"
                  class="flex items-center gap-1 px-2 py-1 rounded bg-red-950/50 hover:bg-red-900/70 border border-red-800/60 text-red-300 text-[11px] disabled:opacity-40 transition"
                  @click="handleDeleteRecord(rec)"
                >
                  <Trash2 class="w-3 h-3" />
                  <span>{{ deletingRecordId === rec.id ? '删除中...' : '删除该批结果' }}</span>
                </button>
              </div>
            </div>
          </div>
        </div>

        <!-- Footer -->
        <div class="flex items-center justify-between pt-2 border-t border-gis-border shrink-0">
          <button
            :disabled="(storageStats?.total_buildings ?? store.activeProject?.building_count ?? 0) === 0"
            class="flex items-center gap-1.5 px-3 py-1.5 rounded bg-red-950/60 hover:bg-red-900/80 border border-red-800/60 text-red-200 font-medium disabled:opacity-35 transition"
            @click="openClearModal"
          >
            <Trash2 class="w-3.5 h-3.5" />
            <span>清空当前全部分析结果</span>
          </button>

          <div class="flex items-center gap-2">
            <button
              class="flex items-center gap-1 px-3 py-1.5 rounded bg-gis-surface hover:bg-slate-700 text-slate-200 transition"
              @click="fetchRecognitionRecords"
            >
              <RefreshCw class="w-3 h-3" />
              <span>刷新</span>
            </button>
            <button class="px-3 py-1.5 rounded bg-sky-600 hover:bg-sky-500 text-white" @click="modal = 'none'">
              关闭
            </button>
          </div>
        </div>
      </div>

      <!-- Clear Current Results Confirmation Modal -->
      <div v-else-if="modal === 'clear_confirm'" class="p-4 space-y-3 text-xs">
        <div class="bg-red-950/30 border border-red-800/50 rounded-lg p-3 text-red-200 leading-relaxed">
          清空操作将同步删除对应的建筑轮廓、清理磁盘上的旧版 <strong>3D Tiles (.glb / tileset.json)</strong> 与导出 ZIP 缓存，并对数据库执行空间回收（VACUUM），释放占用磁盘。
        </div>

        <div class="space-y-2">
          <label
            :class="[
              'flex items-start gap-2.5 p-2.5 rounded-lg border cursor-pointer transition',
              clearScope === 'all'
                ? 'bg-red-950/40 border-red-500/60 text-slate-100'
                : 'bg-gis-bg border-gis-border text-slate-300',
            ]"
          >
            <input v-model="clearScope" type="radio" value="all" class="mt-0.5 accent-red-500" />
            <div>
              <div class="font-medium">清空当前工程全部建筑结果（共 {{ store.activeProject?.building_count ?? 0 }} 栋）</div>
              <div class="text-[11px] text-slate-400 mt-0.5">
                彻底清空所有 AI 识别、历史导入、手工绘制及 SAM 补绘的建筑，同时删除旧白模文件（保留卫星影像与 DSM/DEM）。
              </div>
            </div>
          </label>

          <label
            :class="[
              'flex items-start gap-2.5 p-2.5 rounded-lg border cursor-pointer transition',
              clearScope === 'ai_only'
                ? 'bg-amber-950/30 border-amber-500/60 text-slate-100'
                : 'bg-gis-bg border-gis-border text-slate-300',
            ]"
          >
            <input v-model="clearScope" type="radio" value="ai_only" class="mt-0.5 accent-amber-500" />
            <div>
              <div class="font-medium">仅清空 AI 原始结果（保留人工精修与 SAM 补绘）</div>
              <div class="text-[11px] text-slate-400 mt-0.5">
                只删除未手工改动过的 AI 原始建筑，保留你辛苦调整过的轮廓、手工绘制与 SAM 魔棒补绘结果，并重烘焙 3D 白模。
              </div>
            </div>
          </label>
        </div>

        <label class="flex items-center gap-2 text-slate-300 cursor-pointer pt-1">
          <input v-model="clearHistoryLogs" type="checkbox" class="accent-red-500" />
          <span>同时清空历史 AI 识别记录列表</span>
        </label>

        <div class="flex justify-end gap-2 pt-2 border-t border-gis-border">
          <button class="px-3 py-1.5 rounded bg-gis-surface text-slate-300" @click="modal = 'none'">
            取消
          </button>
          <button
            :disabled="clearingResults"
            class="px-4 py-1.5 rounded bg-red-600 hover:bg-red-500 text-white font-medium disabled:opacity-50"
            @click="handleConfirmClear"
          >
            {{ clearingResults ? '正在清理并回收空间...' : '确认清空' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
