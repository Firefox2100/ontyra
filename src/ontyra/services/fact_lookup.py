"""Resolve explicit names against applicable facts and preserve source spans."""

from __future__ import annotations

import re
from collections.abc import Iterable

from ontyra.models import RecordId
from ontyra.models.recall import FactLookup, FactResolution, RecallItem
from ontyra.services.reasoner import Mention, Ontology

_OPENERS = frozenset(
    [
        "what",
        "which",
        "when",
        "where",
        "who",
        "how",
        "does",
        "is",
        "has",
        "check",
        "show",
        "find",
        "about",
        "the",
    ]
)


_SUBJECT_LINKS = {"for", "of", "about", "on", "from", "at", "in"}
_CLAUSE_LINKS = {"and", "or", "plus", "with", "as", "is", "has", "does", "was"}
_ADJUNCTS = {"please", "now", "today", "currently", "again", "yesterday", "tomorrow"}


def _preceding_word(query: str, start: int) -> tuple[str, int]:
    """Read the whitespace-separated modifier immediately before a name."""
    end = start
    while end and query[end - 1].isspace():
        end -= 1
    if end == start:
        return "", start
    pos = end
    while pos and (query[pos - 1].isalnum() or query[pos - 1] in "_-"):
        pos -= 1
    return query[pos:end], pos


def possible_name_extension(query: str, mention: Mention, fields: set[str]) -> bool:
    """Be conservative with unknown modifiers in a name, including lower-case tails."""
    before, start = _preceding_word(query, mention.start)
    tail = query[mention.end :]
    after = None if query[mention.end - 1] == "." else re.match(r"\s+([\w-]+)", tail)
    for is_after, token in ((False, before), (True, after[1] if after else "")):
        if not token:
            continue
        word = token.casefold()
        if word in _SUBJECT_LINKS | _CLAUSE_LINKS | _ADJUNCTS:
            continue
        if not is_after and start == 0 and word in _OPENERS:
            continue
        if any(word == f.casefold() for f in fields):
            continue
        if is_after and any(
            tail.strip(" ?.!").casefold() == f.replace("_", " ").casefold() for f in fields
        ):
            continue
        if token[0].isupper() or token[0].isdigit():
            return True
        # In "field of <name> ...?" an unknown trailing noun may complete the name.
        if (
            is_after
            and before.casefold() in _SUBJECT_LINKS
            and re.fullmatch(r"\s+[\w-]+(?:\s+[\w-]+)*[?.!]*\s*", tail)
        ):
            return True
    return False


# Only carry a known field when the remaining words form a short follow-up.
# Unknown names, qualifiers and topic changes must not be silently discarded.
_FOLLOW_UP = re.compile(
    r"(?:what|which|where|when|who|how|is|are|was|were|did|do|does|has|have|had|"
    r"its|it|his|her|their|he|she|they|them|him|the|a|an|and|also|about|please|"
    r"show|tell|me|of|for|that|this|one|s)\b",
    re.I,
)


_PLURAL_FORMS = {"they", "them", "their"}
_PRONOUN_GROUPS = ({"he", "his", "him"}, {"she", "her"}, {"it", "its"}, _PLURAL_FORMS)


def _references(words: list[str]) -> int:
    return sum(bool(group.intersection(words)) for group in _PRONOUN_GROUPS)


def contextual_name(query: str, mention: Mention) -> bool:
    """The only name may be the object of an action or a contextual qualifier."""
    prefix = query[: mention.start].casefold()
    # A third-person subject followed by a verb can introduce a named object.
    clause_start = 1 + max(prefix.rfind(mark) for mark in ".!?;")
    if re.search(r"\b(?:he|she|it|they)\s+\w", prefix[clause_start:]):
        return True
    if not re.search(
        r"\b(?:by|with|of|for|from|to|about|on|in|at|against|near|under|after|before)\s+$", prefix
    ):
        return False
    return bool(_references(re.findall(r"\w+", prefix)))


