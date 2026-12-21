---
name: maintain-verification
description: 巡检应用代码与 FEATURE_MAP.md、verify_cli.py 是否发生验证漂移。
---
[skill:used:maintain-verification]

# 验证防漂移巡检规程

1. 对照 `src/webui/app.py` 的全部路由与 `data-testid` 核查 `FEATURE_MAP.md`。
2. 对照 `FEATURE_MAP.md` 核查 `scripts/verify_cli.py` 是否覆盖核心不变量。
3. 若发现漏测路径，仅做追加补充，严禁删除或弱化既有红线不变量。
