from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


AssetType = Literal["satellite", "dsm", "dem", "ndsm"]
HeightSource = Literal["ndsm", "default", "manual"]
EditStatus = Literal["ai_raw", "edited", "verified"]


# ---------------- Projects ----------------
class ProjectCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: str = ""
    default_height: float = Field(default=9.0, ge=1.0, le=500.0)


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    default_height: float | None = Field(default=None, ge=1.0, le=500.0)


class RasterAssetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    asset_type: str
    name: str
    source_path: str
    cog_path: str | None
    crs: str
    width: int
    height: int
    bands: int
    dtype: str
    bounds_4326: list[float] | None = None
    pixel_res_m: dict[str, float] | None = None
    metadata: dict[str, Any] | None = None
    status: str
    tile_url: str | None = None
    created_at: datetime


class ProjectSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: str
    crs: str
    bounds: list[float] | None = None
    default_height: float
    tiles3d_version: int
    tiles3d_ready: bool
    tiles3d_url: str | None = None
    building_count: int = 0
    height_source_counts: dict[str, int] = Field(default_factory=dict)
    rasters: list[RasterAssetOut] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class LocalRasterBindRequest(BaseModel):
    file_path: str
    asset_type: AssetType = "satellite"
    name: str | None = None
    convert_to_cog: bool = True
    sync: bool = False


class ImportGeoJSONRequest(BaseModel):
    file_path: str | None = None
    geojson: dict[str, Any] | None = None
    replace_existing: bool = False
    default_height: float | None = None
    bake_tiles3d: bool = True


# ---------------- Buildings ----------------
class BuildingCreate(BaseModel):
    project_id: int
    footprint: dict[str, Any]
    base_height: float = 0.0
    height: float = Field(default=9.0, ge=0.5, le=800.0)
    floors: int | None = Field(default=None, ge=1, le=250)
    floor_height: float = Field(default=3.0, ge=1.5, le=20.0)
    height_source: HeightSource = "manual"
    confidence: float = 1.0
    edit_status: EditStatus = "edited"


class BuildingUpdate(BaseModel):
    footprint: dict[str, Any] | None = None
    base_height: float | None = None
    height: float | None = Field(default=None, ge=0.5, le=800.0)
    floors: int | None = Field(default=None, ge=1, le=250)
    floor_height: float | None = Field(default=None, ge=1.5, le=20.0)
    height_source: HeightSource | None = None
    edit_status: EditStatus | None = None


class BuildingOut(BaseModel):
    id: int
    project_id: int
    footprint: dict[str, Any]
    bbox: list[float]
    base_height: float
    height: float
    floors: int
    floor_height: float
    height_source: str
    confidence: float
    area_m2: float
    edit_status: str
    source_task_id: str | None = None
    tile_key: str
    version: int
    created_at: datetime
    updated_at: datetime


class BatchHeightUpdateRequest(BaseModel):
    project_id: int
    building_ids: list[int] | None = None
    filter_height_source: HeightSource | None = None
    mode: Literal["set", "delta", "scale"] = "set"
    value: float
    floor_height: float | None = Field(default=None, ge=1.5, le=20.0)
    mark_manual: bool = True


class SplitBuildingRequest(BaseModel):
    line: dict[str, Any]  # GeoJSON LineString in EPSG:4326


class MergeBuildingsRequest(BaseModel):
    project_id: int
    building_ids: list[int] = Field(..., min_length=2)


class RegularizeBuildingsRequest(BaseModel):
    project_id: int
    building_ids: list[int] = Field(..., min_length=1)
    parallel_threshold: float = Field(default=1.0, ge=0.1, le=10.0)
    simplify_tolerance: float = Field(default=0.5, ge=0.05, le=5.0)
    allow_circles: bool = True


# ---------------- Tasks ----------------
class AIInferenceRequest(BaseModel):
    project_id: int
    raster_id: int | None = None
    model_id: str = "hotosm/dinov3s-buildings"
    roi_bbox: list[float] | None = None  # [minx, miny, maxx, maxy] in EPSG:4326
    threshold: float | None = Field(default=None, ge=0.05, le=0.95)
    min_area_m2: float = Field(default=20.0, ge=1.0, le=5000.0)
    multi_scale: bool = True  # 0.5m + 1.0m dual-scale fusion (256m FOV for large industrial halls/tanks)
    use_tta: bool = False  # 4-way flip TTA for smoother roof boundaries
    fill_holes_max_m2: float = Field(default=60.0, ge=0.0, le=5000.0)  # Fill small roof skylights/vents
    use_ndsm_assist: bool = False  # Optional DSM-DEM probability refinement when elevation rasters exist
    use_boundary_split: bool = False
    allow_circles: bool = True
    simplify_tolerance: float = Field(default=0.5, ge=0.05, le=5.0)
    parallel_threshold: float = Field(default=1.0, ge=0.1, le=10.0)
    replace_existing: bool = True
    preserve_manual: bool = True
    auto_bake_tiles3d: bool = True


