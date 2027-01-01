from __future__ import annotations

from pathlib import Path

from src.core.service import TaskService


def test_task_service_tmp_path_lifecycle(tmp_path: Path) -> None:
    db_path = tmp_path / "canary.db"
    svc = TaskService(db_path)

    assert db_path.exists()
    assert svc.list_tasks() == {"items": [], "total": 0, "page": 1, "page_size": 5}

    created = svc.create_task("灰度隔离闭环任务")
    assert created.id > 0
    assert created.title == "灰度隔离闭环任务"
    assert created.status == "todo"

    listed = svc.list_tasks()
    assert listed["total"] == 1
    assert listed["items"] == [created.to_dict()]

    assert svc.delete_task(created.id) is True
    assert svc.list_tasks() == {"items": [], "total": 0, "page": 1, "page_size": 5}


def test_task_service_delete_missing_and_repeated_is_idempotent(tmp_path: Path) -> None:
    svc = TaskService(tmp_path / "idempotent.db")

    assert svc.delete_task(0) is False
    assert svc.delete_task(-1) is False
    assert svc.delete_task(9999) is False

    kept = svc.create_task("保留任务")
    target = svc.create_task("待重复删除任务")

    assert svc.delete_task(target.id) is True
    assert svc.delete_task(target.id) is False
    assert svc.delete_task(target.id) is False

    remaining = svc.list_tasks()
    assert remaining["total"] == 1
    assert remaining["items"] == [kept.to_dict()]


def test_task_service_storage_isolation(tmp_path: Path) -> None:
    svc_a = TaskService(tmp_path / "worker_a.db")
    svc_b = TaskService(tmp_path / "worker_b.db")

    task_a = svc_a.create_task("实例 A 任务")
    assert svc_b.list_tasks()["total"] == 0
    assert svc_b.delete_task(task_a.id) is False

    assert svc_a.list_tasks()["items"] == [task_a.to_dict()]
    assert svc_a.delete_task(task_a.id) is True
    assert svc_a.list_tasks()["total"] == 0
