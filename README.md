# 卫星影像建筑 AI 识别与 Cesium 3D Tiles 1.1 白模平台 (MVP)

面向遥感建筑矢量化与三维白模生产的单人全栈工作台，专为 **Apple Silicon (Mac M4 24GB)** 本地开发与 **Google Colab T4** 模型微调深度优化。

## 核心能力（4 大闭环）

1. **AI 建筑轮廓自动识别（UTM 等比滑窗 + 直角规则化）**
   - 默认内置 Step 0 实测胜出模型 **`hotosm/dinov3s-buildings`**（DINOv3 ViT-S/16 + UperNet ONNX，CoreML `NeuralNetwork` 加速并带输出防退化自检，支持 `prob - 0.8 × boundary` 自动拆分相邻粘连建筑），并保留 **`giswqs/whu-building-unetplusplus-efficientnet-b4`**（PyTorch MPS）作为轻量备选插件。
   - 自动通过 `WarpedVRT` 将非等比 `EPSG:4326` 影像重投影至当地等比 UTM 米制（0.5m/px），经滑窗 Hann 融合、`buildingregulariser(allow_circles=True)` 正交规则化与 `shapely.make_valid` 拓扑修复后转回 WGS84 入库。
2. **2D 矢量精细调整工作台（MapLibre GL JS）**
   - 动态加载后端 COG 金字塔卫星瓦片与建筑矢量（按高度来源分色：绿=`nDSM`、橙=`默认待核`、蓝=`人工精修`）。
   - 支持选择/Shift多选、**顶点级精细编辑**（拖拽顶点、点击边中点插点、右键删点）、自由多边形/矩形绘制、**ROI 框选局部识别**、**划线拆分（Split）**、**多选合并（Merge）**、**一键直角规则化**、删除与 **Undo / Redo** 历史栈。
3. **DSM - DEM (nDSM) 自动初始赋高与 Cesium 3D Tiles 1.1 烘焙**
   - 通过 `WarpedVRT` 将 DEM 虚拟对齐到 DSM 网格，对每栋建筑在 UTM 下内缩 `-0.8m` 避开屋檐误差，校验有效像素占比 `>= 30%`，取 **P80 百分位数**作为初始高度、外围 DEM 最低点作为 `base_height`。
   - 超出高程覆盖范围自动回退 `default_height` 并标记 `height_source = "default"`；默认保护人工调高建筑（`height_source = "manual"`）不被覆盖。
   - 生成水密且支持中庭孔洞的 **Cesium 3D Tiles 1.1 (`tileset.json` + `tile_0.glb`)**，内置双套 PBR 白模材质（`white_model_roof` / `white_model_facade`）及 `EXT_mesh_features` + `EXT_structural_metadata`（`building_id`, `height`, `height_source`, `area_m2`）。
4. **3D 白模 60fps 拖拽调高与一键导出**
   - CesiumJS 加载同源后端 COG 卫星底图（**无需 Cesium Ion Token**）与 3D Tiles 1.1 白模；支持 2D / 双屏联动 / 3D 切换。
   - 点击任意白模隐藏静态单体并生成动态白模与 **Z 轴拉伸手柄（Gizmo）**，上下拖动 **60fps 实时调高**，松手保存并后台热重载 3D Tiles；右侧面板支持精确高度、**层数 × 层高联动换算**与**批量调高**，一键导出离线 `3dtiles.zip` 与 `buildings.geojson`。

---

## 快速启动（零 Docker 本地开发模式，今天即可运行！）

默认无需安装 Docker：使用 SQLite (`./data/app.db`) + 进程内异步任务调度器 + WebSocket 实时推送 + 本地 `./data/` 存储，自动复用 `verification_output/hf_cache/models/` 下已缓存的 AI 权重。

### 1. 启动后端（终端 1）

```bash
cd /Volumes/Warehouse/Project/imageModel
make dev-backend
# 等价于：cd backend && ../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

启动后访问 Swagger API 文档：http://127.0.0.1:8000/docs

### 2. 启动前端（终端 2）

```bash
cd /Volumes/Warehouse/Project/imageModel
make dev-frontend
# 等价于：cd frontend && pnpm dev
```

浏览器打开工作台：http://127.0.0.1:5173

---

## 3 分钟上手演示（挂载 `wanhua.tif` 与 DSM/DEM）

1. 打开 http://127.0.0.1:5173 后，系统会自动创建默认工程。
2. 点击顶部 **「一键挂载 wanhua.tif」**（或点 **「数据接入」**），后端会零拷贝直挂本地 420MB GeoTIFF 并在 ~3 秒内自动构建 JPEG Q85 COG 金字塔，2D 与 3D 视口立即秒开高清卫星底图。
3. **体验两种快速出白模路径**：
   - **路径 A（秒级预览 3D 白模）**：在「数据接入」弹窗点击 **「导入 Step 0 验证建筑样例 (ROI 1)」**，立即导入建筑并生成 3D Tiles 1.1 白模，可直接在右侧 3D 视图点击白模拖动蓝色顶面手柄 60fps 调高！
   - **路径 B（真实 AI 局部识别）**：在 2D 左侧工具栏点击 **「框选 ROI」** 拉一个局部矩形框 → 点击顶部 **「AI 识别」** → 选择 `hotosm/dinov3s-buildings`（可勾选边界拆分）→ 几秒后自动矢量化、直角化并烘焙 3D 白模。
4. **挂载 DSM / DEM 赋初高**：点击顶部 **「数据接入」** 绑定或上传 `DSM` 与 `DEM` GeoTIFF（或现成 `nDSM`）→ 点击顶部 **「DSM-DEM 赋高」** → 覆盖区建筑自动变为绿色 `nDSM 实测`，未覆盖建筑标橙色 `默认待核`，可在右侧属性面板一键选中全部默认建筑批量校核。
5. **导出离线部署包**：点击右上角 **「导出」** 下载标准 Cesium 3D Tiles 1.1 `.zip`（内含 `tileset.json` + `tile_0.glb`）或 `buildings.geojson`。

---

## 切换 Docker 生产模式（PostgreSQL + PostGIS + Redis + Celery）

当你安装 Docker Desktop 后，只需 3 步平滑切换至 PostGIS + Redis + Celery，**前后端业务代码无需任何修改**：

```bash
# 1. 启动 PostGIS 16-3.4 + Redis 7-alpine
make docker-up

