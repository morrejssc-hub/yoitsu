import os
from unittest.mock import patch

from palimpsest.config import LLMConfig
from palimpsest.runtime.llm import LLMResponse, UnifiedLLMGateway


class _GatewayStub:
    def emit(self, event):
        return None


def test_budget_remaining_reports_all_dimensions():
    llm = UnifiedLLMGateway(
        LLMConfig(
            model="gpt-4o-mini",
            max_iterations=5,
            max_total_input_tokens=100,
            max_total_output_tokens=60,
            max_total_cost=1.0,
        ),
        _GatewayStub(),
    )
    llm.total_iterations = 2
    llm.total_input_tokens = 30
    llm.total_output_tokens = 10
    llm.total_cost = 0.25

    remaining = llm.budget_remaining()

    assert remaining["iterations"]["remaining"] == 3
    assert remaining["input_tokens"]["remaining"] == 70
    assert remaining["output_tokens"]["remaining"] == 50
    assert remaining["cost"]["remaining"] == 0.75


def test_budget_exhausted_uses_first_exhausted_dimension():
    llm = UnifiedLLMGateway(
        LLMConfig(
            model="gpt-4o-mini",
            max_iterations=2,
            max_total_input_tokens=100,
            max_total_output_tokens=60,
            max_total_cost=1.0,
        ),
        _GatewayStub(),
    )
    llm.total_iterations = 2
    llm.total_input_tokens = 100

    assert llm.budget_exhausted() == "input_tokens"


def test_budget_cost_limit_is_disabled_for_unknown_pricing():
    llm = UnifiedLLMGateway(
        LLMConfig(model="unknown-model", max_total_cost=0.1),
        _GatewayStub(),
    )

    remaining = llm.budget_remaining()

    assert remaining["cost"]["limited"] is True
    assert llm.cost_tracking_state() == "degraded"
    assert llm.total_cost == 0.0
    assert llm.budget_exhausted() is None


def test_record_usage_accumulates_tokens_and_cost():
    llm = UnifiedLLMGateway(
        LLMConfig(model="gpt-4o-mini"),
        _GatewayStub(),
    )

    llm._record_usage(
        LLMResponse(
            text="done",
            tool_calls=[],
            finish_reason="stop",
            input_tokens=2000,
            output_tokens=500,
            raw_message={},
        )
    )

    assert llm.total_iterations == 1
    assert llm.total_input_tokens == 2000
    assert llm.total_output_tokens == 500
    assert llm.total_cost > 0


