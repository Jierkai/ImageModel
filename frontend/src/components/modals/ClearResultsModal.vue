<script setup lang="ts">
import { ref, watch } from 'vue';
import { useWorkbenchStore } from '../../stores/workbench';

const open = defineModel<boolean>('open', { default: false });

const store = useWorkbenchStore();

const clearScope = ref<'all' | 'ai_only'>('all');
const clearHistoryLogs = ref(false);
const clearingResults = ref(false);

watch(open, (v) => {
  if (v) {
    clearScope.value = 'all';
    clearHistoryLogs.value = false;
  }
});

async function handleConfirmClear() {
  clearingResults.value = true;
  try {
    const res = await store.clearProjectBuildings({
      scope: clearScope.value,
      clear_records: clearHistoryLogs.value,
    });
    if (res) open.value = false;
  } finally {
    clearingResults.value = false;
  }
}
</script>

<template>
  <a-modal v-model:open="open" title="清空分析结果" :width="520" :mask-closable="false">
    <div class="space-y-3 pt-1 text-xs">
      <a-alert
        type="warning"
        show-icon
        message="清空会删除建筑轮廓、旧版 3D Tiles 和导出 ZIP 缓存，并回收数据库空间。卫星影像和 DSM / DEM 不受影响。"
      />

      <a-radio-group v-model:value="clearScope" class="w-full">
        <div class="space-y-2">
          <label
            :class="[
              'flex cursor-pointer items-start gap-2.5 rounded-md border p-2.5 transition',
              clearScope === 'all' ? 'border-red-500/60 bg-red-500/10' : 'border-gis-border bg-gis-bg hover:border-slate-500',
            ]"
          >
            <a-radio value="all" class="!mt-0.5" />
            <div class="text-slate-200">
              <div class="font-medium">全部建筑结果（{{ store.activeProject?.building_count ?? 0 }} 栋）</div>
              <div class="mt-0.5 text-[11px] text-slate-400">包括 AI 识别、历史导入、手工绘制和 SAM 补绘的建筑。</div>
            </div>
          </label>
          <label
            :class="[
              'flex cursor-pointer items-start gap-2.5 rounded-md border p-2.5 transition',
              clearScope === 'ai_only' ? 'border-amber-500/60 bg-amber-500/10' : 'border-gis-border bg-gis-bg hover:border-slate-500',
            ]"
          >
            <a-radio value="ai_only" class="!mt-0.5" />
            <div class="text-slate-200">
              <div class="font-medium">仅 AI 原始结果</div>
              <div class="mt-0.5 text-[11px] text-slate-400">保留人工精修、手工绘制和 SAM 补绘的建筑，并重建 3D 白模。</div>
            </div>
          </label>
        </div>
      </a-radio-group>

      <a-checkbox v-model:checked="clearHistoryLogs">同时清空 AI 识别记录列表</a-checkbox>
    </div>

    <template #footer>
      <div class="flex justify-end gap-2">
        <a-button @click="open = false">取消</a-button>
        <a-button danger type="primary" :loading="clearingResults" @click="handleConfirmClear">
          {{ clearingResults ? '正在清理' : '确认清空' }}
        </a-button>
      </div>
    </template>
  </a-modal>
</template>
