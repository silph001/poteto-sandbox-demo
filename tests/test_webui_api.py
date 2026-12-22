from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from src.webui.app import create_server


def test_webui_http_lifecycle(tmp_path: Path) -> None:
    server = create_server("127.0.0.1", 0, tmp_path / "web.db")
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(f"{base}/healthz") as resp:
            assert resp.status == 200
            health = json.loads(resp.read().decode("utf-8"))
            assert health["status"] == "ok"
            assert health["version"] == "0.1.0"

        with urllib.request.urlopen(f"{base}/tasks") as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8")
            assert 'data-testid="task-input"' in html

        req = urllib.request.Request(
            f"{base}/api/tasks",
            data=json.dumps({"title": "沙箱验证任务"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 201
            created = json.loads(resp.read().decode("utf-8"))
            task_id = created["id"]

        toggle_req = urllib.request.Request(
            f"{base}/api/tasks/{task_id}/toggle", method="POST"
        )
        with urllib.request.urlopen(toggle_req) as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8"))["status"] == "done"

        bad_req = urllib.request.Request(
            f"{base}/api/tasks",
            data=json.dumps({"title": "   "}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(bad_req)
            raise AssertionError("空标题应返回 400")
        except urllib.error.HTTPError as err:
            assert err.code == 400
    finally:
        server.shutdown()
        server.server_close()
