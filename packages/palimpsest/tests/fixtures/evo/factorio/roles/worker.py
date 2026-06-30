"""Factorio-specific worker role - shadows global worker for factorio bundle."""

from palimpsest.runtime.roles import role, JobSpec, context_spec


@role(
    name="worker",
    description="Factorio-specific worker role with RCON integration",
    role_type="worker",
)
def worker(**params):
    """Factorio team worker role definition.

    This shadows the global worker role for factorio bundle.
    Capability-based: no preparation_fn/publication_fn.
    """
    return JobSpec(
        context_fn=context_spec(
            system="You are a Factorio worker agent. Manage game state via RCON.",
            sections=[
                {
                    "kind": "static",
                    "content": "Use factorio_tool to interact with the game server.",
                }
            ],
        ),
        tools=["bash", "factorio_tool"],
    )
