import json
from unittest.mock import MagicMock

from palimpsest.runtime.tools import ToolResult
from palimpsest.stages.interaction import _ENDGAME_PROMPT, run_interaction_loop


class FakeToolCall:
    """Simple stand-in for a tool call object (avoids MagicMock 'name' special handling)."""
    def __init__(self, call_id, name, arguments):
        self.id = call_id
        self.name = name
        self.arguments = arguments


class FakeLLM:
    def __init__(self, turns, *, max_iterations=50, max_iterations_hard=0):
        self._turns = turns
        self.call_count = 0
        self.max_iterations = max_iterations
        self.max_iterations_hard = max_iterations_hard

    def budget_exhausted(self):
        if self.max_iterations_hard > 0 and self.call_count >= self.max_iterations_hard:
            return "max_iterations_hard"
        return None

    def budget_remaining(self):
        remaining = max(0, self.max_iterations - self.call_count)
        return {
            "iterations": {
                "used": self.call_count,
                "limit": self.max_iterations,
                "remaining": remaining,
                "limited": True,
            },
            "iterations_hard": {
                "used": self.call_count,
                "limit": self.max_iterations_hard or None,
                "remaining": (max(0, self.max_iterations_hard - self.call_count) if self.max_iterations_hard else None),
                "limited": bool(self.max_iterations_hard),
            },
            "input_tokens": {"used": 0, "limit": None, "remaining": None, "limited": False},
            "output_tokens": {"used": 0, "limit": None, "remaining": None, "limited": False},
            "cost": {"used": 0.0, "limit": None, "remaining": None, "limited": False},
        }

    def mark_endgame_fired(self):
        pass

    def call(self, messages, tools_schema):
        index = min(self.call_count, len(self._turns) - 1)
        self.call_count += 1
        text, tcs = self._turns[index]
        tool_calls = [FakeToolCall(f"tc{i}", tc[0], tc[1]) for i, tc in enumerate(tcs)]
        raw_message = {
            "role": "assistant",
            "content": text,
            "tool_calls": [
                {
                    "id": f"tc{i}",
                    "type": "function",
                    "function": {"name": tc[0], "arguments": json.dumps(tc[1])},
                }
                for i, tc in enumerate(tcs)
            ],
        }
        return MagicMock(text=text, tool_calls=tool_calls, raw_message=raw_message)


class FakeTools:
    def __init__(self):
        self.calls = []

    def schema(self):
        return []

    def execute(self, name, call_id, args, workspace, runtime_context=None):
        self.calls.append((name, args))
        return ToolResult(success=True, output="ok")


# ---------------------------------------------------------------------------
# Endgame-specific fakes (§2.8)
# ---------------------------------------------------------------------------

class FakeEndgameLLM:
    """Fake LLM that fires 'endgame' on the first budget_exhausted() call,
    then returns a final text response on the subsequent call() with no tools.

    The endgame call captures tools_schema=[] to verify no tools are offered.
    """

    def __init__(self, endgame_summary: str = "Work in progress: summarized."):
        self.call_count = 0
        self._endgame_fired = False
        self.endgame_summary = endgame_summary
        # Record all tools_schema values seen during call()
        self.tools_schemas_seen: list[list] = []

    def budget_exhausted(self):
        if not self._endgame_fired:
            return "endgame"
        return None

    def mark_endgame_fired(self):
        self._endgame_fired = True

    def budget_remaining(self):
        return {
            "iterations": {"used": self.call_count, "limit": 50, "remaining": 50 - self.call_count, "limited": True},
            "iterations_hard": {"used": self.call_count, "limit": None, "remaining": None, "limited": False},
            "input_tokens": {"used": 0, "limit": None, "remaining": None, "limited": False},
            "output_tokens": {"used": 0, "limit": None, "remaining": None, "limited": False},
            "cost": {"used": 0.09, "limit": 0.1, "remaining": 0.01, "limited": True},
        }

    def call(self, messages, tools_schema):
        self.tools_schemas_seen.append(tools_schema)
        self.call_count += 1
        text = self.endgame_summary
        raw_message = {"role": "assistant", "content": text, "tool_calls": []}
        return MagicMock(text=text, tool_calls=[], raw_message=raw_message)


