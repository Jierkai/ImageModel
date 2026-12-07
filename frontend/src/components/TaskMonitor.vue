<script setup lang="ts">
import { computed, ref } from 'vue';
import {
  Activity,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Loader2,
  Wifi,
  WifiOff,
  XCircle,
} from 'lucide-vue-next';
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
</script>

<template>
  <div class="bg-gis-panel border-t border-gis-border shrink-0 z-30">
    <!-- Expandable Drawer -->
    <div
      v-if="expanded"
      class="max-h-52 overflow-y-auto border-b border-gis-border px-3 py-2 space-y-1.5 bg-gis-bg/95"
    >
      <div v-if="store.tasks.length === 0" class="text-xs text-slate-500 py-2">
        暂无异步任务记录
      </div>
      <div
        v-for="t in store.tasks"
        v-else
        :key="t.id"
        class="flex items-center gap-3 text-xs bg-gis-panel border border-gis-border rounded px-2.5 py-1.5"
      >
        <div class="shrink-0">
          <Loader2
            v-if="t.status === 'running' || t.status === 'pending'"
            class="w-3.5 h-3.5 text-sky-400 animate-spin"
          />
          <CheckCircle2 v-else-if="t.status === 'succeeded'" class="w-3.5 h-3.5 text-emerald-400" />
          <XCircle v-else class="w-3.5 h-3.5 text-red-400" />
        </div>
        <span class="font-medium text-slate-200 w-32 shrink-0">
          {{ TASK_LABELS[t.task_type] || t.task_type }}
        </span>
        <div class="flex-1 min-w-0">
          <div class="truncate text-slate-300">{{ t.message }}</div>
          <div v-if="t.status === 'running'" class="w-full h-1 bg-slate-800 rounded mt-1 overflow-hidden">
            <div
              class="h-full bg-sky-500 transition-all duration-300"
              :style="{ width: `${Math.min(100, Math.max(4, t.progress))}%` }"
            />
          </div>
        </div>
        <span class="font-mono text-[11px] text-slate-400 w-12 text-right">
          {{ Math.round(t.progress) }}%
        </span>
      </div>
    </div>

    <!-- Compact Footer Status Bar -->
    <div class="h-8 px-3 flex items-center justify-between text-xs">
      <div class="flex items-center gap-3 min-w-0">
        <div class="flex items-center gap-1.5 shrink-0">
          <template v-if="store.wsConnected">
            <Wifi class="w-3.5 h-3.5 text-emerald-400" />
            <span class="text-emerald-400 text-[11px]">实时通道在线</span>
          </template>
          <template v-else>
            <WifiOff class="w-3.5 h-3.5 text-amber-400" />
            <span class="text-amber-400 text-[11px]">重连中</span>
          </template>
        </div>

        <div class="h-3.5 w-px bg-gis-border" />

        <div v-if="latestTask" class="flex items-center gap-2 min-w-0">
          <Loader2 v-if="runningTask" class="w-3.5 h-3.5 text-sky-400 animate-spin shrink-0" />
          <Activity v-else class="w-3.5 h-3.5 text-slate-400 shrink-0" />
          <span class="text-slate-300 font-medium shrink-0">
            {{ TASK_LABELS[latestTask.task_type] || latestTask.task_type }}:
          </span>
          <span class="text-slate-400 truncate max-w-[360px]">{{ latestTask.message }}</span>
          <div v-if="runningTask" class="w-24 h-1.5 bg-slate-800 rounded overflow-hidden shrink-0">
            <div
              class="h-full bg-sky-500 transition-all duration-300"
              :style="{ width: `${Math.min(100, Math.max(5, runningTask.progress))}%` }"
            />
          </div>
        </div>
        <span v-else class="text-slate-500">工作台就绪 · Vue 3 + 本地零 Docker 模式</span>
      </div>

      <div class="flex items-center gap-3 shrink-0">
        <span v-if="store.activeProject" class="text-[11px] text-slate-400 font-mono hidden sm:inline">
          3D Tiles v{{ store.activeProject.tiles3d_version }} · {{ store.activeProject.building_count }} 栋
        </span>
        <button
          class="flex items-center gap-1 text-slate-300 hover:text-white px-2 py-0.5 rounded hover:bg-gis-surface"
          @click="expanded = !expanded"
        >
          <span>任务队列 ({{ store.tasks.length }})</span>
          <ChevronDown v-if="expanded" class="w-3.5 h-3.5" />
          <ChevronUp v-else class="w-3.5 h-3.5" />
        </button>
      </div>
    </div>
  </div>
</template>
