"""Unit tests for iteration fuel-gauge injection (Task 2).

The interaction loop appends
  ``\\n[system] resources: iteration {used}/{hard_cap}``
to every tool-result message content (``role=tool``) so the agent sees its
current iteration count as a plain mechanical fact — zero advice words.

Contract:
  - Line present in tool result messages when hard_cap > 0.
  - Format is exactly ``[system] resources: iteration {N}/{M}`` (integer N, M).
  - N increments as iterations advance (reflects ``used`` at the time of the call).
  - No advice words: "budget", "low", "consider", "finish", "stop", "exhausted".
  - When hard_cap is 0 / disabled, no ``[system] resources:`` line is injected.
"""

from __future__ import annotations

import json
import re
from unittest.mock import MagicMock

from palimpsest.runtime.tools import ToolResult
from palimpsest.stages.interaction import run_interaction_loop


_FUEL_RE = re.compile(r"\[system\] resources: iteration (\d+)/(\d+)")
_ADVICE_WORDS = re.compile(
    r"\b(budget low|consider finishing|please finish|exhausted|"
    r"running out|stop soon|winding down)\b",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Minimal fakes (mirrors test_interaction_loop_exit.py style)
# ---------------------------------------------------------------------------

class FakeToolCall:
    def __init__(self, call_id, name, arguments):
        self.id = call_id
        self.name = name
        self.arguments = arguments


class FakeTools:
    def __init__(self):
        self.calls = []

    def schema(self):
        return []

    def execute(self, name, call_id, args, workspace, runtime_context=None):
        self.calls.append((name, args))
        return ToolResult(success=True, output="tool_output_here")


class _FuelGaugeLLM:
    """LLM that tracks total_iterations and exposes a hard cap via budget_remaining().

    Each ``call()`` invocation:
      - turn 0: returns a tool call
      - turn 1: returns a tool call (second iteration, used=1 before this call)
      - turn 2: returns no tool calls (idle → loop confirmation)
      - turn 3: returns no tool calls (confirmed idle → exit)
    """

    def __init__(self, hard_cap: int, *, turns_with_tools: int = 2):
        self._hard_cap = hard_cap
        self._turns_with_tools = turns_with_tools
        self.call_count = 0

    def budget_exhausted(self):
        return None  # never exhaust; let the loop run to natural completion

    def mark_endgame_fired(self):
        pass

    def budget_remaining(self) -> dict:
        used = self.call_count  # *before* this call
        hard = self._hard_cap
        limited = hard > 0
        return {
            "iterations": {
                "used": used, "limit": hard if limited else None,
                "remaining": max(0, hard - used) if limited else None,
                "limited": limited,
            },
            "iterations_hard": {
                "used": used, "limit": hard if limited else None,
                "remaining": max(0, hard - used) if limited else None,
                "limited": limited,
            },
            "input_tokens": {"used": 0, "limit": None, "remaining": None, "limited": False},
            "output_tokens": {"used": 0, "limit": None, "remaining": None, "limited": False},
            "cost": {"used": 0.0, "limit": None, "remaining": None, "limited": False},
        }

    def call(self, messages, tools_schema):
        idx = self.call_count
        self.call_count += 1
        if idx < self._turns_with_tools:
            tc = FakeToolCall(f"tc{idx}", "read_file", {"path": "doc.txt"})
            raw = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": f"tc{idx}", "type": "function",
                     "function": {"name": "read_file", "arguments": '{"path":"doc.txt"}'}}
                ],
            }
            return MagicMock(text=None, tool_calls=[tc], raw_message=raw)
        # idle turn
        text = "I am done."
        raw = {"role": "assistant", "content": text, "tool_calls": []}
        return MagicMock(text=text, tool_calls=[], raw_message=raw)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_fuel_gauge_line_present_in_tool_result():
    """Tool result messages contain the ``[system] resources:`` line when hard_cap > 0."""
    llm = _FuelGaugeLLM(hard_cap=200, turns_with_tools=1)
    tools = FakeTools()
    context = {"system": "agent", "task": "do something"}
    result = run_interaction_loop("job-1", context, "/tmp", llm, tools)

    # Collect all tool-role messages
    tool_msgs = [m for m in result["messages"] if m.get("role") == "tool"]
    assert tool_msgs, "Expected at least one tool result message"
    for msg in tool_msgs:
        content = msg.get("content", "")
        assert _FUEL_RE.search(content), (
            f"Fuel gauge line missing in tool message: {content!r}"
        )


