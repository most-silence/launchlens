# CODEBUDDY.md · LaunchLens 后续开发交接

> 本文件是给 CodeBuddy（及后续 AI 编码助手）的项目级工作说明。产品与用户可见文案以 **LaunchLens** 为准；README 中的「核心功能」章节是继承下来的能力基线，不是当前产品定位。

## 1. 产品是什么

LaunchLens = **发布会情报工作台**。

- 入口：发布会视频 / 链接（也兼容部分通用视频平台，这是历史能力）。
- 动作：逐帧理解、参数抽取、保留时间轴与画面来源。
- 产出：车型/参数结构化数据、竞品功能/性能/配置对标矩阵、可视化报告。
- 方向：情报持续积累，后续通过 LLM Wiki 组织、MCP 对外暴露。

品牌符号是**放大镜里嵌一个播放键**：播放键 = 发布会源头；镜片 = 聚焦/抽帧/取证；手柄 = 由人决定看向哪里。品牌资产在 `brand/`（`index.html` 可直接预览，`logo-lens*.svg`、`favicon-lens.svg`、`png/`）。

## 2. 仓库当前状态（2026-12-08）

- 分支 `main`，工作区干净，最新提交 `478ae71`（品牌重绘为「焦点透镜」）。
- 历史任务与 `data/output` 已清空，`tasks.json` 归零；`settings.json` 保留（含 API Key，已 gitignore，勿提交）。
- 生产容器/镜像：`launchlens` / `launchlens:local`，映射 `8400:8000`。**检查时 Docker 守护进程未运行**，服务当前不可用。
- 前端 `public/` 已换用新 LOGO（favicon 32/svg、apple-touch-icon、icon-512），侧栏「项目文档」改为「上游开源项目」，包元数据改为 `launchlens`。
- 用户可见品牌名已全部改为 LaunchLens；根目录名 `video-devour` 与下列技术标识符**故意保留**，不要批量重命名：
  - `VIDEO_DEVOUR_*` 环境变量（`docker-compose.yml` 及代码中的配置开关）
  - `backend.devour`、`backend/algorithm/`、`backend/api/`
  - `videodevour.py`、`mcp_server/videodevour_library_mcp.py`、`.agents/skills/videodevour/`
  - 旧桌面客户端文件名等

## 3. 启动与构建

```bash
# 生产/容器（需要 Docker Desktop 正在运行）
cd E:/AIProjetct/发布会帧级解读/video-devour
docker compose up -d --build          # http://127.0.0.1:8400

# 本地后端（FastAPI :8000）
python backend/api/main.py
# 或
uv run uvicorn backend.api.main:app --host 0.0.0.0 --port 8000

# 前端热更新（:3000，代理 /api 与 /static 到 8000）
cd frontend
npm install
npm run dev

# 前端构建（产物 frontend/dist 已 gitignore）
npm run build
```

`frontend/dist` 不入库；容器构建时会用 `public/` 中的新图标重新生成。若 Windows 上 `vite build` 触发批量删除保护，改用 `npx vite build --outDir dist-new` 后再替换 `dist`。

## 4. 目录职责

| 路径 | 职责 |
|---|---|
| `backend/algorithm/` | 解析流水线：pipeline、LLM/VLM handler、设置存储、报告与 PDF 导出、原图截取 |
| `backend/api/main.py` | FastAPI 全部端点、任务管理、输出落盘 |
| `backend/devour/` | 下载、ASR 引擎工厂与各平台适配器（B站/YouTube/抖音/视频号/小宇宙/腾讯会议等） |
| `frontend/src/` | React 工作台；`components/` 为页面组件，`api/` 为接口封装 |
| `brand/` | 品牌源文件、预览页、高清 PNG（新 LOGO 的最终来源） |
| `docs/`、`planning/` | 历史功能说明、运行示例、规划与验证报告 |
| `.agents/skills/videodevour/` | Agent Skill（跨 agent 通用入口） |
| `mcp_server/` | 文档库 MCP 服务（stdio） |
| `../调研/`（仓库外） | 发布会情报化转型、业务/技术架构重构、AutoInsight 与 WeKnora 调研 |

