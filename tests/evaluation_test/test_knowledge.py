"""Retrieval over ingested knowledge: for each question about a document, does `consult` return
the entries that hold the answer? Runs against a daemon that has the document ingested, so it
needs `BENCH_KNOWLEDGE_URL` (and `BENCH_KNOWLEDGE_TOKEN`); no model is called. Absent-fact
questions are not scored here (they need an answering model)."""

from __future__ import annotations

import os

import httpx
import pytest

from evaluation_test.framework.knowledge import (
    eval_headers,
    first_rank,
    hit_texts,
    lost_groups,
    missing_groups,
    store_texts,
    wide_consult,
)
from evaluation_test.framework.models import load_knowledge_cases
from ontyra.calibration.failures import tally

URL = os.environ.get("BENCH_KNOWLEDGE_URL", "")
LIMITS = (1, 3, 8)


@pytest.mark.skipif(
    not URL, reason="set BENCH_KNOWLEDGE_URL to a daemon with the datasheet ingested"
)
async def test_consult_finds_the_answer(settings, recorder, capsys) -> None:
    token = os.environ.get("BENCH_KNOWLEDGE_TOKEN", "")
    headers = eval_headers(token)
    cases = [c for c in load_knowledge_cases() if not c.absent]
    cases = [c for c in cases if not settings.only or settings.only in c.id]
    rows: list[dict] = []
    async with httpx.AsyncClient(base_url=URL, headers=headers, timeout=60) as client:
        stored = await store_texts(client, cases)
        for case in cases:
            r = await client.post("/v1/consult", json={"query": case.q, "limit": max(LIMITS)})
            r.raise_for_status()
            hits = r.json()["hits"]
            texts = hit_texts(hits)
            rank = first_rank(case, texts)
            lost = (
                {}
                if rank is not None
                else lost_groups(
                    case,
                    delivered=texts,
                    wide=await wide_consult(client, case.q),
                    stored=stored,
                )
            )
            rows.append(
                {
                    "variant": "consult",
                    "id": case.id,
                    "tags": [case.kind],
                    "split": case.split,
                    "passed": rank is not None and rank <= 8,
                    "rank": rank,
                    "lost": lost,
                    "hits": [h["text"] for h in hits],
                }
            )
    path = recorder("knowledge", rows)
    with capsys.disabled():
        line = ", ".join(
            f"hit@{k} {sum(1 for r in rows if r['rank'] and r['rank'] <= k)}/{len(rows)}"
            for k in LIMITS
        )
        stages = tally(v for r in rows for v in r["lost"].values())
        print(f"\nknowledge consult: {line}  lost at {stages}  -> {path}")


@pytest.mark.skipif(
    not URL, reason="set BENCH_KNOWLEDGE_URL to a daemon with the datasheet ingested"
)
async def test_consult_in_parts(settings, recorder, capsys) -> None:
    """The same questions asked as a loop would: one `consult` per sub-question, the entries pooled.
    The sub-questions are written by hand, so this is what a multi-round agent can reach at best.
    The budget is the one-call budget (8 entries) shared between the parts."""
    token = os.environ.get("BENCH_KNOWLEDGE_TOKEN", "")
    headers = eval_headers(token)
    cases = [c for c in load_knowledge_cases() if c.parts]
    cases = [c for c in cases if not settings.only or settings.only in c.id]
    rows: list[dict] = []
    async with httpx.AsyncClient(base_url=URL, headers=headers, timeout=60) as client:
        stored = await store_texts(client, cases)
        for case in cases:
            each = max(1, 8 // len(case.parts))
            texts: list[str] = []
            for part in case.parts:
                r = await client.post("/v1/consult", json={"query": part, "limit": each})
                r.raise_for_status()
                texts += hit_texts(r.json()["hits"])
            wide = [t for part in case.parts for t in await wide_consult(client, part)]
            lost = lost_groups(case, delivered=texts, wide=wide, stored=stored)
            rows.append(
                {
                    "variant": "parts",
                    "id": case.id,
                    "tags": [case.kind],
                    "split": case.split,
                    "passed": not missing_groups(case, texts),
                    "rank": None,
                    "lost": lost,
                    "hits": texts,
                }
            )
    path = recorder("knowledge-parts", rows)
    with capsys.disabled():
        passed = sum(1 for r in rows if r["passed"])
        failed = [r["id"] for r in rows if not r["passed"]]
        stages = tally(v for r in rows for v in r["lost"].values())
        print(f"\nknowledge parts: {passed}/{len(rows)} {failed} lost at {stages} -> {path}")