# 2. 复制 .env.example 为 .env，取消注释 PostgreSQL & Celery 配置项
cp .env.example .env
# 并安装 psycopg 驱动（如尚未安装）：
uv pip install --python backend/.venv/bin/python "psycopg[binary]"

# 3. 启动 Celery Worker（注意 macOS Apple Silicon 必须带 --pool=solo 避免 MPS/Metal fork 崩溃）
make dev-worker
```

---

## 核心 API 概览

| 分类 | 端点 | 说明 |
| :--- | :--- | :--- |
| 系统 | `GET /api/health` | 健康检查、运行模式与样例数据探测 |
| 工程 | `GET/POST /api/projects`、`GET/PATCH/DELETE /api/projects/{id}` | 项目 CRUD 与统计摘要 |
| 影像 | `POST /api/projects/{id}/rasters/local`、`/rasters/upload` | 零拷贝本地挂载或上传卫星/DSM/DEM/nDSM |
| 动态瓦片 | `GET /api/rasters/{id}/info`、`GET /api/rasters/{id}/tiles/{z}/{x}/{y}.png` | COG 元数据与 WebMercator XYZ PNG 瓦片 |
| 异步任务 | `POST /api/tasks/ai-infer`、`/ndsm-height`、`/bake-tiles3d` | 触发 AI 识别 / nDSM 赋高 / 3D Tiles 烘焙 |
| 实时推送 | `WS /ws/projects/{id}` | 推送任务进度、`buildings_updated`、`tiles3d_ready` |
| 建筑精修 | `GET /api/projects/{id}/buildings/geojson`、`POST/PATCH/DELETE /api/buildings/{id}` | 建筑读写、BBox/来源筛选（修改自动触发增量 3D 重烘焙） |
| 空间算子 | `POST /api/buildings/{id}/split`、`/merge`、`/regularize`、`/batch-height` | 划线拆分、多选合并、直角规则化、批量调高 |
| 导出分发 | `GET /api/exports/projects/{id}/tiles3d/{tileset.json\|tile_0.glb}`、`/3dtiles.zip`、`/buildings.geojson` | 在线 3D Tiles 1.1 分发与离线包下载 |

---

## Google Colab 模型微调路线

精修完本地园区的建筑轮廓后：
1. 在平台点击 **导出 → 建筑矢量 GeoJSON**；
2. 打开 [`notebooks/02_colab_finetune.ipynb`](notebooks/02_colab_finetune.ipynb) 上传至 Google Colab（免费 T4 GPU）；
3. Notebook 会自动按 0.5m UTM 裁切 `512×512` 样本块并微调 `UNet++ EfficientNet-B4`，最后将导出的 `.pth` 放回 `data/models/giswqs__whu-building-unetplusplus-efficientnet-b4/model.pth` 即可在本地直接启用！

---

## 目录结构

```text
imageModel/
├── docker-compose.yml              # PostGIS 16-3.4 + Redis 7-alpine
├── .env.example                    # 零 Docker 默认配置 & Docker 切换模板
├── Makefile                        # 一键启动与测试命令
├── backend/                        # Python 3.11 + FastAPI + SQLAlchemy 2.0
│   ├── pyproject.toml
│   ├── app/
│   │   ├── main.py                 # FastAPI 入口 + CORS + WebSocket + 静态分发
│   │   ├── core/                   # config / database / storage / tasks
│   │   ├── models/                 # orm.py / schemas.py
│   │   ├── services/               # raster / ai / height / geometry / tiles3d
│   │   ├── workers/celery_app.py   # Celery 生产任务骨架
│   │   └── api/                    # projects / tiles_cog / tasks / buildings / exports
│   └── tests/test_mvp_e2e.py       # 完整端到端自动化测试套件
├── frontend/                       # Vue 3 + TypeScript + Vite + Tailwind + Pinia
│   └── src/
│       ├── types/index.ts
│       ├── services/api.ts
│       ├── utils/geometry.ts       # Turf.js + 顶点/边中点精修算子
│       ├── stores/workbench.ts     # Pinia Composition Store + Undo/Redo + WebSocket
│       ├── App.vue
│       └── components/             # TopBar.vue / Map2DEditor.vue / Cesium3DViewer.vue / InspectorPanel.vue / TaskMonitor.vue
└── notebooks/
    └── 02_colab_finetune.ipynb     # Google Colab T4 微调模板
```