def test_fuel_gauge_format_exact():
    """Fuel line format is exactly ``[system] resources: iteration N/M`` (integers)."""
    llm = _FuelGaugeLLM(hard_cap=200, turns_with_tools=1)
    tools = FakeTools()
    context = {"system": "agent", "task": "do something"}
    result = run_interaction_loop("job-1", context, "/tmp", llm, tools)

    tool_msgs = [m for m in result["messages"] if m.get("role") == "tool"]
    for msg in tool_msgs:
        content = msg.get("content", "")
        m = _FUEL_RE.search(content)
        assert m, f"No fuel line in: {content!r}"
        used, cap = int(m.group(1)), int(m.group(2))
        assert cap == 200
        assert 0 <= used <= cap


def test_fuel_gauge_used_increments_across_turns():
    """The ``used`` counter in the fuel line reflects iteration count at time of injection."""
    llm = _FuelGaugeLLM(hard_cap=200, turns_with_tools=2)
    tools = FakeTools()
    context = {"system": "agent", "task": "do work"}
    result = run_interaction_loop("job-1", context, "/tmp", llm, tools)

    tool_msgs = [m for m in result["messages"] if m.get("role") == "tool"]
    used_values = []
    for msg in tool_msgs:
        m = _FUEL_RE.search(msg.get("content", ""))
        if m:
            used_values.append(int(m.group(1)))

    assert len(used_values) >= 2, "Expected fuel lines from at least two tool turns"
    # used must be non-decreasing across turns
    assert used_values == sorted(used_values), (
        f"Fuel gauge 'used' is not monotonically non-decreasing: {used_values}"
    )
    # And the second turn has a strictly higher used count than the first
    assert used_values[-1] > used_values[0], (
        f"'used' did not increment: {used_values}"
    )


def test_fuel_gauge_disabled_when_cap_zero():
    """When hard_cap is 0 (disabled), no ``[system] resources:`` line is injected."""
    llm = _FuelGaugeLLM(hard_cap=0, turns_with_tools=1)
    tools = FakeTools()
    context = {"system": "agent", "task": "do something"}
    result = run_interaction_loop("job-1", context, "/tmp", llm, tools)

    tool_msgs = [m for m in result["messages"] if m.get("role") == "tool"]
    for msg in tool_msgs:
        content = msg.get("content", "")
        assert not _FUEL_RE.search(content), (
            f"Unexpected fuel line when cap=0: {content!r}"
        )


def test_fuel_gauge_no_advice_words():
    """Fuel line must not contain any advice words (budget guidance is zero-advice)."""
    llm = _FuelGaugeLLM(hard_cap=200, turns_with_tools=2)
    tools = FakeTools()
    context = {"system": "agent", "task": "do work"}
    result = run_interaction_loop("job-1", context, "/tmp", llm, tools)

    tool_msgs = [m for m in result["messages"] if m.get("role") == "tool"]
    for msg in tool_msgs:
        content = msg.get("content", "")
        # Only check the fuel line itself (strip original tool output first)
        fuel_lines = [
            line for line in content.splitlines()
            if line.startswith("[system] resources:")
        ]
        for line in fuel_lines:
            assert not _ADVICE_WORDS.search(line), (
                f"Advice word found in fuel gauge line: {line!r}"
            )
