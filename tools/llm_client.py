import os
import asyncio
import logging
import httpx
from dotenv import load_dotenv
from langchain_ollama import ChatOllama
from tools.llm_usage import capture_response_usage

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


def ollama_runtime_options() -> dict[str, int | str]:
    """Return one shared set of resource options for every Ollama agent."""
    options: dict[str, int | str] = {"num_ctx": NUM_CTX, "keep_alive": KEEP_ALIVE}
    if NUM_THREAD > 0:
        options["num_thread"] = NUM_THREAD
    return options


def get_llm(timeout_seconds: float | None = None, max_output_tokens: int | None = None):
    """Initialise le modèle IA local avec Ollama."""

    request_timeout = timeout_seconds or REQUEST_TIMEOUT_SECONDS
    return ChatOllama(
        model=MODEL_NAME,
        base_url=BASE_URL,
        temperature=0,
        num_predict=max_output_tokens or MAX_OUTPUT_TOKENS,
        **ollama_runtime_options(),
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
) -> str:
    """Envoie un prompt au modèle et retourne sa réponse."""

    if wall_timeout_seconds is not None:
        async def invoke_with_deadline() -> str:
            llm = get_llm(timeout_seconds=timeout_seconds, max_output_tokens=max_output_tokens)
            response = await asyncio.wait_for(llm.ainvoke(prompt), timeout=wall_timeout_seconds)
            capture_response_usage(response)
            return response.content

        try:
            return asyncio.run(invoke_with_deadline())
        except asyncio.TimeoutError as error:
            raise TimeoutError(
                f"L'appel Ollama a dépassé la limite totale de {wall_timeout_seconds:g} secondes."
            ) from error

    first_timeout = REQUEST_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    retry_count = MAX_RETRIES if max_retries is None else max_retries
    timeouts = [first_timeout]
    timeouts.extend([RETRY_TIMEOUT_SECONDS] * retry_count)
    last_error = None

    for attempt, timeout_seconds in enumerate(timeouts, start=1):
        llm = get_llm(timeout_seconds=timeout_seconds)
        try:
            response = llm.invoke(prompt)
            capture_response_usage(response)
            return response.content
        except httpx.ReadTimeout as error:
            last_error = error
            logger.warning(
                "Timeout Ollama à la tentative %s/%s après %s s (%s)",
                attempt, len(timeouts), timeout_seconds, MODEL_NAME,
            )
            if attempt == len(timeouts):
                break
        except Exception:
            logger.exception("Échec de l'appel Ollama (%s, %s)", MODEL_NAME, BASE_URL)
            raise

    raise TimeoutError(
        f"Ollama n'a pas répondu après {len(timeouts)} tentative(s). "
        f"Dernier délai : {timeouts[-1]} secondes. Vérifie le serveur, "
        "le modèle chargé et la mémoire disponible."
    ) from last_error
