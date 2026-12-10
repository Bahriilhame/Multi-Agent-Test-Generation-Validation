"""Per-agent provider and prompt configuration with backward-compatible defaults."""
from __future__ import annotations

import os
import re
from urllib.parse import urlsplit
from pathlib import Path
from typing import Any

from tools import llm_client


def _env_name(role: str, field: str) -> str:
    role_name = role.upper().replace("-", "_")
    return f"SMARTTEST_AGENT_{role_name}_{field.upper()}"


def agent_profile(role: str, state: dict[str, Any] | None = None) -> dict[str, Any]:
    """Resolve a role profile from run state, role-specific env, then global defaults."""
    state = state or {}
    supplied = (state.get("agent_profiles") or {}).get(role, {})
    env = lambda field: os.getenv(_env_name(role, field))
    token_default = {
        "analyst": int(state.get("analyst_tokens", 400)),
        "analyst_repair": int(state.get("analyst_repair_tokens", 250)),
        "generator": int(state.get("max_generation_tokens", 600)),
        "generator_repair": int(state.get("max_repair_tokens", 350)),
        "critic": int(state.get("critic_tokens", 280)),
        "critic_json_repair": int(state.get("critic_repair_tokens", 250)),
    }.get(role, 350)
    if os.getenv("SMARTTEST_LLM_MAX_OUTPUT_TOKENS"):
        token_default = int(os.environ["SMARTTEST_LLM_MAX_OUTPUT_TOKENS"])
    defaults = {
        "provider": os.getenv("SMARTTEST_LLM_PROVIDER", "ollama"),
        "base_url": os.getenv("SMARTTEST_LLM_BASE_URL", llm_client.BASE_URL),
        "api_key_env": os.getenv("SMARTTEST_LLM_API_KEY_ENV", "OPENAI_API_KEY"),
        "api_key_ref": os.getenv("SMARTTEST_LLM_API_KEY_REF"),
        "temperature": float(os.getenv("SMARTTEST_LLM_TEMPERATURE", "0")),
        "top_p": float(os.getenv("SMARTTEST_LLM_TOP_P")) if os.getenv("SMARTTEST_LLM_TOP_P") else None,
        "model": llm_client.MODEL_NAME,
        "timeout_seconds": state.get("llm_timeout_seconds", int(os.getenv("SMARTTEST_LLM_TIMEOUT_SECONDS", "180"))),
        "num_ctx": llm_client.NUM_CTX,
        "num_thread": llm_client.NUM_THREAD,
        "keep_alive": llm_client.KEEP_ALIVE,
        "reasoning_effort": None,
        "max_output_tokens": token_default,
        "max_prompt_chars": 12_000,
        "source_chars": 2_200,
        "task_chars": 1_200,
        "tests_chars": 3_000,
        "execution_chars": 2_500,
        "intelligence_chars": 1_000,
        "history_chars": 600,
        "prompt_suffix": "",
        "prompt_file": None,
    }
    profile = defaults | {key: value for key, value in supplied.items() if value is not None}
    for key in ("provider", "base_url", "api_key_env", "model", "timeout_seconds", "num_ctx", "num_thread", "keep_alive", "max_output_tokens", "max_prompt_chars", "source_chars", "task_chars", "tests_chars", "execution_chars", "intelligence_chars", "history_chars", "prompt_file", "reasoning_effort"):
        value = env(key)
        if value is not None:
            profile[key] = value
    suffix = env("prompt_suffix")
    if suffix is not None:
        profile["prompt_suffix"] = suffix
    for key in ("timeout_seconds", "num_ctx", "num_thread", "max_output_tokens", "max_prompt_chars", "source_chars", "task_chars", "tests_chars", "execution_chars", "intelligence_chars", "history_chars"):
        profile[key] = int(profile[key])
    profile["model"] = str(profile["model"])
    if profile.get("reasoning_effort") is not None:
        profile["reasoning_effort"] = str(profile["reasoning_effort"]).lower()
        if profile["reasoning_effort"] not in {"low", "medium", "high"}:
            raise ValueError(f"Invalid reasoning_effort for {role}")
    profile["provider"] = str(profile["provider"]).lower()
    if profile["provider"] not in {"ollama", "openai-compatible"}:
        raise ValueError(f"Unsupported LLM provider for {role}: {profile['provider']}")
    profile["base_url"] = str(profile["base_url"])
    profile["api_key_env"] = str(profile["api_key_env"])
    if profile.get("api_key_ref") is not None:
        profile["api_key_ref"] = str(profile["api_key_ref"])
    profile["temperature"] = float(profile["temperature"])
    if profile.get("top_p") is not None:
        profile["top_p"] = float(profile["top_p"])
        if not 0 < profile["top_p"] <= 1:
            raise ValueError(f"Invalid top_p for {role}")
    if not 0 <= profile["temperature"] <= 2:
        raise ValueError(f"Invalid temperature for {role}")
    endpoint = urlsplit(profile["base_url"])
    if endpoint.scheme not in {"http", "https"} or not endpoint.hostname or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
        raise ValueError(f"Invalid or credential-bearing base_url for {role}")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", profile["api_key_env"]):
        raise ValueError(f"Invalid api_key_env reference for {role}")
    if profile.get("api_key_ref") is not None and not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", profile["api_key_ref"]):
        raise ValueError(f"Invalid api_key_ref for {role}")
    profile["keep_alive"] = str(profile["keep_alive"])
    return profile


def configure_prompt(prompt: str, role: str, profile: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Apply optional prompt additions and bounded context without dropping the instructions."""
    custom_file = profile.get("prompt_file")
    addition = str(profile.get("prompt_suffix") or "")
    if custom_file:
        addition += "\n\n" + Path(str(custom_file)).expanduser().read_text(encoding="utf-8")
    if addition:
        prompt += f"\n\nROLE-SPECIFIC INSTRUCTIONS ({role}):\n{addition.strip()}\n"
    max_chars = max(1_000, int(profile.get("max_prompt_chars", 12_000)))
    metadata = {"configured_prompt_chars": len(prompt), "prompt_truncated": False, "prompt_chars_removed": 0}
    if len(prompt) > max_chars:
        # Retain both the role contract at the beginning and required JSON/output
        # constraints at the end; remove only the middle context block.
        removed = len(prompt) - max_chars
        notice = f"\n[Context compacté par profil agent : {removed} caractères retirés]\n"
        available = max(0, max_chars - len(notice))
        removed = len(prompt) - available
        notice = f"\n[Context compacté par profil agent : {removed} caractères retirés]\n"
        available = max(0, max_chars - len(notice))
        head = available * 2 // 3
        tail = available - head
        prompt = prompt[:head] + notice + (prompt[-tail:] if tail else "")
        metadata.update({"prompt_truncated": True, "prompt_chars_removed": removed})
    return prompt, metadata
