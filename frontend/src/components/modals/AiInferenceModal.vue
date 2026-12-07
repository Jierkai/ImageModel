<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { api } from '../../services/api';
import { useWorkbenchStore } from '../../stores/workbench';

const open = defineModel<boolean>('open', { default: false });

const store = useWorkbenchStore();

const aiModelId = ref('hotosm/dinov3s-buildings');
const aiScope = ref<'roi' | 'full'>('roi');
const aiPreset = ref<'industrial' | 'urban' | 'custom'>('industrial');
const aiThreshold = ref(0.4371);
const aiMinArea = ref(20);
const aiMultiScale = ref(true);
const aiUseTta = ref(false);
const aiFillHolesMax = ref(60);
const aiUseNdsmAssist = ref(false);
const aiBoundarySplit = ref(false);
const aiAllowCircles = ref(true);
const aiReplace = ref(true);
const running = ref(false);

const hasElevation = computed(
  () => Boolean((store.dsmRaster && store.demRaster) || store.ndsmRaster)
);

const modelOptions = computed(() =>
  store.models.map((m) => ({
    value: m.id,
    label: `${m.label}${m.cached_locally ? '（本地权重已缓存）' : ''}`,
  }))
);

const scopeOptions = [
  { value: 'roi', label: 'ROI 框选区域' },
  { value: 'full', label: '整景影像' },
];

watch(open, (v) => {
  if (v) aiScope.value = store.roiBbox ? 'roi' : 'full';
});

function applyAIPreset(preset: 'industrial' | 'urban') {
  aiPreset.value = preset;
  if (preset === 'industrial') {
    aiMultiScale.value = true;
    aiUseTta.value = false;
    aiFillHolesMax.value = 60;
    aiAllowCircles.value = true;
    aiBoundarySplit.value = false;
    aiMinArea.value = 25;
    aiThreshold.value = 0.4371;
  } else {
    aiMultiScale.value = false;
    aiUseTta.value = false;
    aiFillHolesMax.value = 20;
    aiAllowCircles.value = false;
    aiBoundarySplit.value = true;
    aiMinArea.value = 18;
    aiThreshold.value = 0.4371;
  }
}

function markCustom() {
  aiPreset.value = 'custom';
}

function onModelChange(val: unknown) {
  const m = store.models.find((x) => x.id === String(val));
  if (m) aiThreshold.value = m.default_threshold;
}

async function handleRunAI() {
  if (!store.activeProjectId) return;
  if (aiScope.value === 'roi' && !store.roiBbox) {
    store.pushToast('error', '尚未框选 ROI 区域，请在 2D 工具栏点击「框选 ROI」或切换为「整景影像」');
    return;
  }
  running.value = true;
  try {
    await api.triggerAIInference({
      project_id: store.activeProjectId,
      model_id: aiModelId.value,
      roi_bbox: aiScope.value === 'roi' ? store.roiBbox : null,
      threshold: aiThreshold.value,
      min_area_m2: aiMinArea.value,
      multi_scale: aiMultiScale.value,
      use_tta: aiUseTta.value,
      fill_holes_max_m2: aiFillHolesMax.value,
      use_ndsm_assist: aiUseNdsmAssist.value,
      use_boundary_split: aiBoundarySplit.value,
      allow_circles: aiAllowCircles.value,
      replace_existing: aiReplace.value,
      preserve_manual: true,
      auto_bake_tiles3d: true,
    });
    await store.refreshTasks();
    open.value = false;
    store.pushToast('info', 'AI 建筑提取任务已启动，请在底部任务栏查看实时进度');
  } catch (err) {
    store.pushToast('error', (err as Error).message);
  } finally {
    running.value = false;
  }
}
</script>

