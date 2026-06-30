"""Minimal leaf role for the unit smoke test.

Any role name outside {planner, actor, join} makes the scripted mock LLM hit its
default branch and go idle immediately, so one scriptio runs to a clean
``agent.job.completed`` with no spawn and no tools. Mirrors the evo actor role's
light path (needs=[]: preparation + skip publication, no capabilities)."""

from palimpsest.runtime import JobSpec, context_spec, git_publication, role, workspace_config


@role(
    name="smoke",
    description="Trivial leaf role that completes immediately (unit smoke test)",
    role_type="worker",
)
def smoke_role(**params) -> JobSpec:
    return JobSpec(
        preparation_fn=workspace_config(new_branch=False),
        context_fn=context_spec(
            "prompts/smoke.md",
            [{"type": "task_description"}],
        ),
        publication_fn=git_publication(strategy="skip"),
        tools=[],
    )
