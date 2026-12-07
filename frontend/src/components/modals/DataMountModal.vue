<script setup lang="ts">
import { computed } from 'vue';
import { FolderOpen, Trash2, UploadCloud, Wand2 } from 'lucide-vue-next';
import { Empty } from 'ant-design-vue';
import { useWorkbenchStore } from '../../stores/workbench';
import { ASSET_OPTIONS, ASSET_TYPE_LABEL, useDataActions } from '../../composables/useDataActions';

const open = defineModel<boolean>('open', { default: false });

const store = useWorkbenchStore();
const {
  localPath,
  localAssetType,
  uploadAssetType,
  submittingData,
  fileInputRef,
  mountWanhua,
  importSampleBuildings,
  bindLocalPath,
  uploadFile,
  deleteRaster,
} = useDataActions();

const simpleEmpty = Empty.PRESENTED_IMAGE_SIMPLE;

const sampleAvailable = computed(() =>
  Boolean(store.health?.sample_satellite_available || store.health?.sample_buildings_available)
);

async function onImportSample() {
  if (await importSampleBuildings()) open.value = false;
}

async function onBind() {
  await bindLocalPath();
}
</script>

<template>
  <a-modal v-model:open="open" title="数据接入" :width="640" :footer="null">
    <div class="space-y-5 pt-1">
      <section v-if="sampleAvailable">
        <div class="section-label mb-2">快速接入样例</div>
        <div class="grid grid-cols-2 gap-2.5">
          <button
            v-if="store.health?.sample_satellite_available"
            type="button"
            :disabled="submittingData"
            class="flex items-center gap-2.5 rounded-lg border border-gis-border bg-gis-bg px-3 py-2.5 text-left transition hover:border-sky-500/60 hover:bg-gis-surface disabled:opacity-50"
            @click="mountWanhua"
          >
            <span class="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-sky-500/15 text-sky-400">
              <FolderOpen class="h-4 w-4" />
            </span>
            <span class="min-w-0">
              <span class="block text-xs font-medium text-slate-100">挂载样例影像 wanhua.tif</span>
              <span class="block text-[11px] text-slate-500">420 MB · 零拷贝直挂</span>
            </span>
          </button>
          <button
            v-if="store.health?.sample_buildings_available"
            type="button"
            :disabled="submittingData"
            class="flex items-center gap-2.5 rounded-lg border border-gis-border bg-gis-bg px-3 py-2.5 text-left transition hover:border-emerald-500/60 hover:bg-gis-surface disabled:opacity-50"
            @click="onImportSample"
          >
            <span class="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-emerald-500/15 text-emerald-400">
              <Wand2 class="h-4 w-4" />
            </span>
            <span class="min-w-0">
              <span class="block text-xs font-medium text-slate-100">导入验证建筑样例</span>
              <span class="block text-[11px] text-slate-500">Step 0 轮廓 · 自动烘焙 3D Tiles</span>
            </span>
          </button>
        </div>
      </section>

      <section>
        <div class="section-label mb-2">绑定本机 GeoTIFF 路径</div>
        <form class="flex gap-2" @submit.prevent="onBind">
          <a-select v-model:value="localAssetType" :options="ASSET_OPTIONS" class="w-[180px] shrink-0" />
          <a-input
            v-model:value="localPath"
            placeholder="/绝对路径/your_file.tif"
            allow-clear
            class="flex-1"
          />
          <a-button type="primary" html-type="submit" :loading="submittingData" :disabled="!localPath.trim()">
            挂载
          </a-button>
        </form>
        <p class="mt-1.5 mb-0 text-[11px] text-slate-500">推荐大文件使用。文件不会被复制，挂载后在后台自动转换为 COG 金字塔。</p>
      </section>

      <section>
        <div class="section-label mb-2">或上传 GeoTIFF 文件</div>
        <div class="flex items-center gap-2">
          <a-select v-model:value="uploadAssetType" :options="ASSET_OPTIONS" class="w-[180px] shrink-0" />
          <input
            ref="fileInputRef"
            type="file"
            accept=".tif,.tiff"
            class="hidden"
            :disabled="submittingData"
            @change="uploadFile"
          />
          <button
            type="button"
            :disabled="submittingData"
            class="flex flex-1 items-center justify-center gap-2 rounded-md border border-dashed border-gis-border bg-gis-bg/70 px-3 py-1.5 text-xs text-slate-300 transition hover:border-sky-500/60 hover:bg-gis-surface hover:text-white disabled:opacity-50"
            @click="fileInputRef?.click()"
          >
            <UploadCloud class="h-4 w-4 text-sky-400" />
            <span>点击选择本地文件</span>
            <span class="text-[11px] text-slate-500">(.tif / .tiff)</span>
          </button>
        </div>
      </section>

      <section class="border-t border-gis-border pt-4">
        <div class="mb-2 flex items-center justify-between">
          <span class="section-label">已挂载的数据</span>
          <span class="font-mono text-[11px] tabular-nums text-slate-500">
            {{ (store.activeProject?.rasters ?? []).length }} 项
          </span>
        </div>
        <a-empty
          v-if="(store.activeProject?.rasters ?? []).length === 0"
          :image="simpleEmpty"
          description="暂无已挂载的影像或高程文件"
          class="!my-4"
        />
        <div v-else class="max-h-[220px] space-y-1.5 overflow-y-auto pr-0.5">
          <div
            v-for="r in store.activeProject?.rasters"
            :key="r.id"
            class="flex items-center justify-between gap-3 rounded-lg border border-gis-border bg-gis-bg px-3 py-2 text-xs"
          >
            <div class="min-w-0">
              <div class="flex items-center gap-2">
                <span class="meta-tag font-semibold uppercase text-sky-300">
                  {{ ASSET_TYPE_LABEL[r.asset_type as keyof typeof ASSET_TYPE_LABEL] ?? r.asset_type }}
                </span>
                <span class="truncate font-medium text-slate-200">{{ r.name }}</span>
                <span :class="['text-[11px]', r.cog_path ? 'text-emerald-400' : 'text-amber-400']">
                  {{ r.cog_path ? 'COG 就绪' : r.status }}
                </span>
              </div>
              <div class="mt-0.5 font-mono text-[11px] tabular-nums text-slate-500">
                {{ r.width }}×{{ r.height }} px · {{ r.crs }} · {{ r.pixel_res_m?.x_m ?? '?' }} m/px
              </div>
            </div>
            <a-popconfirm
              title="移除这条数据？"
              description="只解除挂载，不会删除本机原文件。"
              ok-text="移除"
              cancel-text="取消"
              ok-type="danger"
              @confirm="deleteRaster(r.id)"
            >
              <a-button type="text" size="small" danger class="!h-7 !w-7 !p-0">
                <template #icon><Trash2 class="h-3.5 w-3.5" /></template>
              </a-button>
            </a-popconfirm>
          </div>
        </div>
      </section>
    </div>
  </a-modal>
</template>
