from palimpsest.runtime.roles import JobSpec, context_spec, role


@role(
    name="actor",
    description="Solves one independent sub-problem and reports its integer answer",
    role_type="worker",
    min_cost=0.05,
    recommended_cost=0.10,
    max_cost=0.20,
    min_capability="reasoning_low",
)
def actor_role(**params) -> JobSpec:
    # A leaf compute role. It needs no tools: the answer travels out in the
    # completion summary, which the parent rehydrates into the join's context.
    # ADR-0016: needs=[] => scratch workspace, no git, no publication (the
    # deliverable is the answer, not a git artifact).
    return JobSpec(
        context_fn=context_spec(
            "prompts/actor.md",
            [
                {"type": "task_description"},
            ],
        ),
        tools=[],
    )
