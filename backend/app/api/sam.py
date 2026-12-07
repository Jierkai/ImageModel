from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.models.schemas import SamPredictRequest, SamPredictResponse, SamStatusResponse
from app.services.sam2_service import get_sam2_status, predict_sam2_building

router = APIRouter(prefix="/api/sam", tags=["sam2"])


@router.get("/status", response_model=SamStatusResponse)
def sam_status():
    return SamStatusResponse(**get_sam2_status())


@router.post("/predict", response_model=SamPredictResponse)
def sam_predict(payload: SamPredictRequest):
    if not payload.points and not payload.box:
        raise HTTPException(status_code=400, detail="请至少点击 1 个目标点或提供框选范围")
    try:
        result = predict_sam2_building(
            project_id=payload.project_id,
            points=[p.model_dump() for p in payload.points],
            box=payload.box,
            raster_id=payload.raster_id,
            regularize=payload.regularize,
            allow_circles=payload.allow_circles,
            fill_holes_max_m2=payload.fill_holes_max_m2,
            simplify_tolerance=payload.simplify_tolerance,
            parallel_threshold=payload.parallel_threshold,
        )
        return SamPredictResponse(**result)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"SAM 2.1 推理异常: {exc}") from exc
