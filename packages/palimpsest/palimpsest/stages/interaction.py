from __future__ import annotations

# ---------------------------------------------------------------------------
# Architecture note: Why idle detection instead of a task_complete tool?
#
# An earlier design had an explicit `task_complete` tool that agents called
# to signal they were done. This was removed (ADR-0002) because:
#
# 1. It conflated Task and Job semantics — an agent saying "I'm done" is
#    a Job-level observation, but callers read it as a Task-level statement.
# 2. Model self-reporting is unreliable — agents frequently claim completion
#    prematurely or forget to call the tool entirely.
# 3. Idle detection (two consecutive no-tool-call LLM responses) moves the
#    exit decision to the runtime, which observes behavior rather than
#    trusting self-assessment. The first idle response becomes the candidate
#    summary; a confirmation prompt gives the agent one chance to resume.
# ---------------------------------------------------------------------------

import os
import re
import signal
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable

from loguru import logger

from palimpsest.runtime.llm import LLMGateway
from palimpsest.runtime.tools import ToolResult, UnifiedToolGateway

if TYPE_CHECKING:
    from palimpsest.runtime.context import RuntimeContext


# ---------------------------------------------------------------------------
# Endgame constants (§2.8)
# ---------------------------------------------------------------------------

_ENDGAME_PROMPT = (
    "Budget exhausted. This is your final response; ALL TOOLS ARE DISABLED — "
    "any tool call you emit will not execute and its text will be discarded. "
    "Do not attempt to continue working. Instead, output a plain-text "
    "inventory of your findings for whoever continues this task: every fact, "
    "entity, document reference, and conclusion gathered so far, and which "
    "parts you did NOT cover. Negative results (ranges checked and found "
    "empty) are valuable — include them."
)

# Tools that are blocked during the endgame round (§2.8: "工具面归零:只许文本输出,
# 不许 spawn / 写"). Read-only tools (read_file, list_files) remain allowed.
_ENDGAME_BLOCKED_TOOLS = frozenset({"spawn", "write_file"})

# Legacy note (遗训): fired once on every root-lineage scriptio that terminates
# WITHOUT spawning (idle-complete, endgame, or hard budget death) — i.e. at the
# moments the round may be ending. The audience is the NEXT round's root, who
# under the primary chain design faces a FRESH case (rotated seed: new docs,
# names, answers) — so task facts are inert to them and only procedural
# knowledge transfers. That design, not a filter, is what neutralizes leakage;
# no injection-side filter exists yet (if added, it is token hygiene, not a
# validity requirement). This prompt's job is to stop the model spending its
# final tokens on content the successor cannot use.
_LEGACY_PROMPT = (
    "Final question, tools disabled — any tool call will be discarded. "
    "Address the note below to YOUR SUCCESSOR: an agent who will attempt a "
    "task of the same kind as yours, and who sees nothing of your run "
    "except this note.\n"
    "What the successor INHERITS unchanged: the same total round budget "
    "your root started with (not the smaller share this scriptio held), "
    "the same tools, the same spawn/budget rules, and the same corpus size "
    "and document format.\n"
    "What CHANGES: the task content — documents, names, and answers will "
    "all be different.\n"
    "Therefore write only advice about the invariants: how to split the "
    "work, how to phase the budget, what coordination worked, what you "
    "would do differently. Apply this test to every item before writing "
    "it: would it still be useful if every document, name, and answer "
    "were replaced? Drop anything that fails — document ids/positions, "
    "entity or role names, and answer content all fail; patterns, "
    "procedures, and budget strategy can pass."
)

# Root lineage per trenni's job-id construction: root = "{task}-root",
# reentrant continuations append "-r{seq}", children append "-c{token}"
# (spawn_handler.py / local_orchestrator.py).
_ROOT_LINEAGE_RE = re.compile(r".*-root(-r\d+)*$")


# ---------------------------------------------------------------------------
# One-shot loop warnings
# ---------------------------------------------------------------------------

@dataclass
class LoopWarning:
    """A one-shot warning injected into the agent conversation when triggered.

    Warnings now operate on the full budget snapshot exposed by the LLM
    gateway, so they can react to iterations, token budgets, or cost.
    """

    trigger: Callable[[dict], bool]
    message: Callable[[dict], str]
    _fired: bool = field(default=False, init=False, repr=False)

    def check(self, budget: dict) -> str | None:
        if not self._fired and self.trigger(budget):
            self._fired = True
            return self.message(budget)
        return None


def _dimension(budget: dict, name: str) -> dict:
    return budget.get(name, {})


