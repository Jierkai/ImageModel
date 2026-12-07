<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { Crosshair, HardDrive, RefreshCw, Trash2 } from 'lucide-vue-next';
import { Empty } from 'ant-design-vue';
import { api } from '../../services/api';
import { useWorkbenchStore } from '../../stores/workbench';
import type { ProjectStorageStats, RecognitionRecord } from '../../types';

const open = defineModel<boolean>('open', { default: false });
const emit = defineEmits<{ (e: 'clear'): void }>();

const store = useWorkbenchStore();

const recordsLoading = ref(false);
const recognitionRecords = ref<RecognitionRecord[]>([]);
const storageStats = ref<ProjectStorageStats | null>(null);
const recordIncludeEdited = ref(true);
const deletingRecordId = ref<string | null>(null);

const simpleEmpty = Empty.PRESENTED_IMAGE_SIMPLE;

const canClear = computed(
  () => (storageStats.value?.total_buildings ?? store.activeProject?.building_count ?? 0) > 0
);

watch(open, (v) => {
  if (v) void fetchRecognitionRecords();
});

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

function flyToRecordRoi(rec: RecognitionRecord) {
  if (!rec.roi_bbox) return;
  store.roiBbox = rec.roi_bbox;
  store.requestFlyTo({ bbox: rec.roi_bbox });
  open.value = false;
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

function formatRecordTime(iso: string): string {
  try {
    return new Date(iso).toLocaleString('zh-CN', {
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

const statItems = computed(() => [
  { label: '数据库', value: storageStats.value?.db_size_mb },
  { label: '3D Tiles 白模', value: storageStats.value?.tiles3d_size_mb },
  { label: '导出 ZIP 缓存', value: storageStats.value?.exports_size_mb },
  { label: 'COG 影像金字塔', value: storageStats.value?.cog_size_mb },
]);
</script>

<template>
  <a-modal v-model:open="open" title="识别记录与磁盘占用" :width="780">
    <div class="flex max-h-[78vh] flex-col gap-4 pt-1 text-xs">
      <section v-if="storageStats" class="shrink-0 rounded-lg border border-gis-border bg-gis-bg p-3">
        <div class="mb-2 flex items-center justify-between">
          <span class="flex items-center gap-1.5 font-medium text-slate-200">
            <HardDrive class="h-3.5 w-3.5 text-sky-400" />
            当前工程占用
          </span>
          <span class="font-mono font-semibold tabular-nums text-sky-300">
            {{ storageStats.total_disk_mb.toFixed(2) }} MB
          </span>
        </div>
        <div class="grid grid-cols-4 gap-2">
          <div v-for="s in statItems" :key="s.label" class="rounded-md border border-gis-border/70 bg-gis-panel/70 px-2.5 py-1.5">
            <div class="text-[11px] text-slate-500">{{ s.label }}</div>
            <div class="mt-0.5 font-mono font-medium tabular-nums text-slate-100">{{ (s.value ?? 0).toFixed(2) }} MB</div>
          </div>
        </div>
        <div class="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
          <span class="tabular-nums">
            共 <strong class="font-medium text-slate-100">{{ storageStats.total_buildings }}</strong> 栋，其中 AI 原始
            {{ storageStats.ai_raw_buildings }} 栋，人工精修 {{ storageStats.edited_buildings }} 栋
            <template v-if="storageStats.untracked_buildings > 0">
              ，历史未关联批次 <strong class="font-medium text-amber-300">{{ storageStats.untracked_buildings }}</strong> 栋
            </template>
          </span>
          <a-checkbox v-model:checked="recordIncludeEdited">删除批次时一并删除已编辑的建筑</a-checkbox>
        </div>
      </section>

      <a-spin :spinning="recordsLoading" class="min-h-[160px] flex-1 overflow-hidden">
        <div class="h-full max-h-[46vh] space-y-2 overflow-y-auto pr-1">
          <a-empty
            v-if="!recordsLoading && recognitionRecords.length === 0"
            :image="simpleEmpty"
            description="当前工程还没有 AI 识别记录"
            class="!my-10"
          />
          <article
            v-for="rec in recognitionRecords"
            :key="rec.id"
            class="space-y-2 rounded-lg border border-gis-border bg-gis-bg p-3 transition hover:border-slate-600"
          >
            <div class="flex items-start justify-between gap-3">
              <div class="min-w-0 space-y-1.5">
                <div class="flex flex-wrap items-center gap-1.5">
                  <span
                    :class="[
                      'inline-block h-2 w-2 shrink-0 rounded-full',
                      rec.status === 'succeeded' ? 'bg-emerald-400' : rec.status === 'failed' ? 'bg-red-400' : 'animate-pulse bg-sky-400',
                    ]"
                  />
                  <span class="font-mono text-[11px] tabular-nums text-slate-300">{{ formatRecordTime(rec.created_at) }}</span>
                  <span class="meta-tag text-sky-300">{{ rec.model_id.split('/').pop() || rec.model_id }}</span>
                  <span class="meta-tag text-emerald-300">{{ rec.multi_scale ? '双尺度' : '单尺度' }}</span>
                  <span v-if="rec.use_tta" class="meta-tag text-purple-300">TTA</span>
                  <span v-if="rec.use_boundary_split" class="meta-tag text-amber-300">边界拆分</span>
                  <span class="meta-tag text-cyan-300">{{ rec.roi_bbox ? '局部 ROI' : '整景' }}</span>
                </div>
                <dl class="flex flex-wrap gap-x-4 gap-y-0.5 text-[11px] tabular-nums text-slate-400">
                  <dt class="sr-only">本次产出</dt>
                  <dd>产出 <strong class="font-medium text-slate-200">{{ rec.detected_count }}</strong> 栋</dd>
                  <dd>
                    留存
                    <strong :class="['font-medium', rec.current_building_count > 0 ? 'text-emerald-300' : 'text-slate-500']">
                      {{ rec.current_building_count }}
                    </strong>
                    栋
                  </dd>
                  <dd v-if="rec.total_area_m2 > 0">面积 {{ rec.total_area_m2.toFixed(0) }} m²</dd>
                  <dd v-if="rec.total_sec != null">耗时 {{ rec.total_sec.toFixed(1) }} s</dd>
                  <dd v-if="rec.manual_edited_count > 0" class="text-amber-400">含 {{ rec.manual_edited_count }} 栋人工精修</dd>
                </dl>
                <div v-if="rec.status === 'failed'" class="truncate text-[11px] text-red-400">{{ rec.message }}</div>
              </div>

              <div class="flex shrink-0 items-center gap-1.5">
                <a-tooltip v-if="rec.roi_bbox" title="在地图上定位这次识别的 ROI">
                  <a-button size="small" @click="flyToRecordRoi(rec)">
                    <template #icon><Crosshair class="h-3 w-3" /></template>
                    定位
                  </a-button>
                </a-tooltip>
                <a-popconfirm
                  title="删除这批识别结果？"
                  description="会删除该次识别产生的建筑，并重建 3D Tiles 释放空间。"
                  ok-text="删除"
                  cancel-text="取消"
                  ok-type="danger"
                  @confirm="handleDeleteRecord(rec)"
                >
                  <a-button size="small" danger :loading="deletingRecordId === rec.id">
                    <template #icon><Trash2 class="h-3 w-3" /></template>
                    删除
                  </a-button>
                </a-popconfirm>
              </div>
            </div>
          </article>
        </div>
      </a-spin>
    </div>

    <template #footer>
      <div class="flex items-center justify-between">
        <a-button danger :disabled="!canClear" @click="emit('clear')">
          <template #icon><Trash2 class="h-3.5 w-3.5" /></template>
          清空当前全部分析结果
        </a-button>
        <div class="flex gap-2">
          <a-button :loading="recordsLoading" @click="fetchRecognitionRecords">
            <template #icon><RefreshCw class="h-3.5 w-3.5" /></template>
            刷新
          </a-button>
          <a-button type="primary" @click="open = false">关闭</a-button>
        </div>
      </div>
    </template>
  </a-modal>
</template>
