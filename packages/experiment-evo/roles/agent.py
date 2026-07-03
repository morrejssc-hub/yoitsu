from palimpsest.runtime.roles import JobSpec, context_spec, role


def _agent_context():
    # §2.5 single role / §11.4 reentrant parent: join_context is always included
    # so the reentrant scriptio can see child outcomes.  For the initial scriptio
    # join_context renders empty (no children yet) and is harmless.
    return context_spec(
        "prompts/agent.md",
        [
            {"type": "task_description"},
            {"type": "join_context"},
        ],
    )


@role(
    name="agent",
    description="General agent: solves tasks directly, decomposes by spawning sub-agents, or aggregates child outcomes in a reentrant scriptio",
    role_type="worker",
    min_cost=0.002,  # 2026-07-03 restart point: 0.005 starved the writer layer (P4 pilot; leaf true cost $0.002-0.004 under the 25%/level reserve tax); ~6 docs @ flash rate
    recommended_cost=0.40,
    max_cost=0.50,
    min_capability="reasoning_medium",
    needs=["git_workspace", "shared_dir", "corpus"],
)
def agent_role(**params) -> JobSpec:
    # ADR-0016: needs=["shared_dir"] wires the unified file tools (read_file/write_file/
    # list_files) injected by SharedDirCapability.  The per-spawn-tree shared_root (§11.1)
    # reaches this role via the YOITSU_SHARED_ROOT env var set by the orchestrator;
    # SharedDirCapability.setup() reads it from ctx.resources["shared_root"] as the
    # priority-1 shared-root path.
    #
    # §2.5 / §11.4: a single role handles the initial scriptio (spawns sub-agents),
    # the leaf scriptio (solves and writes answer), and the reentrant scriptio
    # (aggregates child outcomes and writes answers.json).  No mode flag needed;
    # the context_fn always includes join_context so the reentrant scriptio sees
    # child outcomes without branching on a mode param.
    return JobSpec(
        context_fn=_agent_context(),
        # read_file, write_file, list_files are injected by SharedDirCapability (needs=["shared_dir"])
        # and are prefix-aware (shared/ vs repo/).  Do NOT list them here as bundle tools —
        # the capability provides the authoritative, routing-capable versions.
        tools=["spawn"],
    )
