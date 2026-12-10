"""Provider-neutral sync facade for Ollama and OpenAI-compatible chat APIs."""
from __future__ import annotations

import os
import re
import json
import asyncio
import email.utils
import time
import threading
import uuid
from collections import deque
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import httpx
from langchain_ollama import ChatOllama

from tools.llm_usage import (capture_finish_reason, capture_provider_attempt,
                             capture_provider_retry, capture_quota_wait,
                             capture_request_metadata, capture_response_usage)


class ProviderText(str):
    """Text completion with provider termination metadata while remaining str-compatible."""

    def __new__(cls, value: str, finish_reason: str | None = None):
        instance = super().__new__(cls, value)
        instance.finish_reason = finish_reason
        return instance


class LLMProviderRequestError(RuntimeError):
    """HTTP failure with the provider's sanitized machine-readable error."""

    def __init__(self, status_code: int, error: dict[str, Any], *, headers: Any = None):
        self.status_code = status_code
        self.quota_kind = self._quota_kind(error)
        # A daily allowance cannot become available during a bounded per-request
        # retry loop. Surface it as a suspension so orchestrators can checkpoint
        # the experiment and resume it explicitly after reset.
        self.category = ("provider_quota_exhausted" if status_code == 429 and self.quota_kind == "TPD"
                         else "provider_rate_limit" if status_code == 429 else "provider_request")
        self.phase = "llm_request"
        self.retryable = status_code == 429 and self.quota_kind != "TPD"
        self.error_code = str(error.get("code") or "")[:120]
        self.error_type = str(error.get("type") or "")[:120]
        self.error_parameter = str(error.get("param") or "")[:120]
        self.error_message = str(error.get("message") or "")[:1200]
        self.failed_generation = str(error.get("failed_generation") or "")[:1200]
        self.retry_after = _retry_delay(headers or {}, self.error_message)
        self.error_body = {"message": self.error_message, "type": self.error_type,
                           "code": self.error_code, "param": self.error_parameter,
                           "failed_generation": self.failed_generation, "retry_after_seconds": self.retry_after,
                           "quota_kind": self.quota_kind}
        detail = json.dumps(self.error_body, ensure_ascii=False, separators=(",", ":"))
        super().__init__(f"LLM provider HTTP {status_code}: {detail}")

    @staticmethod
    def _quota_kind(error: dict[str, Any]) -> str | None:
        message = " ".join(str(error.get(key) or "") for key in ("message", "type", "code")).lower()
        if re.search(r"\b(tokens?\s*per\s*day|daily\s+tokens?|token\s+daily|tpd)\b", message):
            return "TPD"
        if re.search(r"\b(tokens?\s*per\s*minute|tpm)\b", message):
            return "TPM"
        if re.search(r"\b(requests?\s*per\s*minute|rpm)\b", message):
            return "RPM"
        return "unknown" if "rate_limit" in message or "quota" in message else None


class LLMProviderNetworkError(RuntimeError):
    category = "provider_network"
    phase = "llm_request"
    retryable = True


def _retry_delay(headers: Any, message: str = "") -> float | None:
    """Parse Retry-After (seconds/date), then Groq's token-window reset header."""
    value = headers.get("retry-after") if hasattr(headers, "get") else None
    if value:
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            try:
                return max(0.0, email.utils.parsedate_to_datetime(str(value)).timestamp() - time.time())
            except (TypeError, ValueError, OverflowError):
                pass
    for reset_header in ("x-ratelimit-reset-tokens", "x-ratelimit-reset-requests"):
        value = headers.get(reset_header) if hasattr(headers, "get") else None
        if value:
            match = re.fullmatch(r"\s*(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?\s*", str(value))
            if match and (match.group(1) or match.group(2)):
                return int(match.group(1) or 0) * 60 + float(match.group(2) or 0)
    match = re.search(r"try again in\s+((?:\d+(?:\.\d+)?\s*[hms]\s*)+)", message, re.IGNORECASE)
    if match:
        units = {"h": 3600, "m": 60, "s": 1}
        return sum(float(amount) * units[unit.lower()]
                   for amount, unit in re.findall(r"(\d+(?:\.\d+)?)\s*([hms])", match.group(1), re.IGNORECASE))
    match = re.search(r"try again in\s+(\d+(?:\.\d+)?)\s*s", message, re.IGNORECASE)
    return float(match.group(1)) if match else None


