"""Structured JSON client entry point; the provider facade selects the backend."""

import asyncio
from threading import Event

from langchain_ollama import ChatOllama

from tools.llm_client import (
    BASE_URL,
    MAX_OUTPUT_TOKENS,
    MODEL_NAME,
    REQUEST_TIMEOUT_SECONDS,
    ollama_runtime_options,
)
from tools.llm_provider import ainvoke


def get_json_llm(timeout_seconds: float | None = None, max_output_tokens: int | None = None, model_name: str | None = None, *, num_ctx: int | None = None, num_thread: int | None = None, keep_alive: str | None = None, json_schema: dict | None = None):
    timeout = timeout_seconds or REQUEST_TIMEOUT_SECONDS
    return ChatOllama(
        model=model_name or MODEL_NAME,
        base_url=BASE_URL,
        temperature=0,
        num_predict=max_output_tokens or MAX_OUTPUT_TOKENS,
        format=json_schema or "json",
        **ollama_runtime_options(num_ctx=num_ctx, num_thread=num_thread, keep_alive=keep_alive),
        client_kwargs={"timeout": timeout},
        async_client_kwargs={"timeout": timeout},
    )


def ask_llm_json(
    prompt: str,
    *,
    timeout_seconds: float = REQUEST_TIMEOUT_SECONDS,
    wall_timeout_seconds: float = REQUEST_TIMEOUT_SECONDS,
    max_output_tokens: int = 350,
    model_name: str | None = None,
    cancel_event: Event | None = None,
    num_ctx: int | None = None,
    num_thread: int | None = None,
    keep_alive: str | None = None,
    json_schema: dict | None = None,
    provider: str | None = None,
    base_url: str | None = None,
    api_key_env: str | None = None,
    api_key_ref: str | None = None,
    temperature: float | None = None,
    top_p: float | None = None,
    provider_status_callback=None,
    reasoning_effort: str | None = None,
) -> str:
    async def invoke() -> str:
        task = asyncio.create_task(ainvoke(
            prompt, provider=provider, model_name=model_name, base_url=base_url,
            api_key_env=api_key_env, api_key_ref=api_key_ref, temperature=temperature,
            top_p=top_p, timeout_seconds=timeout_seconds, max_output_tokens=max_output_tokens,
            num_ctx=num_ctx, num_thread=num_thread, keep_alive=keep_alive,
            json_schema=json_schema, structured_json=True,
            provider_status_callback=provider_status_callback,
            reasoning_effort=reasoning_effort,
        ))
        deadline = asyncio.get_running_loop().time() + wall_timeout_seconds
        while not task.done():
            if cancel_event and cancel_event.is_set():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise InterruptedError("LLM review cancelled")
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise TimeoutError
            await asyncio.wait({task}, timeout=min(.2, remaining))
        return task.result()

    try:
        return asyncio.run(invoke())
    except TimeoutError as error:
        raise TimeoutError(f"LLM JSON review exceeded {wall_timeout_seconds:g} seconds.") from error