def joint_reference(query: str) -> bool:
    """A reciprocal question needs an explicit joint subject, even for a known field."""
    words = re.findall(r"\w+", query.casefold())
    if not _PLURAL_FORMS.intersection(words):
        return False
    return bool(
        re.search(
            r"\b(?:each other|one another|together|both|joint|shared|mutual|meet|met|"
            r"partnership|collaboration|relationship|marriage|affair|rivalry)\b",
            " ".join(words),
        )
    )


def _clear_follow_up(remainder: str) -> bool:
    words = re.findall(r"\w+", remainder.casefold())
    return (
        len(words) <= 12
        and _references(words) <= 1
        and all(_FOLLOW_UP.fullmatch(w) for w in words)
        and not re.search(r"[^\w\s?.,'\u2019!]", remainder)
    )


def pronoun_question(query: str) -> bool:
    """Allow field clarification, never value delivery, for a short unnamed question."""
    words = query.strip().rstrip("?").split()
    if not 2 <= len(words) <= 10 or not all(w.isalpha() and w.islower() for w in words[1:]):
        return False
    tokens = query.strip().rstrip("?").casefold().split()
    return (
        tokens[0] in _OPENERS
        and _references(tokens[1:4]) == 1
        and _references(tokens) == 1
        and not set(tokens).intersection(
            {"and", "or", "instead", "other", "new", "topic", "about", "for", "in", "from", "with"}
        )
    )


def _field_hits(
    query: str, fields: Iterable[str], ontology: Ontology, subjects: list[Mention]
) -> dict[tuple[int, int], set[str]]:
    # Subject words are neither predicate names nor conjunctions between fields.
    masked = list(query)
    for mention in subjects:
        masked[mention.start : mention.end] = " " * (mention.end - mention.start)
    searchable = "".join(masked)
    hits: dict[tuple[int, int], set[str]] = {}
    for field in fields:
        names = {field, field.replace("_", " ")}
        ids = ontology.find(field)
        if len(ids) == 1:
            concept = ontology.concepts[ids[0]]
            names.update([concept.label, *concept.aliases])
        for name in names:
            if not name.strip():
                continue
            pattern = r"(?<!\w)" + r"\s+".join(map(re.escape, name.split())) + r"(?!\w)"
            for match in re.finditer(pattern, searchable, re.I):
                hits.setdefault(match.span(), set()).add(field)
    return hits


def _competing_subject(
    query: str, mentions: list[Mention], names: list[Mention], hits: dict[tuple[int, int], set[str]]
) -> bool:
    # A named alternative still counts when it has no applicable facts.
    # Predicate concepts (including aliases) are part of the field instead.
    masked = list(query)
    for start, end in hits:
        masked[start:end] = " " * (end - start)
    for m in mentions:
        if names and m.concept == names[0].concept:
            masked[m.start : m.end] = "@" * (m.end - m.start)
        elif "".join(masked[m.start : m.end]).strip(" ."):
            return True

    # An unknown alternative may have no ontology entry. Keep known compound
    # names intact, and allow a following field or question such as "and what ...".
    text = "".join(masked)
    if re.search(r"(?i)@,?\s+or\b|\bor\s+@", text):
        return True
    for match in re.finditer(
        r"@,?\s*(?i:and|plus|&)\s+([\w-]+)|([\w-]+),?\s+(?i:and|plus|&)\s*@", text
    ):
        word = match[1] or match[2]
        if word.casefold() not in _OPENERS and (
            word[0].isupper() or any(c.isdigit() for c in word)
        ):
            return True
    return False


