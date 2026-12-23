from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeDaemon

from ontyra_ingest_core.daemon import Daemon
from ontyra_ingest_core.llm import Llm
from ontyra_ingest_core.options import Options
from ontyra_ingest_core.pipeline import Pipeline

DOC = """# Widgets

## Limits

The widget must not be used above 80 degrees Celsius. It may be stored at any temperature.

## Data

We release the WidgetBench corpus, a collection of 12,000 annotated widget photographs.
"""


@pytest.fixture
def doc(tmp_path: Path) -> Path:
    path = tmp_path / "widgets.md"
    path.write_text(DOC)
    return path


def answer(calls: list[str]) -> Callable[[str, str], Any]:
    def respond(system: str, user: str) -> Any:
        calls.append(user)
        if '"summary"' in system:
            return {"summary": "A short guide to widgets and their limits."}
        if '"topic"' in system:
            return {"topic": "Widget", "aliases": ["Widgets line", "WGT-1"]}
        if '"claims"' in system:
            if "80 degrees" in user:
                return {
                    "claims": [
                        {
                            "subject": "Widget",
                            "predicate": "must not be used above",
                            "object": "80 degrees Celsius",
                            "text": "A widget must not be used above 80 degrees Celsius.",
                            "quote": "must not be used above 80 degrees Celsius",
                        },
                        {
                            "subject": "Widget",
                            "predicate": "is",
                            "object": "waterproof",
                            "text": "A widget is waterproof.",
                            "quote": "The widget is completely waterproof",
                        },
                    ]
                }
            return {"claims": []}
        if "WidgetBench" in user:
            return {
                "datasets": [
                    {
                        "name": "WidgetBench",
                        "description": "12,000 annotated widget photographs.",
                        "url": "",
                        "usefulness": 5,
                        "quote": "the WidgetBench corpus, a collection of 12,000 annotated widget photographs",
                    },
                    {
                        "name": "Passing",
                        "description": "",
                        "usefulness": 1,
                        "quote": "WidgetBench corpus",
                    },
                ]
            }
        return {"datasets": []}

    return respond


async def test_ingest_grounds_submits_and_resumes(
    settings: Options,
    daemon: Daemon,
    fake_daemon: FakeDaemon,
    make_llm: Callable[[Callable[[str, str], Any]], Llm],
    doc: Path,
) -> None:
    calls: list[str] = []
    pipeline = Pipeline(settings, make_llm(answer(calls)), daemon)
    report = await pipeline.ingest(doc)

    assert report.errors == []
    # the invented quote is refused after one rework round; the weak dataset is dropped
    assert (report.grounded, report.rejected) == (2, 1)
    assert report.committed == 2
    every = [op for p in fake_daemon.proposals for op in p["ops"]]
    ops = [op for op in every if op["fields"].get("scope") != "topical"]
    texts = {op["fields"]["text"] for op in ops}
    assert texts == {
        "A widget must not be used above 80 degrees Celsius.",
        "WidgetBench is a dataset: 12,000 annotated widget photographs.",
    }
    claim = next(op for op in ops if "80 degrees" in op["fields"]["text"])
    source = claim["evidence"][0]["source"]
    assert source["uri"] == doc.resolve().as_uri()
    assert source["quote"] == "must not be used above 80 degrees Celsius"
    assert source["locator"] == "Widgets > Limits"
    assert source["content_hash"].startswith("sha256:")
    # an unknown subject falls back to the document's topic; a dataset gets its own
    assert claim["fields"]["subject"] == "concept:widget"
    assert claim["fields"]["about"] == ["concept:widget"]
    assert "scope" not in claim["fields"]  # the daemon makes a sourced fact reference material
    dataset = next(op for op in ops if "WidgetBench" in op["fields"]["text"])
    assert dataset["fields"]["subject"] == "concept:widgetbench"
    assert "concept:dataset" in fake_daemon.concepts.values()

    # one topical overview points to the detail
    (overview,) = [op for op in every if op["fields"].get("scope") == "topical"]
    assert overview["fields"]["about"] == ["concept:widget"]
    assert "consult" in overview["fields"]["text"]
    assert overview["evidence"][0]["source"]["quote"] == "Widgets"
    assert report.overview == "committed"

    first_calls, first_proposals = len(calls), len(fake_daemon.proposals)
    again = await Pipeline(settings, make_llm(answer(calls)), daemon).ingest(doc)
    assert len(calls) == first_calls  # nothing asked of the model again
    assert len(fake_daemon.proposals) == first_proposals  # nothing sent again
    assert again.skipped == 2 and again.committed == 0


