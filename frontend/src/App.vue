<script setup lang="ts">
import { h, onBeforeUnmount, onMounted } from 'vue';
import { Box, Map as MapIcon, SplitSquareHorizontal } from 'lucide-vue-next';
import zhCN from 'ant-design-vue/es/locale/zh_CN';
import Cesium3DViewer from './components/Cesium3DViewer.vue';
import InspectorPanel from './components/InspectorPanel.vue';
import Map2DEditor from './components/Map2DEditor.vue';
import TaskMonitor from './components/TaskMonitor.vue';
import ToastHost from './components/ToastHost.vue';
import TopBar from './components/TopBar.vue';
import { useWorkbenchStore } from './stores/workbench';
import type { ViewMode } from './types';
import { workbenchTheme } from './theme';

const store = useWorkbenchStore();

const viewOptions = [
  {
    value: '2d',
    label: () => h('span', { class: 'inline-flex items-center gap-1.5' }, [h(MapIcon, { class: 'h-3.5 w-3.5' }), '2D 精修']),
  },
  {
    value: 'split',
    label: () =>
      h('span', { class: 'inline-flex items-center gap-1.5' }, [h(SplitSquareHorizontal, { class: 'h-3.5 w-3.5' }), '双屏联动']),
  },
  {
    value: '3d',
    label: () => h('span', { class: 'inline-flex items-center gap-1.5' }, [h(Box, { class: 'h-3.5 w-3.5' }), '3D 白模']),
  },
];

function onViewChange(val: string | number) {
  store.viewMode = val as ViewMode;
}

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
  <a-config-provider :locale="zhCN" :theme="workbenchTheme">
    <div class="flex h-screen w-screen flex-col overflow-hidden bg-gis-bg text-slate-100 select-none">
      <TopBar />

      <main class="flex min-h-0 flex-1 overflow-hidden">
        <div class="relative flex min-h-0 min-w-0 flex-1">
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

          <div class="float-panel absolute left-1/2 top-3 z-20 -translate-x-1/2 p-1">
            <a-segmented :value="store.viewMode" :options="viewOptions" size="small" @change="onViewChange" />
          </div>
        </div>

        <InspectorPanel />
      </main>

      <TaskMonitor />
      <ToastHost />
    </div>
  </a-config-provider>
</template>
