.PHONY: help dev-backend dev-frontend dev-worker test test-backend build-frontend docker-up docker-down clean-data

PYTHON := backend/.venv/bin/python
UVICORN := backend/.venv/bin/uvicorn
PYTEST := backend/.venv/bin/pytest
CELERY := backend/.venv/bin/celery
NVM_NODE22_BIN := $(shell ls -d $(HOME)/.nvm/versions/node/v22*/bin 2>/dev/null | sort -V | tail -n 1)
FRONTEND_PATH := $(if $(NVM_NODE22_BIN),$(NVM_NODE22_BIN):)$(PATH)
PKG_MGR := $(shell PATH="$(FRONTEND_PATH)" command -v pnpm >/dev/null 2>&1 && echo pnpm || echo npm)

help:
	@echo "Satellite Building 3D Tiles Platform — Dev Commands"
	@echo "  make dev-backend     Start FastAPI backend (Zero-Docker SQLite + Local Worker)"
	@echo "  make dev-frontend    Start Vite + Vue 3 + Pinia + Cesium + MapLibre frontend"
	@echo "  make dev-worker      Start Celery worker (macOS MPS --pool=solo, requires Redis)"
	@echo "  make test            Run backend pytest suite + frontend typecheck & build"
	@echo "  make test-backend    Run backend pytest suite only"
	@echo "  make build-frontend  Run TypeScript check and Vite production build"
	@echo "  make docker-up       Start PostGIS 16-3.4 + Redis 7-alpine via Docker Compose"
	@echo "  make docker-down     Stop Docker infrastructure"

dev-backend:
	cd backend && ../$(UVICORN) app.main:app --host 127.0.0.1 --port 8000 --reload

dev-frontend:
	cd frontend && PATH="$(FRONTEND_PATH)" $(PKG_MGR) run dev

dev-worker:
	cd backend && ../$(CELERY) -A app.workers.celery_app:celery_app worker --loglevel=info --pool=solo

test-backend:
	cd backend && ../$(PYTEST) -v

build-frontend:
	cd frontend && PATH="$(FRONTEND_PATH)" $(PKG_MGR) run build

test: test-backend build-frontend

docker-up:
	docker compose up -d

docker-down:
	docker compose down
