---
name: verify-sandbox
description: 修改界面、接口或核心逻辑后，实机启动沙箱应用并收集客观验证证据。
---
[skill:used:verify-sandbox]

# 沙箱实机验证规程

1. 先阅读 `FEATURE_MAP.md`，定位本次改动涉及的页面、接口与红线不变量。
2. 统一调用 `uv run python scripts/verify_cli.py`（严禁手写临时验证脚本代替）：
   - `uv run python scripts/verify_cli.py smoke --shard 1/1 --out artifacts/verify`
   - `uv run python scripts/verify_cli.py profile --mode abs-memory --out artifacts/verify`
3. 交付汇报必须附带命令退出码、`smoke_summary.md`、`profile_summary.md` 与截图路径。
4. 若新增界面入口或交互，同步追加更新 `FEATURE_MAP.md`（禁止弱化既有不变量）。
