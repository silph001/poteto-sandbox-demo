# Feature Map（用户视角功能地图）

## 1. 任务看板主页 (`/tasks`)
- **入口**：访问 `/`（自动跳转 `/tasks`）或直接访问 `/tasks`，默认加载第 1 页（每页 5 条任务）
- **关键交互**：
  - 在输入框 `[data-testid="task-input"]` 输入标题并点击 `[data-testid="add-task-btn"]`，调用 `POST /api/tasks` 新增任务并刷新列表
  - 切换筛选下拉框 `[data-testid="filter-status"]`（全部 / 待办 / 已完成），调用 `GET /api/tasks?status=...&page=1` 过滤列表
  - 点击任务卡片上的 `[data-testid="toggle-btn"]`，调用 `POST /api/tasks/{id}/toggle` 切换完成状态
  - 点击任务卡片上的 `[data-testid="delete-btn"]`，调用 `POST /api/tasks/{id}/delete` 删除任务并刷新列表，刷新页面后保持已删除状态
- **红线不变量**：
  - Console 零 `Error`
  - Network 零 `5xx`
  - 新增或切换任务状态后刷新页面，状态不丢失且不回滚
  - 空标题提交必须返回 `400` 且页面展示清晰错误提示
- **快速验证命令**：`uv run python scripts/verify_cli.py check-route /tasks --json`
- **标准 JSON 证据**：`uv run python scripts/verify_cli.py smoke --shard 1/1 --out artifacts/verify --json` 输出统一标准 JSON（含 `status`、`passed`、`console_errors`、`network_4xx`、`network_5xx`、`errors` 与 `evidence` 证据字段），失败时也写出 `smoke_report.json` 与 `smoke_summary.md`
- **性能与内存基线**：单次页面加载 P95 < 300ms；5 轮连续操作净 JS Heap 增长 <= 15MB

## 2. 健康检查接口 (`/healthz`)
- **入口**：`GET /healthz`
- **红线不变量**：
  - HTTP 状态码恒为 `200`
  - 返回 JSON 包含 `{"status": "ok"}`
- **快速验证命令**：`uv run python scripts/verify_cli.py check-route /healthz --json`
- **标准 JSON 证据**：`check-route --json` 输出统一标准 JSON，含 `console_errors`、`network_4xx`、`network_5xx`、`errors` 与 `evidence`（`http_status` 记录首跳状态码、`final_http_status` 记录最终状态码、`redirect_chain` 记录完整重定向链与 `artifacts`）
