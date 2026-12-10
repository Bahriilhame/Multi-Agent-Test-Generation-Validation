import os
import asyncio
import logging
import httpx
from dotenv import load_dotenv
from langchain_ollama import ChatOllama
from tools.llm_provider import ainvoke

load_dotenv()

MODEL_NAME = os.getenv(
    "OLLAMA_MODEL",
    "qwen2.5-coder:7b"
)

BASE_URL = os.getenv(
    "OLLAMA_BASE_URL",
    "http://localhost:11434"
)
REQUEST_TIMEOUT_SECONDS = float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "600"))
RETRY_TIMEOUT_SECONDS = float(os.getenv("OLLAMA_RETRY_TIMEOUT_SECONDS", "600"))
MAX_RETRIES = int(os.getenv("OLLAMA_MAX_RETRIES", "0"))
MAX_OUTPUT_TOKENS = int(os.getenv("OLLAMA_NUM_PREDICT", "512"))
NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "4096"))
KEEP_ALIVE = os.getenv("OLLAMA_KEEP_ALIVE", "30m")
# This machine's measured sweet spot is its four physical CPU cores; override per host if needed.
NUM_THREAD = int(os.getenv("OLLAMA_NUM_THREAD", "4"))
logger = logging.getLogger(__name__)


def ollama_runtime_options(*, num_ctx: int | None = None, num_thread: int | None = None, keep_alive: str | None = None, top_p: float | None = None) -> dict[str, int | float | str]:
    """Return one shared set of resource options for every Ollama agent."""
    selected_threads = NUM_THREAD if num_thread is None else int(num_thread)
    options: dict[str, int | str] = {
        "num_ctx": NUM_CTX if num_ctx is None else int(num_ctx),
        "keep_alive": KEEP_ALIVE if keep_alive is None else str(keep_alive),
    }
    if selected_threads > 0:
        options["num_thread"] = selected_threads
    if top_p is not None:
        options["top_p"] = float(top_p)
    return options


def get_llm(timeout_seconds: float | None = None, max_output_tokens: int | None = None, *, model_name: str | None = None, num_ctx: int | None = None, num_thread: int | None = None, keep_alive: str | None = None):
    """Initialise le modèle IA local avec Ollama."""

    request_timeout = timeout_seconds or REQUEST_TIMEOUT_SECONDS
    return ChatOllama(
        model=model_name or MODEL_NAME,
        base_url=BASE_URL,
        temperature=0,
        num_predict=max_output_tokens or MAX_OUTPUT_TOKENS,
        **ollama_runtime_options(num_ctx=num_ctx, num_thread=num_thread, keep_alive=keep_alive),
        client_kwargs={"timeout": request_timeout},
        async_client_kwargs={"timeout": request_timeout},
    )


def ask_llm(
    prompt: str,
    *,
    timeout_seconds: float | None = None,
    max_retries: int | None = None,
    wall_timeout_seconds: float | None = None,
    max_output_tokens: int | None = None,
    model_name: str | None = None,
    num_ctx: int | None = None,
    num_thread: int | None = None,
    keep_alive: str | None = None,
    provider: str | None = None,
    base_url: str | None = None,
    api_key_env: str | None = None,
    api_key_ref: str | None = None,
    temperature: float | None = None,
    top_p: float | None = None,
    provider_status_callback=None,
    reasoning_effort: str | None = None,
    cancel_event=None,
) -> str:
    """Envoie un prompt au modèle et retourne sa réponse."""

    if wall_timeout_seconds is not None:
        async def invoke_with_deadline() -> str:
            return await asyncio.wait_for(ainvoke(
                prompt, provider=provider, model_name=model_name, base_url=base_url,
                api_key_env=api_key_env, api_key_ref=api_key_ref, temperature=temperature,
                top_p=top_p, timeout_seconds=timeout_seconds, max_output_tokens=max_output_tokens,
                num_ctx=num_ctx, num_thread=num_thread, keep_alive=keep_alive,
                provider_status_callback=provider_status_callback,
                reasoning_effort=reasoning_effort,
                cancel_event=cancel_event,
            ), timeout=wall_timeout_seconds)

        try:
            return asyncio.run(invoke_with_deadline())
        except asyncio.TimeoutError as error:
            raise TimeoutError(
                f"L'appel LLM a dépassé la limite totale de {wall_timeout_seconds:g} secondes."
            ) from error

    first_timeout = REQUEST_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    retry_count = MAX_RETRIES if max_retries is None else max_retries
    timeouts = [first_timeout]
    timeouts.extend([RETRY_TIMEOUT_SECONDS] * retry_count)
    last_error = None

    for attempt, timeout_seconds in enumerate(timeouts, start=1):
        try:
            return asyncio.run(ainvoke(prompt, provider=provider, model_name=model_name, base_url=base_url,
                api_key_env=api_key_env, api_key_ref=api_key_ref, temperature=temperature, top_p=top_p,
                timeout_seconds=timeout_seconds, max_output_tokens=max_output_tokens,
                num_ctx=num_ctx, num_thread=num_thread, keep_alive=keep_alive,
                provider_status_callback=provider_status_callback, reasoning_effort=reasoning_effort,
                cancel_event=cancel_event))
        except httpx.ReadTimeout as error:
            last_error = error
            logger.warning(
                "Timeout LLM à la tentative %s/%s après %s s (%s)",
                attempt, len(timeouts), timeout_seconds, model_name or MODEL_NAME,
            )
            if attempt == len(timeouts):
                break
        except Exception:
            logger.exception("Échec de l'appel LLM (%s)", model_name or MODEL_NAME)
            raise

    raise TimeoutError(
        f"Le fournisseur LLM n'a pas répondu après {len(timeouts)} tentative(s). "
        f"Dernier délai : {timeouts[-1]} secondes. Vérifie le serveur, "
        "le modèle chargé et la mémoire disponible."
    ) from last_error
