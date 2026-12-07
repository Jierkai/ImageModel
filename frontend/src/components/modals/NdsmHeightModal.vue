<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useWorkbenchStore } from '../../stores/workbench';
import { api } from '../../services/api';

const open = defineModel<boolean>('open', { default: false });

const store = useWorkbenchStore();

const ndsmDefaultH = ref(9.0);
const ndsmPercentile = ref(80);
const ndsmBuffer = ref(-0.8);
const ndsmMinValid = ref(0.3);
const ndsmOverwriteManual = ref(false);
const running = ref(false);

const canRun = computed(() => Boolean((store.dsmRaster && store.demRaster) || store.ndsmRaster));

watch(open, (v) => {
  if (v) ndsmDefaultH.value = store.activeProject?.default_height ?? 9.0;
});

async function run() {
  if (!store.activeProjectId || !canRun.value) return;
  running.value = true;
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
    open.value = false;
    store.pushToast('info', 'DSM-DEM (nDSM) 赋高任务已提交');
  } catch (err) {
    store.pushToast('error', (err as Error).message);
  } finally {
    running.value = false;
  }
}
</script>

<template>
  <a-modal v-model:open="open" title="DSM - DEM 自动赋高" :width="520" :mask-closable="false">
    <div class="space-y-4 pt-1 text-xs">
      <dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 rounded-md border border-gis-border bg-gis-bg px-3 py-2.5">
        <dt class="text-slate-500">DSM 数字表面模型</dt>
        <dd :class="store.dsmRaster ? 'text-slate-200' : 'text-amber-400'">
          {{ store.dsmRaster?.name ?? '未接入' }}
        </dd>
        <dt class="text-slate-500">DEM 数字高程模型</dt>
        <dd :class="store.demRaster ? 'text-slate-200' : 'text-amber-400'">
          {{ store.demRaster?.name ?? '未接入' }}
        </dd>
        <template v-if="store.ndsmRaster">
          <dt class="text-slate-500">直接挂载的 nDSM</dt>
          <dd class="text-slate-200">{{ store.ndsmRaster.name }}</dd>
        </template>
      </dl>

      <a-alert
        v-if="!canRun"
        type="warning"
        show-icon
        message="需要 DSM 和 DEM，或直接接入的 nDSM，才能自动赋高。请先在「接入数据」中挂载。"
      />

      <div class="grid grid-cols-2 gap-3">
        <div>
          <label class="mb-1 block text-[11px] text-slate-400">未覆盖建筑的默认高度（m）</label>
          <a-input-number v-model:value="ndsmDefaultH" :min="2" :max="200" :step="0.5" class="w-full" />
        </div>
        <div>
          <label class="mb-1 block text-[11px] text-slate-400">高度统计分位数（P80）</label>
          <a-input-number v-model:value="ndsmPercentile" :min="50" :max="99" class="w-full" />
        </div>
        <div>
          <label class="mb-1 block text-[11px] text-slate-400">屋檐内缩缓冲（m）</label>
          <a-input-number v-model:value="ndsmBuffer" :min="-5" :max="0" :step="0.1" class="w-full" />
        </div>
        <div>
          <label class="mb-1 block text-[11px] text-slate-400">有效像素最低占比</label>
          <a-input-number v-model:value="ndsmMinValid" :min="0.05" :max="1" :step="0.05" class="w-full" />
        </div>
      </div>

      <a-checkbox v-model:checked="ndsmOverwriteManual">
        覆盖已人工精修的高度（默认关闭，保护手动调整过的建筑）
      </a-checkbox>
    </div>

    <template #footer>
      <div class="flex justify-end gap-2">
        <a-button @click="open = false">取消</a-button>
        <a-button type="primary" :loading="running" :disabled="!canRun" @click="run">执行赋高</a-button>
      </div>
    </template>
  </a-modal>
</template>
