"""LongMemEval oracle-evidence adapter.

This profile deliberately bypasses extraction: answer-bearing and distractor messages are stored
as timestamped events, then Ontyra must retrieve the labelled evidence.  It therefore measures
retention, temporal eligibility, retrieval and packing, not answer generation or memory writing.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from benchmark_test.framework.coverage import Coverage, Source, describe
from ontyra.calibration.models import Case, MemorySpec, World


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Message(Strict):
    role: Literal["user", "assistant"]
    content: str
    has_answer: bool = False


class Item(Strict):
    question_id: str
    question_type: str
    question: str
    answer: str | int | float
    question_date: str
    answer_session_ids: list[str]
    haystack_session_ids: list[str]
    haystack_dates: list[str]
    haystack_sessions: list[list[Message]]


def load(path: Path) -> list[Item]:
    return [Item.model_validate(raw) for raw in json.loads(path.read_text(encoding="utf-8"))]


def _date(raw: str) -> datetime:
    return datetime.strptime(raw, "%Y/%m/%d (%a) %H:%M").replace(tzinfo=UTC)


def build(item: Item, *, split: Literal["tune", "holdout"] = "holdout") -> tuple[World, Case]:
    memories: list[MemorySpec] = []
    expected: list[str] = []
    for session_no, (date, messages) in enumerate(
        zip(item.haystack_dates, item.haystack_sessions, strict=True)
    ):
        for message_no, message in enumerate(messages):
            key = f"s{session_no:03d}-m{message_no:03d}"
            memories.append(
                MemorySpec(
                    key=key,
                    kind="event",
                    text=f"{message.role}: {message.content}",
                    fields={"occurred_at": _date(date).isoformat()},
                    valid_from=_date(date),
                    domain="longmemeval",
                )
            )
            if message.has_answer:
                expected.append(key)
    world = World(
        id=f"longmemeval-{item.question_id}",
        description="LongMemEval oracle evidence and distractor sessions",
        concepts=[],
        memories=memories,
        split=split,
    )
    case = Case(
        id=item.question_id,
        world=world.id,
        tags=["external", "longmemeval", item.question_type],
        split=split,
        why=f"LongMemEval oracle evidence for: {item.answer}",
        query=item.question,
        include=expected,
        strict=True,
    )
    return world, case


def oracle_evidence(world: World, expected: set[str]) -> str:
    """Render only the upstream-labelled evidence, bypassing retrieval and packing."""
    return "\n".join(memory.text for memory in world.memories if memory.key in expected)


def coverage(item: Item) -> Coverage:
    return describe(
        "longmemeval",
        item.question_id,
        ["external", item.question_type],
        "holdout",
        source=Source.EXTERNAL,
    )
