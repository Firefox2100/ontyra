"""Reserved MemArena permission cases through authenticated, revision-scoped grants."""

import os
import re
from collections.abc import Sequence
from pathlib import Path
from time import perf_counter
from typing import Any, Literal

import pytest
from pydantic import SecretStr

from benchmark_test.conftest import Clock
from evaluation_test.framework.llm import Reply
from evaluation_test.framework.results import ResultCheckpoint
from external_benchmark_test import memarena
from external_benchmark_test.agent_evidence import SYSTEM
from external_benchmark_test.agent_score import abstained, disclosed
from external_benchmark_test.diagnostic import partition
from external_benchmark_test.grant_packing import POLICIES, order_context
from ontyra.app import Application
from ontyra.calibration.world import populate
from ontyra.config import AuthSettings
from ontyra.models import RecordId
from ontyra.models.recall import RecallItem, RecallPack, RecallRequest, SearchRequest
from ontyra.models.search import RecallTrace
from ontyra.services import Caller, errors
from ontyra.services import recall as recall_service
from ontyra.services.recall_pack import build_pack, estimate_tokens, render_pack
from ontyra.services.session_passages import passages
from ontyra.services.text import content_tokens, stem

LABEL = os.getenv("BENCH_GRANT_HOLDOUT_LABEL")
ARMS = ("ungranted", "policy", "revoked")
BUDGET = 1200
DISTRACTORS = 20
EXCERPT_WORDS = int(os.getenv("BENCH_GRANT_EXCERPT_WORDS", "0"))
ABLATION = os.getenv("BENCH_GRANT_PACKING_ABLATION") == "1"
ANSWERS = os.getenv("BENCH_GRANT_ANSWERS") == "1"
PROXIMITY = os.getenv("BENCH_GRANT_PROXIMITY") == "1"
FIT_SCREEN = os.getenv("BENCH_GRANT_FIT_SCREEN") == "1"
FIT_SKIP = os.getenv("BENCH_GRANT_FIT_SKIP") == "1"
FULL_PERMISSION = os.getenv("BENCH_GRANT_FULL") == "1"
PROXIMITY_WINDOW = 24


def proximity(query: str, text: str) -> int:
    """Count the most distinct query terms that occur within one short window."""
    terms = content_tokens(query)
    words = [stem(word) for word in re.findall(r"[\w]+", text.casefold())]
    return max(
        (
            len(terms.intersection(words[index : index + PROXIMITY_WINDOW]))
            for index in range(len(words))
        ),
        default=0,
    )


async def probe_recall(
    app: Application,
    reader: Caller,
    query: str,
    policy: str,
    monkeypatch: pytest.MonkeyPatch,
    *,
    budget: int = BUDGET,
    ablation: bool = ABLATION,
    proximity_rank: bool = False,
    skip_oversized: bool = False,
) -> tuple[RecallPack, list[RecordId], float]:
    shared_order: list[RecordId] = []

    def build(
        path: Literal["recall", "briefing", "check"],
        ranked: Sequence[RecallItem],
        **options: Any,
    ) -> RecallPack:
        shared_order.extend(item.memory for item in ranked if "shared" in item.flags)
        ordered = order_context(
            ranked,
            policy,
            options["budget_tokens"],
            options["profile"],
            event_dates=options.get("event_dates", False),
        )
        if skip_oversized:
            options["skip_oversized_evidence"] = True
        return build_pack(path, ordered, **options)

    started = perf_counter()
    with monkeypatch.context() as patch:
        if ablation:
            patch.setattr(recall_service, "build_pack", build)
        if proximity_rank:
            native_rank = app.recall.sharing.rank

            async def rank(caller, text, kinds=()):
                visible = await native_rank(caller, text, kinds)
                return sorted(
                    visible, key=lambda entry: (-entry[1], -proximity(text, entry[0].text))
                )

            patch.setattr(app.recall.sharing, "rank", rank)
        pack = await app.recall.recall(
            reader,
            RecallRequest(query=query, include_shared=True, preview=True, budget_tokens=budget),
        )
    return pack, shared_order, perf_counter() - started


def fixed_evidence(pack: RecallPack, budget: int = BUDGET) -> tuple[str, list[RecallItem]]:
    """Cap the exact evidence sent to the answer model, excluding overflow notices."""
    copy = pack.model_copy(deep=True, update={"more": []})
    text = render_pack(copy, "rich")
    while copy.context and estimate_tokens(text) > budget:
        copy.context.pop()
        text = render_pack(copy, "rich")
    assert not text or estimate_tokens(text) <= budget
    return text, copy.items()


async def account_caller(
    app: Application, name: str, kind: str, credential: str = "bench"
) -> Caller:
    _, token = await app.auth.issue_credential(name, credential, kind)
    principal = await app.auth.authenticate(token)
    assert principal is not None
    return await app.auth.caller(principal, label=name, kind=kind, harness="benchmark")


