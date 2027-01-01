from __future__ import annotations

from dataclasses import dataclass

VALID_STATUSES = ("todo", "done")


@dataclass(frozen=True)
class Task:
    id: int
    title: str
    status: str

    def is_completed(self) -> bool:
        return self.status == "done"

    def is_pending(self) -> bool:
        return self.status == "todo"

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status,
        }
