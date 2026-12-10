"""Capture per-call usage metadata without coupling agent code to LangChain."""
from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any

_CURRENT: ContextVar[dict[str, Any] | None] = ContextVar("smarttest_llm_usage", default=None)


def begin_capture() -> tuple[dict[str, Any], Token]:
    metrics: dict[str, Any] = {}
    return metrics, _CURRENT.set(metrics)


def capture_request_metadata(**values: Any) -> None:
    metrics = _CURRENT.get()
    if metrics is not None:
        metrics.update({key: value for key, value in values.items() if value is not None})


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


def capture_provider_retry(*, kind: str, delay_seconds: float, status_code: int | None = None) -> None:
    """Record transport retries separately from agentic repair calls."""
    metrics = _CURRENT.get()
    if metrics is None:
        return
    metrics["provider_retries"] = int(metrics.get("provider_retries", 0)) + 1
    metrics["provider_retry_wait_seconds"] = round(
        float(metrics.get("provider_retry_wait_seconds", 0.0)) + delay_seconds, 3
    )
    by_kind = metrics.setdefault("provider_retry_kinds", {})
    by_kind[kind] = int(by_kind.get(kind, 0)) + 1
    if status_code is not None:
        metrics["provider_retry_last_status"] = status_code


def capture_quota_wait(*, delay_seconds: float, reason: str = "proactive") -> None:
    """Record a shared quota reservation wait separately from provider retries."""
    metrics = _CURRENT.get()
    if metrics is None:
        return
    metrics["provider_quota_waits"] = int(metrics.get("provider_quota_waits", 0)) + 1
    metrics["provider_quota_wait_seconds"] = round(
        float(metrics.get("provider_quota_wait_seconds", 0.0)) + max(0.0, delay_seconds), 3
    )
    kinds = metrics.setdefault("provider_quota_wait_reasons", {})
    kinds[reason] = int(kinds.get(reason, 0)) + 1


def capture_provider_attempt(*, estimated_prompt_tokens: int, estimated_total_tokens: int) -> None:
    metrics = _CURRENT.get()
    if metrics is None:
        return
    metrics["provider_attempts"] = int(metrics.get("provider_attempts", 0)) + 1
    metrics["estimated_prompt_tokens"] = max(int(metrics.get("estimated_prompt_tokens", 0)), estimated_prompt_tokens)
    metrics["estimated_total_tokens"] = max(int(metrics.get("estimated_total_tokens", 0)), estimated_total_tokens)


def capture_finish_reason(reason: str | None) -> None:
    metrics = _CURRENT.get()
    if metrics is not None and reason:
        metrics["finish_reason"] = str(reason)[:80]
