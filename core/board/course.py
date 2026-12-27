"""The curriculum task a board belongs to, from its key ("<curriculum>/<topic>/<task or problem>"): what the tutor has to know about it, and
where a verdict on the work goes. The rules of the tasks themselves are in core/curriculum/tasks.py."""

from __future__ import annotations

from typing import Any

from core.curriculum import tasks
from core.curriculum.schema import TASKS


class Course:
    def __init__(self, curriculum: Any) -> None:
        self.curriculum = curriculum

    @staticmethod
    def task(key: Any) -> tasks.ActiveTask | None:
        """The same reading of a key as `taskOf` in ui/board_core.js. None: a board of its own, or one of a match."""
        parts = key.split("/") if isinstance(key, str) else []
        if len(parts) != 3 or not all(parts) or parts[0].startswith("match"):
            return None
        kind = parts[2] if parts[2] in TASKS else "problem_set"
        return tasks.ActiveTask(parts[0], parts[1], kind, "", problem_id="" if parts[2] in TASKS else parts[2])

    def info(self, task: tasks.ActiveTask) -> dict[str, Any] | None:
        return self.curriculum.task_info(task.curriculum_id, task.topic_id, task.kind, task.problem_id)

    def held(self, task: tasks.ActiveTask) -> bool:
        return task.kind == "problem_set" and self.curriculum.held(task.curriculum_id, task.topic_id, task.problem_id)

    def open(self, task: tasks.ActiveTask) -> tuple[int, dict[str, Any]]:
        return self.curriculum.open_task(task.curriculum_id, task.topic_id, {"task_kind": task.kind, **({"problem_id": task.problem_id} if task.problem_id else {})})

    def judged(self, task: tasks.ActiveTask, verdict: tasks.Verdict, notes: str = "") -> None:
        self.curriculum.judged(task, verdict, notes)