async def _cancellable_wait(delay: float, cancel_event: Any = None) -> None:
    deadline = asyncio.get_running_loop().time() + delay
    while True:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("LLM provider retry cancelled")
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return
        await asyncio.sleep(min(.1, remaining))


class SharedQuotaController:
    """Process-wide rolling RPM/TPM reservations shared by every call path."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._windows: dict[str, deque[dict[str, Any]]] = {}
        self._limits: dict[str, dict[str, int | float | None]] = {}
        self._blocked_until: dict[str, float] = {}

    @staticmethod
    def _key(endpoint: str, model: str) -> str:
        parsed = urlsplit(endpoint)
        return f"{(parsed.hostname or endpoint).lower()}::{model}"

    @staticmethod
    def _positive_limit(value: Any) -> int | None:
        try:
            parsed = int(value)
            return parsed if parsed > 0 else None
        except (TypeError, ValueError):
            return None

    def _prune(self, key: str, now: float) -> deque[dict[str, Any]]:
        entries = self._windows.setdefault(key, deque())
        while entries and now - entries[0]["at"] >= 60:
            entries.popleft()
        return entries

    async def reserve(self, endpoint: str, model: str, estimated_tokens: int,
                      cancel_event: Any = None, status_callback: Any = None) -> str:
        key = self._key(endpoint, model)
        env_tpm = self._positive_limit(os.getenv("SMARTTEST_LLM_TPM_LIMIT"))
        env_rpm = self._positive_limit(os.getenv("SMARTTEST_LLM_RPM_LIMIT"))
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("LLM quota wait cancelled")
            now = time.monotonic()
            with self._lock:
                entries = self._prune(key, now)
                learned = self._limits.setdefault(key, {"tpm": None, "rpm": None, "blocked_until": 0.0})
                tpm = env_tpm or learned.get("tpm")
                rpm = env_rpm or learned.get("rpm")
                used_tokens = sum(int(item.get("tokens", 0)) for item in entries)
                wait_until = max(self._blocked_until.get(key, 0.0), float(learned.get("blocked_until") or 0.0))
                reserved_tokens = min(estimated_tokens, int(tpm)) if tpm else estimated_tokens
                if tpm and used_tokens + reserved_tokens > int(tpm) and entries:
                    wait_until = max(wait_until, entries[0]["at"] + 60.0)
                if rpm and len(entries) + 1 > int(rpm) and entries:
                    wait_until = max(wait_until, entries[0]["at"] + 60.0)
                if wait_until <= now or not entries and ((tpm and estimated_tokens > int(tpm)) or (rpm and int(rpm) < 1)):
                    reservation = {"id": uuid.uuid4().hex, "at": now,
                                   "tokens": min(estimated_tokens, int(tpm)) if tpm else estimated_tokens}
                    entries.append(reservation)
                    return f"{key}::{reservation['id']}"
                delay = max(0.05, wait_until - now)
            capture_quota_wait(delay_seconds=delay)
            if status_callback:
                status_callback({"status": "waiting_provider", "kind": "quota_preflight", "delay_seconds": delay,
                                 "detail": f"Régulation proactive partagée {key}: attente estimée {delay:.1f} s avant requête."})
            await _cancellable_wait(delay, cancel_event)

    def finish(self, reservation_id: str, *, usage_tokens: int | None = None,
               headers: Any = None, retry_after: float | None = None) -> None:
        key, _, rid = reservation_id.rpartition("::")
        now = time.monotonic()
        with self._lock:
            entries = self._prune(key, now)
            entry = next((item for item in entries if item["id"] == rid), None)
            if entry is not None and usage_tokens is not None:
                entry["tokens"] = max(0, int(usage_tokens))
            if headers is not None:
                limits = self._limits.setdefault(key, {"tpm": None, "rpm": None, "blocked_until": 0.0})
                for field, header in (("tpm", "x-ratelimit-limit-tokens"), ("rpm", "x-ratelimit-limit-requests")):
                    limit = self._positive_limit(headers.get(header) if hasattr(headers, "get") else None)
                    if limit:
                        limits[field] = limit
                remaining = self._positive_limit(headers.get("x-ratelimit-remaining-tokens") if hasattr(headers, "get") else None)
                remaining_requests = self._positive_limit(headers.get("x-ratelimit-remaining-requests") if hasattr(headers, "get") else None)
                reset = _retry_delay(headers or {}) if headers is not None else None
                if reset and ((remaining is not None and remaining == 0) or (remaining_requests is not None and remaining_requests == 0)):
                    limits["blocked_until"] = now + min(60.0, reset)
            if retry_after is not None:
                until = now + max(0.0, min(60.0, retry_after))
                self._blocked_until[key] = max(self._blocked_until.get(key, 0.0), until)

    def release(self, reservation_id: str) -> None:
        """Drop a reservation when cancellation occurs before sending a request."""
        key, _, rid = reservation_id.rpartition("::")
        with self._lock:
            entries = self._windows.get(key)
            if entries is not None:
                remaining = deque(item for item in entries if item["id"] != rid)
                if remaining:
                    self._windows[key] = remaining
                else:
                    self._windows.pop(key, None)

    def reset(self) -> None:
        """Clear in-memory windows; intended for isolated tests only."""
        with self._lock:
            self._windows.clear(); self._limits.clear(); self._blocked_until.clear()


_quota_controller = SharedQuotaController()


def resolve_config(*, provider: str | None = None, model_name: str | None = None,
                   base_url: str | None = None, api_key_env: str | None = None,
                   api_key_ref: str | None = None, temperature: float | None = None,
                   top_p: float | None = None, timeout_seconds: float | None = None,
                   max_output_tokens: int | None = None, num_ctx: int | None = None,
                   num_thread: int | None = None, keep_alive: str | None = None,
                   reasoning_effort: str | None = None) -> dict[str, Any]:
    selected_provider = (provider or os.getenv("SMARTTEST_LLM_PROVIDER") or "ollama").strip().lower()
    if selected_provider not in {"ollama", "openai-compatible"}:
        raise ValueError(f"Unsupported LLM provider: {selected_provider}")
    endpoint = (base_url or os.getenv("SMARTTEST_LLM_BASE_URL") or os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")).rstrip("/")
    parsed_endpoint = urlsplit(endpoint)
    if (parsed_endpoint.scheme not in {"http", "https"} or not parsed_endpoint.hostname
            or parsed_endpoint.username or parsed_endpoint.password or parsed_endpoint.query or parsed_endpoint.fragment):
        raise ValueError("LLM base_url must be an HTTP(S) endpoint without embedded credentials or query parameters")
    key_env = api_key_env or os.getenv("SMARTTEST_LLM_API_KEY_ENV", "OPENAI_API_KEY")
    key_ref = api_key_ref or os.getenv("SMARTTEST_LLM_API_KEY_REF")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", key_env):
        raise ValueError("LLM API key environment reference is invalid")
    if key_ref and not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", key_ref):
        raise ValueError("LLM secure credential reference is invalid")
    return {
        "provider": selected_provider,
        "model": model_name or os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b"),
        "base_url": endpoint,
        "api_key_env": key_env,
        "api_key_ref": key_ref,
        "temperature": float(os.getenv("SMARTTEST_LLM_TEMPERATURE", "0")) if temperature is None else float(temperature),
        "top_p": top_p,
        "timeout_seconds": float(timeout_seconds or os.getenv("OLLAMA_TIMEOUT_SECONDS", "600")),
        "max_output_tokens": int(max_output_tokens or os.getenv("OLLAMA_NUM_PREDICT", "512")),
        "num_ctx": num_ctx,
        "num_thread": num_thread,
        "keep_alive": keep_alive,
        "reasoning_effort": reasoning_effort,
    }


def _api_key(config: dict[str, Any]) -> str:
    name = config.get("api_key_env")
    key = os.getenv(str(name)) if name else None
    if not key and config.get("api_key_ref"):
        try:
            import keyring
            key = keyring.get_password("SmartTest-AI", str(config["api_key_ref"]))
        except Exception as error:  # pragma: no cover - OS credential backend specific
            raise RuntimeError("Secure credential store is unavailable; configure a secure keyring or API-key environment variable.") from error
    if not key:
        raise RuntimeError(f"No API credential is configured for provider {config['provider']}; save it in Desktop Settings or set {name}.")
    return key


async def ainvoke(prompt: str, *, json_schema: dict[str, Any] | None = None,
                  cancel_event: Any = None, **options: Any) -> str:
    status_callback = options.pop("provider_status_callback", None)
    rate_retries = max(0, min(5, int(os.getenv("SMARTTEST_LLM_RATE_LIMIT_RETRIES", "2"))))
    network_retries = max(0, min(3, int(os.getenv("SMARTTEST_LLM_NETWORK_RETRIES", "1"))))
    max_wait = max(0.0, min(60.0, float(os.getenv("SMARTTEST_LLM_MAX_RETRY_WAIT_SECONDS", "20"))))
    options.pop("structured_json", None)
    config = resolve_config(**options)
    timeout = config["timeout_seconds"]
    if config["provider"] == "ollama":
        from tools.llm_client import ollama_runtime_options
        ollama_options = ollama_runtime_options(num_ctx=config.get("num_ctx"), num_thread=config.get("num_thread"), keep_alive=config.get("keep_alive"), top_p=config.get("top_p"))
        llm_options = dict(
            model=config["model"], base_url=config["base_url"], temperature=config["temperature"],
            num_predict=config["max_output_tokens"],
            **ollama_options,
            client_kwargs={"timeout": timeout}, async_client_kwargs={"timeout": timeout},
        )
        if json_schema or options.get("structured_json"):
            llm_options["format"] = json_schema or "json"
        llm = ChatOllama(**llm_options)
        response = await llm.ainvoke(prompt)
        capture_response_usage(response)
        reason = (getattr(response, "response_metadata", None) or {}).get("done_reason")
        capture_finish_reason(reason)
        return ProviderText(str(response.content), reason)

    if cancel_event and cancel_event.is_set():
        raise InterruptedError("LLM request cancelled")
    base = config["base_url"].rstrip("/")
    if not base.endswith("/v1"):
        base += "/v1"
    body: dict[str, Any] = {
        "model": config["model"], "messages": [{"role": "user", "content": prompt}],
        "temperature": config["temperature"],
    }
    groq_endpoint = urlsplit(config["base_url"]).hostname == "api.groq.com"
    body["max_completion_tokens" if groq_endpoint else "max_tokens"] = config["max_output_tokens"]
    if (groq_endpoint and config.get("reasoning_effort")
            and config["model"].startswith(("openai/gpt-oss-", "qwen/qwen3"))):
        body["reasoning_effort"] = config["reasoning_effort"]
    effective_output_tokens = config["max_output_tokens"]
    groq_gpt_oss = urlsplit(config["base_url"]).hostname == "api.groq.com" and config["model"].startswith("openai/gpt-oss-")
    if groq_gpt_oss and json_schema:
        # GPT-OSS spends completion tokens on its reasoning channel as well as
        # the JSON body. Replaying the archived 12k-character Critic prompt
        # produced truncated JSON at 1024 tokens and a complete answer at 2048;
        # Groq reports truncation as json_validate_failed. Keep this provider
        # floor local to structured GPT-OSS calls; semantic validation is unchanged.
        effective_output_tokens = max(effective_output_tokens, 2048)
        body["max_completion_tokens"] = effective_output_tokens
    capture_request_metadata(requested_output_tokens=config["max_output_tokens"],
                             effective_output_tokens=effective_output_tokens,
                             structured_output=bool(json_schema), provider=config["provider"], model=config["model"],
                             reasoning_effort=body.get("reasoning_effort"))
    if config.get("top_p") is not None:
        body["top_p"] = config["top_p"]
    if json_schema:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "smarttest_response", "strict": True, "schema": json_schema}}
    headers = {"Authorization": f"Bearer {_api_key(config)}"}
    rate_attempt = network_attempt = 0
    prompt_estimate = max(1, (len(prompt) + 3) // 4 + 24)
    completion_estimate = min(effective_output_tokens, max(64, int(prompt_estimate * 0.35)))
    estimated_total = prompt_estimate + completion_estimate
    capture_request_metadata(estimated_prompt_tokens=prompt_estimate, estimated_total_tokens=estimated_total,
                             tpm_limit=_quota_controller._positive_limit(os.getenv("SMARTTEST_LLM_TPM_LIMIT")),
                             rpm_limit=_quota_controller._positive_limit(os.getenv("SMARTTEST_LLM_RPM_LIMIT")))
    async with httpx.AsyncClient(timeout=timeout) as client:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("LLM request cancelled")
            reservation_id = await _quota_controller.reserve(config["base_url"], config["model"], estimated_total,
                                                               cancel_event, status_callback)
            if cancel_event is not None and cancel_event.is_set():
                _quota_controller.release(reservation_id)
                raise InterruptedError("LLM request cancelled before provider attempt")
            capture_provider_attempt(estimated_prompt_tokens=prompt_estimate, estimated_total_tokens=estimated_total)
            try:
                response = await client.post(f"{base}/chat/completions", headers=headers, json=body)
            except httpx.TransportError as error:
                _quota_controller.finish(reservation_id)
                if network_attempt >= network_retries:
                    raise LLMProviderNetworkError(
                        f"LLM provider network request failed after {network_attempt + 1} attempt(s): {type(error).__name__}: {error}"
                    ) from error
                delay = min(max_wait, min(4.0, 0.5 * (2 ** network_attempt)))
                network_attempt += 1
                capture_provider_retry(kind="network", delay_seconds=delay)
                if status_callback:
                    status_callback({"status": "waiting_provider", "kind": "network", "retry": network_attempt, "delay_seconds": delay, "detail": f"Erreur réseau temporaire ({type(error).__name__}); nouvelle tentative."})
                await _cancellable_wait(delay, cancel_event)
                continue
            if response.is_error:
                try:
                    error = response.json().get("error", {})
                except (ValueError, AttributeError):
                    error = {"message": response.text[:1200]}
                if not isinstance(error, dict):
                    error = {"message": str(error)}
                request_error = LLMProviderRequestError(response.status_code, error, headers=getattr(response, "headers", {}))
                _quota_controller.finish(reservation_id, headers=getattr(response, "headers", {}),
                                         retry_after=request_error.retry_after if response.status_code == 429 else None)
                if response.status_code == 429 and request_error.quota_kind != "TPD" and rate_attempt < rate_retries:
                    advertised = request_error.retry_after
                    if advertised is not None and advertised > max_wait:
                        # Do not violate Retry-After to satisfy the local retry budget.
                        raise request_error
                    delay = min(max_wait, advertised if advertised is not None else min(2.0, .5 * (2 ** rate_attempt)))
                    rate_attempt += 1
                    capture_provider_retry(kind="rate_limit", delay_seconds=delay, status_code=429)
                    if status_callback:
                        status_callback({"status": "waiting_provider", "kind": "rate_limit", "retry": rate_attempt, "delay_seconds": delay, "detail": f"Quota fournisseur (HTTP 429); reprise dans {delay:.1f} s."})
                    await _cancellable_wait(delay, cancel_event)
                    continue
                raise request_error
            data = response.json()
            usage = data.get("usage") or {}
            used = usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0)
            _quota_controller.finish(reservation_id, usage_tokens=used if used else None,
                                     headers=getattr(response, "headers", {}))
            break
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError("OpenAI-compatible endpoint returned no chat completion content") from error
    usage = data.get("usage") or {}
    choice = data.get("choices", [{}])[0]
    finish_reason = choice.get("finish_reason")
    capture_response_usage(SimpleNamespace(
        usage_metadata={"input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens")},
        response_metadata={"finish_reason": finish_reason},
    ))
    capture_finish_reason(finish_reason)
    if not isinstance(content, str):
        raise ValueError("OpenAI-compatible endpoint returned non-text content")
    if finish_reason == "length":
        capture_request_metadata(response_truncated=True)
    return ProviderText(content, finish_reason)