def test_mock_fallback_respects_configured_api_key_env(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("CUSTOM_OPENAI_KEY", "present")

    llm = UnifiedLLMGateway(
        LLMConfig(model="gpt-4o-mini", api_key_env="CUSTOM_OPENAI_KEY"),
        _GatewayStub(),
    )

    assert llm._mock_gateway is None


def test_degraded_cost_tracking_warns_at_initialization():
    with patch("palimpsest.runtime.llm.logger.warning") as warning:
        llm = UnifiedLLMGateway(
            LLMConfig(model="unknown-model", max_total_cost=0.5),
            _GatewayStub(),
        )

    assert llm.cost_tracking_degraded() is True
    warning.assert_any_call(
        "Cost budget configured for model 'unknown-model', but pricing is unknown; token-cost tracking is degraded"
    )


def test_hard_iteration_ceiling_is_independent_backstop():
    llm = UnifiedLLMGateway(
        LLMConfig(
            model="gpt-4o-mini",
            max_iterations=50,
            max_iterations_hard=3,
            max_total_cost=10.0,
        ),
        _GatewayStub(),
    )
    llm.total_iterations = 3

    assert llm.budget_exhausted() == "max_iterations_hard"


def test_credit_gate_max_total_cost_triggers_cost_exhausted():
    """credit = amount (§2.1): the dollar-denominated max_total_cost IS the credit gate.

    With endgame_reserve_fraction=0.0 (disabled), budget_exhausted() returns 'cost'
    exactly at max_total_cost and None below it. When endgame is enabled (default),
    budget_exhausted() returns 'endgame' at the reserve line (see
    test_endgame_llm_budget_exhausted_near_reserve_line for that path).

    WRC / iteration-denominated conserved credit was rejected 2026-07-01 (architecture §7).
    """
    llm = UnifiedLLMGateway(
        LLMConfig(model="gpt-4o-mini", max_total_cost=0.5, endgame_reserve_fraction=0.0),
        _GatewayStub(),
    )
    llm.total_cost = 0.49
    assert llm.budget_exhausted() is None
    llm.total_cost = 0.50
    assert llm.budget_exhausted() == "cost"


def test_credit_gate_cost_checked_before_hard_backstop():
    """When cost (credit gate) and hard backstop are both exhausted, cost is reported first."""
    llm = UnifiedLLMGateway(
        LLMConfig(model="gpt-4o-mini", max_total_cost=0.1, max_iterations_hard=3),
        _GatewayStub(),
    )
    llm.total_cost = 0.1
    llm.total_iterations = 3

    assert llm.budget_exhausted() == "cost"


def test_credit_gate_unset_falls_back_to_hard_backstop():
    """When max_total_cost is 0 (unset), the hard backstop still fires."""
    llm = UnifiedLLMGateway(
        LLMConfig(model="gpt-4o-mini", max_total_cost=0, max_iterations_hard=3),
        _GatewayStub(),
    )
    llm.total_iterations = 3

    assert llm.budget_exhausted() == "max_iterations_hard"


def test_credit_gate_predictive_fires_before_crossing():
    """Debt ① (enforcement slack, m3-probe arc): the gate projects the next call
    at the last call's cost and fires when that projection would cross the line,
    so the final call cannot land a whole call's cost (measured 4–9.5% of B per
    round) past it. Overshoot is bounded by the call-to-call growth increment."""
    llm = UnifiedLLMGateway(
        LLMConfig(model="gpt-4o-mini", max_total_cost=0.5, endgame_reserve_fraction=0.0),
        _GatewayStub(),
    )
    llm.total_cost = 0.45
    llm._last_call_cost = 0.04
    assert llm.budget_exhausted() is None  # projected 0.49 < 0.50
    llm._last_call_cost = 0.06
    assert llm.budget_exhausted() == "cost"  # projected 0.51 >= 0.50


def test_endgame_reserve_line_is_predictive_too():
    """The endgame line uses the same projection, so the reserve keeps room for
    the endgame call instead of being eaten by the crossing call."""
    llm = UnifiedLLMGateway(
        LLMConfig(model="gpt-4o-mini", max_total_cost=1.0, endgame_reserve_fraction=0.1),
        _GatewayStub(),
    )
    llm.total_cost = 0.87
    llm._last_call_cost = 0.02
    assert llm.budget_exhausted() is None  # projected 0.89 < 0.90
    llm._last_call_cost = 0.05
    assert llm.budget_exhausted() == "endgame"  # projected 0.92 >= 0.90


def test_record_usage_updates_last_call_cost_predictor():
    llm = UnifiedLLMGateway(
        LLMConfig(model="gpt-4o-mini"),
        _GatewayStub(),
    )
    llm._record_usage(
        LLMResponse(
            text="a",
            tool_calls=[],
            finish_reason="stop",
            input_tokens=1_000_000,
            output_tokens=0,
            raw_message={},
        )
    )
    # gpt-4o-mini input $0.15/M -> the predictor holds the last call's cost
    assert abs(llm._last_call_cost - 0.15) < 1e-9
    llm._record_usage(
        LLMResponse(
            text="b",
            tool_calls=[],
            finish_reason="stop",
            input_tokens=2_000_000,
            output_tokens=0,
            raw_message={},
        )
    )
    assert abs(llm._last_call_cost - 0.30) < 1e-9  # replaced, not accumulated


class _CapturingGateway:
    def __init__(self):
        self.events = []

    def emit(self, event):
        self.events.append(event)


def test_llm_request_carries_gauge_audit_fields():
    """agent.llm.request must record the gauge reading (fuel-gauge audit trail)."""
    gw = _CapturingGateway()
    with patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=False):
        llm = UnifiedLLMGateway(
            LLMConfig(model="gpt-4o-mini", max_total_cost=0.5),
            gw,
        )
        llm.total_cost = 0.123456
        llm.call([{"role": "user", "content": "hi"}], [])

    requests = [e for e in gw.events if e.event_type == "agent.llm.request"]
    assert requests, "no llm.request emitted"
    assert requests[0].gauge_spent_cost == 0.123456
    assert requests[0].gauge_budget_cost == 0.5


def test_llm_request_gauge_negative_when_cost_tracking_off():
    gw = _CapturingGateway()
    with patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=False):
        llm = UnifiedLLMGateway(
            LLMConfig(model="gpt-4o-mini", max_total_cost=0),
            gw,
        )
        llm.call([{"role": "user", "content": "hi"}], [])

    requests = [e for e in gw.events if e.event_type == "agent.llm.request"]
    assert requests
    assert requests[0].gauge_spent_cost == -1.0
    assert requests[0].gauge_budget_cost == -1.0