<template>
  <a-modal v-model:open="open" title="AI 建筑识别" :width="660" :mask-closable="false">
    <div class="space-y-5 pt-1 text-xs">
      <section>
        <div class="mb-2 flex items-center justify-between">
          <span class="section-label">场景预设</span>
          <span v-if="aiPreset === 'custom'" class="text-[11px] text-slate-500">参数已手动调整</span>
        </div>
        <div class="grid grid-cols-2 gap-2">
          <button
            type="button"
            :class="[
              'rounded-md border p-2.5 text-left transition',
              aiPreset === 'industrial'
                ? 'border-sky-500 bg-sky-500/10 text-slate-100'
                : 'border-gis-border bg-gis-bg text-slate-300 hover:border-slate-500',
            ]"
            @click="applyAIPreset('industrial')"
          >
            <div class="font-medium">工业园区</div>
            <div class="text-[11px] text-slate-400">双尺度推理，保留储罐和料仓，适合大厂房</div>
          </button>
          <button
            type="button"
            :class="[
              'rounded-md border p-2.5 text-left transition',
              aiPreset === 'urban'
                ? 'border-sky-500 bg-sky-500/10 text-slate-100'
                : 'border-gis-border bg-gis-bg text-slate-300 hover:border-slate-500',
            ]"
            @click="applyAIPreset('urban')"
          >
            <div class="font-medium">密集城区 / 住宅</div>
            <div class="text-[11px] text-slate-400">精细尺度，拆分相邻粘连的楼栋</div>
          </button>
        </div>
      </section>

      <section>
        <div class="section-label mb-2">模型与范围</div>
        <div class="grid grid-cols-3 gap-2.5">
          <div class="col-span-2">
            <a-select
              v-model:value="aiModelId"
              :options="modelOptions"
              show-search
              option-filter-prop="label"
              class="w-full"
              @change="onModelChange"
            />
            <div class="mt-1 text-[11px] text-slate-500">影像会自动重投影到 UTM 0.5 m/px 后推理</div>
          </div>
          <div>
            <a-select v-model:value="aiScope" :options="scopeOptions" class="w-full" />
            <div class="mt-1 text-[11px] text-slate-500">识别范围</div>
          </div>
        </div>

        <div
          v-if="aiScope === 'roi'"
          class="mt-2.5 flex items-center justify-between rounded-md border border-gis-border bg-gis-bg px-3 py-2"
        >
          <template v-if="store.roiBbox">
            <span class="font-mono text-[11px] tabular-nums text-sky-300">
              ROI [{{ store.roiBbox.map((v) => v.toFixed(4)).join(', ') }}]
            </span>
            <a-button type="link" size="small" @click="store.roiBbox = null">清除</a-button>
          </template>
          <span v-else class="text-amber-400">
            尚未框选 ROI，请先在 2D 地图上框选，或把范围改为「整景影像」
          </span>
        </div>
      </section>

      <section>
        <div class="section-label mb-2">识别参数</div>
        <div class="grid grid-cols-2 gap-2.5">
          <div>
            <label class="mb-1 block text-[11px] text-slate-400">最小建筑面积（m²）</label>
            <a-input-number v-model:value="aiMinArea" :min="5" :max="500" class="w-full" @change="markCustom" />
          </div>
          <div>
            <label class="mb-1 block text-[11px] text-slate-400" title="填充厂房屋顶小天窗、设备产生的假孔洞，保留大中庭">
              填充假孔洞上限（m²）
            </label>
            <a-input-number
              v-model:value="aiFillHolesMax"
              :min="0"
              :max="1000"
              :step="10"
              class="w-full"
              @change="markCustom"
            />
          </div>
        </div>

        <div class="mt-3 flex items-center gap-3">
          <span class="w-20 shrink-0 text-[11px] text-slate-400">建筑概率阈值</span>
          <a-slider
            v-model:value="aiThreshold"
            :min="0.15"
            :max="0.85"
            :step="0.01"
            :tooltip-open="false"
            class="flex-1"
            @change="markCustom"
          />
          <span class="w-12 text-right font-mono text-[11px] tabular-nums text-sky-300">
            {{ aiThreshold.toFixed(4) }}
          </span>
        </div>
      </section>

      <section>
        <div class="section-label mb-2">推理选项</div>
        <div class="grid grid-cols-1 gap-x-4 gap-y-1.5 text-slate-200">
          <a-checkbox v-model:checked="aiMultiScale" @change="markCustom">
            多尺度广视野融合（0.5 m + 1.0 m，视野扩到 256 m，耗时约增 22%）
          </a-checkbox>
          <a-checkbox v-model:checked="aiUseTta" @change="markCustom">
            四向翻转增强（屋顶边界更平滑，耗时约 ×3）
          </a-checkbox>
          <a-checkbox v-model:checked="aiUseNdsmAssist" :disabled="!hasElevation" @change="markCustom">
            叠加 nDSM 高程辅助精滤{{ hasElevation ? '' : '（需先接入 DSM / DEM）' }}
          </a-checkbox>
          <a-checkbox
            v-if="aiModelId === 'hotosm/dinov3s-buildings'"
            v-model:checked="aiBoundarySplit"
            @change="markCustom"
          >
            用边界通道拆分相邻粘连的建筑
          </a-checkbox>
          <a-checkbox v-model:checked="aiAllowCircles" @change="markCustom">
            规则化时保留圆形储罐、料仓
          </a-checkbox>
          <a-checkbox v-model:checked="aiReplace">
            重新识别时覆盖同区域的旧 AI 结果，保留人工精修的部分
          </a-checkbox>
        </div>
      </section>
    </div>

    <template #footer>
      <div class="flex items-center justify-between">
        <span class="text-[11px] text-slate-500">识别结果可在右侧面板和 3D 视图里逐栋修正</span>
        <div class="flex gap-2">
          <a-button @click="open = false">取消</a-button>
          <a-button type="primary" :loading="running" @click="handleRunAI">开始识别</a-button>
        </div>
      </div>
    </template>
  </a-modal>
</template>
