"""Application rules for task creation and retrieval."""

from collections.abc import Callable
from typing import Any

from repository import TaskRepository


class ValidationError(ValueError):
    """Raised when a task does not satisfy the API contract."""


class TaskService:
    def __init__(self, repository_provider: Callable[[], TaskRepository]) -> None:
        self.repository_provider = repository_provider

    def create(self, title: Any) -> dict[str, Any]:
        if not isinstance(title, str) or not title.strip():
            raise ValidationError("title must be a non-empty string")
        normalized = title.strip()
        if len(normalized) > 120:
            raise ValidationError("title must contain at most 120 characters")
        return self.repository_provider().create(normalized)

    def list_all(self) -> list[dict[str, Any]]:
        return self.repository_provider().list_all()
