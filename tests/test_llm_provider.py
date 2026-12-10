from __future__ import annotations

import json

import pytest

from tools import llm_provider


@pytest.fixture(autouse=True)
def reset_shared_quota_controller():
    llm_provider._quota_controller.reset()
    yield
    llm_provider._quota_controller.reset()


class _FakeResponse:
    status_code = 200
    is_error = False
    headers = {}

    def raise_for_status(self):
        return None

    def json(self):
        return {"choices": [{"message": {"content": '{"ok":true}'}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 9, "completion_tokens": 3}}


class _FakeAsyncClient:
    calls = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def post(self, url, *, headers, json):
        self.calls.append({"url": url, "headers": headers, "body": json, "timeout": self.kwargs["timeout"]})
        return _FakeResponse()


def test_openai_compatible_provider_uses_json_schema_and_secret_from_environment(monkeypatch):
    _FakeAsyncClient.calls.clear()
    monkeypatch.setattr(llm_provider.httpx, "AsyncClient", _FakeAsyncClient)
    monkeypatch.setenv("TEST_LLM_KEY", "never-log-this")
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    result = __import__("asyncio").run(llm_provider.ainvoke(
        "review", provider="openai-compatible", model_name="remote-model",
        base_url="https://llm.example/v1", api_key_env="TEST_LLM_KEY",
        timeout_seconds=17, max_output_tokens=45, json_schema=schema,
    ))
    request = _FakeAsyncClient.calls[0]
    assert result == '{"ok":true}'
    assert request["url"] == "https://llm.example/v1/chat/completions"
    assert request["headers"]["Authorization"] == "Bearer never-log-this"
    assert request["body"]["response_format"]["json_schema"]["schema"] == schema
    assert request["timeout"] == 17
    assert "never-log-this" not in json.dumps(request["body"])


def test_groq_gpt_oss_structured_requests_reserve_completion_budget(monkeypatch):
    _FakeAsyncClient.calls.clear()
    monkeypatch.setattr(llm_provider.httpx, "AsyncClient", _FakeAsyncClient)
    monkeypatch.setenv("TEST_LLM_KEY", "test")
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    __import__("asyncio").run(llm_provider.ainvoke(
        "review", provider="openai-compatible", model_name="openai/gpt-oss-120b",
        base_url="https://api.groq.com/openai/v1", api_key_env="TEST_LLM_KEY",
        max_output_tokens=300, json_schema=schema,
    ))
    assert _FakeAsyncClient.calls[0]["body"]["max_completion_tokens"] == 2048


def test_groq_reasoning_effort_is_applied_only_when_explicitly_configured(monkeypatch):
    _FakeAsyncClient.calls.clear()
    monkeypatch.setattr(llm_provider.httpx, "AsyncClient", _FakeAsyncClient)
    monkeypatch.setenv("TEST_LLM_KEY", "test")
    __import__("asyncio").run(llm_provider.ainvoke(
        "repair", provider="openai-compatible", model_name="openai/gpt-oss-120b",
        base_url="https://api.groq.com/openai/v1", api_key_env="TEST_LLM_KEY",
        max_output_tokens=512, reasoning_effort="low",
    ))
    body = _FakeAsyncClient.calls[0]["body"]
    assert body["max_completion_tokens"] == 512
    assert body["reasoning_effort"] == "low"


def test_groq_rate_limit_retries_after_header_and_records_provider_retry(monkeypatch):
    from tools.llm_usage import begin_capture, end_capture

    _FakeAsyncClient.calls.clear()
    responses = []
    class Limited(_FakeResponse):
        status_code = 429
        is_error = True
        headers = {"retry-after": "3.015", "x-ratelimit-reset-tokens": "4.2s"}
        def json(self):
            return {"error": {"message": "rate limit"}}
    responses.extend([Limited(), _FakeResponse()])
    class SequenceClient(_FakeAsyncClient):
        async def post(self, url, *, headers, json):
            self.calls.append({"url": url, "headers": headers, "body": json})
            return responses.pop(0)
    delays = []
    now = [100.0]
    monkeypatch.setattr(llm_provider.time, "monotonic", lambda: now[0])
    async def no_wait(delay, cancel_event=None):
        delays.append(delay)
        now[0] += delay
    monkeypatch.setattr(llm_provider.httpx, "AsyncClient", SequenceClient)
    monkeypatch.setattr(llm_provider, "_cancellable_wait", no_wait)
    monkeypatch.setenv("TEST_LLM_KEY", "test")
    monkeypatch.setenv("SMARTTEST_LLM_RATE_LIMIT_RETRIES", "2")
    metrics, token = begin_capture()
    try:
        result = __import__("asyncio").run(llm_provider.ainvoke(
            "generate", provider="openai-compatible", model_name="openai/gpt-oss-120b",
            base_url="https://api.groq.com/openai/v1", api_key_env="TEST_LLM_KEY", max_output_tokens=400,
        ))
    finally:
        end_capture(token)
    assert result == '{"ok":true}'
    assert len(SequenceClient.calls) == 2
    assert delays == [3.015]
    assert metrics["provider_retries"] == 1
    assert metrics["provider_retry_kinds"] == {"rate_limit": 1}
    assert metrics["finish_reason"] == "stop"


def test_groq_rate_limit_wait_is_cancellable(monkeypatch):
    import asyncio
    import threading

    event = threading.Event()
    original_sleep = asyncio.sleep
    async def cancelling_sleep(_delay):
        event.set()
        await original_sleep(0)
    monkeypatch.setattr(asyncio, "sleep", cancelling_sleep)
    with pytest.raises(InterruptedError, match="retry cancelled"):
        asyncio.run(llm_provider._cancellable_wait(5, event))


def test_shared_provider_quota_wait_is_proactive_and_separate_from_retries(monkeypatch):
    import asyncio
    from tools.llm_usage import begin_capture, end_capture

    now = [100.0]
    controller = llm_provider.SharedQuotaController()
    monkeypatch.setenv("SMARTTEST_LLM_TPM_LIMIT", "100")
    monkeypatch.delenv("SMARTTEST_LLM_RPM_LIMIT", raising=False)
    monkeypatch.setattr(llm_provider.time, "monotonic", lambda: now[0])
    first = asyncio.run(controller.reserve("https://api.groq.com/openai/v1", "model", 60))
    controller.finish(first, usage_tokens=70)
    waits = []

    async def advance(delay, _cancel=None):
        waits.append(delay)
        now[0] += delay

    monkeypatch.setattr(llm_provider, "_cancellable_wait", advance)
    metrics, token = begin_capture()
    try:
        second = asyncio.run(controller.reserve("https://api.groq.com/openai/v1", "model", 40))
    finally:
        end_capture(token)
    assert second
    assert waits == [60.0]
    assert metrics["provider_quota_waits"] == 1
    assert metrics["provider_quota_wait_seconds"] == 60.0
    assert metrics.get("provider_retries", 0) == 0


def test_shared_quota_wait_observes_cancellation(monkeypatch):
    import asyncio
    import threading

    controller = llm_provider.SharedQuotaController()
    monkeypatch.setenv("SMARTTEST_LLM_RPM_LIMIT", "1")
    monkeypatch.delenv("SMARTTEST_LLM_TPM_LIMIT", raising=False)
    first = asyncio.run(controller.reserve("https://api.groq.com/openai/v1", "model", 10))
    controller.finish(first, usage_tokens=10)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(InterruptedError, match="quota wait cancelled"):
        asyncio.run(controller.reserve("https://api.groq.com/openai/v1", "model", 10, cancel))


def test_cancelled_reservation_is_removed_before_any_provider_attempt(monkeypatch):
    import asyncio
    import threading
    controller = llm_provider.SharedQuotaController()
    event = threading.Event()
    event.set()
    with pytest.raises(InterruptedError, match="quota wait cancelled"):
        asyncio.run(controller.reserve("https://api.groq.com/openai/v1", "model", 25, event))
    assert not controller._windows


def test_cancellation_after_proactive_reservation_releases_slot(monkeypatch):
    import asyncio
    import threading
    event = threading.Event()
    controller = llm_provider._quota_controller
    original_reserve = controller.reserve
    async def reserve_then_cancel(*args, **kwargs):
        reservation = await original_reserve("https://api.groq.com/openai/v1", "model", 25)
        event.set()
        return reservation
    monkeypatch.setattr(llm_provider._quota_controller, "reserve", reserve_then_cancel)
    monkeypatch.setenv("TEST_LLM_KEY", "test")
    class NoNetwork(_FakeAsyncClient):
        async def post(self, *_args, **_kwargs):
            pytest.fail("Cancelled request must not reach the provider")
    monkeypatch.setattr(llm_provider.httpx, "AsyncClient", NoNetwork)
    with pytest.raises(InterruptedError, match="before provider attempt"):
        asyncio.run(llm_provider.ainvoke("cancel before send", provider="openai-compatible", model_name="model",
                                        base_url="https://api.groq.com/openai/v1", api_key_env="TEST_LLM_KEY", cancel_event=event))
    assert not controller._windows


def test_groq_rate_limit_retries_are_bounded_and_keep_retry_after_in_final_error(monkeypatch):
    from tools.llm_usage import begin_capture, end_capture

    class Limited(_FakeResponse):
        status_code = 429
        is_error = True
        headers = {"retry-after": "5"}
        def json(self):
            return {"error": {"message": "rate limit", "code": "rate_limit_exceeded"}}
    class LimitedClient(_FakeAsyncClient):
        calls = []
        async def post(self, url, *, headers, json):
            self.calls.append(url)
            return Limited()
    async def no_wait(_delay, _cancel=None):
        return None
    monkeypatch.setattr(llm_provider.httpx, "AsyncClient", LimitedClient)
    monkeypatch.setattr(llm_provider, "_cancellable_wait", no_wait)
    monkeypatch.setenv("TEST_LLM_KEY", "test")
    monkeypatch.setenv("SMARTTEST_LLM_RATE_LIMIT_RETRIES", "1")
    metrics, token = begin_capture()
    try:
        with pytest.raises(llm_provider.LLMProviderRequestError) as error:
            __import__("asyncio").run(llm_provider.ainvoke(
                "generate", provider="openai-compatible", model_name="openai/gpt-oss-120b",
                base_url="https://api.groq.com/openai/v1", api_key_env="TEST_LLM_KEY",
            ))
    finally:
        end_capture(token)
    assert len(LimitedClient.calls) == 2
    assert error.value.retry_after == 5
    assert error.value.category == "provider_rate_limit"
    assert error.value.phase == "llm_request"
    assert '"retry_after_seconds":5.0' in str(error.value)
    assert metrics["provider_retries"] == 1


def test_groq_daily_token_quota_is_surfaced_without_transient_retries(monkeypatch):
    class DailyLimit(_FakeResponse):
        status_code = 429
        is_error = True
        headers = {"retry-after": "86400"}
        def json(self):
            return {"error": {"message": "Rate limit reached on tokens per day (TPD): Limit 200000, Used 199000, Requested 2000. Please try again in 86400s.",
                              "type": "tokens", "code": "rate_limit_exceeded"}}
    class DailyLimitClient(_FakeAsyncClient):
        requests = 0
        async def post(self, *_args, **_kwargs):
            type(self).requests += 1
            return DailyLimit()
    monkeypatch.setattr(llm_provider.httpx, "AsyncClient", DailyLimitClient)
    monkeypatch.setenv("TEST_LLM_KEY", "test")
    monkeypatch.setenv("SMARTTEST_LLM_RATE_LIMIT_RETRIES", "4")
    with pytest.raises(llm_provider.LLMProviderRequestError) as error:
        __import__("asyncio").run(llm_provider.ainvoke(
            "review", provider="openai-compatible", model_name="openai/gpt-oss-120b",
            base_url="https://api.groq.com/openai/v1", api_key_env="TEST_LLM_KEY",
        ))
    assert DailyLimitClient.requests == 1
    assert error.value.category == "provider_quota_exhausted"
    assert error.value.quota_kind == "TPD"
    assert error.value.retryable is False
    assert error.value.retry_after == 86400
    assert llm_provider._retry_delay({}, "Please try again in 2h 30m") == 9000


def test_provider_http_errors_retain_sanitized_groq_error_body(monkeypatch):
    class BadResponse(_FakeResponse):
        status_code = 400
        is_error = True

        def json(self):
            return {"error": {"message": "Failed to validate JSON", "type": "invalid_request_error",
                              "code": "json_validate_failed", "failed_generation": ""}}

    class BadClient(_FakeAsyncClient):
        async def post(self, url, *, headers, json):
            return BadResponse()

    monkeypatch.setattr(llm_provider.httpx, "AsyncClient", BadClient)
    monkeypatch.setenv("TEST_LLM_KEY", "test")
    with pytest.raises(llm_provider.LLMProviderRequestError, match="json_validate_failed") as error:
        __import__("asyncio").run(llm_provider.ainvoke(
            "review", provider="openai-compatible", model_name="openai/gpt-oss-120b",
            base_url="https://api.groq.com/openai/v1", api_key_env="TEST_LLM_KEY",
            json_schema={"type": "object"},
        ))
    assert error.value.status_code == 400
    assert error.value.category == "provider_request"
    assert error.value.phase == "llm_request"
    assert error.value.failed_generation == ""
    assert '"code":"json_validate_failed"' in str(error.value)
    assert '"failed_generation":""' in str(error.value)


def test_missing_remote_api_key_fails_without_a_network_request(monkeypatch):
    _FakeAsyncClient.calls.clear()
    monkeypatch.setattr(llm_provider.httpx, "AsyncClient", _FakeAsyncClient)
    monkeypatch.delenv("TEST_LLM_KEY", raising=False)
    with pytest.raises(RuntimeError, match="No API credential"):
        __import__("asyncio").run(llm_provider.ainvoke(
            "review", provider="openai-compatible", model_name="remote-model",
            base_url="https://llm.example/v1", api_key_env="TEST_LLM_KEY",
        ))
    assert not _FakeAsyncClient.calls


def test_existing_text_and_structured_clients_share_provider_dispatch(monkeypatch):
    from tools import llm_client, ollama_json

    received = []

    async def fake_invoke(prompt, **kwargs):
        received.append((prompt, kwargs))
        return '{"ok":true}'

    monkeypatch.setattr(llm_client, "ainvoke", fake_invoke)
    monkeypatch.setattr(ollama_json, "ainvoke", fake_invoke)
    text = llm_client.ask_llm("text", provider="openai-compatible", model_name="remote", wall_timeout_seconds=2)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    structured = ollama_json.ask_llm_json("json", provider="openai-compatible", model_name="remote",
                                          wall_timeout_seconds=2, json_schema=schema)
    assert text == structured == '{"ok":true}'
    assert received[0][1]["provider"] == "openai-compatible"
    assert received[1][1]["json_schema"] == schema
