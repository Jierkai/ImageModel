<script setup lang="ts">
import { Check, ChevronDown } from 'lucide-vue-next';

defineProps<{
  index: number;
  label: string;
  note: string;
  done: boolean;
  active?: boolean;
  disabled?: boolean;
  hasDropdown?: boolean;
  badge?: string;
}>();

defineEmits<{ (e: 'click'): void }>();
</script>

<template>
  <button
    type="button"
    :disabled="disabled"
    :class="[
      'group flex items-center gap-2 rounded-md border px-2 py-1 text-left transition focus-visible:outline focus-visible:outline-2 focus-visible:outline-sky-400',
      disabled
        ? 'cursor-not-allowed border-transparent opacity-45'
        : active
          ? 'border-sky-500/45 bg-sky-500/10 hover:bg-sky-500/15'
          : 'border-transparent hover:border-gis-border hover:bg-gis-surface/80',
    ]"
    @click="!disabled && $emit('click')"
  >
    <span
      :class="[
        'flex h-[18px] w-[18px] shrink-0 items-center justify-center rounded-full text-[10px] font-semibold tabular-nums transition',
        done
          ? 'bg-sky-400 text-slate-950'
          : active
            ? 'border border-sky-400 bg-sky-500/20 text-sky-300'
            : 'border border-slate-600 text-slate-400 group-hover:border-slate-400',
      ]"
    >
      <Check v-if="done" class="h-2.5 w-2.5 stroke-[2.6]" />
      <template v-else>{{ index }}</template>
    </span>

    <span class="min-w-0">
      <span class="flex items-center gap-1 whitespace-nowrap text-xs font-medium leading-4 text-slate-100">
        <span>{{ label }}</span>
        <span
          v-if="badge"
          class="rounded bg-cyan-500/20 px-1 text-[10px] font-medium leading-[15px] text-cyan-300"
        >
          {{ badge }}
        </span>
      </span>
      <span
        :class="[
          'block whitespace-nowrap text-[11px] leading-4 tabular-nums',
          done ? 'text-sky-300' : active ? 'text-sky-400/90' : 'text-slate-500',
        ]"
      >
        {{ note }}
      </span>
    </span>

    <ChevronDown
      v-if="hasDropdown"
      class="ml-0.5 h-3 w-3 shrink-0 text-slate-500 transition group-hover:text-slate-300"
    />
  </button>
</template>
