from __future__ import annotations

import asyncio
import logging
import threading
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable

from fastapi import WebSocket

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models.orm import TaskJob

logger = logging.getLogger(__name__)


class WebSocketManager:
    """Thread-safe WebSocket manager broadcasting project events to connected clients."""

    def __init__(self) -> None:
        self._connections: dict[int, set[WebSocket]] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()

    def set_event_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def connect(self, project_id: int, ws: WebSocket) -> None:
        await ws.accept()
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        with self._lock:
            self._connections.setdefault(project_id, set()).add(ws)

    def disconnect(self, project_id: int, ws: WebSocket) -> None:
        with self._lock:
            conns = self._connections.get(project_id)
            if conns:
                conns.discard(ws)
                if not conns:
                    self._connections.pop(project_id, None)

    async def broadcast(self, project_id: int, event: dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._connections.get(project_id, set()))
        if not targets:
            return
        stale: list[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_json(event)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.disconnect(project_id, ws)

    def broadcast_from_thread(self, project_id: int, event_type: str, payload: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        message = {
            "type": event_type,
            "project_id": project_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "payload": payload,
        }
        try:
            asyncio.run_coroutine_threadsafe(self.broadcast(project_id, message), loop)
        except RuntimeError:
            pass


ws_manager = WebSocketManager()


ProgressCallback = Callable[[float, str], None]


def serialize_task(job: TaskJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "project_id": job.project_id,
        "task_type": job.task_type,
        "status": job.status,
        "progress": round(float(job.progress), 1),
        "message": job.message,
        "params": job.params_json,
        "result": job.result_json,
        "error": job.error,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
    }


class LocalTaskRunner:
    """In-process async task runner using ThreadPoolExecutor for Zero-Docker Mac M4 local dev,
    with clean extension point for Celery when TASK_RUNNER_MODE='celery'.
    """

    def __init__(self, max_workers: int = 2) -> None:
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="mvp-worker")
        self._bake_locks: dict[int, threading.Lock] = {}
        self._bake_pending: dict[int, bool] = {}
        self._meta_lock = threading.Lock()

    def get_bake_lock(self, project_id: int) -> threading.Lock:
        with self._meta_lock:
            lock = self._bake_locks.get(project_id)
            if lock is None:
                lock = threading.Lock()
                self._bake_locks[project_id] = lock
            return lock

    def submit(
        self,
        project_id: int,
        task_type: str,
        fn: Callable[[ProgressCallback], dict[str, Any]],
        params: dict[str, Any] | None = None,
        done_event_type: str | None = None,
        sync: bool = False,
        task_id: str | None = None,
    ) -> TaskJob:
        task_id = task_id or str(uuid.uuid4())
        db = SessionLocal()
        try:
            job = TaskJob(
                id=task_id,
                project_id=project_id,
                task_type=task_type,
                status="pending",
                progress=0.0,
                message="任务已入队",
                params_json=params or {},
            )
            db.add(job)
            db.commit()
            db.refresh(job)
        finally:
            db.close()

        ws_manager.broadcast_from_thread(project_id, "task_update", serialize_task(job))

        def _run() -> None:
            self._execute_task(task_id, project_id, fn, done_event_type)

        if sync:
            _run()
            db_check = SessionLocal()
            try:
                refreshed = db_check.get(TaskJob, task_id)
                return refreshed or job
            finally:
                db_check.close()

        mode = get_settings().TASK_RUNNER_MODE
        if mode == "celery":
            # Production Celery dispatch hook (falls back to threadpool if broker unavailable)
            try:
                from app.workers.celery_app import dispatch_celery_task
                if dispatch_celery_task(task_id, project_id, task_type, params or {}):
                    return job
            except Exception as exc:
                logger.warning("Celery dispatch unavailable (%s); falling back to local thread runner", exc)

        self._executor.submit(_run)
        return job

    def _execute_task(
        self,
        task_id: str,
        project_id: int,
        fn: Callable[[ProgressCallback], dict[str, Any]],
        done_event_type: str | None,
    ) -> None:
        last_sent = {"pct": -5.0, "msg": ""}

        def report_progress(pct: float, message: str) -> None:
            clamped = max(0.0, min(100.0, float(pct)))
            if abs(clamped - last_sent["pct"]) < 1.0 and message == last_sent["msg"]:
                return
            last_sent["pct"] = clamped
            last_sent["msg"] = message
            db_p = SessionLocal()
            try:
                j = db_p.get(TaskJob, task_id)
                if j:
                    j.status = "running"
                    j.progress = clamped
                    j.message = message[:480]
                    db_p.commit()
                    db_p.refresh(j)
                    ws_manager.broadcast_from_thread(project_id, "task_update", serialize_task(j))
            finally:
                db_p.close()

        # Mark running
        report_progress(1.0, "任务启动中...")

        try:
            result = fn(report_progress)
            db_done = SessionLocal()
            try:
                j = db_done.get(TaskJob, task_id)
                if j:
                    j.status = "succeeded"
                    j.progress = 100.0
                    j.message = result.get("summary_message", "任务完成") if isinstance(result, dict) else "任务完成"
                    j.result_json = result if isinstance(result, dict) else {"result": result}
                    db_done.commit()
                    db_done.refresh(j)
                    ws_manager.broadcast_from_thread(project_id, "task_update", serialize_task(j))
            finally:
                db_done.close()

            if done_event_type:
                ws_manager.broadcast_from_thread(
                    project_id,
                    done_event_type,
                    result if isinstance(result, dict) else {},
                )
        except Exception as exc:
            logger.exception("Task %s failed: %s", task_id, exc)
            err_text = f"{type(exc).__name__}: {exc}"
            tb_tail = traceback.format_exc()[-1500:]
            db_err = SessionLocal()
            try:
                j = db_err.get(TaskJob, task_id)
                if j:
                    j.status = "failed"
                    j.message = err_text[:480]
                    j.error = f"{err_text}\n{tb_tail}"
                    db_err.commit()
                    db_err.refresh(j)
                    ws_manager.broadcast_from_thread(project_id, "task_update", serialize_task(j))
            finally:
                db_err.close()

    def trigger_debounced_tiles3d_rebake(self, project_id: int, use_base_height: bool = True) -> None:
        """Lightweight async 3D Tiles incremental rebake triggered after building edits.
        Coalesces concurrent edits per project so disk writes are always serialized & consistent.
        """
        with self._meta_lock:
            if self._bake_pending.get(project_id):
                return
            self._bake_pending[project_id] = True

        def _rebake_worker() -> None:
            from app.services.tiles3d_service import bake_project_tiles3d

            lock = self.get_bake_lock(project_id)
            with lock:
                with self._meta_lock:
                    self._bake_pending[project_id] = False
                try:
                    result = bake_project_tiles3d(project_id=project_id, use_base_height=use_base_height)
                    ws_manager.broadcast_from_thread(project_id, "tiles3d_ready", result)
                except Exception as exc:
                    logger.exception("Auto tiles3d rebake failed for project %s: %s", project_id, exc)

        self._executor.submit(_rebake_worker)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)


task_runner = LocalTaskRunner(max_workers=2)
