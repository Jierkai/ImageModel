<script setup lang="ts">
import { onBeforeUnmount, onMounted } from 'vue';
import { X } from 'lucide-vue-next';
import Cesium3DViewer from './components/Cesium3DViewer.vue';
import InspectorPanel from './components/InspectorPanel.vue';
import Map2DEditor from './components/Map2DEditor.vue';
import TaskMonitor from './components/TaskMonitor.vue';
import TopBar from './components/TopBar.vue';
import { useWorkbenchStore } from './stores/workbench';

const store = useWorkbenchStore();

function handleGlobalKeyDown(e: KeyboardEvent) {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'z') {
    const tag = (e.target as HTMLElement | null)?.tagName;
    if (tag === 'INPUT' || tag === 'TEXTAREA') return;
    e.preventDefault();
    if (e.shiftKey) void store.redo();
    else void store.undo();
  }
}

onMounted(() => {
  void store.initApp();
  window.addEventListener('keydown', handleGlobalKeyDown);
});

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleGlobalKeyDown);
  store.disconnectProjectWs();
});
</script>

<template>
  <div class="h-screen w-screen flex flex-col bg-gis-bg text-slate-100 overflow-hidden">
    <TopBar />

    <main class="flex-1 flex min-h-0 overflow-hidden">
      <!-- Main Viewport Area: 2D / Split / 3D -->
      <div class="flex-1 flex min-w-0 min-h-0 relative">
        <div
          v-if="store.viewMode === '2d' || store.viewMode === 'split'"
          :class="[
            'h-full min-w-0',
            store.viewMode === 'split' ? 'w-1/2 border-r border-gis-border' : 'w-full',
          ]"
        >
          <Map2DEditor />
        </div>

        <div
          v-if="store.viewMode === '3d' || store.viewMode === 'split'"
          :class="['h-full min-w-0', store.viewMode === 'split' ? 'w-1/2' : 'w-full']"
        >
          <Cesium3DViewer />
        </div>
      </div>

      <!-- Right Inspector Panel -->
      <InspectorPanel />
    </main>

    <TaskMonitor />

    <!-- Toast Stack -->
    <div
      v-if="store.toasts.length > 0"
      class="fixed bottom-11 right-[324px] flex flex-col gap-1.5 z-50 pointer-events-none"
    >
      <div
        v-for="t in store.toasts"
        :key="t.id"
        :class="[
          'pointer-events-auto flex items-center gap-2 px-3 py-2 rounded-lg border text-xs shadow-xl backdrop-blur',
          t.kind === 'error'
            ? 'bg-red-950/90 border-red-500/50 text-red-200'
            : t.kind === 'success'
              ? 'bg-emerald-950/90 border-emerald-500/50 text-emerald-200'
              : 'bg-gis-panel/95 border-sky-500/50 text-slate-100',
        ]"
      >
        <span>{{ t.text }}</span>
        <button class="opacity-70 hover:opacity-100" @click="store.dismissToast(t.id)">
          <X class="w-3.5 h-3.5" />
        </button>
      </div>
    </div>
  </div>
</template>
