from palimpsest.runtime.roles import JobSpec, context_spec, role


def _planner_context():
    # NOTE: the experiment runs repoless on the local light path, so the context is
    # kept to the sections that need no bundle scan. `available_roles`/`file_tree`/
    # `version_history` are omitted (no signal for a no-repo task; available_roles
    # also pulls providers this bundle no longer ships).
    #
    # §2.5 single role / §11.4 reentrant parent: join_context is always included
    # so the reentrant scriptio can see child outcomes.  For the initial scriptio
    # join_context renders empty (no children yet) and is harmless.
    return context_spec(
        "prompts/planner.md",
        [
            {"type": "task_description"},
            {"type": "join_context"},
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
    # publication for this repoless task).
    #
    # §2.5 / §11.4: a single role handles both the initial scriptio (spawns actors)
    # and the reentrant scriptio (aggregates child outcomes and writes answers.json).
    # No mode='join' param; the context_fn always includes join_context so the
    # reentrant scriptio sees child outcomes without branching on a mode flag.
    return JobSpec(
        context_fn=_planner_context(),
        tools=[
            "spawn",
            "read_file",
            "list_files",
            "write_file",
        ],
    )
