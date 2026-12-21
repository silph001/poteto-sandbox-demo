# Poteto Sandbox（V2.44 阶段 1 极简沙箱演示项目）

这是一个零风险、零外部数据库依赖的极简任务看板项目，专为新手验证「土豆姐虚拟团队架构 V2.44」完整工程闭环而设计。

## 目录一览
- `src/core/`：纯业务与 SQLite 存储层（禁止反向引用 `src/webui/`）
- `src/webui/`：零依赖内置 HTTP 任务看板（禁止写裸 SQL）
- `tests/`：单元测试与接口集成测试
- `scripts/arch_lint.py`：L1/L2 AST 架构守卫 + 注释硬阻断 + 棘轮基线
- `scripts/gate.py`：统一门禁（`--fast` / `--all`）
- `scripts/verify_cli.py`：实机验证 CLI（`smoke` / `check-route` / `profile` / `diff-perf` / `fuzz`）
- `scripts/one_way_door_guard.py`：纯标准库单文件单向门守卫（三点 merge-base diff）
- `scripts/hook_gate.py`：跨平台统一 Pre/Post/Stop Hook
- `scripts/sync_local_journal.ps1`：Windows 11 本地纠偏日志回传脚本（阶段 2 用）
- `.agents/` & `.claude/`：双端 Hook 配置与 5 个精简常驻 Skill
- `.github/workflows/`：`one_way_door_gate.yml` 与 `verify.yml` 双安全工作流
