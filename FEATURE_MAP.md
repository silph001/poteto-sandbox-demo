# Feature Map（用户视角功能地图）

> 本文件为根目录单一总入口。下游业务仓可扩展 `docs/feature-map/` 存放分模块子页面地图，并在下方索引表中登记。

## 页面导航契约（标准字段）

| 路由路径 | 进入路径 | 语义选择器（`data-testid` / ARIA） | 异步完成态轮询/断言条件 |
| --- | --- | --- | --- |
| `/` | 直接访问 `/` | 服务端 302 重定向至 `/tasks` | `redirect_chain` 首跳 `302`、`Location: /tasks`，最终落点 `200 /tasks` |
| `/tasks` | 访问 `/` 自动跳转或直接访问 `/tasks` | `[data-testid="task-input"]`、`[data-testid="add-task-btn"]`、`[data-testid="filter-status"]`、`[data-testid="stats-bar"]`、`[data-testid="todo-count"]`、`[data-testid="done-count"]`、`[data-testid="error-box"]`、`[data-testid="empty-state"]`、`[data-testid="task-list"]`、`[data-testid="toggle-btn"]`、`[data-testid="delete-btn"]`、`[data-testid="prev-page"]`、`[data-testid="next-page"]`、`[data-testid="page-indicator"]`、`[data-testid="app-footer"]` | 页面 `networkidle` 且存在 `[data-testid="task-input"]`；新增后 `[data-testid="toggle-btn"]` 可见；切换状态后等待 `POST /api/tasks/{id}/toggle` 返回 `200` 且对应按钮文本变为 `标为待办`，刷新后状态保持；全程 `console_errors` 为空 |
| `/healthz` | `GET /healthz` | JSON 接口（无 DOM 选择器） | HTTP `200` 且响应 JSON 满足 `{"status": "ok"}` |

## 0-Console-Error 与证据契约

- **环境健康检查**：`uv run python scripts/verify_cli.py doctor --json`（校验 Python 版本、依赖导入、本地端口绑定、`FEATURE_MAP.md` 与 Playwright 浏览器可用性）
- **冒烟与路由门禁**：`smoke` 与 `check-route` 在浏览器模式下强制监听 `console.error` 与 `pageerror`，存在任意 Console Error 时返回非零退出码；0 Console Error 时产出截图与结构化证据 JSON（含 `status`、`passed`、`duration_ms`、`console_errors: []`、`screenshots`、`network_4xx`、`network_5xx`、`errors` 与 `evidence`）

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

## 子文档索引（`docs/feature-map/`）

| 模块 | 子文档路径 | 覆盖路由 | 状态 |
| --- | --- | --- | --- |
| 示例（下游扩展位） | `docs/feature-map/<module>.md` | `/<module>/*` | 预留 |
