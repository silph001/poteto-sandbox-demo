from __future__ import annotations

import ast
import dataclasses
import json
import sys
from pathlib import Path

import pytest

from src.core.models import VALID_STATUSES, Task


def test_task_model_fields_defaults_and_frozen() -> None:
    assert VALID_STATUSES == ("todo", "done")
    assert dataclasses.is_dataclass(Task)

    fields = dataclasses.fields(Task)
    assert [f.name for f in fields] == ["id", "title", "status"]
    assert all(
        f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING
        for f in fields
    )

    with pytest.raises(TypeError):
        Task(id=1, title="缺少状态")

    positional = Task(1, "示例任务", "todo")
    keyword = Task(id=1, title="示例任务", status="todo")
    assert positional == keyword

    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(keyword, "status", "done")


@pytest.mark.parametrize("status", ["todo", "done"])
def test_task_model_serialization_roundtrip(status: str) -> None:
    task = Task(id=7, title="兼容性验证", status=status)
    payload = task.to_dict()

    assert type(payload) is dict
    assert list(payload.keys()) == ["id", "title", "status"]
    assert payload == {"id": 7, "title": "兼容性验证", "status": status}
    assert type(payload["id"]) is int
    assert type(payload["title"]) is str
    assert type(payload["status"]) is str
    assert dataclasses.asdict(task) == payload

    decoded = json.loads(json.dumps(payload))
    assert decoded == payload
    assert Task(**decoded) == task


def test_task_model_zero_external_dependencies() -> None:
    models_path = Path(__file__).resolve().parent.parent / "src" / "core" / "models.py"
    tree = ast.parse(models_path.read_text("utf-8"), filename=str(models_path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in sys.stdlib_module_names
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            assert node.module is not None
            assert node.module.split(".")[0] in sys.stdlib_module_names


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("todo", False),
        ("done", True),
        ("pending", False),
        ("", False),
    ],
)
def test_task_is_completed_strict_bool_and_readonly(status: str, expected: bool) -> None:
    assert callable(getattr(Task, "is_completed", None))
    task = Task(id=42, title="只读状态检查", status=status)
    before_dict = task.to_dict()
    before_asdict = dataclasses.asdict(task)
    before_attrs = dict(task.__dict__) if hasattr(task, "__dict__") else None

    result = task.is_completed()

    assert type(result) is bool
    assert result is expected
    assert task.to_dict() == before_dict
    assert dataclasses.asdict(task) == before_asdict
    if before_attrs is not None:
        assert dict(task.__dict__) == before_attrs
