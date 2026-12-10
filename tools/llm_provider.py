"""Provider-neutral sync facade for Ollama and OpenAI-compatible chat APIs."""
from __future__ import annotations

import os
import re
import json
import asyncio
import email.utils
import time
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import httpx
from langchain_ollama import ChatOllama

from tools.llm_usage import (capture_finish_reason, capture_provider_retry,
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
        self.category = "provider_rate_limit" if status_code == 429 else "provider_request"
        self.phase = "llm_request"
        self.retryable = status_code == 429
        self.error_code = str(error.get("code") or "")[:120]
        self.error_type = str(error.get("type") or "")[:120]
        self.error_parameter = str(error.get("param") or "")[:120]
        self.error_message = str(error.get("message") or "")[:1200]
        self.failed_generation = str(error.get("failed_generation") or "")[:1200]
        self.retry_after = _retry_delay(headers or {}, self.error_message)
        self.error_body = {"message": self.error_message, "type": self.error_type,
                           "code": self.error_code, "param": self.error_parameter,
                           "failed_generation": self.failed_generation, "retry_after_seconds": self.retry_after}
        detail = json.dumps(self.error_body, ensure_ascii=False, separators=(",", ":"))
        super().__init__(f"LLM provider HTTP {status_code}: {detail}")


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
    value = headers.get("x-ratelimit-reset-tokens") if hasattr(headers, "get") else None
    if value:
        match = re.fullmatch(r"\s*(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?\s*", str(value))
        if match and (match.group(1) or match.group(2)):
            return int(match.group(1) or 0) * 60 + float(match.group(2) or 0)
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
    async with httpx.AsyncClient(timeout=timeout) as client:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("LLM request cancelled")
            try:
                response = await client.post(f"{base}/chat/completions", headers=headers, json=body)
            except httpx.TransportError as error:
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
                if response.status_code == 429 and rate_attempt < rate_retries:
                    advertised = request_error.retry_after
                    delay = min(max_wait, advertised if advertised is not None else min(2.0, .5 * (2 ** rate_attempt)))
                    rate_attempt += 1
                    capture_provider_retry(kind="rate_limit", delay_seconds=delay, status_code=429)
                    if status_callback:
                        status_callback({"status": "waiting_provider", "kind": "rate_limit", "retry": rate_attempt, "delay_seconds": delay, "detail": f"Quota fournisseur (HTTP 429); reprise dans {delay:.1f} s."})
                    await _cancellable_wait(delay, cancel_event)
                    continue
                raise request_error
            data = response.json()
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
