from palimpsest.runtime.roles import JobSpec, context_spec, role


def _planner_context(mode: str):
    # NOTE: the experiment runs repoless on the local light path, so the context is
    # kept to the sections that need no bundle scan. `available_roles`/`file_tree`/
    # `version_history` are omitted (no signal for a no-repo task; available_roles
    # also pulls providers this bundle no longer ships). The join keeps
    # `join_context` -- the rehydrated child outcomes it must aggregate.
    if mode == "join":
        return context_spec(
            "prompts/planner-join.md",
            [
                {"type": "task_description"},
                {"type": "join_context"},
            ],
        )
    return context_spec(
        "prompts/planner.md",
        [
            {"type": "task_description"},
        ],
    )


@role(
    name="planner",
    description="Decomposes goals into concrete subtasks with deliverables and verification criteria",
    role_type="planner",
    min_cost=0.10,
    recommended_cost=0.40,
    max_cost=0.50,  # ADR-0004 D1a: conservative ceiling for planning
    min_capability="reasoning_medium",
)
def planner_role(**params) -> JobSpec:
    # ADR-0016: JobSpec carries context_fn + tools only; workspace/publication are
    # the capability pipeline's job (needs=[] => scratch workspace, no git, no
    # publication for this repoless task). The join reuses this same role in
    # mode="join" and aggregates the children's answers into answers.json via
    # write_file.
    _mode = str(params.get("mode") or "initial")
    return JobSpec(
        context_fn=_planner_context(_mode),
        tools=[
            "spawn",
            "read_file",
            "list_files",
            # join mode aggregates the children's answers into answers.json
            "write_file",
        ],
    )
