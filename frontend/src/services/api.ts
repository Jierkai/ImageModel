import type {
  AIModelInfo,
  AssetType,
  BuildingFeatureCollection,
  BuildingRecord,
  ClearBuildingsResult,
  DeleteRecordResult,
  GeoJSONLineString,
  GeoJSONPolygon,
  HealthInfo,
  HeightSource,
  ProjectSummary,
  ProjectWsEvent,
  RecognitionRecordsResponse,
  SamPredictResponse,
  SamPromptPoint,
  SamStatusResponse,
  TaskJob,
} from '../types';

async function request<T>(url: string, options?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: options?.body instanceof FormData ? undefined : { 'Content-Type': 'application/json' },
    ...options,
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      detail = body.detail || JSON.stringify(body);
    } catch {
      const txt = await res.text();
      if (txt) detail = txt;
    }
    throw new Error(detail);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const api = {
  // System
  getHealth: () => request<HealthInfo>('/api/health'),
  getModels: () => request<{ models: AIModelInfo[] }>('/api/tasks/models'),

  // Projects
  listProjects: () => request<ProjectSummary[]>('/api/projects'),
  getProject: (id: number) => request<ProjectSummary>(`/api/projects/${id}`),
  createProject: (data: { name: string; description?: string; default_height?: number }) =>
    request<ProjectSummary>('/api/projects', { method: 'POST', body: JSON.stringify(data) }),
  updateProject: (id: number, data: { name?: string; description?: string; default_height?: number }) =>
    request<ProjectSummary>(`/api/projects/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  deleteProject: (id: number) => request<void>(`/api/projects/${id}`, { method: 'DELETE' }),

  // Rasters
  bindLocalRaster: (
    projectId: number,
    data: { file_path: string; asset_type: AssetType; name?: string; convert_to_cog?: boolean; sync?: boolean }
  ) =>
    request<{ raster: unknown; task_id: string | null }>(`/api/projects/${projectId}/rasters/local`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  uploadRaster: (projectId: number, file: File, assetType: AssetType, convertToCog = true) => {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('asset_type', assetType);
    fd.append('convert_to_cog_flag', String(convertToCog));
    return request<{ raster: unknown; task_id: string | null }>(`/api/projects/${projectId}/rasters/upload`, {
      method: 'POST',
      body: fd,
    });
  },

  deleteRaster: (projectId: number, rasterId: number) =>
    request<void>(`/api/projects/${projectId}/rasters/${rasterId}`, { method: 'DELETE' }),

  importGeoJSON: (
    projectId: number,
    data: { file_path?: string; geojson?: unknown; replace_existing?: boolean; bake_tiles3d?: boolean }
  ) =>
    request<{ project_id: number; imported_count: number }>(`/api/projects/${projectId}/import-geojson`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  // Buildings
  getBuildingsGeoJSON: (projectId: number, params?: { bbox?: string; height_source?: HeightSource }) => {
    const qs = new URLSearchParams();
    if (params?.bbox) qs.set('bbox', params.bbox);
    if (params?.height_source) qs.set('height_source', params.height_source);
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return request<BuildingFeatureCollection>(`/api/projects/${projectId}/buildings/geojson${suffix}`);
  },

  getBuilding: (id: number) => request<BuildingRecord>(`/api/buildings/${id}`),

  createBuilding: (data: {
    project_id: number;
    footprint: GeoJSONPolygon;
    height?: number;
    base_height?: number;
    floor_height?: number;
    height_source?: HeightSource;
  }) => request<BuildingRecord>('/api/buildings', { method: 'POST', body: JSON.stringify(data) }),

  updateBuilding: (
    id: number,
    data: {
      footprint?: GeoJSONPolygon;
      height?: number;
      base_height?: number;
      floors?: number;
      floor_height?: number;
      height_source?: HeightSource;
      edit_status?: 'ai_raw' | 'edited' | 'verified';
    }
  ) => request<BuildingRecord>(`/api/buildings/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),

  deleteBuilding: (id: number) => request<void>(`/api/buildings/${id}`, { method: 'DELETE' }),

  batchDeleteBuildings: (projectId: number, buildingIds: number[]) =>
    request<{ deleted_count: number }>('/api/buildings/batch-delete', {
      method: 'POST',
      body: JSON.stringify({ project_id: projectId, building_ids: buildingIds }),
    }),

  batchUpdateHeight: (data: {
    project_id: number;
    building_ids?: number[];
    filter_height_source?: HeightSource;
    mode: 'set' | 'delta' | 'scale';
    value: number;
    floor_height?: number;
    mark_manual?: boolean;
  }) =>
    request<{ updated_count: number; building_ids: number[] }>('/api/buildings/batch-height', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  splitBuilding: (buildingId: number, line: GeoJSONLineString) =>
    request<BuildingRecord[]>(`/api/buildings/${buildingId}/split`, {
      method: 'POST',
      body: JSON.stringify({ line }),
    }),

  mergeBuildings: (projectId: number, buildingIds: number[]) =>
    request<BuildingRecord>('/api/buildings/merge', {
      method: 'POST',
      body: JSON.stringify({ project_id: projectId, building_ids: buildingIds }),
    }),

  regularizeBuildings: (projectId: number, buildingIds: number[], allowCircles = true) =>
    request<BuildingRecord[]>('/api/buildings/regularize', {
      method: 'POST',
      body: JSON.stringify({
        project_id: projectId,
        building_ids: buildingIds,
        allow_circles: allowCircles,
      }),
    }),

  // Tasks & Recognition History
  listProjectTasks: (projectId: number) => request<TaskJob[]>(`/api/projects/${projectId}/tasks`),

  listRecognitionRecords: (projectId: number, limit = 50) =>
    request<RecognitionRecordsResponse>(`/api/projects/${projectId}/recognition-records?limit=${limit}`),

  deleteRecognitionRecord: (
    projectId: number,
    taskId: string,
    opts?: { include_edited?: boolean; delete_record?: boolean }
  ) => {
    const qs = new URLSearchParams();
    if (opts?.include_edited !== undefined) qs.set('include_edited', String(opts.include_edited));
    if (opts?.delete_record !== undefined) qs.set('delete_record', String(opts.delete_record));
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return request<DeleteRecordResult>(`/api/projects/${projectId}/recognition-records/${taskId}${suffix}`, {
      method: 'DELETE',
    });
  },

  clearProjectBuildings: (
    projectId: number,
    opts?: { scope?: 'all' | 'ai_only'; clear_records?: boolean }
  ) => {
    const qs = new URLSearchParams();
    if (opts?.scope) qs.set('scope', opts.scope);
    if (opts?.clear_records !== undefined) qs.set('clear_records', String(opts.clear_records));
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return request<ClearBuildingsResult>(`/api/projects/${projectId}/buildings${suffix}`, {
      method: 'DELETE',
    });
  },

  triggerAIInference: (data: {
    project_id: number;
    model_id: string;
    roi_bbox?: [number, number, number, number] | null;
    threshold?: number;
    min_area_m2?: number;
    multi_scale?: boolean;
    use_tta?: boolean;
    fill_holes_max_m2?: number;
    use_ndsm_assist?: boolean;
    use_boundary_split?: boolean;
    allow_circles?: boolean;
    replace_existing?: boolean;
    preserve_manual?: boolean;
    auto_bake_tiles3d?: boolean;
  }) => request<TaskJob>('/api/tasks/ai-infer', { method: 'POST', body: JSON.stringify(data) }),

  // SAM 2.1 Interactive Click-to-Segment
  getSamStatus: () => request<SamStatusResponse>('/api/sam/status'),

  samPredict: (data: {
    project_id: number;
    raster_id?: number | null;
    points: SamPromptPoint[];
    box?: [number, number, number, number] | null;
    regularize?: boolean;
    allow_circles?: boolean;
    fill_holes_max_m2?: number;
  }) => request<SamPredictResponse>('/api/sam/predict', { method: 'POST', body: JSON.stringify(data) }),

  triggerNDSMHeight: (data: {
    project_id: number;
    default_height?: number;
    inward_buffer_m?: number;
    min_valid_ratio?: number;
    percentile?: number;
    overwrite_manual?: boolean;
    auto_bake_tiles3d?: boolean;
  }) => request<TaskJob>('/api/tasks/ndsm-height', { method: 'POST', body: JSON.stringify(data) }),

  triggerBakeTiles3D: (projectId: number, useBaseHeight = true) =>
    request<TaskJob>('/api/tasks/bake-tiles3d', {
      method: 'POST',
      body: JSON.stringify({ project_id: projectId, use_base_height: useBaseHeight }),
    }),

  // Exports URLs
  getTiles3DZipUrl: (projectId: number) => `/api/exports/projects/${projectId}/3dtiles.zip`,
  getBuildingsGeoJSONExportUrl: (projectId: number) => `/api/exports/projects/${projectId}/buildings.geojson`,
};

export function subscribeProjectEvents(
  projectId: number,
  onEvent: (ev: ProjectWsEvent) => void,
  onStatusChange?: (connected: boolean) => void
): () => void {
  let ws: WebSocket | null = null;
  let closed = false;
  let reconnectTimer: number | null = null;
  let pingTimer: number | null = null;

  const connect = () => {
    if (closed) return;
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const url = `${proto}//${window.location.host}/ws/projects/${projectId}`;
    ws = new WebSocket(url);

    ws.onopen = () => {
      onStatusChange?.(true);
      pingTimer = window.setInterval(() => {
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send('ping');
        }
      }, 25000);
    };

    ws.onmessage = (msg) => {
      try {
        const parsed = JSON.parse(msg.data) as ProjectWsEvent;
        onEvent(parsed);
      } catch {
        // Ignore malformed non-JSON messages
      }
    };

    ws.onclose = () => {
      onStatusChange?.(false);
      if (pingTimer !== null) {
        window.clearInterval(pingTimer);
        pingTimer = null;
      }
      if (!closed) {
        reconnectTimer = window.setTimeout(connect, 2500);
      }
    };

    ws.onerror = () => {
      ws?.close();
    };
  };

  connect();

  return () => {
    closed = true;
    if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
    if (pingTimer !== null) window.clearInterval(pingTimer);
    ws?.close();
  };
}
