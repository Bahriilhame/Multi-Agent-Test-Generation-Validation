"""Ollama client helper for structured JSON-only critic responses."""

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
from tools.llm_usage import capture_response_usage


def get_json_llm(timeout_seconds: float | None = None, max_output_tokens: int | None = None, model_name: str | None = None):
    timeout = timeout_seconds or REQUEST_TIMEOUT_SECONDS
    return ChatOllama(
        model=model_name or MODEL_NAME,
        base_url=BASE_URL,
        temperature=0,
        num_predict=max_output_tokens or MAX_OUTPUT_TOKENS,
        format="json",
        **ollama_runtime_options(),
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
) -> str:
    async def invoke() -> str:
        llm = get_json_llm(timeout_seconds, max_output_tokens, model_name)
        task = asyncio.create_task(llm.ainvoke(prompt))
        deadline = asyncio.get_running_loop().time() + wall_timeout_seconds
        while not task.done():
            if cancel_event and cancel_event.is_set():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise InterruptedError("Ollama review cancelled")
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise TimeoutError
            await asyncio.wait({task}, timeout=min(.2, remaining))
        response = task.result()
        capture_response_usage(response)
        return response.content

    try:
        return asyncio.run(invoke())
    except TimeoutError as error:
        raise TimeoutError(f"Ollama JSON review exceeded {wall_timeout_seconds:g} seconds.") from error