class FakeEndgameLLMWithBlockedToolAttempt:
    """Variant that, on the main-loop call, returns spawn + kv_put tool calls.
    After endgame fires, the loop should never call us with tools again (endgame exits).
    This exercises the defence-in-depth path: the loop is already in endgame when tools arrive.
    """

    def __init__(self):
        self.call_count = 0
        self._endgame_fired = False
        self.tools_schemas_seen: list[list] = []
        # Track which tool calls were actually executed by FakeTools
        self.blocked_calls_seen: list[str] = []

    def budget_exhausted(self):
        # Return endgame immediately on first check (before any call)
        if not self._endgame_fired:
            return "endgame"
        return None

    def mark_endgame_fired(self):
        self._endgame_fired = True

    def budget_remaining(self):
        return {
            "iterations": {"used": self.call_count, "limit": 50, "remaining": 50 - self.call_count, "limited": True},
            "iterations_hard": {"used": self.call_count, "limit": None, "remaining": None, "limited": False},
            "input_tokens": {"used": 0, "limit": None, "remaining": None, "limited": False},
            "output_tokens": {"used": 0, "limit": None, "remaining": None, "limited": False},
            "cost": {"used": 0.09, "limit": 0.1, "remaining": 0.01, "limited": True},
        }

    def call(self, messages, tools_schema):
        self.tools_schemas_seen.append(tools_schema)
        self.call_count += 1
        text = "Endgame summary text."
        raw_message = {"role": "assistant", "content": text, "tool_calls": []}
        return MagicMock(text=text, tool_calls=[], raw_message=raw_message)


def test_interaction_loop_confirms_idle_and_uses_first_summary():
    llm = FakeLLM([
        ("I think I am done.", []),
        ("This confirmation text should not replace the first summary.", []),
    ])
    tools = FakeTools()
    context = {"system": "test agent", "task": "do nothing"}
    result = run_interaction_loop("job-1", context, "/tmp", llm, tools)
    assert llm.call_count == 2
    assert result["status"] == "complete"
    assert result["summary"] == "I think I am done."


def test_interaction_loop_resets_idle_state_when_tool_calls_resume():
    llm = FakeLLM(
        [
            ("Maybe finished soon.", []),
            (None, [("bash", {"command": "echo hi"})]),
            ("Now the work is actually done.", []),
            ("Ignored confirmation follow-up.", []),
        ]
    )
    tools = FakeTools()
    context = {"system": "test agent", "task": "do something then stop"}
    result = run_interaction_loop("job-1", context, "/tmp", llm, tools)
    assert llm.call_count == 4
    assert result["summary"] == "Now the work is actually done."
    assert tools.calls == [("bash", {"command": "echo hi"})]


def test_interaction_loop_can_resume_with_user_prompt():
    llm = FakeLLM([
        (None, [("bash", {"command": "echo hi"})]),
        ("Fixed publication issues.", []),
        ("Ignored follow-up.", []),
    ])
    tools = FakeTools()
    context = {"system": "test agent", "task": "do nothing"}
    prior_messages = [{"role": "user", "content": "initial task"}]
    result = run_interaction_loop(
        "job-1",
        context,
        "/tmp",
        llm,
        tools,
        messages=prior_messages,
        user_prompt="Please fix publication issues and continue if needed.",
    )
    assert llm.call_count == 3
    assert result["summary"] == "Fixed publication issues."
    assert any(
        message["role"] == "user" and "publication issues" in message["content"]
        for message in result["messages"]
    )


def test_interaction_loop_budget_exhaustion_returns_partial_code():
    llm = FakeLLM(
        [
            ("Budget nearly exhausted but summary is available.", []),
        ],
        max_iterations_hard=1,
    )
    tools = FakeTools()
    context = {"system": "test agent", "task": "wrap up quickly"}
    result = run_interaction_loop("job-1", context, "/tmp", llm, tools)
    assert result["status"] == "partial"
    assert result["code"] == "budget_exhausted"
    assert result["budget_dim"] == "max_iterations_hard"
    assert result["summary"] == "Budget nearly exhausted but summary is available."


# ---------------------------------------------------------------------------
# Endgame round tests (§2.8)
# ---------------------------------------------------------------------------

