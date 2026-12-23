from __future__ import annotations

import argparse
import json
import os
import re
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from src.core.service import TaskService

INDEX_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Poteto 沙箱任务看板</title>
  <style>
    body { font-family: system-ui, -apple-system, sans-serif; max-width: 720px;
           margin: 32px auto; padding: 0 16px; background: #f7f8fa; color: #1f2937; }
    .card { background: #fff; border-radius: 10px; padding: 20px;
            box-shadow: 0 2px 10px rgba(0,0,0,0.06); }
    h1 { margin-top: 0; font-size: 22px; }
    .row { display: flex; gap: 8px; margin-bottom: 14px; }
    input[type="text"] { flex: 1; padding: 8px 12px; border: 1px solid #d1d5db;
                         border-radius: 6px; }
    select, button { padding: 8px 12px; border-radius: 6px; border: 1px solid #d1d5db;
                     background: #fff; cursor: pointer; }
    button.primary { background: #2563eb; color: #fff; border-color: #2563eb; }
    .actions { display: flex; gap: 8px; }
    .danger { color: #b91c1c; border-color: #fca5a5; }
    .error { color: #b91c1c; font-size: 13px; min-height: 18px; margin-bottom: 8px; }
    ul { list-style: none; padding: 0; margin: 0; }
    li { display: flex; justify-content: space-between; align-items: center;
         padding: 10px 0; border-bottom: 1px solid #eef0f3; }
    .done { text-decoration: line-through; color: #6b7280; }
    .pager { display: flex; justify-content: space-between; align-items: center;
             margin-top: 14px; font-size: 14px; }
    .footer { text-align: center; margin-top: 12px; font-size: 12px; color: #6b7280; }
  </style>
</head>
<body>
  <div class="card">
    <h1>Poteto 极简沙箱任务看板</h1>
    <div class="row">
      <input id="task-input" data-testid="task-input" type="text"
             placeholder="输入新任务，例如：跑通阶段 1 门禁" />
      <button id="add-btn" data-testid="add-task-btn" class="primary">添加任务</button>
    </div>
    <div class="row">
      <label for="filter-status">状态筛选：</label>
      <select id="filter-status" data-testid="filter-status">
        <option value="">全部</option>
        <option value="todo">待办</option>
        <option value="done">已完成</option>
      </select>
    </div>
    <div class="row" data-testid="stats-bar">
      <span>待办：<span id="todo-count" data-testid="todo-count">0</span></span>
      <span>已完成：<span id="done-count" data-testid="done-count">0</span></span>
    </div>
    <div id="error-box" data-testid="error-box" class="error"></div>
    <div id="empty-state" data-testid="empty-state" hidden>暂无任务</div>
    <ul id="task-list" data-testid="task-list"></ul>
    <div class="pager">
      <button id="prev-page" data-testid="prev-page">上一页</button>
      <span id="page-indicator" data-testid="page-indicator">第 1 页</span>
      <button id="next-page" data-testid="next-page">下一页</button>
    </div>
  </div>
  <footer class="footer" data-testid="app-footer">v0.1.0</footer>
  <script>
    let currentPage = 1;
    const initialStatus = new URLSearchParams(location.search).get("status");
    let currentStatus = ["todo", "done"].includes(initialStatus) ? initialStatus : "";
    document.getElementById("filter-status").value = currentStatus;

    async function loadTasks() {
      const qs = new URLSearchParams({ page: String(currentPage), page_size: "5" });
      if (currentStatus) qs.set("status", currentStatus);
      const [resp, todoResp, doneResp] = await Promise.all([
        fetch(`/api/tasks?${qs.toString()}`),
        fetch("/api/tasks?status=todo&page=1&page_size=1"),
        fetch("/api/tasks?status=done&page=1&page_size=1")
      ]);
      const [todo, done] = await Promise.all([todoResp.json(), doneResp.json()]);
      document.getElementById("todo-count").textContent = todo.total;
      document.getElementById("done-count").textContent = done.total;
      const data = await resp.json();
      const ul = document.getElementById("task-list");
      ul.innerHTML = "";
      document.getElementById("empty-state").hidden = data.items.length > 0;
      for (const item of data.items) {
        const li = document.createElement("li");
        const span = document.createElement("span");
        span.textContent = item.title;
        if (item.status === "done") span.className = "done";
        const actions = document.createElement("div");
        actions.className = "actions";
        actions.innerHTML =
          '<button data-testid="toggle-btn"></button>' +
          '<button data-testid="delete-btn" class="danger">删除</button>';
        const btn = actions.querySelector('[data-testid="toggle-btn"]');
        btn.textContent = item.status === "done" ? "标为待办" : "标为完成";
        btn.onclick = async () => {
          await fetch(`/api/tasks/${item.id}/toggle`, { method: "POST" });
          await loadTasks();
        };
        const delBtn = actions.querySelector('[data-testid="delete-btn"]');
        delBtn.onclick = async () => {
          await fetch(`/api/tasks/${item.id}/delete`, { method: "POST" });
          if (data.items.length === 1 && currentPage > 1) currentPage -= 1;
          await loadTasks();
        };
        li.appendChild(span);
        li.appendChild(actions);
        ul.appendChild(li);
      }
      const ind = document.getElementById("page-indicator");
      ind.textContent = `第 ${data.page} 页（共 ${data.total} 条）`;
      document.getElementById("prev-page").disabled = data.page <= 1;
      document.getElementById("next-page").disabled = data.page * data.page_size >= data.total;
    }

    document.getElementById("add-btn").onclick = async () => {
      const input = document.getElementById("task-input");
      const errBox = document.getElementById("error-box");
      errBox.textContent = "";
      const resp = await fetch("/api/tasks", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: input.value })
      });
      if (!resp.ok) {
        const err = await resp.json();
        errBox.textContent = err.error || "创建失败";
        return;
      }
      input.value = "";
      currentPage = 1;
      await loadTasks();
    };

    document.getElementById("filter-status").onchange = async (e) => {
      currentStatus = e.target.value;
      currentPage = 1;
      const url = new URL(location.href);
      if (currentStatus) url.searchParams.set("status", currentStatus);
      else url.searchParams.delete("status");
      history.replaceState(null, "", url);
      await loadTasks();
    };

    document.getElementById("prev-page").onclick = async () => {
      if (currentPage > 1) { currentPage -= 1; await loadTasks(); }
    };
    document.getElementById("next-page").onclick = async () => {
      currentPage += 1; await loadTasks();
    };

    loadTasks();
  </script>
</body>
</html>
"""


def create_server(host: str, port: int, db_path: str | Path) -> ThreadingHTTPServer:
    service = TaskService(db_path)
    started_at = time.monotonic()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, status: int, html: str) -> None:
            body = html.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/healthz":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "version": "0.1.0",
                        "uptime_seconds": max(0, int(time.monotonic() - started_at)),
                    },
                )
                return
            if parsed.path == "/":
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", "/tasks")
                self.end_headers()
                return
            if parsed.path == "/tasks":
                self._send_html(HTTPStatus.OK, INDEX_HTML)
                return
            if parsed.path == "/api/tasks":
                qs = parse_qs(parsed.query)
                status_filter = qs.get("status", [None])[0] or None
                try:
                    page = int(qs.get("page", ["1"])[0])
                    page_size = int(qs.get("page_size", ["5"])[0])
                    data = service.list_tasks(
                        status=status_filter, page=page, page_size=page_size
                    )
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                self._send_json(HTTPStatus.OK, data)
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not Found"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/api/tasks":
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(min(length, 8192))
                try:
                    payload = json.loads(raw.decode("utf-8") or "{}")
                    task = service.create_task(str(payload.get("title", "")))
                except (json.JSONDecodeError, ValueError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                self._send_json(HTTPStatus.CREATED, task.to_dict())
                return

            match = re.fullmatch(r"/api/tasks/(\d+)/toggle", parsed.path)
            if match:
                try:
                    task = service.toggle_task(int(match.group(1)))
                except KeyError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                    return
                self._send_json(HTTPStatus.OK, task.to_dict())
                return

            delete_match = re.fullmatch(r"/api/tasks/(\d+)/delete", parsed.path)
            if delete_match:
                task_id = int(delete_match.group(1))
                if not service.delete_task(task_id):
                    self._send_json(
                        HTTPStatus.NOT_FOUND, {"error": f"任务不存在: {task_id}"}
                    )
                    return
                self._send_json(HTTPStatus.OK, {"deleted": True, "id": task_id})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not Found"})

    return ThreadingHTTPServer((host, port), Handler)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Poteto Sandbox Web App")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db", default=os.environ.get("SANDBOX_DB", "sandbox_tasks.db"))
    args = parser.parse_args()
    server = create_server(args.host, args.port, args.db)
    print(f"Poteto Sandbox running at http://{args.host}:{args.port}/tasks")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
