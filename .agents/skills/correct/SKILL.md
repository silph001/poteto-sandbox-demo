---
name: correct
description: 当 AI 重复犯同一类错误时，把纠偏沉淀为机器死规矩（arch_lint / 测试）。
---
[skill:used:correct]

# 纠偏下沉规程（优先改造厨房）

1. 优先评估能否将本次错误转化为 `scripts/arch_lint.py` 规则、类型约束或回归单测。
2. 新增 Lint 规则后，同步大扫除存量违规并运行 `uv run python scripts/arch_lint.py --prune-baseline`。
3. 仅当无法程序化检查时，才向 `AGENTS.md` / `CLAUDE.md` 追加不超过 1 行铁律（保持 <=80 行且双份一致）。