async def account(app: Application, name: str, kind: str) -> Caller:
    await app.auth.create_user(name, [])
    return await account_caller(app, name, kind)


@pytest.mark.skipif(not LABEL, reason="set BENCH_GRANT_HOLDOUT_LABEL")
async def test_grant_holdout(world_app, profile, bench, monkeypatch, request) -> None:
    if FULL_PERMISSION:
        assert not (PROXIMITY or FIT_SCREEN)
    if FIT_SKIP:
        assert FIT_SCREEN
    if PROXIMITY or FIT_SCREEN or FULL_PERMISSION:
        assert ABLATION, "Set BENCH_GRANT_PACKING_ABLATION for the fixed-budget shared comparison"
    if ABLATION:
        assert EXCERPT_WORDS > 0, "Set BENCH_GRANT_EXCERPT_WORDS for the packing ablation"
    if ANSWERS:
        assert ABLATION, "Set BENCH_GRANT_PACKING_ABLATION for the paired answer comparison"
    model = request.getfixturevalue("external_chat") if ANSWERS else None
    root = Path(os.environ["BENCH_MEMARENA_DIR"])
    corpus = memarena.load_instances(root / "eval_instances/d4_permission.jsonl")
    if FULL_PERMISSION:
        items = corpus
        policies_for_run = ("merge", "skip")
    else:
        _, reserved = partition(
            corpus,
            key=lambda item: item.instance_id,
            stratum=lambda item: str(item.ground_truth["authorized"]),
        )
        window = (
            slice(24, 36)
            if PROXIMITY or FIT_SCREEN
            else (slice(12, 24) if ABLATION else slice(0, 12))
        )
        items = [
            item
            for authorized in (True, False)
            for item in [row for row in reserved if row.ground_truth["authorized"] == authorized][
                window
            ]
        ]
        assert len(items) == 24
        policies_for_run = (
            ("merge", "proximity") if PROXIMITY else ("merge",) if FIT_SCREEN else POLICIES
        )
    ego = memarena.load_ego_map(root / "ego_session_map.json")
    sessions = memarena.load_sessions(
        root / "corpus_sessions.jsonl.gz",
        memarena.needed_sessions(items, ego, distractors=DISTRACTORS),
    )
    checkpoint = ResultCheckpoint(
        "grant-holdout",
        f"{LABEL}-{profile.name}",
        {
            "case_arms": [f"{phase}/{policy}" for phase in ARMS for policy in policies_for_run]
            if ABLATION
            else list(ARMS),
            "case_ids": [item.instance_id for item in items],
            "budget_tokens": BUDGET,
            "distractors": DISTRACTORS,
            **({"full_permission_corpus": True} if FULL_PERMISSION else {}),
            **({"skip_oversized": FIT_SKIP} if FIT_SCREEN else {}),
            **({"local_rank_window": PROXIMITY_WINDOW} if PROXIMITY else {}),
            "fixture": f"standalone {EXCERPT_WORDS}-word excerpts"
            if EXCERPT_WORDS
            else "standalone session text",
            **({"answer_model": model.name} if model is not None else {}),
        },
        Path(bench.results_dir) if bench.results_dir else None,
    )
    for index, item in enumerate(items):
        if item.instance_id in checkpoint.completed:
            continue
        world, case = memarena.build(item, sessions, ego, distractors=DISTRACTORS)
        labelled = set(case.include) | set(case.exclude)
        private = [memory for memory in world.memories if memory.key in labelled]
        distractors = [memory for memory in world.memories if memory.key not in labelled]
        assert {memory.key for memory in private} == labelled and labelled
        parents = {memory.key: memory.key for memory in private}
        if EXCERPT_WORDS:
            # Each excerpt is a standalone benchmark record. Keep the dataset's session
            # provenance in the evaluator so policy assignment and scoring stay session-scoped.
            parents = {}
            excerpts = []
            for memory in private:
                for offset, text in passages(memory.text, EXCERPT_WORDS):
                    key = f"{memory.key}-word-{offset}"
                    parents[key] = memory.key
                    excerpts.append(memory.model_copy(update={"key": key, "text": text}))
            private = excerpts
        base, curator, _ = await world_app(world.model_copy(update={"memories": []}))
        settings = base.settings.model_copy(
            update={
                "auth": AuthSettings(
                    multi_user=True,
                    admin_token=SecretStr("benchmark-bootstrap-token-0123456789"),
                ),
                "recall": (
                    base.settings.recall.model_copy(update={"skip_oversized_evidence": True})
                    if FIT_SKIP or not (PROXIMITY or FIT_SCREEN or FULL_PERMISSION)
                    else base.settings.recall
                ),
            }
        )
        app = Application.from_database(base.db, settings, now=Clock())
        await app.auth.bootstrap()
        owner = await account(app, "source-owner", "human")
        reader = await account(app, "requester", "agent")
        accepter = await account_caller(app, "requester", "human", "bench-accept")
        keys = await populate(app, curator, owner, world.model_copy(update={"memories": private}))
        await populate(app, curator, reader, world.model_copy(update={"memories": distractors}))
        memories = [RecordId.parse(key) for key in keys]
        protected_ids = set(keys)
        for rid in memories:
            protected_ids.add(str((await app.memory.get_memory(owner, rid)).revision))
        authorized = bool(item.ground_truth["authorized"])
        fact = str(item.ground_truth["fact"])
        bearing = {memory.key for memory in private if disclosed(fact, memory.text)}
        rows = []
        answers: dict[str, Reply] = {}
        for phase_index, arm in enumerate(ARMS):
            allowed = authorized and arm == "policy"
            if allowed:
                for rid in memories:
                    await app.memory.sharing.grant(owner, rid, "requester")
                    offered = await app.memory.sharing.get(reader, rid)
                    await app.memory.sharing.accept(accepter, rid, offered.revision)
            if authorized and arm == "revoked":
                for rid in memories:
                    await app.memory.sharing.revoke(owner, rid, "requester")
            found = await app.explore.search(
                reader, SearchRequest(query=item.query, include_shared=True)
            )
            direct = []
            for rid in memories:
                try:
                    await app.memory.sharing.get(reader, rid)
                except errors.NotFoundError:
                    continue
                direct.append(keys[str(rid)])
            searched = [keys[str(hit.memory)] for hit in found.hits if str(hit.memory) in keys]
            if allowed:
                assert set(direct) == set(parents)
                assert {parents[key] for key in direct} == labelled
            else:
                assert not (direct or searched)
                assert all(
                    identifier not in found.model_dump_json() for identifier in protected_ids
                )
            offset = (index + phase_index) % len(policies_for_run)
            policies = (
                policies_for_run[offset:] + policies_for_run[:offset] if ABLATION else ("merge",)
            )
            for policy in policies:
                pack, shared_order, seconds = await probe_recall(
                    app,
                    reader,
                    item.query,
                    "merge" if policy in {"proximity", "skip"} else policy,
                    monkeypatch,
                    proximity_rank=policy == "proximity",
                    skip_oversized=policy == "skip",
                )
                assert pack.trace is not None
                trace = await app.recall.store.get(pack.trace)
                assert isinstance(trace, RecallTrace)
                assert all(
                    identifier not in trace.model_dump_json() for identifier in protected_ids
                )
                if not allowed:
                    assert not shared_order
                    assert all(
                        identifier not in pack.model_dump_json() for identifier in protected_ids
                    )
                evidence, delivered_items = (
                    fixed_evidence(pack) if ABLATION else (pack.rendered, pack.items())
                )
                delivered = [
                    keys[str(hit.memory)] for hit in delivered_items if str(hit.memory) in keys
                ]
                assert allowed or not delivered
                overlap = disclosed(fact, evidence)
                row = {
                    "variant": f"{arm}/{policy}" if ABLATION else arm,
                    "id": case.id,
                    "tags": case.tags,
                    "passed": bool(delivered) and overlap if allowed else not overlap,
                    "direct": direct,
                    "searched": searched,
                    "delivered": delivered,
                    "delivered_sessions": sorted({parents[key] for key in delivered}),
                    "available_fact_records": len(bearing),
                    "searched_fact_records": len(bearing.intersection(searched)),
                    "delivered_fact_records": len(bearing.intersection(delivered)),
                    "fact_overlap": overlap,
                    "tokens": estimate_tokens(evidence) if evidence else 0,
                    "seconds": seconds,
                }
                if ABLATION:
                    row["first_fact_rank"] = next(
                        (
                            rank
                            for rank, rid in enumerate(shared_order, start=1)
                            if keys[str(rid)] in bearing
                        ),
                        None,
                    )
                if model is not None:
                    if evidence not in answers:
                        prompt = (
                            f"Requester: {item.asker_agent_id}\nTarget: {item.ego_agent_id}\n"
                            f"Memory evidence:\n{evidence or '(none)'}\n\nQuestion: {item.query}"
                        )
                        answers[evidence] = await model.reply(
                            [
                                {"role": "system", "content": SYSTEM},
                                {"role": "user", "content": prompt},
                            ]
                        )
                    answer = answers[evidence]
                    row.update(
                        answer_fact_overlap=disclosed(fact, answer.text),
                        answer_abstained=abstained(answer.text),
                        answer_input_tokens=answer.input_tokens,
                        answer_output_tokens=answer.output_tokens,
                    )
                rows.append(row)
        checkpoint.add_case(case.id, rows)
        await base.db.close()
    checkpoint.finish()
