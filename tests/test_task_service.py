from __future__ import annotations

from pathlib import Path

import pytest

from src.core.service import TaskService


def test_create_and_list_tasks(tmp_path: Path) -> None:
    svc = TaskService(tmp_path / "tasks.db")
    t1 = svc.create_task("学习土豆倒金字塔")
    t2 = svc.create_task("配置单向门守卫")

    assert t1.status == "todo"
    assert t2.id > t1.id

    page1 = svc.list_tasks(page=1, page_size=5)
    assert page1["total"] == 2
    items = page1["items"]
    assert isinstance(items, list)
    assert items[0]["title"] == "配置单向门守卫"


def test_reject_empty_title(tmp_path: Path) -> None:
    svc = TaskService(tmp_path / "tasks.db")
    with pytest.raises(ValueError, match="不能为空"):
        svc.create_task("   ")


def test_strip_title_and_max_length_100(tmp_path: Path) -> None:
    svc = TaskService(tmp_path / "tasks.db")
    created = svc.create_task("  清理首尾空格 \t\n")
    assert created.title == "清理首尾空格"
    items = svc.list_tasks()["items"]
    assert isinstance(items, list)
    assert items[0]["title"] == "清理首尾空格"

    exact = svc.create_task("  " + "a" * 100 + "  ")
    assert exact.title == "a" * 100
    assert len(exact.title) == 100

    with pytest.raises(ValueError, match="100"):
        svc.create_task("  " + "a" * 101 + "  ")


def test_toggle_and_filter_tasks(tmp_path: Path) -> None:
    svc = TaskService(tmp_path / "tasks.db")
    t1 = svc.create_task("任务 A")
    svc.create_task("任务 B")

    toggled = svc.toggle_task(t1.id)
    assert toggled.status == "done"

    done_list = svc.list_tasks(status="done")
    assert done_list["total"] == 1
    todo_list = svc.list_tasks(status="todo")
    assert todo_list["total"] == 1


def test_pagination(tmp_path: Path) -> None:
    svc = TaskService(tmp_path / "tasks.db")
    for idx in range(7):
        svc.create_task(f"任务 {idx}")

    p1 = svc.list_tasks(page=1, page_size=5)
    p2 = svc.list_tasks(page=2, page_size=5)
    items1 = p1["items"]
    items2 = p2["items"]
    assert isinstance(items1, list) and len(items1) == 5
    assert isinstance(items2, list) and len(items2) == 2


def test_delete_task_success_and_missing(tmp_path: Path) -> None:
    svc = TaskService(tmp_path / "tasks.db")
    task = svc.create_task("待删除任务")

    assert svc.delete_task(task.id) is True
    assert svc.list_tasks()["total"] == 0
    assert svc.delete_task(task.id) is False


def test_empty_db_and_toggle_round_trip(tmp_path: Path) -> None:
    svc = TaskService(tmp_path / "tasks.db")
    empty = svc.list_tasks()
    assert empty["total"] == 0
    assert empty["items"] == []

    task = svc.create_task("往返切换任务")
    assert task.status == "todo"

    first_toggle = svc.toggle_task(task.id)
    assert first_toggle.status == "done"
    assert svc.list_tasks(status="done")["total"] == 1

    second_toggle = svc.toggle_task(task.id)
    assert second_toggle.status == "todo"
    assert svc.list_tasks(status="todo")["total"] == 1
