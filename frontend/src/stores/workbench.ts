import { computed, ref } from 'vue';
import { defineStore } from 'pinia';
import { api, subscribeProjectEvents } from '../services/api';
import type {
  AIModelInfo,
  BuildingFeature,
  BuildingFeatureCollection,
  FlyToTarget,
  GeoJSONPolygon,
  HealthInfo,
  HeightSource,
  ProjectSummary,
  TaskJob,
  ToolMode,
  ViewMode,
} from '../types';

export interface HistoryCommand {
  label: string;
  undo: () => Promise<void>;
  redo: () => Promise<void>;
}

export interface ToastMessage {
  id: number;
  kind: 'info' | 'success' | 'error';
  text: string;
}

const EMPTY_FC: BuildingFeatureCollection = { type: 'FeatureCollection', features: [] };
let toastSeq = 1;

export const useWorkbenchStore = defineStore('workbench', () => {
  // System & projects
  const health = ref<HealthInfo | null>(null);
  const models = ref<AIModelInfo[]>([]);
  const projects = ref<ProjectSummary[]>([]);
  const activeProjectId = ref<number | null>(null);
  const activeProject = ref<ProjectSummary | null>(null);

  // Buildings & selection
  const buildings = ref<BuildingFeatureCollection>(EMPTY_FC);
  const selectedIds = ref<number[]>([]);
  const heightFilter = ref<HeightSource | 'all'>('all');

  // UI & View state
  const viewMode = ref<ViewMode>('split');
  const toolMode = ref<ToolMode>('select');
  const roiBbox = ref<[number, number, number, number] | null>(null);
  const flyToTarget = ref<FlyToTarget | null>(null);
  const showDsmOverlay = ref(false);
  const tiles3dVersion = ref(0);
  const wsConnected = ref(false);

  // Tasks & feedback
  const tasks = ref<TaskJob[]>([]);
  const toasts = ref<ToastMessage[]>([]);
  const busy = ref(false);

  // Undo / Redo command stack
  const undoStack = ref<HistoryCommand[]>([]);
  const redoStack = ref<HistoryCommand[]>([]);

  // Active WebSocket unsubscribe handle
  let wsUnsub: (() => void) | null = null;

  // Derived getters
  const satelliteRaster = computed(
    () => activeProject.value?.rasters.find((r) => r.asset_type === 'satellite') ?? null
  );
  const dsmRaster = computed(
    () => activeProject.value?.rasters.find((r) => r.asset_type === 'dsm') ?? null
  );
  const demRaster = computed(
    () => activeProject.value?.rasters.find((r) => r.asset_type === 'dem') ?? null
  );
  const ndsmRaster = computed(
    () => activeProject.value?.rasters.find((r) => r.asset_type === 'ndsm') ?? null
  );
  const elevationOverlayRaster = computed(() => dsmRaster.value ?? ndsmRaster.value ?? null);

  const selectedSingleFeature = computed<BuildingFeature | null>(() => {
    if (selectedIds.value.length !== 1) return null;
    return buildings.value.features.find((f) => f.properties.id === selectedIds.value[0]) ?? null;
  });

  function pushToast(kind: ToastMessage['kind'], text: string) {
    const id = toastSeq++;
    toasts.value = [...toasts.value.slice(-3), { id, kind, text }];
    window.setTimeout(() => {
      toasts.value = toasts.value.filter((t) => t.id !== id);
    }, 4200);
  }

  function dismissToast(id: number) {
    toasts.value = toasts.value.filter((t) => t.id !== id);
  }

  function disconnectProjectWs() {
    if (wsUnsub) {
      wsUnsub();
      wsUnsub = null;
    }
    wsConnected.value = false;
  }

  function connectProjectWs(projectId: number) {
    disconnectProjectWs();
    wsUnsub = subscribeProjectEvents(
      projectId,
      (ev) => {
        if (ev.type === 'task_update' && ev.payload) {
          const job = ev.payload as unknown as TaskJob;
          upsertTask(job);
          if (job.status === 'succeeded') {
            pushToast('success', job.message);
          } else if (job.status === 'failed') {
            pushToast('error', `任务失败: ${job.message}`);
          }
        } else if (ev.type === 'raster_ready') {
          void refreshProject();
        } else if (ev.type === 'buildings_updated') {
          void refreshBuildings();
          void refreshProject();
        } else if (ev.type === 'tiles3d_ready') {
          const ver = ev.payload?.tiles3d_version;
          const isReady = ev.payload?.tileset_ready !== false;
          bumpTiles3dVersion(typeof ver === 'number' ? ver : undefined, isReady);
          void refreshProject();
        }
      },
      (connected) => {
        wsConnected.value = connected;
      }
    );
  }

  function requestFlyTo(target: Omit<FlyToTarget, 'nonce'>) {
    flyToTarget.value = { ...target, nonce: Date.now() + Math.random() };
  }

  function upsertTask(job: TaskJob) {
    const idx = tasks.value.findIndex((t) => t.id === job.id);
    if (idx === -1) {
      tasks.value = [job, ...tasks.value].slice(0, 30);
    } else {
      const next = [...tasks.value];
      next[idx] = job;
      tasks.value = next;
    }
  }

  function bumpTiles3dVersion(version?: number, ready = true) {
    const nextVer = version !== undefined ? version : tiles3dVersion.value + 1;
    tiles3dVersion.value = nextVer;
    if (activeProject.value) {
      activeProject.value = {
        ...activeProject.value,
        tiles3d_ready: ready,
        tiles3d_version: nextVer,
        tiles3d_url: ready
          ? `/api/exports/projects/${activeProject.value.id}/tiles3d/tileset.json?v=${nextVer}`
          : null,
      };
    }
  }

  function setSelectedIds(ids: number[]) {
    selectedIds.value = ids;
  }

  function toggleSelectId(id: number, multi: boolean) {
    if (!multi) {
      selectedIds.value = [id];
      return;
    }
    const exists = selectedIds.value.includes(id);
    selectedIds.value = exists
      ? selectedIds.value.filter((x) => x !== id)
      : [...selectedIds.value, id];
  }

  async function initApp() {
    try {
      const [h, modelRes, projList] = await Promise.all([
        api.getHealth(),
        api.getModels(),
        api.listProjects(),
      ]);
      health.value = h;
      models.value = modelRes.models;
      projects.value = projList;

      if (projList.length > 0) {
        await selectProject(projList[0].id);
      } else {
        const created = await api.createProject({
          name: '万华园区示范工程',
          description: '支持 0.5m 卫星影像 AI 建筑提取、2D 精修、nDSM 赋高与 Cesium 3D Tiles 1.1 白模',
          default_height: 9.0,
        });
        projects.value = [created];
        await selectProject(created.id);
      }
    } catch (err) {
      pushToast('error', `初始化失败: ${(err as Error).message}`);
    }
  }

  async function selectProject(projectId: number) {
    activeProjectId.value = projectId;
    selectedIds.value = [];
    roiBbox.value = null;
    undoStack.value = [];
    redoStack.value = [];
    connectProjectWs(projectId);

    const [proj, fc, taskList] = await Promise.all([
      api.getProject(projectId),
      api.getBuildingsGeoJSON(projectId),
      api.listProjectTasks(projectId),
    ]);
    activeProject.value = proj;
    buildings.value = fc;
    tasks.value = taskList;
    tiles3dVersion.value = proj.tiles3d_version;

    if (proj.bounds) {
      requestFlyTo({ bbox: proj.bounds });
    }
  }

  async function refreshProject() {
    const pid = activeProjectId.value;
    if (!pid) return;
    const [projList, proj] = await Promise.all([api.listProjects(), api.getProject(pid)]);
    projects.value = projList;
    activeProject.value = proj;
    tiles3dVersion.value = Math.max(tiles3dVersion.value, proj.tiles3d_version);
  }

  async function refreshBuildings() {
    const pid = activeProjectId.value;
    if (!pid) return;
    const fc = await api.getBuildingsGeoJSON(pid);
    buildings.value = fc;
    const validIds = new Set(fc.features.map((f) => f.properties.id));
    selectedIds.value = selectedIds.value.filter((id) => validIds.has(id));
  }

  async function refreshTasks() {
    const pid = activeProjectId.value;
    if (!pid) return;
    tasks.value = await api.listProjectTasks(pid);
  }

  async function createProject(name: string, defaultHeight = 9.0) {
    const proj = await api.createProject({ name, default_height: defaultHeight });
    projects.value = await api.listProjects();
    await selectProject(proj.id);
    pushToast('success', `已创建工程「${proj.name}」`);
    return proj;
  }

  async function updateBuildingWithHistory(
    buildingId: number,
    patch: {
      footprint?: GeoJSONPolygon;
      height?: number;
      base_height?: number;
      floors?: number;
      floor_height?: number;
      height_source?: HeightSource;
    },
    label: string
  ) {
    const prevFeat = buildings.value.features.find((f) => f.properties.id === buildingId);
    if (!prevFeat) return;
    const prevSnapshot = {
      footprint: JSON.parse(JSON.stringify(prevFeat.geometry)) as GeoJSONPolygon,
      height: prevFeat.properties.height,
      base_height: prevFeat.properties.base_height,
      floors: prevFeat.properties.floors,
      floor_height: prevFeat.properties.floor_height,
      height_source: prevFeat.properties.height_source,
    };

    const updated = await api.updateBuilding(buildingId, patch);
    await refreshBuildings();
    await refreshProject();

    const nextSnapshot = {
      footprint: updated.footprint,
      height: updated.height,
      base_height: updated.base_height,
      floors: updated.floors,
      floor_height: updated.floor_height,
      height_source: updated.height_source,
    };

    const cmd: HistoryCommand = {
      label,
      undo: async () => {
        await api.updateBuilding(buildingId, prevSnapshot);
        await refreshBuildings();
      },
      redo: async () => {
        await api.updateBuilding(buildingId, nextSnapshot);
        await refreshBuildings();
      },
    };
    undoStack.value = [...undoStack.value.slice(-29), cmd];
    redoStack.value = [];
  }

  async function createBuildingWithHistory(footprint: GeoJSONPolygon) {
    const pid = activeProjectId.value;
    if (!pid) return;
    const defaultH = activeProject.value?.default_height ?? 9.0;
    const created = await api.createBuilding({
      project_id: pid,
      footprint,
      height: defaultH,
      height_source: 'manual',
    });
    await refreshBuildings();
    await refreshProject();
    selectedIds.value = [created.id];

    let currentId = created.id;
    const cmd: HistoryCommand = {
      label: `新建建筑 #${created.id}`,
      undo: async () => {
        await api.deleteBuilding(currentId);
        await refreshBuildings();
      },
      redo: async () => {
        const recreated = await api.createBuilding({
          project_id: pid,
          footprint: created.footprint,
          height: created.height,
          base_height: created.base_height,
          height_source: created.height_source,
        });
        currentId = recreated.id;
        await refreshBuildings();
      },
    };
    undoStack.value = [...undoStack.value.slice(-29), cmd];
    redoStack.value = [];
    pushToast('success', `已新建建筑 #${created.id}（${created.area_m2} m²）`);
  }

  async function deleteSelectedWithHistory() {
    const pid = activeProjectId.value;
    const ids = [...selectedIds.value];
    if (!pid || ids.length === 0) return;

    const deletedFeats = buildings.value.features.filter((f) => ids.includes(f.properties.id));
    await api.batchDeleteBuildings(pid, ids);
    selectedIds.value = [];
    await refreshBuildings();
    await refreshProject();

    let restoredIds: number[] = [];
    const cmd: HistoryCommand = {
      label: `删除 ${deletedFeats.length} 栋建筑`,
      undo: async () => {
        restoredIds = [];
        for (const f of deletedFeats) {
          const rec = await api.createBuilding({
            project_id: pid,
            footprint: f.geometry,
            height: f.properties.height,
            base_height: f.properties.base_height,
            floor_height: f.properties.floor_height,
            height_source: f.properties.height_source,
          });
          restoredIds.push(rec.id);
        }
        await refreshBuildings();
      },
      redo: async () => {
        if (restoredIds.length > 0) {
          await api.batchDeleteBuildings(pid, restoredIds);
          await refreshBuildings();
        }
      },
    };
    undoStack.value = [...undoStack.value.slice(-29), cmd];
    redoStack.value = [];
    pushToast('info', `已删除 ${deletedFeats.length} 栋建筑`);
  }

  async function regularizeSelected() {
    const pid = activeProjectId.value;
    const ids = [...selectedIds.value];
    if (!pid || ids.length === 0) return;

    const prevMap = new Map<number, GeoJSONPolygon>();
    for (const f of buildings.value.features) {
      if (ids.includes(f.properties.id)) {
        prevMap.set(f.properties.id, JSON.parse(JSON.stringify(f.geometry)) as GeoJSONPolygon);
      }
    }

    const updated = await api.regularizeBuildings(pid, ids, true);
    await refreshBuildings();

    const nextMap = new Map<number, GeoJSONPolygon>(updated.map((b) => [b.id, b.footprint]));
    const cmd: HistoryCommand = {
      label: `直角规则化 ${ids.length} 栋`,
      undo: async () => {
        for (const [id, geom] of prevMap.entries()) {
          await api.updateBuilding(id, { footprint: geom });
        }
        await refreshBuildings();
      },
      redo: async () => {
        for (const [id, geom] of nextMap.entries()) {
          await api.updateBuilding(id, { footprint: geom });
        }
        await refreshBuildings();
      },
    };
    undoStack.value = [...undoStack.value.slice(-29), cmd];
    redoStack.value = [];
    pushToast('success', `已完成 ${updated.length} 栋建筑直角规则化`);
  }

  async function mergeSelected() {
    const pid = activeProjectId.value;
    const ids = [...selectedIds.value];
    if (!pid || ids.length < 2) {
      pushToast('error', '请至少按住 Shift 多选 2 栋相邻建筑后再合并');
      return;
    }
    try {
      const merged = await api.mergeBuildings(pid, ids);
      selectedIds.value = [merged.id];
      await refreshBuildings();
      await refreshProject();
      pushToast('success', `已合并为建筑 #${merged.id}（${merged.area_m2} m²）`);
    } catch (err) {
      pushToast('error', (err as Error).message);
    }
  }

  async function splitBuildingByLine(buildingId: number, coords: number[][]) {
    try {
      const pieces = await api.splitBuilding(buildingId, {
        type: 'LineString',
        coordinates: coords,
      });
      selectedIds.value = pieces.map((p) => p.id);
      toolMode.value = 'select';
      await refreshBuildings();
      await refreshProject();
      pushToast('success', `建筑 #${buildingId} 已拆分为 ${pieces.length} 栋`);
    } catch (err) {
      pushToast('error', (err as Error).message);
    }
  }

  async function batchAdjustHeight(params: {
    buildingIds?: number[];
    filterHeightSource?: HeightSource;
    mode: 'set' | 'delta' | 'scale';
    value: number;
  }) {
    const pid = activeProjectId.value;
    if (!pid) return;
    const res = await api.batchUpdateHeight({
      project_id: pid,
      building_ids: params.buildingIds,
      filter_height_source: params.filterHeightSource,
      mode: params.mode,
      value: params.value,
      mark_manual: true,
    });
    await refreshBuildings();
    await refreshProject();
    pushToast('success', `已批量更新 ${res.updated_count} 栋建筑高度`);
  }

  async function undo() {
    if (undoStack.value.length === 0) return;
    const cmd = undoStack.value[undoStack.value.length - 1];
    undoStack.value = undoStack.value.slice(0, -1);
    busy.value = true;
    try {
      await cmd.undo();
      redoStack.value = [...redoStack.value, cmd];
      pushToast('info', `已撤销: ${cmd.label}`);
    } catch (err) {
      pushToast('error', `撤销失败: ${(err as Error).message}`);
    } finally {
      busy.value = false;
    }
  }

  async function redo() {
    if (redoStack.value.length === 0) return;
    const cmd = redoStack.value[redoStack.value.length - 1];
    redoStack.value = redoStack.value.slice(0, -1);
    busy.value = true;
    try {
      await cmd.redo();
      undoStack.value = [...undoStack.value, cmd];
      pushToast('info', `已重做: ${cmd.label}`);
    } catch (err) {
      pushToast('error', `重做失败: ${(err as Error).message}`);
    } finally {
      busy.value = false;
    }
  }

  async function deleteRecognitionRecord(
    taskId: string,
    opts?: { include_edited?: boolean; delete_record?: boolean }
  ) {
    const pid = activeProjectId.value;
    if (!pid) return null;
    busy.value = true;
    try {
      const res = await api.deleteRecognitionRecord(pid, taskId, opts);
      selectedIds.value = [];
      undoStack.value = [];
      redoStack.value = [];
      bumpTiles3dVersion(res.tiles3d_version, res.tiles3d_ready);
      await Promise.all([refreshBuildings(), refreshProject(), refreshTasks()]);
      pushToast(
        'success',
        `已删除该次识别的 ${res.deleted_buildings} 栋建筑（剩余 ${res.remaining_buildings} 栋，3D Tiles 已更新，当前占用 ${res.storage.total_disk_mb.toFixed(1)} MB）`
      );
      return res;
    } catch (err) {
      pushToast('error', `删除识别结果失败: ${(err as Error).message}`);
      return null;
    } finally {
      busy.value = false;
    }
  }

  async function clearProjectBuildings(opts?: { scope?: 'all' | 'ai_only'; clear_records?: boolean }) {
    const pid = activeProjectId.value;
    if (!pid) return null;
    busy.value = true;
    try {
      const res = await api.clearProjectBuildings(pid, opts);
      selectedIds.value = [];
      undoStack.value = [];
      redoStack.value = [];
      bumpTiles3dVersion(res.tiles3d_version, res.tiles3d_ready);
      await Promise.all([refreshBuildings(), refreshProject(), refreshTasks()]);
      pushToast(
        'success',
        `已清空 ${res.deleted_buildings} 栋分析结果（剩余 ${res.remaining_buildings} 栋，已清理旧白模与释放磁盘空间）`
      );
      return res;
    } catch (err) {
      pushToast('error', `清空分析结果失败: ${(err as Error).message}`);
      return null;
    } finally {
      busy.value = false;
    }
  }

  return {
    health,
    models,
    projects,
    activeProjectId,
    activeProject,
    buildings,
    selectedIds,
    heightFilter,
    viewMode,
    toolMode,
    roiBbox,
    flyToTarget,
    showDsmOverlay,
    tiles3dVersion,
    wsConnected,
    tasks,
    toasts,
    busy,
    undoStack,
    redoStack,
    satelliteRaster,
    dsmRaster,
    demRaster,
    ndsmRaster,
    elevationOverlayRaster,
    selectedSingleFeature,
    pushToast,
    dismissToast,
    disconnectProjectWs,
    requestFlyTo,
    upsertTask,
    bumpTiles3dVersion,
    setSelectedIds,
    toggleSelectId,
    initApp,
    selectProject,
    refreshProject,
    refreshBuildings,
    refreshTasks,
    createProject,
    updateBuildingWithHistory,
    createBuildingWithHistory,
    deleteSelectedWithHistory,
    regularizeSelected,
    mergeSelected,
    splitBuildingByLine,
    batchAdjustHeight,
    deleteRecognitionRecord,
    clearProjectBuildings,
    undo,
    redo,
  };
});