async def test_dry_run_writes_nothing_to_the_daemon(
    settings: Options,
    make_llm: Callable[[Callable[[str, str], Any]], Llm],
    fake_daemon: FakeDaemon,
    doc: Path,
) -> None:
    report = await Pipeline(settings, make_llm(answer([])), None).ingest(doc, dry_run=True)
    assert report.grounded == 2 and report.committed == 0
    assert fake_daemon.proposals == []


async def test_a_refused_statement_does_not_sink_the_others(
    settings: Options,
    daemon: Daemon,
    fake_daemon: FakeDaemon,
    make_llm: Callable[[Callable[[str, str], Any]], Llm],
    doc: Path,
) -> None:
    fake_daemon.reject_containing = "WidgetBench"
    report = await Pipeline(settings, make_llm(answer([])), daemon).ingest(doc)
    assert (report.committed, report.refused) == (1, 1)
    assert any("bad_source" in e for e in report.errors)


async def test_held_proposals_are_counted_as_held(
    settings: Options,
    daemon: Daemon,
    fake_daemon: FakeDaemon,
    make_llm: Callable[[Callable[[str, str], Any]], Llm],
    doc: Path,
) -> None:
    fake_daemon.decision = 202
    report = await Pipeline(settings, make_llm(answer([])), daemon).ingest(doc)
    assert (report.held, report.committed) == (2, 0)


async def test_an_edit_redoes_only_the_chunk_it_touched(
    settings: Options,
    daemon: Daemon,
    fake_daemon: FakeDaemon,
    make_llm: Callable[[Callable[[str, str], Any]], Llm],
    doc: Path,
) -> None:
    calls: list[str] = []
    pipeline = Pipeline(settings, make_llm(answer(calls)), daemon)
    await pipeline.ingest(doc)
    sent = len(fake_daemon.proposals)
    calls.clear()
    doc.write_text(DOC + "\nWidgetBench is released under a permissive licence.\n")
    report = await pipeline.ingest(doc)
    assert report.errors == []
    assert all("80 degrees" not in c for c in calls)  # the section nobody touched is not re-read
    assert any("permissive licence" in c for c in calls)
    assert report.reused > 0
    assert fake_daemon.checks == []  # nothing the document said before was lost
    assert report.skipped == 2  # and the statements already sent are not sent again
    assert len(fake_daemon.proposals) >= sent


async def test_only_statements_the_source_no_longer_makes_go_to_review(
    settings: Options,
    daemon: Daemon,
    fake_daemon: FakeDaemon,
    make_llm: Callable[[Callable[[str, str], Any]], Llm],
    doc: Path,
) -> None:
    pipeline = Pipeline(settings, make_llm(answer([])), daemon)
    await pipeline.ingest(doc)
    assert fake_daemon.checks == []
    doc.write_text(DOC.replace("must not be used above 80 degrees Celsius", "is rated for heat"))
    report = await pipeline.ingest(doc)
    (check,) = fake_daemon.checks
    assert check["state"] == "changed"
    assert check["texts"] == ["A widget must not be used above 80 degrees Celsius."]
    assert (report.retired, report.changed_tasks) == (1, 2)
    again = await pipeline.ingest(doc)  # raised once
    assert again.retired == 0 and len(fake_daemon.checks) == 1


