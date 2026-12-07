<script setup lang="ts">
import { useWorkbenchStore } from '../stores/workbench';

const store = useWorkbenchStore();

const ALERT_TYPE = { info: 'info', success: 'success', error: 'error' } as const;
const ACCENT_BORDER = {
  info: '!border-l-sky-400',
  success: '!border-l-emerald-400',
  error: '!border-l-red-400',
} as const;
</script>

<template>
  <div
    v-if="store.toasts.length > 0"
    class="pointer-events-none fixed bottom-10 right-[332px] z-[60] flex w-[360px] max-w-[calc(100vw-356px)] flex-col gap-1.5"
  >
    <a-alert
      v-for="t in store.toasts"
      :key="t.id"
      :type="ALERT_TYPE[t.kind]"
      :message="t.text"
      show-icon
      closable
      :class="[
        'toast-item pointer-events-auto !rounded-lg !border !border-gis-border !border-l-2 !bg-gis-panel/95 !text-slate-100 !shadow-xl !backdrop-blur-md',
        ACCENT_BORDER[t.kind],
      ]"
      @close="store.dismissToast(t.id)"
    />
  </div>
</template>
