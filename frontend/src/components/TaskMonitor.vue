<script setup lang="ts">
import { computed, ref } from 'vue';
import { Activity, ChevronDown, ChevronUp, Loader2, CheckCircle2, XCircle } from 'lucide-vue-next';
import { Empty } from 'ant-design-vue';
import { useWorkbenchStore } from '../stores/workbench';

const store = useWorkbenchStore();
const expanded = ref(false);

const TASK_LABELS: Record<string, string> = {
  cog_convert: 'COG 影像金字塔',
  ai_infer: 'AI 建筑识别',
  ndsm_height: 'nDSM 自动赋高',
  tiles3d_bake: '3D Tiles 1.1 烘焙',
};

const runningTask = computed(
  () => store.tasks.find((t) => t.status === 'running' || t.status === 'pending') ?? null
);
const latestTask = computed(() => runningTask.value ?? store.tasks[0] ?? null);

const simpleEmpty = Empty.PRESENTED_IMAGE_SIMPLE;

function progressStatus(status: string) {
  if (status === 'failed') return 'exception';
  if (status === 'succeeded') return 'success';
  return 'active';
}
</script>

<template>
  <div class="z-30 shrink-0 border-t border-gis-border bg-gis-panel">
    <div v-if="expanded" class="max-h-56 space-y-1.5 overflow-y-auto border-b border-gis-border bg-gis-bg/95 px-3 py-2">
      <a-empty v-if="store.tasks.length === 0" :image="simpleEmpty" description="还没有任务记录" class="!my-6" />
      <div
        v-for="t in store.tasks"
        v-else
        :key="t.id"
        class="flex items-center gap-3 rounded-md border border-gis-border bg-gis-panel px-2.5 py-1.5 text-xs"
      >
        <Loader2 v-if="t.status === 'running' || t.status === 'pending'" class="h-3.5 w-3.5 shrink-0 animate-spin text-sky-400" />
        <CheckCircle2 v-else-if="t.status === 'succeeded'" class="h-3.5 w-3.5 shrink-0 text-emerald-400" />
        <XCircle v-else class="h-3.5 w-3.5 shrink-0 text-red-400" />
        <span class="w-32 shrink-0 font-medium text-slate-200">{{ TASK_LABELS[t.task_type] || t.task_type }}</span>
        <span class="min-w-0 flex-1 truncate text-slate-300">{{ t.message }}</span>
        <a-progress
          :percent="Math.min(100, Math.max(0, t.progress))"
          :show-info="false"
          size="small"
          :status="progressStatus(t.status)"
          class="w-32 !my-0"
        />
        <span class="w-10 text-right font-mono text-[11px] tabular-nums text-slate-400">{{ Math.round(t.progress) }}%</span>
      </div>
    </div>

    <div class="flex h-8 items-center justify-between px-3 text-xs">
      <div class="flex min-w-0 items-center gap-3">
        <a-badge :status="store.wsConnected ? 'processing' : 'warning'" :text="store.wsConnected ? '实时通道在线' : '正在重连'" />

        <div class="h-3.5 w-px bg-gis-border" />

        <div v-if="latestTask" class="flex min-w-0 items-center gap-2">
          <Loader2 v-if="runningTask" class="h-3.5 w-3.5 shrink-0 animate-spin text-sky-400" />
          <Activity v-else class="h-3.5 w-3.5 shrink-0 text-slate-500" />
          <span class="shrink-0 font-medium text-slate-300">{{ TASK_LABELS[latestTask.task_type] || latestTask.task_type }}</span>
          <span class="max-w-[360px] truncate text-slate-400">{{ latestTask.message }}</span>
          <a-progress
            v-if="runningTask"
            :percent="Math.min(100, Math.max(0, runningTask.progress))"
            :show-info="false"
            size="small"
            class="!my-0 !w-24"
          />
          <span v-if="runningTask" class="font-mono text-[11px] tabular-nums text-slate-400">{{ Math.round(runningTask.progress) }}%</span>
        </div>
        <span v-else class="text-[11px] text-slate-500">工作台就绪</span>
      </div>

      <div class="flex shrink-0 items-center gap-3">
        <span v-if="store.activeProject" class="hidden font-mono text-[11px] tabular-nums text-slate-500 sm:inline">
          3D Tiles v{{ store.activeProject.tiles3d_version }} · {{ store.activeProject.building_count }} 栋
        </span>
        <a-button type="text" size="small" class="!px-2 !text-xs !text-slate-300 hover:!text-white" @click="expanded = !expanded">
          <span>任务队列（{{ store.tasks.length }}）</span>
          <ChevronDown v-if="expanded" class="h-3.5 w-3.5" />
          <ChevronUp v-else class="h-3.5 w-3.5" />
        </a-button>
      </div>
    </div>
  </div>
</template>