def test_endgame_round_enters_on_reserve_line_and_captures_summary():
    """When budget_exhausted() returns 'endgame', loop injects the endgame prompt
    and makes one final LLM call with no tools; result carries the summary."""
    endgame_text = "I have been working on X; current status is Y."
    llm = FakeEndgameLLM(endgame_summary=endgame_text)
    tools = FakeTools()
    context = {"system": "test agent", "task": "do something"}
    result = run_interaction_loop("job-1", context, "/tmp", llm, tools)

    assert result["status"] == "partial"
    assert result["code"] == "budget_exhausted"
    assert result["budget_dim"] == "endgame"
    assert result["summary"] == endgame_text

    # Exactly one LLM call was made (the endgame call)
    assert llm.call_count == 1

    # That call was made with no tools (tools_schema=[])
    assert llm.tools_schemas_seen == [[]]

    # The endgame prompt was injected into messages
    assert any(
        m.get("role") == "user" and _ENDGAME_PROMPT in m.get("content", "")
        for m in result["messages"]
    )


def test_endgame_round_no_tool_calls_executed():
    """The endgame call passes tools_schema=[], so FakeTools receives no calls."""
    llm = FakeEndgameLLM(endgame_summary="Done.")
    tools = FakeTools()
    context = {"system": "test agent", "task": "do something"}
    run_interaction_loop("job-1", context, "/tmp", llm, tools)
    assert tools.calls == []


def test_spawn_is_scriptio_terminal():
    """§11.3/§11.4: spawn is a scriptio-TERMINAL action. A turn that issues spawn
    ends the scriptio immediately as status=complete ("spawned sub-tasks"), and the
    orchestrator launches the reentrant continuation once children finish. Because
    the scriptio ends at the spawn, endgame (a budget concern) does not fire within
    a scriptio that has already forked — it would apply to the next (reentrant) one.
    """

    class _SpawnThenEndgameLLM:
        """First call returns spawn tool call; second budget_exhausted returns 'endgame'
        (never reached, since spawn ends the scriptio on turn 1)."""

        def __init__(self):
            self.call_count = 0
            self._endgame_fired = False
            self.tools_schemas_seen: list[list] = []

        def budget_exhausted(self):
            if self.call_count >= 1 and not self._endgame_fired:
                return "endgame"
            return None

        def mark_endgame_fired(self):
            self._endgame_fired = True

        def budget_remaining(self):
            return {
                "iterations": {"used": self.call_count, "limit": 50, "remaining": 50 - self.call_count, "limited": True},
                "iterations_hard": {"used": 0, "limit": None, "remaining": None, "limited": False},
                "input_tokens": {"used": 0, "limit": None, "remaining": None, "limited": False},
                "output_tokens": {"used": 0, "limit": None, "remaining": None, "limited": False},
                "cost": {"used": 0.0, "limit": None, "remaining": None, "limited": False},
            }

        def call(self, messages, tools_schema):
            self.tools_schemas_seen.append(tools_schema)
            self.call_count += 1
            if self.call_count == 1:
                # Main loop call — return spawn tool call
                tc_raw = [{"id": "tc0", "type": "function", "function": {"name": "spawn", "arguments": "{}"}}]
                tcs = [FakeToolCall("tc0", "spawn", {})]
                raw_message = {"role": "assistant", "content": None, "tool_calls": tc_raw}
                return MagicMock(text=None, tool_calls=tcs, raw_message=raw_message)
            # Endgame call — return summary text
            text = "Summary: worked on X."
            raw_message = {"role": "assistant", "content": text, "tool_calls": []}
            return MagicMock(text=text, tool_calls=[], raw_message=raw_message)

    llm = _SpawnThenEndgameLLM()
    tools = FakeTools()
    context = {"system": "test agent", "task": "do something"}
    result = run_interaction_loop("job-1", context, "/tmp", llm, tools)

    # The spawn on turn-1 was executed
    assert ("spawn", {}) in tools.calls

    # §11.3/§11.4: spawn ends the scriptio immediately as a normal completion;
    # endgame never fires this turn (the scriptio already forked and exited).
    assert result["status"] == "complete"
    assert result["summary"].startswith("Spawned sub-tasks")
    assert "budget_dim" not in result


def test_endgame_write_blocked_read_allowed():
    """write_file is blocked during endgame; read_file is allowed (read-only tools pass through).

    We use a custom LLM that: (1) fires endgame immediately; (2) on the endgame
    call attempts write_file AND read_file — but since endgame call uses tools_schema=[],
    only text comes back. The key test is the _ENDGAME_BLOCKED_TOOLS set:
    spawn and write_file are in it; read_file is NOT.
    """
    from palimpsest.stages.interaction import _ENDGAME_BLOCKED_TOOLS

    assert "spawn" in _ENDGAME_BLOCKED_TOOLS
    assert "write_file" in _ENDGAME_BLOCKED_TOOLS
    assert "read_file" not in _ENDGAME_BLOCKED_TOOLS
    assert "list_files" not in _ENDGAME_BLOCKED_TOOLS


