"""Project detection and executable language adapter registry.

Inventory is language-neutral. A project is marked supported only when an
adapter is registered for its primary source language; detecting a framework
or a test file alone never implies that SmartTest-AI can execute it.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from adapters.base import ProjectAdapter, ProjectInfo, inspect_project


class AdapterRegistry:
    """Small registry for test runners, coverage tools and environments."""

    def __init__(self, adapters: Iterable[ProjectAdapter] = ()) -> None:
        self._adapters: dict[str, ProjectAdapter] = {}
        for adapter in adapters:
            self.register(adapter)

    def register(self, adapter: ProjectAdapter, *, replace: bool = False) -> None:
        key = adapter.adapter_id
        if not key or not key.strip():
            raise ValueError("An adapter must declare a non-empty adapter_id")
        if key in self._adapters and not replace:
            raise ValueError(f"Adapter {key!r} is already registered")
        self._adapters[key] = adapter

    def get(self, adapter_id: str | None) -> ProjectAdapter | None:
        return self._adapters.get(adapter_id or "")

    def select(self, info: ProjectInfo) -> ProjectAdapter | None:
        return next((adapter for adapter in self._adapters.values() if adapter.supports(info)), None)

    def list(self) -> list[dict[str, str | None]]:
        return [
            {"id": item.adapter_id, "language": item.language, "runner": item.test_runner,
             "coverage": item.coverage_tool, "environment": item.environment}
            for item in self._adapters.values()
        ]


from adapters.python import PythonAdapter

registry = AdapterRegistry([PythonAdapter()])


def register_adapter(adapter: ProjectAdapter, *, replace: bool = False) -> None:
    """Register a project adapter for future detections/workflow dispatch."""
    registry.register(adapter, replace=replace)


def get_adapter(adapter_id: str | None) -> ProjectAdapter | None:
    return registry.get(adapter_id)


def available_adapters() -> list[dict[str, str | None]]:
    return registry.list()


def detect_project(root: str | Path) -> ProjectInfo:
    """Inventory a project, then resolve support only through registered adapters."""
    info = inspect_project(root)
    adapter = registry.select(info)
    if adapter is None:
        language = info.primary_language or "unknown language"
        tool_hint = ", ".join(info.detected_test_tools) or "no test runner detected"
        info.supported = False
        info.adapter = None
        info.unsupported_reason = (
            f"No executable SmartTest-AI adapter is registered for {language}; "
            f"detected test tools: {tool_hint}. No tests were run."
        )
        return info
    info.adapter = adapter.adapter_id
    info.supported = bool(adapter.generic_workflow)
    info.unsupported_reason = None if info.supported else (
        f"Adapter {adapter.adapter_id!r} can inspect {info.primary_language}, but no compatible "
        "generic generation/validation workflow is registered. No tests were run."
    )
    return info


__all__ = [
    "AdapterRegistry", "ProjectAdapter", "ProjectInfo", "available_adapters",
    "detect_project", "get_adapter", "register_adapter",
]
