<script setup lang="ts">
import { ref, watch } from 'vue';
import { useWorkbenchStore } from '../../stores/workbench';

const open = defineModel<boolean>('open', { default: false });

const store = useWorkbenchStore();

const newProjName = ref('');
const newProjDefH = ref(9.0);

watch(open, (v) => {
  if (v) newProjName.value = '';
});

async function submit() {
  if (!newProjName.value.trim()) return;
  await store.createProject(newProjName.value.trim(), newProjDefH.value);
  open.value = false;
}
</script>

<template>
  <a-modal v-model:open="open" title="新建工程" :width="440" :mask-closable="false">
    <a-form layout="vertical" class="pt-2" @finish="submit">
      <a-form-item label="工程名称" required>
        <a-input
          v-model:value="newProjName"
          placeholder="如：烟台万华园区白模工程"
          allow-clear
          @press-enter="submit"
        />
      </a-form-item>
      <a-form-item label="默认兜底高度（米）" extra="无法从高程数据测得高度的建筑，使用这个高度。">
        <a-input-number v-model:value="newProjDefH" :min="2" :max="200" :step="0.5" class="w-full" />
      </a-form-item>
    </a-form>
    <template #footer>
      <div class="flex items-center justify-between">
        <span class="text-[11px] text-slate-500">工程保存在本机 data/ 目录，无需额外配置</span>
        <div class="flex gap-2">
          <a-button @click="open = false">取消</a-button>
          <a-button type="primary" :disabled="!newProjName.trim()" @click="submit">创建工程</a-button>
        </div>
      </div>
    </template>
  </a-modal>
</template>
