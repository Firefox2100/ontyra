"""Duplicate scan suite: how many of the planted duplicates are clustered, and how many pairs it
puts together that are not the same statement. Measures, never averages with recall; with the
hash embedder (lexical, no model) it only guards against false merges.

A profile may configure a decision model (`decision`) and the scan thresholds
(`consolidation`); the result file records which.
"""

from __future__ import annotations

import json
from pathlib import Path

from benchmark_test.conftest import STAMP
from benchmark_test.framework.config import BenchSettings, Profile
from benchmark_test.framework.duplicates import score, score_scan
from benchmark_test.framework.results import RESULTS, git_state
from ontyra.calibration.models import world_ids
from ontyra.models.consolidation import ScanRequest


async def test_duplicate_scan(world_app, worlds, bench: BenchSettings, profile: Profile, capsys):
    out: dict[str, object] = {}
    for world_id in world_ids():
        world = worlds(world_id)
        if not any(
            m.duplicate_of or m.update_of or m.agrees_with or m.sibling_of for m in world.memories
        ):
            continue
        app, caller, keys = await world_app(world)
        report = await app.consolidation.scan(caller, ScanRequest())
        s = score(world, report, keys)
        scan = score_scan(world, report, keys)
        out[world_id] = {
            "split": world.split,
            "planted": s.planted,
            "found": s.found,
            "recall": round(s.recall, 3),
            "reported_pairs": s.reported,
            "precision": round(s.precision, 3),
            "missed": s.missed,
            "false_pairs": s.false,
            "clusters": len(report.duplicates),
            "updates_reported": len(report.updates),
            "rejected_by_model": report.rejected,
            "model_errors": report.model_errors,
            "judged_by_model": sum(
                p.judged_by == "model" for c in report.duplicates for p in c.pairs
            ),
            "updates": {
                "planted": scan.updates_planted,
                "found": scan.updates_found,
                "recall": round(scan.update_recall, 3),
                "precision": round(scan.update_precision, 3),
                "false": scan.updates_false,
            },
            "corroborations": {
                "planted": scan.corroborations_planted,
                "found": scan.corroborations_found,
                "recall": round(scan.corroboration_recall, 3),
                "precision": round(scan.corroboration_precision, 3),
                "false": scan.corroborations_false,
            },
            "siblings": {"planted": scan.siblings_planted, "errors": scan.sibling_errors},
            "unjudged": report.unjudged,
            "decision_model": report.decision_model,
            "scanned": report.scanned,
            "unembedded": report.unembedded,
        }
        with capsys.disabled():
            print(
                f"\nduplicates [{profile.name}] {world_id}: recall {s.recall:.2f} "
                f"({s.found}/{s.planted}) precision {s.precision:.2f} "
                f"({s.correct}/{s.reported} pairs) model={report.decision_model} "
                f"rejected={report.rejected} errors={report.model_errors}"
            )
            for pair in s.false:
                print("  false:", pair)
            if scan.siblings_planted or scan.updates_planted or scan.corroborations_planted:
                print(
                    f"  updates {scan.updates_found}/{scan.updates_planted} "
                    f"(precision {scan.update_precision:.2f}); corroborations "
                    f"{scan.corroborations_found}/{scan.corroborations_planted} "
                    f"(precision {scan.corroboration_precision:.2f}); "
                    f"siblings kept apart {scan.siblings_planted - len(scan.sibling_errors)}"
                    f"/{scan.siblings_planted}"
                )
                for error in scan.sibling_errors:
                    print("  paired siblings:", error)
        assert report.unembedded == 0
        # the same findings become tasks once: one per cluster (and per update), then none
        queued = await app.tasks.detect(caller)
        clusters = [t for t in queued.created if t.kind == "consolidate"]
        assert len(clusters) == len(report.duplicates)
        contradictions = [t for t in queued.created if t.kind == "review_contradiction"]
        assert len(contradictions) <= len(report.updates)  # (expiry tasks depend on today's date)
        assert (await app.tasks.detect(caller)).created == []
        if profile.baseline:  # the lexical embedder: only never merge things that differ
            assert s.precision >= 0.9, s.false
            if scan.siblings_planted or scan.updates_planted or scan.corroborations_planted:
                # what the subject and one-document rules guarantee whatever the embedder
                assert scan.sibling_errors == [], scan.sibling_errors
                assert scan.updates_false == [], scan.updates_false
                assert scan.corroborations_false == [], scan.corroborations_false

    directory = Path(bench.results_dir) if bench.results_dir else RESULTS
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"duplicates-{bench.run_label(profile, STAMP)}.json"
    meta = {
        "profile": profile.name,
        "embedding": profile.embedding().model_dump(exclude={"kwargs"}),
        "decision": profile.decision_settings().model_dump(exclude={"kwargs", "api_key"}),
        "consolidation": profile.consolidation_settings().model_dump(),
        "git": git_state(),
    }
    path.write_text(json.dumps({"meta": meta, "worlds": out}, indent=2), encoding="utf-8")
