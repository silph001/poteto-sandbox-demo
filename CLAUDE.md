# Poteto Sandbox 工程总览（V2.44 阶段 1）

## 核心命令（每次改动后必须跑通）
- 快速门禁（≤10s）：`uv run python scripts/gate.py --fast`
- 全量门禁：`uv run python scripts/gate.py --all`
- 单元测试：`uv run pytest -q`
- 实机冒烟：`uv run python scripts/verify_cli.py smoke --shard 1/1 --out artifacts/verify`
- 单路由检查：`uv run python scripts/verify_cli.py check-route /tasks --json`
- 内存硬门禁：`uv run python scripts/verify_cli.py profile --mode abs-memory --out artifacts/verify`
- 模糊压测：`uv run python scripts/verify_cli.py fuzz --duration 15s --out artifacts/verify`

## 功能地图与架构硬边界
- 用户视角功能地图：`FEATURE_MAP.md`（修改界面/接口前必读；新增页面须同步更新）
- `src/core/`：纯业务逻辑与数据访问层，**严禁导入 `src.webui` 或 `webui`**
- `src/webui/`：HTTP 路由与页面渲染层，**严禁直接写裸 SQL，必须调用 `src.core.service.TaskService`**
- `scripts/`、`.github/`、`.agents/`、`.claude/`、`.one_way_door.json`：单向门受保护资产，严禁私自弱化规则

## 六条工作铁律
1. 任何 Bug 修复必须先复现失败（红灯测试或失败实机日志），再改代码至绿灯。
2. 严禁通过删除断言、加无工单 `noqa`/`type: ignore` 或写大段辩解注释绕过报错。
3. 新增代码禁止普通 `#` 注释与废话说明：仅允许首行 shebang/编码声明、单行 `# WHY:`（连续不超过 2 行）和带工单号指令（如 `# noqa: E402 ticket:123`）；悬空独立字符串说明与超长 docstring（>2 行或 >120 字符）一律阻断（`arch_lint.py` 规则 `BAN_NEW_COMMENT` / `BAN_FLOATING_STRING_COMMENT` / `DOCSTRING_TOO_LONG`），历史存量不追溯。
4. `AGENTS.md` 与 `CLAUDE.md` 为普通双份同步文件，修改其中一份必须同步另一份。
5. 汇报完成严禁只说“已修复”，必须附带真实命令、退出码与证据路径。
6. 进度/里程碑记录严禁直接编辑 `PROGRESS.md`（避免并行 PR 冲突）；一律在 `progress.d/` 下新建独立碎片文件（如 `progress.d/issue-123.md`），合入 `main` 后由 GitHub Action 自动归档进 `PROGRESS.md`。
