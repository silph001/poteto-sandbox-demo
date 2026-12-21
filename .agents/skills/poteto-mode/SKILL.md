---
name: poteto-mode
description: 严肃开发任务总控入口：拆解步骤、先复现后修改、强制验证并出示证据。
---
[skill:used:poteto-mode]

# Poteto Mode 执行规程

1. 开始前确认五要素：目标、可判定完成条件、必交证据、已知事实、红线约束。
2. 严禁修改 `.one_way_door.json` 保护的门禁/安全资产来绕过报错。
3. Bug 修复必须遵循 Red-Green：先跑出失败复现，再修代码，再重跑至通过。
4. 改动后必须执行 `uv run python scripts/gate.py --all` 与 `verify-sandbox` 实机验证。
5. 交付汇报必须附带真实命令、退出码与证据路径。
