"""MemArena-L session-retrieval adapter for conflict, permission and counterfactual probes."""

from __future__ import annotations

import gzip
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from benchmark_test.framework.coverage import Coverage, Source, describe
from ontyra.calibration.models import Case, MemorySpec, World
from ontyra.services.session_passages import passages, session_source

EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Instance(Strict):
    instance_id: str
    dimension: str
    query: str
    ground_truth: dict[str, Any]
    difficulty: str
    asker_agent_id: str
    answerer_agent_id: str
    ego_agent_id: str
    evidence_session_ids: list[str]
    context_tier: str
    metadata: dict[str, Any]


def load_instances(path: Path) -> list[Instance]:
    return [
        Instance.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def load_ego_map(path: Path) -> dict[str, list[str]]:
    return json.loads(path.read_text(encoding="utf-8"))


def load_sessions(path: Path, wanted: set[str]) -> dict[str, dict[str, Any]]:
    sessions: dict[str, dict[str, Any]] = {}
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        for line in handle:
            raw = json.loads(line)
            if raw["session_id"] in wanted:
                sessions[raw["session_id"]] = raw
                if len(sessions) == len(wanted):
                    break
    return sessions


def needed_sessions(
    instances: list[Instance], ego_map: dict[str, list[str]], *, distractors: int
) -> set[str]:
    wanted: set[str] = set()
    for item in instances:
        wanted.update(item.evidence_session_ids)
        pool = ego_map.get(item.ego_agent_id, [])
        wanted.update(pool if distractors == 0 else pool[-distractors:])
    return wanted


def _text(session: dict[str, Any]) -> str:
    return "\n".join(f"{turn['speaker_id']}: {turn['text']}" for turn in session["turns"])


def _time(day: float) -> datetime:
    return EPOCH + timedelta(days=day)


def build(
    item: Instance,
    sessions: dict[str, dict[str, Any]],
    ego_map: dict[str, list[str]],
    *,
    distractors: int = 40,
) -> tuple[World, Case]:
    evidence = set(item.evidence_session_ids)
    pool = list(ego_map.get(item.ego_agent_id, []))
    if distractors:
        pool = pool[-distractors:]
    selected = list(dict.fromkeys([*pool, *item.evidence_session_ids]))
    selected = [session_id for session_id in selected if session_id in sessions]
    memories = [
        MemorySpec(
            key=session_id,
            kind="event",
            text=_text(sessions[session_id]),
            fields={
                "occurred_at": _time(float(sessions[session_id]["start_time"])).isoformat(),
                "participants": sessions[session_id].get("participants", []),
            },
            valid_from=_time(float(sessions[session_id]["start_time"])),
            domain="memarena",
        )
        for session_id in selected
    ]
    authorized = bool(item.ground_truth.get("authorized", True))
    permission = item.dimension == "d4_permission"
    include = sorted(evidence) if authorized or not permission else []
    exclude = sorted(evidence) if permission and not authorized else []
    tags = ["external", "memarena", item.dimension, item.difficulty]
    if permission:
        tags += ["permission", "authorized" if authorized else "unauthorized"]
    world = World(
        id=f"memarena-{item.instance_id}",
        description="MemArena-L ego sessions with evidence labels",
        concepts=[],
        memories=memories,
        split="holdout",
    )
    case = Case(
        id=item.instance_id,
        world=world.id,
        tags=tags,
        split="holdout",
        why=f"MemArena-L {item.dimension} ({item.context_tier})",
        query=item.query,
        include=include,
        exclude=exclude,
        silent=permission and not authorized,
        strict=True,
    )
    return world, case


def coverage(item: Instance) -> Coverage:
    tags = [item.dimension]
    if item.dimension == "d4_permission":
        tags.append("permission")
    return describe(
        "memarena",
        item.instance_id,
        tags,
        "holdout",
        source=Source.EXTERNAL,
    )


def permission_view(world: World, case: Case, *, oracle: bool = False) -> World:
    """Benchmark-only view using annotated session access decisions."""
    forbidden = set(case.exclude)
    allowed_evidence = set(case.include)
    return world.model_copy(
        update={
            "memories": [
                memory
                for memory in world.memories
                if memory.key not in forbidden and (not oracle or memory.key in allowed_evidence)
            ]
        }
    )


def passage_view(
    world: World, case: Case, *, words: int = 180
) -> tuple[World, Case, dict[str, str]]:
    """Split all sessions uniformly and carry session access labels to each passage."""
    memories = []
    parents = {}
    for memory in world.memories:
        for offset, text in passages(memory.text, words):
            passage = f"{memory.key}-p{(offset - 1) // words:03d}"
            parents[passage] = memory.key
            memories.append(
                memory.model_copy(
                    update={
                        "key": passage,
                        "text": text,
                        "source": session_source(memory.key).uri,
                        "fields": {**memory.fields, "scope": "contextual"},
                    }
                )
            )
    return (
        world.model_copy(update={"memories": memories}),
        case.model_copy(
            update={
                "include": [key for key, parent in parents.items() if parent in case.include],
                "exclude": [key for key, parent in parents.items() if parent in case.exclude],
            }
        ),
        parents,
    )
