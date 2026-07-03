"""Cache-split observability (real-wallet accounting, mechanism-neutral).

The in-experiment currency is deterministic total-input × table price
(cache-independent by design — same trace costs the same regardless of
provider cache state). The provider's context-cache split is recorded for
OBSERVABILITY only, so exact real-wallet spend can be computed post-hoc:

    real ≈ hit×$0.0028/M + miss×$0.14/M + out×$0.28/M   (deepseek-v4-flash)

Measured 2026-07-03: resent prefix hits 2304/2419 (95%); multi-iteration agent
loops therefore cost ~4-5× less in real money than the accounted figure.
"""

from types import SimpleNamespace

from palimpsest.runtime.llm import LLMResponse
from yoitsu_contracts.events import LLMResponseData


def test_llm_response_cache_fields_default_zero():
    r = LLMResponse(
        text="x", tool_calls=[], finish_reason="stop",
        input_tokens=10, output_tokens=5, raw_message={},
    )
    assert r.cache_hit_tokens == 0 and r.cache_miss_tokens == 0


def test_llm_response_data_event_carries_cache_split():
    ev = LLMResponseData(
        model="deepseek-v4-flash", finish_reason="stop",
        input_tokens=2419, output_tokens=10, duration_ms=100,
        cache_hit_tokens=2304, cache_miss_tokens=115,
    )
    d = ev.model_dump()
    assert d["cache_hit_tokens"] == 2304
    assert d["cache_miss_tokens"] == 115


def test_llm_response_data_backward_compatible_without_split():
    # Old events (no split fields) must still validate — fields default to 0.
    ev = LLMResponseData(
        model="m", finish_reason="stop",
        input_tokens=1, output_tokens=1, duration_ms=1,
    )
    assert ev.cache_hit_tokens == 0 and ev.cache_miss_tokens == 0


def test_openai_usage_extraction_shape():
    """The extraction contract: getattr on prompt_cache_{hit,miss}_tokens,
    tolerant of providers that omit them (None → 0)."""
    usage = SimpleNamespace(
        prompt_tokens=2419, completion_tokens=10,
        prompt_cache_hit_tokens=2304, prompt_cache_miss_tokens=115,
    )
    assert (getattr(usage, "prompt_cache_hit_tokens", 0) or 0) == 2304
    usage_no_split = SimpleNamespace(prompt_tokens=5, completion_tokens=1)
    assert (getattr(usage_no_split, "prompt_cache_hit_tokens", 0) or 0) == 0
