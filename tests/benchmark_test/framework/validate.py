"""Consistency checks over benchmark data (no database, no model)."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from ontyra.calibration.models import TRAPS, Case, MemorySpec, World
from ontyra.models.ontology import concept_slug
from ontyra.models.uri import canonical_uri
from ontyra.services.text import coverage


def _concept_refs(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value.startswith("concept:") else []
    if isinstance(value, list):
        return [r for v in value for r in _concept_refs(v)]
    if isinstance(value, dict):
        return [r for v in value.values() for r in _concept_refs(v)]
    return []


def world_problems(world: World) -> list[str]:
    problems: list[str] = []
    known = world.concept_ids
    names = known | {concept_slug(a) for c in world.concepts for a in c.aliases}
    labels = [concept_slug(c.label) for c in world.concepts]
    problems += [
        f"duplicate concept {c}" for c in sorted({c for c in labels if labels.count(c) > 1})
    ]
    for rel in world.relations:
        for end in (rel.source, rel.target):
            if concept_slug(end) not in names:
                problems.append(
                    f"relation {rel.source} {rel.relation} {rel.target}: unknown {end!r}"
                )
    seen: set[str] = set()
    kinds = {m.key: m.kind for m in world.memories}
    about_of = {m.key: world.fields_of(m).get("about", []) for m in world.memories}
    for mem in world.memories:
        if mem.duplicate_of and mem.duplicate_of not in seen:
            problems.append(
                f"{mem.key}: duplicate_of {mem.duplicate_of!r} is not an earlier memory"
            )
        elif mem.duplicate_of and kinds[mem.duplicate_of] != mem.kind:
            problems.append(
                f"{mem.key}: a duplicate must be of the same kind as {mem.duplicate_of!r}"
            )
        for label in ("update_of", "agrees_with", "sibling_of"):
            target = getattr(mem, label)
            if target and target not in seen:
                problems.append(f"{mem.key}: {label} {target!r} is not an earlier memory")
            elif target and kinds[target] != mem.kind:
                problems.append(f"{mem.key}: {label} {target!r} is of another kind")
        if mem.update_of and set(about_of[mem.update_of]) != set(about_of[mem.key]):
            problems.append(f"{mem.key}: an update is about the same things as {mem.update_of!r}")
        if mem.agrees_with and set(about_of[mem.agrees_with]) & set(about_of[mem.key]):
            problems.append(f"{mem.key}: agreement is across subjects, but it shares one")
        if mem.key in seen:
            problems.append(f"duplicate memory key {mem.key}")
        for ref in [mem.supersedes, *[link.target for link in mem.links]]:
            if ref and ref not in seen:
                problems.append(f"{mem.key}: refers to {ref!r}, which is not an earlier memory")
        try:
            resolved = world.fields_of(mem)
        except ValueError as exc:
            problems.append(str(exc))
            continue
        for ref in _concept_refs(resolved):
            if ref.removeprefix("concept:") not in known:
                problems.append(f"{mem.key}: unknown concept {ref!r}")
        for anchor in resolved.get("anchors", []):
            try:
                canonical_uri(anchor["uri"])
            except ValueError as exc:
                problems.append(f"{mem.key}: {exc}")
        problems += [f"{mem.key}: unknown trap {t!r}" for t in mem.trap if t not in TRAPS]
        seen.add(mem.key)
    return problems


def case_problems(cases: list[Case], worlds: dict[str, World]) -> list[str]:
    problems: list[str] = []
    ids = [c.id for c in cases]
    problems += [f"duplicate case id {i}" for i in sorted({i for i in ids if ids.count(i) > 1})]
    for case in cases:
        world = worlds.get(case.world)
        if world is None:
            problems.append(f"{case.id}: unknown world {case.world!r}")
            continue
        keys = {m.key for m in world.memories}
        kinds = {m.key: m.kind for m in world.memories}
        for step in [case, *case.then]:
            named = [
                *step.include,
                *step.exclude,
                *step.allow,
                *step.checks,
                *step.caveats,
                *step.revisions,
                *(step.notices or ()),
                *step.procedure_order,
                *step.procedure_rates,
                *step.correct,
                *step.forget,
            ]
            problems += [f"{case.id}: unknown memory key {k!r}" for k in named if k not in keys]
            for prefix in step.allow_prefix:
                if not any(k.startswith(prefix) for k in keys):
                    problems.append(f"{case.id}: allow_prefix {prefix!r} matches no memory")
            both = set(step.include) & set(step.exclude)
            problems += [f"{case.id}: {k!r} is both included and excluded" for k in sorted(both)]
            if step.silent and step.include:
                problems.append(f"{case.id}: silent but includes keys")
            if step.silent and step.notices:
                problems.append(f"{case.id}: silent but expects notices")
            if step.abstain is not None and not step.silent:
                problems.append(f"{case.id}: abstain needs silent")
            for key in step.procedure_order:
                if kinds[key] != "procedure":
                    problems.append(f"{case.id}: procedure_order names non-procedure {key!r}")
            for key in step.procedure_rates:
                if kinds[key] != "procedure":
                    problems.append(f"{case.id}: procedure_rates names non-procedure {key!r}")
            if step.mode == "check" and not step.query:
                problems.append(f"{case.id}: a check needs a query")
            if step.mode == "recall" and not step.query:
                problems.append(f"{case.id}: a recall needs a query")
            for concept in (s.concept for s in step.context.signals):
                if concept_slug(concept) not in world.concept_ids | {
                    concept_slug(a) for c in world.concepts for a in c.aliases
                }:
                    problems.append(f"{case.id}: unknown signal concept {concept!r}")
        if "paraphrase" in case.tags:
            texts = {m.key: memory_text(m) for m in world.memories}
            for key in case.include:
                shared = coverage(case.query or "", texts[key])
                if shared > PARAPHRASE_MAX_OVERLAP:
                    problems.append(
                        f"{case.id}: a paraphrase must not reuse the memory's words "
                        f"({shared:.2f} of the query's words appear in {key})"
                    )
    return problems


PARAPHRASE_MAX_OVERLAP = 0.2  # share of the query's content words found in the memory


_STRUCTURAL = {
    "about",
    "anchors",
    "qualifiers",
    "strength",
    "polarity",
    "decided_at",
    "occurred_at",
    "due",
    "state",
    "expires_at",
    "subject",
    "alternatives",
    "participants",
}


def _leaves(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [x for v in value for x in _leaves(v)]
    if isinstance(value, dict):
        return [x for v in value.values() for x in _leaves(v)]
    return []


def memory_text(mem: MemorySpec) -> str:
    """Approximately what lexical search sees: the text and the kind's own free-text fields."""
    own = {k: v for k, v in mem.fields.items() if k not in _STRUCTURAL}
    return " ".join([mem.text, *_leaves(own)])


