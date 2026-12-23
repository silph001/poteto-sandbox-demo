from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from src.core.models import VALID_STATUSES, Task


class TaskService:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'todo'
                )
                """
            )
            conn.commit()

    def create_task(self, title: str) -> Task:
        cleaned = title.strip()
        if not cleaned:
            raise ValueError("任务标题不能为空")
        if len(cleaned) > 100:
            raise ValueError("任务标题不能超过 100 字")
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO tasks (title, status) VALUES (?, 'todo')",
                (cleaned,),
            )
            conn.commit()
            task_id = int(cur.lastrowid or 0)
        return Task(id=task_id, title=cleaned, status="todo")

    def list_tasks(
        self,
        status: str | None = None,
        page: int = 1,
        page_size: int = 5,
    ) -> dict[str, object]:
        if status and status not in VALID_STATUSES:
            raise ValueError(f"非法状态: {status}")
        safe_page = max(1, page)
        safe_size = max(1, min(page_size, 50))
        offset = (safe_page - 1) * safe_size

        with self._connect() as conn:
            if status:
                total_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM tasks WHERE status = ?",
                    (status,),
                ).fetchone()
                rows = conn.execute(
                    "SELECT id, title, status FROM tasks WHERE status = ? "
                    "ORDER BY id DESC LIMIT ? OFFSET ?",
                    (status, safe_size, offset),
                ).fetchall()
            else:
                total_row = conn.execute("SELECT COUNT(*) AS cnt FROM tasks").fetchone()
                rows = conn.execute(
                    "SELECT id, title, status FROM tasks ORDER BY id DESC LIMIT ? OFFSET ?",
                    (safe_size, offset),
                ).fetchall()

        total = int(total_row["cnt"]) if total_row else 0
        items = [
            Task(id=int(r["id"]), title=str(r["title"]), status=str(r["status"])).to_dict()
            for r in rows
        ]
        return {
            "items": items,
            "total": total,
            "page": safe_page,
            "page_size": safe_size,
        }

    def toggle_task(self, task_id: int) -> Task:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, title, status FROM tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"任务不存在: {task_id}")
            next_status = "done" if row["status"] == "todo" else "todo"
            conn.execute(
                "UPDATE tasks SET status = ? WHERE id = ?",
                (next_status, task_id),
            )
            conn.commit()
            return Task(id=int(row["id"]), title=str(row["title"]), status=next_status)

    def delete_task(self, task_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            conn.commit()
            return cur.rowcount > 0
