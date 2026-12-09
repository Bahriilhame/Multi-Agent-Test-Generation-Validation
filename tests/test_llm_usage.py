from types import SimpleNamespace

from tools.llm_usage import begin_capture, capture_response_usage, end_capture


def test_ollama_usage_metadata_is_captured_without_losing_partial_metrics():
    metrics, token = begin_capture()
    try:
        capture_response_usage(SimpleNamespace(
            usage_metadata={"input_tokens": 120, "output_tokens": 30},
            response_metadata={"prompt_eval_duration": 2_000_000_000, "eval_duration": 1_500_000_000,
                               "load_duration": 100_000_000, "total_duration": 4_000_000_000},
        ))
    finally:
        end_capture(token)
    assert metrics == {
        "prompt_tokens": 120, "output_tokens": 30, "prompt_eval_duration_ns": 2_000_000_000,
        "generation_duration_ns": 1_500_000_000, "load_duration_ns": 100_000_000,
        "total_duration_ns": 4_000_000_000,
    }


def test_usage_capture_is_isolated_per_agent_context():
    first, first_token = begin_capture()
    try:
        capture_response_usage(SimpleNamespace(usage_metadata={"input_tokens": 10}, response_metadata={}))
    finally:
        end_capture(first_token)
    second, second_token = begin_capture()
    try:
        capture_response_usage(SimpleNamespace(usage_metadata={"output_tokens": 2}, response_metadata={}))
    finally:
        end_capture(second_token)
    assert first == {"prompt_tokens": 10}
    assert second == {"output_tokens": 2}
