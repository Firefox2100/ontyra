"""Offline checks for the dataset cache and paired regression gate."""

import io
import json
from copy import deepcopy
from typing import Any

import pytest

from external_benchmark_test import canard


def test_download_rejects_bad_bytes_and_preserves_cache(tmp_path, monkeypatch):
    path = tmp_path / "dataset.zip"
    calls = []

    def download(url, timeout):
        calls.append(url)
        return io.BytesIO(b"unexpected archive")

    monkeypatch.setattr(canard.urllib.request, "urlopen", download)
    with pytest.raises(ValueError, match="checksum"):
        canard.prepare(path, download=True)
    assert not list(tmp_path.iterdir())
    path.write_bytes(b"local file")
    for download_flag in (True, False):
        with pytest.raises(ValueError, match="checksum"):
            canard.prepare(path, download=download_flag)
    assert path.read_bytes() == b"local file"
    assert calls == [canard.URL]


def checkpoint() -> dict[str, Any]:
    ids = [str(c[0]) for c in canard.CASES]
    arms = list(canard.MODES["turns"])
    return dict(
        area="canard-context",
        status="complete",
        label="turns-test",
        case_ids=ids,
        completed_case_ids=ids,
        case_arms=arms,
        digest=canard.DIGEST,
        profile="fixture",
        model="reader",
        protocol="canard-v1",
        max_tokens=128,
        rows=[
            dict(
                id=i,
                variant=arm,
                group="person",
                passed=True,
                status="clarify",
                needs_clarification=True,
                target=["k" + i],
                delivered=[],
            )
            for arm in arms
            for i in ids
        ],
    )


def test_reject_incomplete_or_duplicate_rows(tmp_path):
    path = tmp_path / "canard-context-turns-test.json"
    data = checkpoint()
    path.write_text(json.dumps(data))
    assert canard.read_run(tmp_path, "turns", "test") == data
    data["rows"][1] = data["rows"][0]
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="incomplete"):
        canard.read_run(tmp_path, "turns", "test")


def test_comparison_pairs_by_id_and_flags_new_guesses_even_on_a_tie(capsys):
    old = checkpoint()
    old["rows"][0].update(passed=False, status="invalid")
    new = deepcopy(old)
    new["rows"].reverse()
    assert not canard.compare(old, new)
    new["rows"][-1].update(passed=True, status="clarify")
    new["rows"][-2].update(passed=False, status="lookup", delivered=["wrong"])
    assert canard.compare(old, new)
    output = capsys.readouterr().out
    assert "wins=['35'] losses=['38'] new guesses=['38'] new wrong records=['38']" in output
    new["model"] = "changed"
    with pytest.raises(ValueError, match="model"):
        canard.compare(old, new)


def test_net_loss_and_target_change():
    old = checkpoint()
    new = deepcopy(old)
    new["rows"][0].update(passed=False, status="invalid")
    assert canard.compare(old, new)
    new["rows"][0]["target"] = ["other"]
    with pytest.raises(ValueError, match="target"):
        canard.compare(old, new)


def test_dialogue_report_separates_wrong_carry_from_abstention(capsys):
    rows = [
        dict(
            id="1",
            dialogue=1,
            variant=arm,
            tags=["switch"],
            passed=False,
            prediction=value,
            stale=arm == "tracked",
        )
        for arm, value in [
            ("isolated", None),
            ("tracked", "earlier"),
            ("last", "invalid"),
            ("full", "other"),
        ]
    ]
    canard.report(
        dict(
            area="canard-dialogues",
            status="complete",
            completed_case_ids=["1"],
            case_arms=[r["variant"] for r in rows],
            rows=rows,
        )
    )
    output = capsys.readouterr().out
    assert "isolated switch 1 0 1 0 0 0" in output
    assert "tracked switch 1 0 0 1 1 0" in output
    assert "last switch 1 0 0 0 0 1" in output
    assert "full switch 1 0 0 1 0 0" in output
