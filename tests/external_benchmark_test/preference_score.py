"""Case-specific rubrics for recommendation answers."""

import re
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from evaluation_test.framework.score import extract_json

RUBRIC_PATH = Path(__file__).with_name("longmemeval_preference_rubrics.json")
PREFERENCE_EXTENSION = RUBRIC_PATH.with_name("longmemeval_preference_extension.json")
PROMPT_VERSION = "structured-preference-v2"
SCORER_VERSION = "preference-attributes-v2"
_ACTION_BOUNDARY = re.compile(
    r"[,.!?;:]|\b(?:but|then|(?:and|or) (?:try|use|watch|read|listen))\b", re.I
)
_EXCLUDES = re.compile(
    r"\b(?:beyond|rather than|instead of|avoid(?:ing)?|skip|move (?:away from|past)|"
    r"alternatives? to|do not|don't)\s+(?:[\w'-]+\s+){0,5}$",
    re.I,
)


class Attribute(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    pattern: str = Field(min_length=1)


class Rubric(BaseModel):
    model_config = ConfigDict(extra="forbid")

    required: list[Attribute] = Field(min_length=1)
    avoided: list[Attribute] = []

    @model_validator(mode="after")
    def check_attributes(self) -> "Rubric":
        attributes = self.required + self.avoided
        if len({a.name for a in attributes}) != len(attributes):
            raise ValueError("attribute names must be unique per rubric")
        for a in attributes:
            re.compile(a.pattern)
        return self


class PreferenceRubrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    criteria: dict[str, Rubric]

    @classmethod
    def load(cls, path: Path) -> "PreferenceRubrics":
        return cls.model_validate_json(path.read_text(encoding="utf-8"))


class Suggestion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    action: str = Field(min_length=1)
    reason: str = Field(min_length=1)

    def readable(self) -> str:
        return f"{self.action} {self.reason}"


class Recommendation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    recommendations: list[Suggestion]
    notes: str
    abstain: bool

    @model_validator(mode="after")
    def check_recommendations(self) -> "Recommendation":
        if self.abstain == bool(self.recommendations):
            raise ValueError("provide recommendations or mark abstention")
        return self

    def readable(self) -> str:
        return "\n".join(
            [*(suggestion.readable() for suggestion in self.recommendations), self.notes]
        )


@dataclass(frozen=True)
class PreferenceGrade:
    matched: tuple[str, ...]
    missing: tuple[str, ...]
    violations: tuple[str, ...]
    abstained: bool

    @property
    def passed(self) -> bool:
        return not (self.missing or self.violations or self.abstained)


def score_preference(rubric: Rubric, answer: Recommendation) -> PreferenceGrade:
    """Match required attributes on proposals and avoided attributes on actions."""
    matched = tuple(
        a.name
        for a in rubric.required
        if any(re.search(a.pattern, item.readable(), re.I) for item in answer.recommendations)
    )
    violations = tuple(
        a.name
        for a in rubric.avoided
        if any(_recommends(a.pattern, item.action) for item in answer.recommendations)
    )
    return PreferenceGrade(
        matched=matched,
        missing=tuple(a.name for a in rubric.required if a.name not in matched),
        violations=violations,
        abstained=answer.abstain,
    )


def _recommends(pattern: str, action: str) -> bool:
    for match in re.finditer(pattern, action, re.I):
        clause = _ACTION_BOUNDARY.split(action[: match.start()])[-1]
        if not _EXCLUDES.search(clause):
            return True
    return False


def preference_prompt(question: str, evidence: str) -> str:
    return (
        f"Memory evidence:\n{evidence or '(none)'}\n\nQuestion: {question}\n\n"
        'Return only JSON with this exact shape: {"recommendations":[{"action":"Do this",'
        '"reason":"Why it fits"}],"notes":"","abstain":false}. Give at most two recommendations. '
        "Keep each action and reason to one short sentence. Put cautions in notes. "
        "Use an empty list and abstain true only when you cannot give a useful answer."
    )


def parse_recommendation(text: str) -> Recommendation | None:
    try:
        return Recommendation.model_validate(extract_json(text))
    except ValidationError:
        return None