def overlap(case: Case, world: World) -> float | None:
    """The smallest share of the query's words found in any expected memory (None: no query)."""
    texts = {m.key: memory_text(m) for m in world.memories}
    shares = [coverage(case.query or "", texts[k]) for k in case.include if k in texts]
    return min(shares) if shares and case.query else None


def matrix(world: World) -> dict[str, dict[str, int]]:
    """Memories per domain group (the part-file prefix) and kind."""
    out: dict[str, dict[str, int]] = {}
    for mem in world.memories:
        group = mem.domain.split("-")[0]
        row = out.setdefault(group, {})
        row[mem.kind] = row.get(mem.kind, 0) + 1
    return out


def trap_counts(world: World) -> dict[str, int]:
    counts: dict[str, int] = {}
    for mem in world.memories:
        for trap in mem.trap:
            counts[trap] = counts.get(trap, 0) + 1
    return counts


# A risk tag needs enough holdout cases for one case not to move its rate by a double-digit
# percentage point. Tags absent here still have to reach the generic two-case floor.
HOLDOUT_MINIMUMS: dict[str, int] = {
    "temporal": 10,
    "validity": 2,
    "abstain": 4,
    "procedure": 2,
    "contradiction": 2,
    "lineage": 2,
    "workspace": 2,
    "session": 1,
    "subagent": 1,
    "notice": 1,
    "correction": 1,
    "forget": 1,
    "version": 1,
    "prerequisite": 1,
    "interplay": 1,
    "silence": 2,
    "lifecycle": 2,
    "ontology": 2,
}