# ---------------- SAM 2 Interactive Segmentation ----------------
class SamPromptPoint(BaseModel):
    lng: float
    lat: float
    label: Literal[0, 1] = 1  # 1 = positive foreground, 0 = negative background


class SamPredictRequest(BaseModel):
    project_id: int
    raster_id: int | None = None
    points: list[SamPromptPoint] = Field(default_factory=list)
    box: list[float] | None = None  # optional [minx, miny, maxx, maxy] in EPSG:4326
    regularize: bool = True
    allow_circles: bool = True
    fill_holes_max_m2: float = Field(default=60.0, ge=0.0, le=5000.0)
    simplify_tolerance: float = Field(default=0.5, ge=0.05, le=5.0)
    parallel_threshold: float = Field(default=1.0, ge=0.1, le=10.0)


class SamPredictResponse(BaseModel):
    footprint: dict[str, Any]
    raw_footprint: dict[str, Any]
    area_m2: float
    iou_score: float
    device: str
    cache_hit: bool
    encoder_ms: float
    decoder_ms: float
    total_ms: float
    crop_bbox_4326: list[float]


class SamStatusResponse(BaseModel):
    available: bool
    model_id: str
    cached_locally: bool
    cached_path: str | None = None
    device: str
    cache_entries: int = 0


class NDSMHeightRequest(BaseModel):
    project_id: int
    dsm_raster_id: int | None = None
    dem_raster_id: int | None = None
    ndsm_raster_id: int | None = None
    default_height: float | None = Field(default=None, ge=1.0, le=500.0)
    inward_buffer_m: float = Field(default=-0.8, ge=-5.0, le=0.0)
    min_valid_ratio: float = Field(default=0.30, ge=0.05, le=1.0)
    percentile: float = Field(default=80.0, ge=50.0, le=99.0)
    overwrite_manual: bool = False
    auto_bake_tiles3d: bool = True


class Tiles3DBakeRequest(BaseModel):
    project_id: int
    use_base_height: bool = True


class TaskJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: int
    task_type: str
    status: str
    progress: float
    message: str
    params: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    created_at: datetime
    updated_at: datetime


class RecognitionRecordOut(BaseModel):
    id: str
    project_id: int
    status: str
    progress: float
    message: str
    model_id: str
    roi_bbox: list[float] | None = None
    multi_scale: bool = False
    use_tta: bool = False
    use_boundary_split: bool = False
    use_ndsm_assist: bool = False
    threshold: float | None = None
    replace_existing: bool = False
    detected_count: int = 0
    removed_count: int = 0
    current_building_count: int = 0
    manual_edited_count: int = 0
    total_area_m2: float = 0.0
    infer_sec: float | None = None
    total_sec: float | None = None
    provider: str | None = None
    created_at: datetime
    updated_at: datetime


class ProjectStorageStatsOut(BaseModel):
    db_size_mb: float
    tiles3d_size_mb: float
    exports_size_mb: float
    cog_size_mb: float
    total_disk_mb: float
    total_buildings: int
    ai_raw_buildings: int
    edited_buildings: int
    untracked_buildings: int


class RecognitionRecordsListOut(BaseModel):
    project_id: int
    records: list[RecognitionRecordOut]
    storage: ProjectStorageStatsOut


class DeleteRecordResultOut(BaseModel):
    task_id: str
    deleted_buildings: int
    deleted_record: bool
    remaining_buildings: int
    tiles3d_ready: bool
    tiles3d_version: int
    storage: ProjectStorageStatsOut


class ClearBuildingsResultOut(BaseModel):
    project_id: int
    scope: str
    deleted_buildings: int
    deleted_records: int
    remaining_buildings: int
    tiles3d_ready: bool
    tiles3d_version: int
    storage: ProjectStorageStatsOut


class HealthOut(BaseModel):
    status: str
    runner_mode: str
    database_dialect: str
    default_ai_model: str
    sample_satellite_available: bool
    sample_satellite_path: str
    sample_buildings_available: bool
    sample_buildings_path: str
