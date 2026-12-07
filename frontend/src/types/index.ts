export type AssetType = 'satellite' | 'dsm' | 'dem' | 'ndsm';
export type HeightSource = 'ndsm' | 'default' | 'manual';
export type EditStatus = 'ai_raw' | 'edited' | 'verified';
export type ViewMode = '2d' | 'split' | '3d';
export type ToolMode =
  | 'select'
  | 'sam_magic'
  | 'edit_vertices'
  | 'draw_polygon'
  | 'draw_rect'
  | 'draw_roi'
  | 'split_line';

export interface GeoJSONPolygon {
  type: 'Polygon';
  coordinates: number[][][];
}

export interface GeoJSONLineString {
  type: 'LineString';
  coordinates: number[][];
}

export interface BuildingProperties {
  id: number;
  building_id: number;
  project_id: number;
  base_height: number;
  height: number;
  floors: number;
  floor_height: number;
  height_source: HeightSource;
  confidence: number;
  area_m2: number;
  edit_status: EditStatus;
  source_task_id?: string | null;
  tile_key: string;
  version: number;
}

export interface BuildingFeature {
  type: 'Feature';
  id: number;
  geometry: GeoJSONPolygon;
  properties: BuildingProperties;
}

export interface BuildingFeatureCollection {
  type: 'FeatureCollection';
  features: BuildingFeature[];
}

export interface BuildingRecord {
  id: number;
  project_id: number;
  footprint: GeoJSONPolygon;
  bbox: [number, number, number, number];
  base_height: number;
  height: number;
  floors: number;
  floor_height: number;
  height_source: HeightSource;
  confidence: number;
  area_m2: number;
  edit_status: EditStatus;
  tile_key: string;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface RasterAsset {
  id: number;
  project_id: number;
  asset_type: AssetType;
  name: string;
  source_path: string;
  cog_path: string | null;
  crs: string;
  width: number;
  height: number;
  bands: number;
  dtype: string;
  bounds_4326: [number, number, number, number] | null;
  pixel_res_m: { x_m: number; y_m: number; aspect_ratio?: number } | null;
  metadata: Record<string, unknown> | null;
  status: string;
  tile_url: string | null;
  created_at: string;
}

export interface ProjectSummary {
  id: number;
  name: string;
  description: string;
  crs: string;
  bounds: [number, number, number, number] | null;
  default_height: number;
  tiles3d_version: number;
  tiles3d_ready: boolean;
  tiles3d_url: string | null;
  building_count: number;
  height_source_counts: Record<string, number>;
  rasters: RasterAsset[];
  created_at: string;
  updated_at: string;
}

export interface TaskJob {
  id: string;
  project_id: number;
  task_type: 'cog_convert' | 'ai_infer' | 'ndsm_height' | 'tiles3d_bake' | string;
  status: 'pending' | 'running' | 'succeeded' | 'failed';
  progress: number;
  message: string;
  params?: Record<string, unknown> | null;
  result?: Record<string, unknown> | null;
  error?: string | null;
  created_at: string;
  updated_at: string;
}

export interface AIModelInfo {
  id: string;
  label: string;
  runtime: string;
  tile_size: number;
  default_threshold: number;
  supports_boundary_split: boolean;
  is_default: boolean;
  cached_locally: boolean;
  cached_path: string | null;
}

export interface HealthInfo {
  status: string;
  runner_mode: string;
  database_dialect: string;
  default_ai_model: string;
  sample_satellite_available: boolean;
  sample_satellite_path: string;
  sample_buildings_available: boolean;
  sample_buildings_path: string;
}

export interface ProjectWsEvent {
  type: 'connected' | 'pong' | 'task_update' | 'raster_ready' | 'buildings_updated' | 'tiles3d_ready';
  project_id: number;
  timestamp?: string;
  payload?: Record<string, unknown>;
}

export interface FlyToTarget {
  bbox?: [number, number, number, number];
  center?: [number, number];
  zoom?: number;
  nonce: number;
}

export interface SamPromptPoint {
  lng: number;
  lat: number;
  label: 0 | 1;
}

export interface SamPredictResponse {
  footprint: GeoJSONPolygon;
  raw_footprint: GeoJSONPolygon;
  area_m2: number;
  iou_score: number;
  device: string;
  cache_hit: boolean;
  encoder_ms: number;
  decoder_ms: number;
  total_ms: number;
  crop_bbox_4326: [number, number, number, number];
}

export interface SamStatusResponse {
  available: boolean;
  model_id: string;
  cached_locally: boolean;
  cached_path: string | null;
  device: string;
  cache_entries: number;
}

export interface RecognitionRecord {
  id: string;
  project_id: number;
  status: 'pending' | 'running' | 'succeeded' | 'failed' | string;
  progress: number;
  message: string;
  model_id: string;
  roi_bbox: [number, number, number, number] | null;
  multi_scale: boolean;
  use_tta: boolean;
  use_boundary_split: boolean;
  use_ndsm_assist: boolean;
  threshold: number | null;
  replace_existing: boolean;
  detected_count: number;
  removed_count: number;
  current_building_count: number;
  manual_edited_count: number;
  total_area_m2: number;
  infer_sec: number | null;
  total_sec: number | null;
  provider: string | null;
  created_at: string;
  updated_at: string;
}

export interface ProjectStorageStats {
  db_size_mb: number;
  tiles3d_size_mb: number;
  exports_size_mb: number;
  cog_size_mb: number;
  total_disk_mb: number;
  total_buildings: number;
  ai_raw_buildings: number;
  edited_buildings: number;
  untracked_buildings: number;
}

export interface RecognitionRecordsResponse {
  project_id: number;
  records: RecognitionRecord[];
  storage: ProjectStorageStats;
}

export interface DeleteRecordResult {
  task_id: string;
  deleted_buildings: number;
  deleted_record: boolean;
  remaining_buildings: number;
  tiles3d_ready: boolean;
  tiles3d_version: number;
  storage: ProjectStorageStats;
}

export interface ClearBuildingsResult {
  project_id: number;
  scope: 'all' | 'ai_only' | string;
  deleted_buildings: number;
  deleted_records: number;
  remaining_buildings: number;
  tiles3d_ready: boolean;
  tiles3d_version: number;
  storage: ProjectStorageStats;
}
