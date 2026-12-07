import { ref } from 'vue';
import { api } from '../services/api';
import { useWorkbenchStore } from '../stores/workbench';
import type { AssetType } from '../types';

export const ASSET_TYPE_LABEL: Record<AssetType, string> = {
  satellite: '影像',
  dsm: 'DSM',
  dem: 'DEM',
  ndsm: 'nDSM',
};

export const ASSET_OPTIONS: Array<{ label: string; value: AssetType }> = [
  { label: '卫星影像 (RGB)', value: 'satellite' },
  { label: 'DSM 数字表面模型', value: 'dsm' },
  { label: 'DEM 数字高程模型', value: 'dem' },
  { label: 'nDSM 归一化高度', value: 'ndsm' },
];

export function useDataActions() {
  const store = useWorkbenchStore();

  const localPath = ref('');
  const localAssetType = ref<AssetType>('satellite');
  const uploadAssetType = ref<AssetType>('dsm');
  const submittingData = ref(false);
  const fileInputRef = ref<HTMLInputElement | null>(null);

  async function mountWanhua() {
    if (!store.activeProjectId || !store.health?.sample_satellite_path) return;
    submittingData.value = true;
    try {
      await api.bindLocalRaster(store.activeProjectId, {
        file_path: store.health.sample_satellite_path,
        asset_type: 'satellite',
        name: 'wanhua.tif',
        convert_to_cog: true,
      });
      await Promise.all([store.refreshProject(), store.refreshTasks()]);
      store.pushToast('success', '已挂载 wanhua.tif，正在后台构建 COG 金字塔（约 3 秒）');
    } catch (err) {
      store.pushToast('error', `挂载失败: ${(err as Error).message}`);
    } finally {
      submittingData.value = false;
    }
  }

  async function importSampleBuildings(): Promise<boolean> {
    if (!store.activeProjectId || !store.health?.sample_buildings_path) return false;
    submittingData.value = true;
    try {
      const res = await api.importGeoJSON(store.activeProjectId, {
        file_path: store.health.sample_buildings_path,
        replace_existing: false,
        bake_tiles3d: true,
      });
      await Promise.all([store.refreshProject(), store.refreshBuildings()]);
      store.pushToast('success', `已导入 Step 0 实测样例 ${res.imported_count} 栋建筑并生成 3D Tiles`);
      return true;
    } catch (err) {
      store.pushToast('error', `导入失败: ${(err as Error).message}`);
      return false;
    } finally {
      submittingData.value = false;
    }
  }

  async function bindLocalPath(): Promise<boolean> {
    if (!store.activeProjectId || !localPath.value.trim()) return false;
    submittingData.value = true;
    try {
      await api.bindLocalRaster(store.activeProjectId, {
        file_path: localPath.value.trim(),
        asset_type: localAssetType.value,
        convert_to_cog: true,
      });
      localPath.value = '';
      await Promise.all([store.refreshProject(), store.refreshTasks()]);
      store.pushToast('success', `已挂载本地 ${localAssetType.value.toUpperCase()} 影像`);
      return true;
    } catch (err) {
      store.pushToast('error', (err as Error).message);
      return false;
    } finally {
      submittingData.value = false;
    }
  }

  async function uploadFile(e: Event) {
    const input = e.target as HTMLInputElement;
    const file = input.files?.[0];
    if (!file || !store.activeProjectId) return;
    submittingData.value = true;
    try {
      await api.uploadRaster(store.activeProjectId, file, uploadAssetType.value, true);
      await Promise.all([store.refreshProject(), store.refreshTasks()]);
      store.pushToast('success', `已上传 ${file.name} (${uploadAssetType.value.toUpperCase()})`);
    } catch (err) {
      store.pushToast('error', (err as Error).message);
    } finally {
      submittingData.value = false;
      if (fileInputRef.value) fileInputRef.value.value = '';
    }
  }

  async function deleteRaster(rasterId: number) {
    if (!store.activeProjectId) return;
    await api.deleteRaster(store.activeProjectId, rasterId);
    await store.refreshProject();
  }

  return {
    localPath,
    localAssetType,
    uploadAssetType,
    submittingData,
    fileInputRef,
    mountWanhua,
    importSampleBuildings,
    bindLocalPath,
    uploadFile,
    deleteRaster,
  };
}
