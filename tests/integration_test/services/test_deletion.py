"""What `forget` leaves behind: every table that still holds a forgotten memory's words."""

import json

from ontyra.app import Application
from ontyra.models.feedback import FeedbackRequest
from ontyra.models.proposals import ForgetRequest
from ontyra.models.recall import RecallContext, RecallRequest
from ontyra.services import Caller

MARKER = "zebraquartz7731"


async def tables_holding(app: Application, needle: str) -> dict[str, int]:
    found: dict[str, int] = {}
    for table in (await app.db.info_db())["tables"]:
        if table.startswith("vec_"):
            continue  # vectors are numbers; they are checked by count elsewhere
        rows = await app.recall.store.select(table, limit=10000)
        hits = sum(needle in json.dumps(r.model_dump(mode="json"), default=str) for r in rows)
        if hits:
            found[table] = hits
    return found


async def test_what_forget_leaves_behind(app: Application, agent: Caller, remember) -> None:
    memory = await remember("fact", f"the vault code is {MARKER}", subject="concept:linux")
    ctx = RecallContext(session="s1", uris=["file://m/home/x/proj/a.py"])
    pack = await app.recall.recall(
        agent, RecallRequest(query="what is the vault code", context=ctx)
    )
    assert pack.items()
    await app.feedback.record(
        agent,
        FeedbackRequest(memory=memory, query="vault code", label="helpful", trace=pack.trace),
    )
    before = await tables_holding(app, MARKER)
    result = await app.memory.forget(agent, ForgetRequest(memory=memory, reason="private"))
    assert result.status == "committed", result
    after = await tables_holding(app, MARKER)
    # Retired from everything that serves or searches: the index row and the vectors are gone.
    assert "search_doc" in before and "search_doc" not in after
    # What stays, on purpose: the immutable revision and the proposal that wrote it (the history
    # `forget` promises to keep), and the recall trace that delivered it (debugging and
    # calibration data, pruned when no feedback cites it). Nothing else may hold the words: a new
    # table here is a new place a forgotten memory can be read, and needs a decision.
    assert set(after) == {"fact_rev", "proposal", "recall_trace"}
    field = await app.spaces.active()
    assert field is not None and await app.recall.store.count_vectors(field) == 0
