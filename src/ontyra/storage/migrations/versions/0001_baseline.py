"""Baseline: the schema frozen for 1.0.

Creates every table on an empty database. On a database made before the freeze it adds what an
older daemon had not defined yet, giving rows that exist the field's default or an empty value,
exactly as the daemon's start-up did until then. Nothing is removed.
"""

from ontyra.storage.migrations import Operations

revision = "0001"
down_revision = None
message = "baseline: the schema frozen for 1.0"


async def upgrade(op: Operations) -> None:
    await op.apply_snapshot(op.load("0001_baseline.json"))