def test_endgame_non_endgame_budget_exhausted_unchanged():
    """Normal (non-endgame) budget_exhausted still exits immediately with status='partial'.

    The existing code path for 'max_iterations_hard' / 'cost' / 'input_tokens'
    must not be broken by the endgame feature.
    """
    llm = FakeLLM(
        [("text", [])],
        max_iterations_hard=0,
    )
    # Override budget_exhausted to return 'cost' immediately
    llm.budget_exhausted = lambda: "cost"
    llm.budget_remaining = lambda: {
        "iterations": {"used": 0, "limit": 50, "remaining": 50, "limited": True},
        "iterations_hard": {"used": 0, "limit": None, "remaining": None, "limited": False},
        "input_tokens": {"used": 0, "limit": None, "remaining": None, "limited": False},
        "output_tokens": {"used": 0, "limit": None, "remaining": None, "limited": False},
        "cost": {"used": 1.0, "limit": 1.0, "remaining": 0.0, "limited": True},
    }
    tools = FakeTools()
    context = {"system": "test agent", "task": "do something"}
    result = run_interaction_loop("job-1", context, "/tmp", llm, tools)

    assert result["status"] == "partial"
    assert result["code"] == "budget_exhausted"
    assert result["budget_dim"] == "cost"
    # No LLM call was made (hard kill path)
    assert llm.call_count == 0


def test_endgame_watchdog_timeout_returns_sentinel():
    """When the endgame LLM call raises, _run_endgame_call returns 'endgame timed out'.

    We simulate the watchdog firing by patching the LLM call to raise an exception
    (what happens when SIGKILL fires from the watchdog thread is a process kill in
    production; in tests we verify the exception path returns the sentinel).
    """
    from palimpsest.stages.interaction import _run_endgame_call

    class _FailingLLM:
        def call(self, messages, tools_schema):
            raise RuntimeError("simulated timeout / connection error")

    result = _run_endgame_call(
        _FailingLLM(),
        {"system": "test", "task": "do something"},
        [{"role": "user", "content": "task"}],
        timeout_seconds=30.0,
    )
    assert result == "endgame timed out"


def test_endgame_llm_budget_exhausted_near_reserve_line():
    """UnifiedLLMGateway.budget_exhausted() returns 'endgame' when cost reaches
    the reserve line (max_total_cost * (1 - endgame_reserve_fraction)).

    Verifies that the gateway-level "endgame" signal fires before "cost".
    """
    from palimpsest.config import LLMConfig
    from palimpsest.runtime.llm import UnifiedLLMGateway

    class _StubGateway:
        def emit(self, event):
            pass

    llm = UnifiedLLMGateway(
        LLMConfig(
            model="gpt-4o-mini",
            max_total_cost=1.0,
            endgame_reserve_fraction=0.1,
        ),
        _StubGateway(),
    )
    # Below reserve line (cost = 0.85 < 0.90)
    llm.total_cost = 0.85
    assert llm.budget_exhausted() is None

    # At reserve line (cost = 0.90)
    llm.total_cost = 0.90
    assert llm.budget_exhausted() == "endgame"

    # After mark_endgame_fired, no longer returns 'endgame'
    llm.mark_endgame_fired()
    assert llm.budget_exhausted() is None  # not yet at hard limit

    # At hard limit (cost = 1.0), returns 'cost'
    llm.total_cost = 1.0
    assert llm.budget_exhausted() == "cost"


def test_endgame_reserve_fraction_zero_disables_endgame():
    """When endgame_reserve_fraction=0.0, no endgame signal is emitted — hard kill only."""
    from palimpsest.config import LLMConfig
    from palimpsest.runtime.llm import UnifiedLLMGateway

    class _StubGateway:
        def emit(self, event):
            pass

    llm = UnifiedLLMGateway(
        LLMConfig(
            model="gpt-4o-mini",
            max_total_cost=1.0,
            endgame_reserve_fraction=0.0,
        ),
        _StubGateway(),
    )
    llm.total_cost = 0.99
    # At 99% of budget, no endgame with reserve_fraction=0
    assert llm.budget_exhausted() is None

    llm.total_cost = 1.0
    # At hard limit, returns 'cost' directly
    assert llm.budget_exhausted() == "cost"
