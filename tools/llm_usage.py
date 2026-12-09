"""Capture per-call usage metadata without coupling agent code to LangChain."""
from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any

_CURRENT: ContextVar[dict[str, Any] | None] = ContextVar("smarttest_llm_usage", default=None)


def begin_capture() -> tuple[dict[str, Any], Token]:
    metrics: dict[str, Any] = {}
    return metrics, _CURRENT.set(metrics)


def end_capture(token: Token) -> None:
    _CURRENT.reset(token)


def capture_response_usage(response: Any) -> None:
    metrics = _CURRENT.get()
    if metrics is None:
        return
    usage = getattr(response, "usage_metadata", None) or {}
    metadata = getattr(response, "response_metadata", None) or {}
    pairs = {
        "prompt_tokens": usage.get("input_tokens", metadata.get("prompt_eval_count")),
        "output_tokens": usage.get("output_tokens", metadata.get("eval_count")),
        "prompt_eval_duration_ns": metadata.get("prompt_eval_duration"),
        "generation_duration_ns": metadata.get("eval_duration"),
        "load_duration_ns": metadata.get("load_duration"),
        "total_duration_ns": metadata.get("total_duration"),
    }
    metrics.update({key: value for key, value in pairs.items() if isinstance(value, (int, float))})
