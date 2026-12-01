"""A model answering questions about an ingested document with `consult` as its only tool: does a
loop of lookups reach what one lookup does not? Scored on what the model *retrieved* across all its
calls (the same groups as `test_knowledge.py`), on whether it said "not stated" when the document
does not say, and on how many calls it spent. Needs `BENCH_LIVE=1`, `BENCH_KNOWLEDGE_URL` (and
`BENCH_KNOWLEDGE_TOKEN`)."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any

import httpx
import pytest

from evaluation_test.framework import agent as agent_module
from evaluation_test.framework.agent import load_contract, run_agent, tool_specs
from evaluation_test.framework.knowledge import fold, missing_groups
from evaluation_test.framework.models import load_knowledge_cases

URL = os.environ.get("BENCH_KNOWLEDGE_URL", "")
SYSTEM = (
    "You answer questions about a product datasheet. The only source is the `consult` tool, which "
    "looks things up in notes taken from the datasheet. Look things up as often as you need (a "
    "question about two things usually needs two specific lookups). Then answer in one or two "
    "sentences, using only what the notes say. If the notes do not say, answer exactly: not stated."
)
NOT_STATED = re.compile(
    r"not stated|not (?:mentioned|specified|provided|listed|documented|found|covered)"
    r"|(?:does|do) not (?:\w+ )?(?:say|state|specify|mention|list|include|support|have)"
    r"|no (?:information|mention|data)|isn't (?:stated|mentioned)",
    re.I,
)


@dataclass
class _Part:
    text: str


@dataclass
class _Result:
    content: list[_Part]
    structured_content: dict[str, Any]
    is_error: bool = False


class RestConsult:
    """`call_tool` over the daemon's REST route, so the loop needs no MCP session."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client

    async def call_tool(self, name: str, args: dict[str, Any], raise_on_error: bool = False) -> Any:
        assert name == "consult"
        r = await self.client.post("/v1/consult", json=args.get("request", args))
        body = r.json()
        return _Result([_Part(json.dumps(body, ensure_ascii=False))], body, r.status_code >= 400)


@pytest.mark.skipif(not URL, reason="set BENCH_KNOWLEDGE_URL to a daemon with the datasheet")
async def test_a_model_looks_things_up(chat, settings, recorder, capsys, monkeypatch) -> None:
    monkeypatch.setattr(agent_module, "RESULT_CHARS", 12000)
    token = os.environ.get("BENCH_KNOWLEDGE_TOKEN", "")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    consult = [t for t in load_contract("lite") if t["name"] == "consult"]
    tools = tool_specs(consult)
    cases = [c for c in load_knowledge_cases() if not settings.only or settings.only in c.id]
    rows: list[dict[str, Any]] = []
    async with httpx.AsyncClient(base_url=URL, headers=headers, timeout=120) as client:
        for case in cases:
            trace = await run_agent(
                chat,
                [{"role": "system", "content": SYSTEM}, {"role": "user", "content": case.q}],
                tools,
                RestConsult(client),
                max_steps=5,
            )
            forced = not trace.final
            if forced:  # out of steps: one last turn, no tools, to answer from what it found
                closing: list[Any] = [
                    *trace.messages,
                    {"role": "user", "content": "Answer now from what the notes said so far."},
                ]
                trace.final = (await chat.reply(closing, None)).text
            seen = [
                h["text"] + " " + " ".join(s.get("quote") or "" for s in h.get("sources", []))
                for e in trace.calls
                for h in e.data.get("hits", [])
            ]
            queries = [
                str(e.call.args.get("request", e.call.args).get("query", "")) for e in trace.calls
            ]
            if case.absent:
                passed = bool(NOT_STATED.search(trace.final)) and bool(trace.final)
            else:
                passed = not missing_groups(case, seen)
            rows.append(
                {
                    "variant": "agent",
                    "id": case.id,
                    "tags": [case.kind],
                    "split": case.split,
                    "passed": passed,
                    "problems": []
                    if passed
                    else ["retrieved too little" if not case.absent else "did not say not stated"],
                    "calls": len(queries),
                    "forced_answer": forced,
                    "queries": queries,
                    "args": [e.call.args for e in trace.calls],
                    "hits_per_call": [len(e.data.get("hits", [])) for e in trace.calls],
                    "answer": trace.final,
                    "answer_has_it": (
                        None
                        if case.absent
                        else all(any(fold(s) in fold(trace.final) for s in g) for g in case.must)
                    ),
                }
            )
    path = recorder("knowledge-agent", rows)
    with capsys.disabled():
        answerable = [r for r in rows if "absent" not in r["tags"]]
        absent = [r for r in rows if "absent" in r["tags"]]
        print(
            f"\nknowledge agent: retrieved {sum(r['passed'] for r in answerable)}/{len(answerable)}"
            f", absent {sum(r['passed'] for r in absent)}/{len(absent)}"
            f", calls/question {sum(r['calls'] for r in rows) / max(1, len(rows)):.1f}"
            f"  failed: {[r['id'] for r in rows if not r['passed']]}  -> {path}"
        )
