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


@pytest.mark.parametrize(
    "status,expected", [(None, [5, 4, 3, 2, 1]), ("todo", [5, 3, 1]), ("done", [4, 2])]
)
def test_filtered_pagination_totals_and_order(
    tmp_path: Path, status: str | None, expected: list[int]
) -> None:
    svc = TaskService(tmp_path / "tasks.db")
    for idx in range(5):
        task = svc.create_task(str(idx))
        if task.id in (2, 4):
            svc.toggle_task(task.id)
    for page in (1, 2, 4):
        result = svc.list_tasks(status=status, page=page, page_size=2)
        assert result["total"] == len(expected)
        assert result["page"] == page
        assert result["page_size"] == 2
        assert [item["id"] for item in result["items"]] == expected[(page - 1) * 2:page * 2]