def coverage_report(cases: list[Case], world: World) -> dict[str, list[str]]:
    """Memories no case includes, excludes or allows (dead weight), and tags by case count."""
    used: set[str] = set()
    tags: dict[str, int] = defaultdict(int)
    holdout: dict[str, int] = defaultdict(int)
    for case in cases:
        if case.world != world.id:
            continue
        for step in [case, *case.then]:
            used |= {*step.include, *step.exclude, *step.allow}
            used |= {
                *step.revisions,
                *(step.notices or ()),
                *step.procedure_order,
                *step.correct,
                *step.forget,
            }
            used |= {m.key for m in world.memories if m.key.startswith(tuple(step.allow_prefix))}
        for tag in case.tags:
            tags[tag] += 1
            if case.split == "holdout":
                holdout[tag] += 1
    used |= {m.key for m in world.memories if m.duplicate_of in used}  # a restatement rides along
    return {
        "unused": [m.key for m in world.memories if m.key not in used],
        "thin_tags": [t for t, n in sorted(tags.items()) if n < 2],
        "thin_holdout": [
            f"{tag} ({holdout.get(tag, 0)} < {need})"
            for tag, need in sorted(HOLDOUT_MINIMUMS.items())
            if holdout.get(tag, 0) < need
        ],
    }


def dialogue_problems(dialogues: list[Any], worlds: dict[str, World]) -> list[str]:
    """Consistency of dialogue data: real keys, usable turns, history-dependent turns marked."""
    problems: list[str] = []
    ids = [d.id for d in dialogues]
    problems += [f"duplicate dialogue id {i}" for i in sorted({i for i in ids if ids.count(i) > 1})]
    for dialogue in dialogues:
        world = worlds.get(dialogue.world)
        if world is None:
            problems.append(f"{dialogue.id}: unknown world {dialogue.world!r}")
            continue
        keys = {m.key for m in world.memories}
        texts = {m.key: memory_text(m) for m in world.memories}
        known = world.concept_ids | {concept_slug(a) for c in world.concepts for a in c.aliases}
        contexts = [dialogue.context, *[t.context for t in dialogue.turns if t.context]]
        for ctx in contexts:
            for signal in ctx.signals:
                if concept_slug(signal.concept) not in known:
                    problems.append(f"{dialogue.id}: unknown signal concept {signal.concept!r}")
        for n, turn in enumerate(dialogue.turns, 1):
            where = f"{dialogue.id}#{n}"
            named = [*turn.include, *turn.exclude, *turn.allow]
            problems += [f"{where}: unknown memory key {k!r}" for k in named if k not in keys]
            for prefix in turn.allow_prefix:
                if not any(k.startswith(prefix) for k in keys):
                    problems.append(f"{where}: allow_prefix {prefix!r} matches no memory")
            if set(turn.include) & set(turn.exclude):
                problems.append(f"{where}: a key is both included and excluded")
            if turn.silent and turn.include:
                problems.append(f"{where}: silent but includes keys")
            if turn.mode != "briefing" and not turn.say.strip():
                problems.append(f"{where}: a {turn.mode} turn needs a message")
            if turn.needs_history and not turn.standalone:
                problems.append(f"{where}: a history-dependent turn needs a standalone query")
            if turn.standalone and not turn.needs_history:
                problems.append(f"{where}: standalone is only for history-dependent turns")
            if turn.needs_history:
                for key in turn.include:
                    shared = coverage(turn.say, texts.get(key, ""))
                    if shared > PARAPHRASE_MAX_OVERLAP:
                        problems.append(
                            f"{where}: a history-dependent message must not name its answer "
                            f"({shared:.2f} of its words appear in {key})"
                        )
            if turn.redeliver and not dialogue.session:
                problems.append(f"{where}: redeliver needs a session dialogue")
    return problems
