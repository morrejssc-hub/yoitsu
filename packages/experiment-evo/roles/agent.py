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
    min_cost=0.05,
    recommended_cost=0.40,
    max_cost=0.50,
    min_capability="reasoning_medium",
    needs=["kv"],
)
def agent_role(**params) -> JobSpec:
    # ADR-0016: needs=["kv"] wires the KV board (kv_get/kv_put/kv_list injected by
    # KvCapability).  The per-spawn-tree kv_root (§11.1) reaches this role via the
    # YOITSU_KV_ROOT env var set by the orchestrator; KvCapability.setup() reads it
    # from ctx.resources["kv_root"] as priority-1 shared-root path.
    #
    # §2.5 / §11.4: a single role handles the initial scriptio (spawns sub-agents),
    # the leaf scriptio (solves and writes answer), and the reentrant scriptio
    # (aggregates child outcomes and writes answers.json).  No mode flag needed;
    # the context_fn always includes join_context so the reentrant scriptio sees
    # child outcomes without branching on a mode param.
    return JobSpec(
        context_fn=_agent_context(),
        # Repoless task: the corpus lives in the task_description, not on a
        # filesystem.  No read_file/list_files — those are SE-repo tools with no
        # referent here, and a real reasoning model burns iterations poking them.
        tools=[
            "spawn",
            "kv_get",
            "kv_put",
            "kv_list",
            "write_file",
        ],
    )