## 5. 建议的开发顺序

1. **情报数据模型**：Event / Model / Spec / Claim / Benchmark，明确 ID、置信度、来源时间点与原画面引用。
2. **参数抽取升级**：在现有抽帧 + VLM + ASR 结果上做参数候选、归一化与冲突消解；保持可溯源率优先于覆盖率。
3. **对标引擎**：自建对比矩阵计算（不交给 Wiki 或 WeKnora 算），支持功能/性能/配置三维度。
4. **可视化交付**：报告页、对比卡片、图表导出；复用现有自然有机风 UI（深棕 `#5c4033`、暖米、鼠尾草、陶土）。
5. **知识组织与开放**：SQLite 作为结构化主库 → Agent 写入 LLM Wiki → MCP 对外暴露检索/对比能力。

可剥离包袱：测验、学习卡片、思维导图、知识图谱、`education_level`；P4/P5 阶段与人像页过滤暂缓。

## 6. 已决策事项

- **WeKnora 不作为结构化主库**：全套服务偏重，`custom_metadata` 最多 20 项，无法承载车型参数体系。采用「SQLite 算 + Wiki 写 + MCP 接」：对比矩阵由自建引擎计算，再由 Agent 写入 Wiki。
- **AutoInsight**：`#/intel` 页面需登录态，抓取工具只能拿到 SPA 壳；如再分析需用户提供页面截图，不要声称已读取其登录内容。
- **性能基线（V8 第三版）**：总耗时 246.9 → 109.5 分钟，详细报告 68.5 → 4.7 分钟；参数召回率 95.1%，溯源率 67.3%。
- **VLM 选帧并发固定为 4**：并发 5 实测触发限流、耗时反而上升到 84.7 分钟。
- **原图报告 PDF**：无标题/页码/页脚，剔除 OCR 为空的页面；`export_pdf_full_bleed` 输出满幅无白边页面。`keyframes.pdf` 不受影响。

## 7. 验证清单

- `git status --short` 应为干净；提交前 `git diff --check`。
- 后端/算法改动：运行 `python -m pytest tests/ -q`（或对应测试文件）。**注意**：2026-12-08 检查时系统 Python 缺少 `camel` 依赖（`ModuleNotFoundError: No module named 'camel'`），7 个测试在收集阶段即报错；需先建立项目虚拟环境并安装 `requirements.txt` 才能跑通，这与本次文档/前端改动无关。
- 前端改动：至少 `npm run lint`；构建验证用 `npm run build`（注意上面的 Windows 坑）。
- 品牌资产改动：检查 `brand/index.html` 在深浅底与 32px 下的表现，并确认 `frontend/public/` 同步。
- 启动验证：Docker 可用时 `docker compose ps` 应见 `launchlens`，页面标题为 `LaunchLens · 发布会情报工作台`。

## 8. 已知工程坑

- 评估脚本读取 `timing_report.json` 时，API 层可能尚未落盘；评估前先调用 `timing.current_tracker().write_reports(main_output_path)`。
- 模型重试链：当前模型失败耗尽后切换，成功后记住可用模型；空字符串不能覆盖已有设置（`update_settings` 已处理）。
- reportlab 不接受 `onPage=None`，用 no-op 回调。
- 中文路径下容器操作可能产生乱码目录，清理用 Python `shutil.rmtree` 精确删除。
- LOGO 中文渲染需使用 `msyh.ttc` 一类中文字体，否则出现方框。
- 无头 Edge/Chrome 截图有 **500px 最小布局宽度**；验证 390px 窄屏要用 iframe 包裹页面再测量，直接截 390px 会假性裁切。
