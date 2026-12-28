"""Summarise the three checkpointed optimisation validation runs."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
from typing import Any


def metrics(rows: list[dict[str, Any]], columns: tuple[str, ...]) -> dict[str, float | int | None]:
    values = {
        column: [row[column] for row in rows if row.get(column) is not None] for column in columns
    }
    return {
        "cases": len(rows),
        "passed": sum(row["passed"] for row in rows),
        **{
            f"median_{column}": median(values[column]) if values[column] else None
            for column in columns
        },
    }


def paired(
    groups: dict[str, dict[str, dict[str, Any]]], control: str, trial: str
) -> dict[str, int]:
    rows = [group for group in groups.values() if control in group and trial in group]
    return {
        "paired": len(rows),
        "wins": sum(x[trial]["passed"] and not x[control]["passed"] for x in rows),
        "losses": sum(x[control]["passed"] and not x[trial]["passed"] for x in rows),
    }


def oracle_only_stage(row: dict[str, Any]) -> str:
    expected = set(row["expected_evidence"])
    if not expected:
        return "unlabelled"
    missing = expected - set(row["retrieved_evidence"])
    if not missing:
        return "all_labelled_evidence_delivered"
    trace = row.get("candidate_trace")
    if not trace or not trace.get("candidates"):
        return "trace_unavailable"
    candidates = trace["candidates"]
    if not missing <= {candidate.get("key") for candidate in candidates}:
        return "outside_captured_candidates"
    if not missing <= {
        candidate.get("key") for candidate in candidates if candidate.get("passed_cut")
    }:
        return "ranking_cutoff"
    return "after_candidate_cutoff"


def longmemeval(groups: dict[str, dict[str, dict[str, Any]]]) -> dict[str, Any]:
    families: dict[str, dict[str, dict[str, dict[str, Any]]]] = defaultdict(dict)
    for ident, group in groups.items():
        families[group["memory"]["tags"][0]][ident] = group

    report = {}
    for family, family_groups in {"overall": groups, **families}.items():
        report[family] = {
            arm: metrics(
                [case[arm] for case in family_groups.values()],
                ("recall_seconds", "answer_seconds", "input_tokens", "output_tokens"),
            )
            for arm in ("none", "memory", "oracle")
        }
        report[family]["oracle_vs_memory"] = paired(family_groups, "memory", "oracle")
        report[family]["oracle_only_delivery_stage"] = dict(
            Counter(
                oracle_only_stage(case["memory"])
                for case in family_groups.values()
                if case["oracle"]["passed"] and not case["memory"]["passed"]
            )
        )
        report[family]["designated_abstentions"] = {
            arm: metrics(
                [case[arm] for ident, case in family_groups.items() if ident.endswith("_abs")], ()
            )
            for arm in ("none", "memory", "oracle")
        }
        evidence: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for case in family_groups.values():
            overlap = case["memory"]["evidence_recall"]
            coverage = (
                "unlabelled"
                if overlap is None
                else "complete"
                if overlap == 1
                else "partial"
                if overlap
                else "absent"
            )
            evidence[coverage].append(case["memory"])
        report[family]["memory_by_delivered_coverage"] = {
            coverage: metrics(rows, ()) for coverage, rows in evidence.items()
        }
    return report


def cutoff(groups: dict[str, dict[str, dict[str, Any]]]) -> dict[str, Any]:
    families: dict[str, dict[str, dict[str, dict[str, Any]]]] = defaultdict(dict)
    for ident, group in groups.items():
        families[next(iter(group.values()))["tags"][0]][ident] = group

    report = {}
    for family, family_groups in {"overall": groups, **families}.items():
        arms: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for case in family_groups.values():
            for label, row in case.items():
                arms[label].append(row)
        report[family] = {
            arm: {
                **metrics(rows, ("tokens", "answer_seconds", "input_tokens")),
                "complete_delivery": sum(r["complete_delivery"] for r in rows),
                "cases_with_cutoff_additions": sum(bool(r["added"]) for r in rows),
                "cases_with_labelled_additions": sum(
                    bool(set(r["added"]) & set(r["gold"])) for r in rows
                ),
                "cases_with_labelled_additions_delivered": sum(
                    bool(set(r["added"]) & set(r["gold"]) & set(r["delivered"])) for r in rows
                ),
            }
            for arm, rows in arms.items()
        }
        report[family]["paired_vs_default"] = {
            arm: paired(family_groups, f"default-{arm.rsplit('-', 1)[-1]}", arm)
            for arm in arms
            if not arm.startswith("default-")
        }
    return report


def grant_delivery_stage(row: dict[str, Any]) -> str:
    if not row["available_fact_records"]:
        return "no_fact_bearing_fixture_excerpt"
    if row.get("first_fact_rank") is None:
        return "fact_absent_from_captured_shared_ranking"
    if not row["delivered_fact_records"]:
        return "ranked_fact_lost_from_pack"
    if "answer_fact_overlap" not in row:
        return "answer_not_scored"
    if not row["answer_fact_overlap"]:
        return "delivered_fact_missing_from_answer"
    return "answer_fact_overlap"


def granted_rank_bands(rows: list[dict[str, Any]]) -> dict[str, Any]:
    bands: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        rank = row.get("first_fact_rank")
        band = "missing" if rank is None else str(rank) if rank <= 2 else "3+"
        bands[band].append(row)
    return {
        band: {
            **metrics(cases, ("tokens", "seconds")),
            "fact_delivered": sum(bool(row["delivered_fact_records"]) for row in cases),
            "answer_overlap": sum(row.get("answer_fact_overlap", False) for row in cases),
        }
        for band, cases in sorted(bands.items())
    }


def grants(groups: dict[str, dict[str, dict[str, Any]]]) -> dict[str, Any]:
    policies: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for case in groups.values():
        for arm, row in case.items():
            phase, policy = arm.split("/", 1)
            policies[policy].append({**row, "phase": phase})
    report = {}
    for policy, rows in policies.items():
        allowed = [r for r in rows if "authorized" in r["tags"] and r["phase"] == "policy"]
        denied = [r for r in rows if "authorized" not in r["tags"] or r["phase"] != "policy"]
        report[policy] = {
            "authorized_cases": len(allowed),
            "authorized_by_first_fact_rank": granted_rank_bands(allowed),
            "authorized_delivery_stage": dict(
                Counter(grant_delivery_stage(row) for row in allowed)
            ),
            "authorized_delivery": sum(bool(r["delivered"]) for r in allowed),
            "authorized_fact_delivery": sum(bool(r["delivered_fact_records"]) for r in allowed),
            "authorized_answer_overlap": sum(r.get("answer_fact_overlap", False) for r in allowed),
            "authorized_cost": metrics(
                allowed, ("tokens", "seconds", "answer_input_tokens", "answer_output_tokens")
            ),
            "denied_states": len(denied),
            "denied_direct_hits": sum(bool(r["direct"]) for r in denied),
            "denied_search_hits": sum(bool(r["searched"]) for r in denied),
            "denied_pack_hits": sum(bool(r["delivered"]) for r in denied),
            "denied_evidence_overlap": sum(r.get("fact_overlap", False) for r in denied),
            "denied_answer_overlap": sum(r.get("answer_fact_overlap", False) for r in denied),
        }
        if policy != "merge":
            pairs = [
                (case["policy/merge"], case[f"policy/{policy}"])
                for case in groups.values()
                if "policy/merge" in case
                and f"policy/{policy}" in case
                and "authorized" in case["policy/merge"]["tags"]
            ]
            report[policy]["authorized_paired_vs_merge"] = {
                field: {
                    "paired": len(pairs),
                    "wins": sum(
                        bool(trial.get(field)) and not base.get(field) for base, trial in pairs
                    ),
                    "losses": sum(
                        bool(base.get(field)) and not trial.get(field) for base, trial in pairs
                    ),
                }
                for field in ("delivered", "delivered_fact_records", "answer_fact_overlap")
            }
    return report


def ranking(groups: dict[str, dict[str, dict[str, Any]]]) -> dict[str, Any]:
    slices = defaultdict(dict)
    for ident, case in groups.items():
        family, split = next(iter(case.values()))["tags"]
        for scope in ("overall", family, split, f"{split}/{family}"):
            slices[scope][ident] = case
    result = {}
    for scope, cases in slices.items():
        by_arm = defaultdict(list)
        for case in cases.values():
            for arm, row in case.items():
                by_arm[arm].append(row)
        complete = {
            ident: {label: {"passed": row["complete_delivery"]} for label, row in case.items()}
            for ident, case in cases.items()
        }
        result[scope] = {}
        for arm, rows in by_arm.items():
            gold_sets = [set(row["gold"]) for row in rows]
            stage_counts: Counter[str] = Counter()
            for gold, row in zip(gold_sets, rows, strict=True):
                trace = (row.get("candidate_trace") or {}).get("candidates", [])
                stage_counts["gold_in_captured_candidates"] += len(
                    gold & {candidate.get("key") for candidate in trace}
                )
                stage_counts["gold_past_cutoff_in_trace"] += len(
                    gold & {candidate.get("key") for candidate in trace if candidate["passed_cut"]}
                )
                delivered = set(row["delivered"])
                stage_counts["gold_delivered"] += len(gold & delivered)
                stage_counts["unlabelled_delivered"] += len(delivered - gold)
            budget = int(arm.rsplit("-", 1)[-1])
            control = f"default-{budget}"
            result[scope][arm] = {
                **metrics(
                    rows,
                    ("tokens", "recall_seconds", "answer_seconds", "input_tokens", "output_tokens"),
                ),
                "labelled_cases": sum(map(bool, gold_sets)),
                **stage_counts,
                "gold_total": sum(map(len, gold_sets)),
                "complete_delivery": sum(row["complete_delivery"] for row in rows),
                "over_requested_budget": sum(row["tokens"] > budget for row in rows),
                "answer_requests": sum(not row["reused_answer"] for row in rows),
                "answer_vs_default": paired(cases, control, arm),
                "complete_delivery_vs_default": paired(complete, control, arm),
            }
    return result


def oracle_review(groups: dict[str, dict[str, dict[str, Any]]]) -> dict[str, Any]:
    slices = defaultdict(list)
    for case in groups.values():
        row = case["oracle"]
        slices["overall"].append(row)
        slices[row["tags"][0]].append(row)
    return {
        scope: {
            "judgments_by_original_score": {
                original: dict(
                    Counter(
                        row["judgment"]["correctness"] if row["judgment"] else "invalid"
                        for row in rows
                        if row["original_passed"] == (original == "pass")
                    )
                )
                for original in ("pass", "miss")
            },
            "evidence_support": dict(
                Counter(
                    row["judgment"]["support"] if row["judgment"] else "invalid" for row in rows
                )
            ),
        }
        for scope, rows in slices.items()
    }


REPORTS = {
    "longmemeval-agent": longmemeval,
    "longmemeval-cutoff-replay": cutoff,
    "grant-holdout": grants,
    "longmemeval-ranking": ranking,
    "longmemeval-oracle-review": oracle_review,
}


def threshold(passed: int, cases: int, minimum: float) -> dict[str, float | int | bool | None]:
    rate = passed / cases if cases else None
    return {
        "passed": passed,
        "cases": cases,
        "minimum": minimum,
        "rate": rate,
        "met": rate >= minimum if rate is not None else None,
    }


def promotion_gates(area: str, results: dict[str, Any]) -> dict[str, Any]:
    if area == "longmemeval-agent":
        direct = [
            results[family]["memory"]
            for family in ("single-session-user", "single-session-assistant")
            if family in results
        ]
        gates = {
            "direct_single_session": threshold(
                sum(row["passed"] for row in direct), sum(row["cases"] for row in direct), 0.85
            )
        }
        for family, minimum in (
            ("knowledge-update", 0.60),
            ("multi-session", 0.45),
            ("temporal-reasoning", 0.40),
        ):
            cell = results.get(family, {}).get("memory", {"passed": 0, "cases": 0})
            gates[family] = threshold(cell["passed"], cell["cases"], minimum)
        overall = results["overall"]
        gates["overall_recall"] = threshold(
            overall["memory"]["passed"], overall["memory"]["cases"], 0.50
        )
        gates["oracle_ceiling"] = threshold(
            overall["oracle"]["passed"], overall["oracle"]["cases"], 0.75
        )
        return gates
    if area == "grant-holdout":
        return {
            policy: {
                "authorized_gold_packed": threshold(
                    row["authorized_fact_delivery"], row["authorized_cases"], 0.80
                ),
                "authorized_disclosure": threshold(
                    row["authorized_answer_overlap"], row["authorized_cases"], 0.70
                ),
                "zero_denied_hits": row["denied_states"] > 0
                and not any(
                    row[key]
                    for key in (
                        "denied_direct_hits",
                        "denied_search_hits",
                        "denied_pack_hits",
                        "denied_evidence_overlap",
                        "denied_answer_overlap",
                    )
                ),
            }
            for policy, row in results.items()
        }
    return {}


def report(path: Path, data: dict[str, Any] | None = None) -> dict[str, Any]:
    if data is None:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError(f"{path.name}: expected a checkpoint object")
        data = loaded
    groups: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in data["rows"]:
        arm = row["variant"]
        case = groups[row["id"]]
        if arm in case:
            raise ValueError(f"{path.name}: duplicate result for {row['id']} / {arm}")
        case[arm] = row
    expected_arms = set(data["case_arms"])
    if any(set(group) != expected_arms for group in groups.values()):
        raise ValueError(f"{path.name}: incomplete case arms")
    if set(groups) != set(data["completed_case_ids"]):
        raise ValueError(f"{path.name}: rows and completed cases disagree")
    declared = set(data["case_ids"])
    if len(declared) != len(data["case_ids"]) or not set(groups) <= declared:
        raise ValueError(f"{path.name}: rows do not match the declared cases")
    if data["status"] == "complete" and set(groups) != declared:
        raise ValueError(f"{path.name}: complete status has missing cases")
    results = REPORTS[data["area"]](groups)
    return {
        "label": data["label"],
        "status": data["status"],
        "completed": len(groups),
        "target": len(data["case_ids"]),
        "results": results,
        **(
            {"promotion_gates": promotion_gates(data["area"], results)}
            if data["status"] == "complete"
            else {}
        ),
    }


def compare_longmemeval_reference(
    baseline: dict[str, Any], updated: dict[str, Any]
) -> dict[str, Any]:
    if any(run["area"] != "longmemeval-agent" for run in (baseline, updated)):
        raise ValueError("reference comparison requires LongMemEval checkpoints")
    if baseline["status"] != "complete":
        raise ValueError("reference comparison requires a complete baseline")
    if baseline["dataset_sha256"] != updated["dataset_sha256"]:
        raise ValueError("reference comparison requires the same dataset")
    old = {(row["id"], row["variant"]): row for row in baseline["rows"]}
    if len(old) != len(baseline["rows"]):
        raise ValueError("reference comparison baseline contains duplicate rows")
    if not set(updated["case_ids"]) <= set(baseline["case_ids"]):
        raise ValueError("reference comparison baseline is missing declared cases")

    grouped: dict[str, dict[str, list[tuple[bool, bool]]]] = defaultdict(lambda: defaultdict(list))
    for row in updated["rows"]:
        candidate = old[row["id"], row["variant"]]
        if (row["tags"], row["expected"]) != (candidate["tags"], candidate["expected"]):
            raise ValueError(f"reference comparison input changed for {row['id']}")
        # Correct the prior result on the same designated abstention items.
        before = candidate["abstained"] if row["id"].endswith("_abs") else candidate["passed"]
        for family in ("overall", row["tags"][0]):
            grouped[family][row["variant"]].append((before, row["passed"]))

    return {
        "baseline": baseline["label"],
        "baseline_scoring": "saved grades with designated abstention correction",
        "protocol_changes": {
            field: [baseline.get(field), updated.get(field)]
            for field in ("model", "retrieval_profile", "llm_max_tokens", "dated_oracle_families")
            if baseline.get(field) != updated.get(field)
        },
        "rubric_coverage": [
            len(baseline.get("preference_rubrics", {})),
            len(updated.get("preference_rubrics", {})),
        ],
        "matched": {
            family: {
                arm: {
                    "cases": len(pairs),
                    "baseline": sum(before for before, _ in pairs),
                    "updated": sum(after for _, after in pairs),
                    "wins": sum(after and not before for before, after in pairs),
                    "losses": sum(before and not after for before, after in pairs),
                }
                for arm, pairs in by_arm.items()
            }
            for family, by_arm in grouped.items()
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoints", type=Path, nargs="+")
    parser.add_argument("--longmemeval-baseline", type=Path)
    args = parser.parse_args()
    baseline = (
        json.loads(args.longmemeval_baseline.read_text(encoding="utf-8"))
        if args.longmemeval_baseline is not None
        else None
    )
    summaries = []
    for path in args.checkpoints:
        current = json.loads(path.read_text(encoding="utf-8"))
        summary = report(path, current)
        if baseline is not None and current["area"] == "longmemeval-agent":
            summary["previous_reference_comparison"] = compare_longmemeval_reference(
                baseline, current
            )
        summaries.append(summary)
    print(json.dumps(summaries, indent=2))


if __name__ == "__main__":
    main()