async def test_a_moved_file_is_the_same_source_and_a_moved_edit_can_be_named(
    settings: Options,
    daemon: Daemon,
    fake_daemon: FakeDaemon,
    make_llm: Callable[[Callable[[str, str], Any]], Llm],
    doc: Path,
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    pipeline = Pipeline(settings, make_llm(answer(calls)), daemon)
    first = await pipeline.ingest(doc)
    sent, asked = len(fake_daemon.proposals), len(calls)
    moved = tmp_path / "archive" / "widgets-v1.md"
    moved.parent.mkdir()
    doc.rename(moved)
    report = await pipeline.ingest(moved)
    assert report.uri == first.uri  # by content: no new source
    assert (len(fake_daemon.proposals), len(calls)) == (sent, asked)
    assert report.skipped == 2

    moved.write_text(DOC.replace("80 degrees", "90 degrees"))
    elsewhere = tmp_path / "widgets-v2.md"
    moved.rename(elsewhere)  # moved and edited: nothing matches, so it is a new source...
    other = await pipeline.ingest(elsewhere, dry_run=True)
    assert other.uri != first.uri
    named = await pipeline.ingest(elsewhere, uri=first.uri)  # ...unless it is named
    assert named.uri == first.uri
    assert named.reused > 0 and named.retired == 1
    assert fake_daemon.checks[-1]["uri"] == first.uri


async def test_a_value_the_excerpt_does_not_contain_is_not_sent(
    settings: Options,
    daemon: Daemon,
    fake_daemon: FakeDaemon,
    make_llm: Callable[[Callable[[str, str], Any]], Llm],
    doc: Path,
) -> None:
    def respond(system: str, user: str) -> Any:
        if '"summary"' in system:
            return {"summary": "Widgets."}
        if '"topic"' in system:
            return {"topic": "Widget", "aliases": []}
        if '"claims"' in system and "80 degrees" in user:
            return {
                "claims": [
                    {
                        "subject": "Widget",
                        "predicate": "must not be used above",
                        "object": "90 degrees Celsius",
                        "text": "A widget must not be used above 90 degrees Celsius.",
                        "quote": "must not be used above 80 degrees Celsius",
                    }
                ]
            }
        return {"claims": [], "datasets": []}

    report = await Pipeline(settings, make_llm(respond), daemon).ingest(doc)
    assert (report.grounded, report.rejected) == (0, 1)
    assert not any(
        "90 degrees" in op["fields"]["text"] for p in fake_daemon.proposals for op in p["ops"]
    )


async def test_create_mode_defines_new_subjects(
    settings: Options,
    daemon: Daemon,
    fake_daemon: FakeDaemon,
    make_llm: Callable[[Callable[[str, str], Any]], Llm],
    doc: Path,
) -> None:
    created = settings.model_copy(update={"concepts": "create"})
    await Pipeline(created, make_llm(answer([])), daemon).ingest(doc)
    assert "concept:widget" in fake_daemon.concepts.values()
    claim = next(
        op for p in fake_daemon.proposals for op in p["ops"] if "80 degrees" in op["fields"]["text"]
    )
    assert claim["fields"]["subject"] == "concept:widget"


async def test_a_dead_model_is_reported_and_retried_next_time(
    settings: Options,
    daemon: Daemon,
    make_llm: Callable[[Callable[[str, str], Any]], Llm],
    doc: Path,
) -> None:

    from ontyra_ingest_core.llm import LlmError

    class Dead(Llm):
        async def json(self, system: str, user: str) -> Any:
            raise LlmError("down")

    live = make_llm(answer([]))
    dead = Dead(settings, live._client)  # pyright: ignore[reportPrivateUsage]
    report = await Pipeline(settings, dead, daemon).ingest(doc)
    assert report.errors and report.committed == 0
    ok = await Pipeline(settings, live, daemon).ingest(doc)
    assert ok.committed == 2


async def test_the_topic_is_defined_once_with_its_aliases_and_can_be_given(
    settings: Options,
    daemon: Daemon,
    fake_daemon: FakeDaemon,
    make_llm: Callable[[Callable[[str, str], Any]], Llm],
    doc: Path,
) -> None:
    given = settings.model_copy(
        update={"topic": "Gizmo", "aliases": ["GZ-9"], "scope": "contextual"}
    )
    report = await Pipeline(given, make_llm(answer([])), daemon).ingest(doc)
    assert report.topic == "Gizmo"
    assert "concept:gizmo" in fake_daemon.concepts.values()
    claim = next(
        op for p in fake_daemon.proposals for op in p["ops"] if "80 degrees" in op["fields"]["text"]
    )
    assert claim["fields"]["about"] == ["concept:gizmo"]
    assert claim["fields"]["scope"] == "contextual"  # an explicit choice is passed on
    assert fake_daemon.aliases["concept:gizmo"] == ["GZ-9"]


async def test_a_subject_that_cannot_be_a_concept_falls_back_to_the_topic(
    settings: Options,
    daemon: Daemon,
    fake_daemon: FakeDaemon,
    make_llm: Callable[[Callable[[str, str], Any]], Llm],
    doc: Path,
) -> None:
    fake_daemon.unnameable.add("\u03b1")

    def respond(system: str, user: str) -> Any:
        if '"summary"' in system:
            return {"summary": "Widgets."}
        if '"topic"' in system:
            return {"topic": "Widget", "aliases": []}
        if '"claims"' in system and "80 degrees" in user:
            return {
                "claims": [
                    {
                        "subject": "\u03b1",
                        "predicate": "must not be used above",
                        "object": "80 degrees Celsius",
                        "text": "A widget must not be used above 80 degrees Celsius.",
                        "quote": "must not be used above 80 degrees Celsius",
                    }
                ]
            }
        return {"claims": [], "datasets": []}

    create = settings.model_copy(update={"concepts": "create"})
    report = await Pipeline(create, make_llm(respond), daemon).ingest(doc)
    assert report.errors == [] and report.committed >= 1
    ops = [op for p in fake_daemon.proposals for op in p["ops"]]
    claim = next(op for op in ops if "80 degrees" in op["fields"]["text"])
    assert claim["fields"]["subject"] == "concept:widget"


async def test_a_chunk_read_again_in_other_words_does_not_retire_what_was_sent(
    settings: Options,
    daemon: Daemon,
    fake_daemon: FakeDaemon,
    make_llm: Callable[[Callable[[str, str], Any]], Llm],
    doc: Path,
) -> None:
    await Pipeline(settings, make_llm(answer([])), daemon).ingest(doc)
    sent = len(fake_daemon.proposals)

    def reworded(system: str, user: str) -> Any:
        found = answer([])(system, user)
        for claim in found.get("claims", []):
            claim["text"] = claim["text"].replace("A widget", "The widget")
        return found

    # another model reads every chunk again and words the claim differently
    other = settings.model_copy(update={"llm_model": "another-model"})
    report = await Pipeline(other, make_llm(reworded), daemon).ingest(doc)
    assert report.reworded == 1 and report.retired == 0
    assert fake_daemon.checks == []  # nothing the document said before is lost
    assert len(fake_daemon.proposals) == sent  # nor sent again


async def test_a_statement_kept_twice_is_superseded_by_the_wording_that_remains(
    settings: Options,
    daemon: Daemon,
    fake_daemon: FakeDaemon,
    make_llm: Callable[[Callable[[str, str], Any]], Llm],
    doc: Path,
) -> None:
    def twice(system: str, user: str) -> Any:
        found = answer([])(system, user)
        claims = found.get("claims", [])
        if claims:  # an earlier reading kept the limit in two wordings, as two memories
            claims.append(
                dict(claims[0], text="The widget must never be used above 80 degrees Celsius.")
            )
        return found

    await Pipeline(settings, make_llm(twice), daemon).ingest(doc)
    first = len(fake_daemon.proposals)

    other = settings.model_copy(update={"llm_model": "another-model"})
    report = await Pipeline(other, make_llm(answer([])), daemon).ingest(doc)
    assert report.errors == [] and (report.restated, report.retired) == (1, 0)
    assert fake_daemon.checks == []  # no review task: the source still says it
    (op,) = fake_daemon.proposals[first]["ops"]
    assert op["op"] == "supersede" and op["reason_code"] == "merged"
    assert op["target"] != op["new"] and "80 degrees" in op["reason"]