def requested_fields(
    query: str,
    fields: Iterable[str],
    ontology: Ontology,
    subjects: list[Mention],
    *,
    follow_up: bool = False,
    mentions: list[Mention] | None = None,
) -> tuple[list[str], list[str]] | None:
    """Prefer longer names, refusing ambiguous aliases instead of choosing by rank."""
    hits = _field_hits(query, fields, ontology, subjects)
    if mentions and _competing_subject(query, mentions, subjects, hits):
        return None
    masked = list(query)
    for mention in subjects:
        masked[mention.start : mention.end] = " " * (mention.end - mention.start)
    selected: list[tuple[int, int]] = []
    for start, end in sorted(hits, key=lambda pair: pair[0] - pair[1]):
        if any(a <= start and end <= b for a, b in selected):
            continue
        if len(hits[start, end]) != 1 or any(a < end and b > start for a, b in selected):
            return [], []
        selected.append((start, end))
    predicates = list(dict.fromkeys(next(iter(hits[span])) for span in sorted(selected)))
    if not predicates:
        return [], []
    for start, end in selected:
        masked[start:end] = " " * (end - start)
    if follow_up and not _clear_follow_up("".join(masked)):
        return [], []
    # Only split explicit coordination outside known names and predicates.
    missing: list[str] = []
    start = 0
    for boundary in re.finditer(r"(?i)\b(?:and|plus|as\s+well\s+as)\b|[&;]|\Z", "".join(masked)):
        end = boundary.start()
        if not any(start <= a < end for a, _ in selected):
            part = query[start:end].strip(" \t\r\n,.?!")
            if part and len(part) <= 300 and len(missing) < 10:
                missing.append(part)
        start = boundary.end()
    return predicates, missing


def resolve_fact_question(
    query: str,
    ontology: Ontology,
    mentions: list[Mention],
    subjects: dict[RecordId, set[str]],
    *,
    continued: bool,
    excerpt: bool,
) -> FactResolution | tuple[FactLookup, FactResolution | None]:
    """Resolve visible fields or ask for clarification before fetching evidence."""
    unclear = FactResolution(
        action="clarify_subject",
        question="Which subject do you mean? Please give its full name or identifier.",
    )
    if continued and joint_reference(query):
        unclear.question = "Which people or group do you mean? Please name them."
        return unclear
    if len(subjects) != 1:
        return unclear

    subject, fields = next(iter(subjects.items()))
    names = [m for m in mentions if m.concept == subject]
    if any(
        len(ontology.find(m.phrase)) != 1
        or contextual_name(query, m)
        or possible_name_extension(query, m, fields)
        for m in names
    ):
        return unclear

    selected = requested_fields(
        query, fields, ontology, names, follow_up=continued, mentions=mentions
    )
    if selected is None:
        return unclear
    predicates, unmatched = selected
    available = sorted(f for f in fields if 0 < len(f) <= 200)
    if not predicates or len(predicates) > 20 or any(len(p) > 200 for p in predicates):
        if continued and (mentions or not pronoun_question(query)):
            return unclear
        return FactResolution(
            action="clarify_fields",
            subject=subject,
            available_predicates=available[:20],
            question="Which field or fields should I look up for that subject?",
        )

    partial = None
    if unmatched:
        partial = FactResolution(
            action="clarify_fields",
            unmatched=unmatched,
            available_predicates=[p for p in available if p not in predicates][:20],
            question="Which field did you mean for the remaining part?",
        )
    return FactLookup(
        subject=subject, predicates=predicates, excerpt=excerpt, single_value=True
    ), partial


def excerpt_fact(item: RecallItem) -> None:
    """Keep every predicate-bearing line, or fall back to the complete revision."""
    value = item.detail.get("object")
    if (
        not item.sources
        or not isinstance(value, str)
        or not value.strip()
        or item.caveats
        or item.flags
    ):
        return
    field = re.escape(str(item.detail["predicate"]))
    lines = list(re.finditer(rf"(?im)^[^\r\n]*?(?<!\w){field}(?!\w)[^\r\n]*", item.text))
    matches = [m for m in lines if re.search(rf"(?<!\w){re.escape(value)}(?!\w)", m.group())]
    if len(matches) != 1 or len(lines) > 4:
        return
    if len(lines) > 1 and any(re.search(r"\d|[:=]", m.group()) for m in lines if m != matches[0]):
        return
    selected = "\n[…]\n".join(m.group() for m in lines)
    if len(selected) >= len(item.text):
        return
    spans = [m.span() for m in lines]
    if len(spans) == 1:
        item.detail["excerpt_start"], item.detail["excerpt_end"] = spans[0]
    else:
        item.detail["excerpt_spans"] = [list(span) for span in spans]
    item.text = selected
    item.flags.append("excerpt")
    locations = ", ".join(f"{start}-{end}" for start, end in spans)
    item.caveats.append(f"excerpt of {item.revision}, characters {locations} (end exclusive)")
