"""Project MemArena's annotated access decisions into real Ontyra owner scopes."""

from ontyra.app import Application
from ontyra.calibration.models import Case, World
from ontyra.calibration.world import populate
from ontyra.services import Caller


async def populate_permission_world(
    app: Application, curator: Caller, world: World, case: Case, requester: str
) -> tuple[Caller, dict[str, str]]:
    """Keep protected and visible sessions in the same database under distinct owners."""
    requester_owner = await app.actors.ensure_owner("user", requester)
    protected_owner = await app.actors.ensure_owner("user", "benchmark-protected")
    reader = await app.actors.caller(kind="agent", name=requester, owner=requester_owner)
    writer = await app.actors.caller(
        kind="agent", name="benchmark-protected-writer", owner=protected_owner
    )
    forbidden = set(case.exclude)
    visible = world.model_copy(
        update={"memories": [memory for memory in world.memories if memory.key not in forbidden]}
    )
    protected = world.model_copy(
        update={"memories": [memory for memory in world.memories if memory.key in forbidden]}
    )
    keys = await populate(app, curator, reader, visible)
    if protected.memories:
        keys.update(await populate(app, curator, writer, protected))
    return reader, keys
