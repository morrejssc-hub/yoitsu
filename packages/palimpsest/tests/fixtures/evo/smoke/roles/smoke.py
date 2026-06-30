"""Minimal leaf role for the unit smoke test.

Any role name outside {planner, actor, join} makes the scripted mock LLM hit its
default branch and go idle immediately, so one scriptio runs to a clean
``agent.job.completed`` with no spawn and no tools. needs=[] means scratch workspace,
zero capabilities, no git, no publication."""

from palimpsest.runtime.roles import JobSpec, context_spec, role


@role(
    name="smoke",
    description="Trivial leaf role that completes immediately (unit smoke test)",
    role_type="worker",
)
def smoke_role(**params) -> JobSpec:
    return JobSpec(
        context_fn=context_spec(
            "prompts/smoke.md",
            [{"type": "task_description"}],
        ),
        tools=[],
    )
