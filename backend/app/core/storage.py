from __future__ import annotations

import shutil
from abc import ABC, abstractmethod
from pathlib import Path
from typing import BinaryIO

from app.core.config import get_settings


class StorageBackend(ABC):
    """Abstract storage layer enabling seamless Local FS -> MinIO/S3/OSS migration."""

    @abstractmethod
    def get_path(self, relative_key: str) -> Path:
        raise NotImplementedError

    @abstractmethod
    def save_bytes(self, relative_key: str, data: bytes) -> Path:
        raise NotImplementedError

    @abstractmethod
    def save_stream(self, relative_key: str, stream: BinaryIO) -> Path:
        raise NotImplementedError

    @abstractmethod
    def exists(self, relative_key: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    def delete(self, relative_key: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def ensure_dir(self, relative_dir: str) -> Path:
        raise NotImplementedError


class LocalStorageBackend(StorageBackend):
    def __init__(self, root_dir: Path | None = None):
        self.root = (root_dir or get_settings().data_dir_path).resolve()
        for sub in ("raw", "cog", "tiles3d", "exports", "models"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)

    def get_path(self, relative_key: str) -> Path:
        cleaned = relative_key.lstrip("/")
        p = (self.root / cleaned).resolve()
        if not str(p).startswith(str(self.root)):
            raise ValueError(f"Unsafe storage key escaping root: {relative_key}")
        return p

    def ensure_dir(self, relative_dir: str) -> Path:
        p = self.get_path(relative_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p

    def save_bytes(self, relative_key: str, data: bytes) -> Path:
        target = self.get_path(relative_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
        return target

    def save_stream(self, relative_key: str, stream: BinaryIO) -> Path:
        target = self.get_path(relative_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        with tmp.open("wb") as f:
            shutil.copyfileobj(stream, f, length=1024 * 1024)
        tmp.replace(target)
        return target

    def exists(self, relative_key: str) -> bool:
        return self.get_path(relative_key).exists()

    def delete(self, relative_key: str) -> None:
        p = self.get_path(relative_key)
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        elif p.exists():
            p.unlink(missing_ok=True)


_storage_instance: LocalStorageBackend | None = None


def get_storage() -> LocalStorageBackend:
    global _storage_instance
    if _storage_instance is None:
        _storage_instance = LocalStorageBackend()
    return _storage_instance


def set_storage_root(root_dir: Path) -> LocalStorageBackend:
    """Reconfigure local storage root (used in tests)."""
    global _storage_instance
    _storage_instance = LocalStorageBackend(root_dir=root_dir)
    return _storage_instance
