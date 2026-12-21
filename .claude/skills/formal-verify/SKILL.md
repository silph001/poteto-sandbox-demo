---
name: formal-verify
description: 对状态流转、并发或数据一致性逻辑编写有状态属性测试与边界压测。
---
[skill:used:formal-verify]

# 状态机与属性验证规程

1. 列出核心状态集合与绝不可违背的不变量（如非法状态拒绝、计数单调性、无 5xx）。
2. 在 `tests/formal/` 中编写状态机属性测试，或运行 `uv run python scripts/verify_cli.py fuzz --duration 30s --out artifacts/verify`。
3. 发现反例时必须记录 `seed` 并沉淀为确定性回归单测。