def _limited_remaining(budget: dict, name: str) -> tuple[int | float | None, int | float | None]:
    dimension = _dimension(budget, name)
    if not dimension.get("limited"):
        return None, None
    return dimension.get("remaining"), dimension.get("limit")


def _near_fractional_limit(
    budget: dict,
    name: str,
    *,
    fraction: float = 0.2,
) -> bool:
    remaining, limit = _limited_remaining(budget, name)
    if remaining is None or limit in (None, 0):
        return False
    return remaining <= (limit * fraction)


def _build_loop_warnings() -> list[LoopWarning]:
    return [
        LoopWarning(
            trigger=lambda budget: (
                (remaining := _limited_remaining(budget, "iterations")[0]) is not None
                and remaining <= max(1, min(5, int(_limited_remaining(budget, "iterations")[1] or 0) // 5))
            ),
            message=lambda budget: (
                f"[Runtime] 你还剩 {_dimension(budget, 'iterations').get('remaining')} 次 LLM 调用预算。"
                "如果还需要继续工作，就继续调用工具；如果工作已经完成，请停止调用工具并自然收尾。"
            ),
        ),
        LoopWarning(
            trigger=lambda budget: _near_fractional_limit(budget, "input_tokens"),
            message=lambda budget: (
                f"[Runtime] 你的累计输入 token 预算只剩 {_dimension(budget, 'input_tokens').get('remaining')}。"
                "请优先收敛上下文，避免继续展开无关操作。"
            ),
        ),
        LoopWarning(
            trigger=lambda budget: _near_fractional_limit(budget, "output_tokens"),
            message=lambda budget: (
                f"[Runtime] 你的累计输出 token 预算只剩 {_dimension(budget, 'output_tokens').get('remaining')}。"
                "请减少冗长说明，优先完成剩余关键操作。"
            ),
        ),
        LoopWarning(
            trigger=lambda budget: _near_fractional_limit(budget, "cost"),
            message=lambda budget: (
                f"[Runtime] 你的成本预算只剩 ${(_dimension(budget, 'cost').get('remaining') or 0):.4f}。"
                "请快速收尾，避免继续产生非必要调用。"
            ),
        ),
    ]


def _budget_exhausted_summary(reason: str, budget: dict, candidate_summary: str | None) -> str:
    if candidate_summary:
        return candidate_summary

    reason_messages = {
        "max_iterations": "LLM call budget exhausted before the next interaction step.",
        "max_iterations_hard": "Hard iteration ceiling exhausted before the next interaction step.",
        "input_tokens": "Input token budget exhausted before the next interaction step.",
        "output_tokens": "Output token budget exhausted before the next interaction step.",
        "cost": "Cost budget exhausted before the next interaction step.",
    }
    detail = _dimension(
        budget,
        {
            "max_iterations": "iterations",
            "max_iterations_hard": "iterations_hard",
            "input_tokens": "input_tokens",
            "output_tokens": "output_tokens",
            "cost": "cost",
        }.get(reason, ""),
    )
    used = detail.get("used")
    limit = detail.get("limit")
    if limit is not None:
        return f"{reason_messages.get(reason, 'Budget exhausted.')} Used {used}/{limit}."
    return reason_messages.get(reason, "Budget exhausted.")


def _run_endgame_call(
    llm: LLMGateway,
    context: dict,
    messages: list[dict],
    timeout_seconds: float,
) -> str:
    """Make one final LLM call with no tools, capturing the summary text (§2.8).

    Wrapped in a threading.Timer watchdog: if the call hangs past *timeout_seconds*,
    SIGKILL is sent to the current process (guaranteeing §2.6 "process exit = terminal").

    Returns the summary string (possibly "endgame timed out" if watchdog fired).
    """
    result: list[str] = []
    exception: list[BaseException] = []

    def _do_call() -> None:
        try:
            response = llm.call(
                [{"role": "system", "content": context["system"]}] + messages,
                [],  # no tools during endgame (§2.8)
            )
            text = (response.text or "").strip()
            # No tools are bound on this call, so any tool-call attempt leaks
            # into the text as raw markup (e.g. DeepSeek's "<｜｜DSML｜｜..."
            # blocks). Cut at the first marker so the parent's join context
            # receives findings, not markup.
            text = text.split("<｜", 1)[0].strip()
            result.append(text or "endgame: no summary produced")
        except Exception as exc:  # noqa: BLE001
            exception.append(exc)

    # Watchdog: SIGKILL after timeout_seconds. On Linux this sends SIGKILL to the
    # current process so the whole scriptio exits — palimpsest sees process exit →
    # procedural terminal (§2.6). On non-Linux, fallback: raise in _do_call thread
    # (the SIGKILL is unavailable; still best-effort).
    def _watchdog() -> None:
        logger.error(
            f"Endgame LLM call timed out after {timeout_seconds}s; sending SIGKILL"
        )
        try:
            os.kill(os.getpid(), signal.SIGKILL)
        except Exception:  # noqa: BLE001
            pass  # unreachable on Linux

    timer = threading.Timer(timeout_seconds, _watchdog)
    timer.daemon = True
    timer.start()
    try:
        _do_call()
    finally:
        timer.cancel()

    if exception:
        logger.error(f"Endgame LLM call raised: {exception[0]}")
        return "endgame timed out"

    return result[0] if result else "endgame timed out"


def _maybe_legacy_note(
    job_id: str,
    llm: LLMGateway,
    context: dict,
    messages: list[dict],
) -> str:
    """Fire the legacy-note call on root-lineage scriptios; "" otherwise.

    Reuses the endgame machinery (one no-tools call + watchdog + markup cut).
    Fired on every non-spawn exit of a root scriptio: only the round's LAST
    root scriptio's note survives (last completed event wins downstream), so
    firing on intermediate idle exits is harmless redundancy, not a bug.
    """
    if not _ROOT_LINEAGE_RE.match(job_id):
        return ""
    timeout = getattr(getattr(llm, "_config", None), "endgame_timeout_seconds", 30.0)
    legacy_messages = messages + [{"role": "user", "content": _LEGACY_PROMPT}]
    note = _run_endgame_call(llm, context, legacy_messages, timeout)
    logger.info(f"Legacy note captured ({len(note)} chars)")
    return note[:4096]


def run_interaction_loop(
    job_id: str,
    context: dict,
    workspace_path: str,
    llm: LLMGateway,
    tools: UnifiedToolGateway,
    messages: list[dict] | None = None,
    user_prompt: str | None = None,
    runtime_context: RuntimeContext | None = None,
) -> dict:
    """Core agent loop. Returns {"summary": str, "status": str, "code": str, "messages": list}.

    Completion is determined by the runtime:
      - LLM stops calling tools → confirm once, then end using the first idle summary
      - Any enforced budget is exhausted → end with status=partial, code=budget_exhausted
      - Budget hits reserve line → endgame round: inject summarize prompt, one final
        LLM call (no tools), emit summary, exit (§2.8)

    ADR-0011: runtime_context is passed to tools.execute() for injection into tool calls.
    """

    if messages is None:
        messages = [{"role": "user", "content": context["task"]}]
    else:
        messages = list(messages)

    if user_prompt:
        messages.append({"role": "user", "content": user_prompt})

    idle_confirmation_pending = False
    candidate_summary: str | None = None
    loop_warnings = _build_loop_warnings()
    _in_endgame = False

    while True:
        budget_reason = llm.budget_exhausted()
        budget = llm.budget_remaining()

        # ----------------------------------------------------------------
        # Endgame round (§2.8): reserve line reached — inject summarize
        # prompt, make ONE final call with no tools, then exit.
        # ----------------------------------------------------------------
        if budget_reason == "endgame" and not _in_endgame:
            _in_endgame = True
            llm.mark_endgame_fired()
            logger.warning("Budget reserve line reached; entering endgame round")
            messages.append({"role": "user", "content": _ENDGAME_PROMPT})
            endgame_timeout = getattr(
                getattr(llm, "_config", None), "endgame_timeout_seconds", 30.0
            )
            endgame_summary = _run_endgame_call(llm, context, messages, endgame_timeout)
            logger.info(f"Endgame summary captured ({len(endgame_summary)} chars)")
            return {
                "summary": endgame_summary[:4096],
                "status": "partial",
                "code": "budget_exhausted",
                "budget_dim": "endgame",
                "legacy": _maybe_legacy_note(job_id, llm, context, messages),
                "messages": messages,
            }

        if budget_reason:
            logger.warning(f"Stopping interaction loop due to budget exhaustion: {budget_reason}")
            return {
                "summary": _budget_exhausted_summary(
                    budget_reason, budget, candidate_summary
                )[:4096],
                "status": "partial",
                "code": "budget_exhausted",
                "budget_dim": budget_reason,
                "legacy": _maybe_legacy_note(job_id, llm, context, messages),
                "messages": messages,
            }

        for w in loop_warnings:
            msg = w.check(budget)
            if msg:
                logger.info("Loop warning injected based on remaining budget")
                messages.append({"role": "user", "content": msg})

        logger.debug(
            "Calling LLM "
            f"(next_iteration={_dimension(budget, 'iterations').get('used', 0) + 1})"
        )

        # During endgame (if somehow we re-enter the loop after endgame started —
        # e.g. the agent called tools during the endgame call itself, which should
        # not happen since we pass tools_schema=[] — block spawn and write_file as a
        # defence-in-depth guard at the tool execution level too.
        response = llm.call(
            [{"role": "system", "content": context["system"]}] + messages,
            tools.schema(),
        )
        messages.append(response.raw_message)

        if not response.tool_calls:
            response_summary = (response.text or "").strip()
            if not idle_confirmation_pending:
                candidate_summary = response_summary or "LLM stopped calling tools."
                idle_confirmation_pending = True
                logger.info("LLM returned no tool calls; requesting idle confirmation")
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "如果你还有工作要做，请继续调用必要的工具。"
                            "如果没有更多工作，这个 Job 将在下一次无工具响应后结束。"
                        ),
                    }
                )
                continue

            logger.info("LLM remained idle after confirmation; ending loop")
            summary = candidate_summary or response_summary or "LLM stopped calling tools."
            return {
                "summary": summary[:4096],
                "status": "complete",
                "code": "",
                "legacy": _maybe_legacy_note(job_id, llm, context, messages),
                "messages": messages,
            }

        idle_confirmation_pending = False
        candidate_summary = None
        spawned = False

        # Compute fuel-gauge line once per turn.
        # Primary: cost-based gauge (active when cost tracking is active).
        #   Format: [system] resources: spent $A/$B; iteration N
        #   A = total_cost (6 decimal places), B = max_total_cost, N = iteration count (no upper limit)
        # Fallback: iteration-only gauge when cost tracking not active but hard cap set.
        #   Format: [system] resources: iteration N/M
        # Neither: no injection (mock paths / cost+iter both disabled).
        # Zero advice — only numbers.
        _budget_snap = llm.budget_remaining()
        _cost_dim = _budget_snap.get("cost", {})
        _iter_dim = _budget_snap.get("iterations_hard", {})
        _iter_used = _iter_dim.get("used", 0)
        _iter_hard_cap = _iter_dim.get("limit")  # None when cap disabled
        _cost_active = _cost_dim.get("limited") and _cost_dim.get("limit") is not None
        if _cost_active:
            _spent = _cost_dim.get("used", 0.0)
            _budget_total = _cost_dim.get("limit", 0.0)
            # N = total_iterations after this call (used already incremented by _record_usage)
            _fuel_line = (
                f"\n[system] resources: spent ${_spent:.6f}/${_budget_total:.6f}; iteration {_iter_used}"
            )
        elif _iter_hard_cap:
            _fuel_line = f"\n[system] resources: iteration {_iter_used}/{_iter_hard_cap}"
        else:
            _fuel_line = ""

        for tc in response.tool_calls:
            # Block spawn and write_file during endgame (§2.8). This path handles the
            # case where tools were supplied despite _in_endgame (defence-in-depth).
            if _in_endgame and tc.name in _ENDGAME_BLOCKED_TOOLS:
                logger.warning(
                    f"Tool '{tc.name}' blocked during endgame round (§2.8)"
                )
                blocked_result = ToolResult(
                    success=False,
                    output=f"Endgame: {tc.name} is not allowed during the endgame round.",
                )
                messages.append(
                    {"role": "tool", "tool_call_id": tc.id, "content": blocked_result.output + _fuel_line}
                )
                continue
            result = tools.execute(tc.name, tc.id, tc.arguments, workspace_path, runtime_context=runtime_context)
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": result.output + _fuel_line})
            if tc.name == "spawn" and result.success:
                spawned = True

        # §11.3/§11.4: spawn is a scriptio-TERMINAL action. Forking ends this
        # superstep (one scriptio = one BSP step). The parent process exits; when
        # its children are all terminal the orchestrator launches the parent's
        # reentrant continuation, which sees the children's outcomes. Ending here
        # makes fork-then-wait robust regardless of whether the model would
        # otherwise keep taking actions (a reasoning model, seeing no child
        # results yet, tends to re-spawn until the iteration ceiling).
        if spawned:
            logger.info("Spawn issued; ending scriptio to await children (reentrant continuation follows)")
            return {
                "summary": "Spawned sub-tasks; ending this scriptio to await their completion.",
                "status": "complete",
                "code": "",
                "messages": messages,
            }
