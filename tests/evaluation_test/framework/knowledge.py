"""Scoring retrieval over ingested knowledge: did the entries a lookup returned contain what the
answer needs? No model is involved, so a run is cheap and repeatable."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

import httpx

from evaluation_test.framework.models import KnowledgeCase
from ontyra.calibration.failures import first_failure

_FOLD = str.maketrans(
    {"\u2013": "-", "\u2212": "-", "\u2014": "-", "\u00a0": " ", "\u00d7": "x", "_": " ", "*": " "}
)


def fold(text: str) -> str:
    """Case, spacing and dash variants folded, so a hyphen and an en dash compare equal, and the
    markdown a model adds (`**T_A = 3**`) does not hide a value from the scorer."""
    return re.sub(r"\s+", " ", text.translate(_FOLD)).strip().lower()


def missing_groups(case: KnowledgeCase, texts: list[str]) -> list[list[str]]:
    """The groups of `case.must` that no entry satisfies."""
    folded = [fold(t) for t in texts]
    return [g for g in case.must if not any(fold(s) in t for s in g for t in folded)]


def first_rank(case: KnowledgeCase, texts: list[str]) -> int | None:
    """1-based rank by which the returned entries (best first) contain every group, or None."""
    for k in range(1, len(texts) + 1):
        if not missing_groups(case, texts[:k]):
            return k
    return None


# ---- where a missing answer was lost (plans/38; ontyra.calibration.failures) -------------------

# Evaluations against a live daemon say who they are, so plan 34's natural-usage counts can leave
# them out (a self-declared label: it works with an open daemon or a single token, not with
# per-credential accounts, where the credential's own name is the actor).
EVAL_ACTOR = "bench-eval"


def eval_headers(token: str = "") -> dict[str, str]:
    headers = {"X-Ontyra-Actor": EVAL_ACTOR, "X-Ontyra-Harness": "evaluation"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


LISTED = 500  # the most `GET /v1/memories` returns
WIDE = 50  # the most `consult` returns: what retrieval finds before the budget cuts it


def _has(group: list[str], texts: list[str]) -> bool:
    folded = [fold(t) for t in texts]
    return any(fold(s) in t for s in group for t in folded)


@dataclass
class Stored:
    """Texts of the caller's live memories and of superseded, retracted and expired ones.
    `complete`: `live` holds every live memory, so not finding a group there proves it absent;
    otherwise only finding it counts (`search` adds the hits for each group)."""

    live: list[str]
    gone: list[str]
    complete: bool = True

    def holds(self, group: list[str]) -> tuple[bool | None, bool | None]:
        """(stored at all, live)."""
        in_live, in_gone = _has(group, self.live), _has(group, self.gone)
        if in_live or in_gone:
            return True, in_live
        return (False, False) if self.complete else (None, None)


def lost_groups(
    case: KnowledgeCase,
    *,
    delivered: list[str],
    wide: list[str],
    stored: Stored,
    answer: str | None = None,
) -> dict[str, str]:
    """The stage each `must` group was lost at, for the groups that failed: not in what was
    delivered or, when `answer` is given, not in the answer. `wide`: what `consult` returns at its
    largest limit."""
    out: dict[str, str] = {}
    for group in case.must:
        got = _has(group, delivered)
        used = None if answer is None else _has(group, [answer])
        if got and (answer is None or used):
            continue
        written, live = stored.holds(group)
        stage = first_failure(
            stored=written, eligible=live, retrieved=_has(group, wide), delivered=got, used=used
        )
        out[" | ".join(group)] = stage or "unknown"
    return out


async def store_texts(client: httpx.AsyncClient, cases: list[KnowledgeCase]) -> Stored:
    """What the store holds, read through the API: the listings, plus (when the live listing is
    cut off) a full-text search for every answer string of the cases."""

    async def listed(status: str) -> list[str]:
        r = await client.get("/v1/memories", params={"status": status, "limit": LISTED})
        r.raise_for_status()
        return [m["text"] + " " + json.dumps(m["content"], ensure_ascii=False) for m in r.json()]

    live = await listed("active")
    gone = [t for s in ("superseded", "retracted", "expired") for t in await listed(s)]
    if len(live) < LISTED:
        return Stored(live, gone)
    for text in sorted({s for c in cases for g in c.must for s in g}):
        r = await client.post("/v1/search", json={"query": text, "limit": 20})
        r.raise_for_status()
        live += [h["text"] for h in r.json()["hits"]]
    return Stored(live, gone, complete=False)


async def wide_consult(
    client: httpx.AsyncClient, query: str | dict[str, Any] | list[dict[str, Any]]
) -> list[str]:
    """What `consult` finds at the widest limit: for a question, or for the requests (query,
    topic, ...) an agent actually sent, whose results are pooled."""
    requests: list[dict[str, Any]]
    if isinstance(query, str):
        requests = [{"query": query}]
    elif isinstance(query, dict):
        requests = [query]
    else:
        requests = query
    texts: list[str] = []
    for request in requests:
        r = await client.post("/v1/consult", json={**request, "limit": WIDE})
        r.raise_for_status()
        texts += hit_texts(r.json()["hits"])
    return texts


def hit_texts(hits: list[dict[str, Any]]) -> list[str]:
    return [
        h["text"] + " " + " ".join(s.get("quote") or "" for s in h.get("sources", [])) for h in hits
    ]
