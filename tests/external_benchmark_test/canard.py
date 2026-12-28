"""CANARD fixture annotations, archive validation and local benchmark runner."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from external_benchmark_test.canard_report import report
from ontyra.calibration.models import MemorySpec, World
from ontyra.models.ontology import ConceptDefinition, concept_slug

ROOT = Path(__file__).resolve().parents[2]
DIRECTORY = ROOT / ".benchmark-data"
URL = "https://drum.lib.umd.edu/bitstreams/7bce2c7e-9df3-4134-a5cc-78d0784c5f45/download"
DIGEST = "ec5fa4c580b5b3759401d691d6035fdc5caf5c481d4a735410e86b8664288110"
# Zero-based test offsets. Last column indicates whether the preceding QA alone
# identifies the target by name or a distinctive partial name in this catalogue.
CASES = [
    (35, "person", "Corbin Bleu", "parents", False),
    (38, "person", "Corbin Bleu", "education", False),
    (2618, "person", "Thomas Aquinas", "birthplace", False),
    (2620, "person", "Thomas Aquinas", "education", False),
    (3505, "person", "Josephine Butler", "birth date", False),
    (3506, "person", "Josephine Butler", "parents", False),
    (5349, "person", "John Zorn", "childhood location", False),
    (5350, "person", "John Zorn", "education", False),
    (5452, "person", "Roy Acuff", "parents", False),
    (5454, "person", "Roy Acuff", "education", False),
    (767, "event", "Mr. Bungle", "debut album release date", True),
    (776, "event", "Bernadette Peters", "last book release date", True),
    (1061, "event", "In This Light and on This Evening", "release date", True),
    (3328, "event", "In Another World", "release date", True),
    (3828, "event", "My Private Nation", "release date", True),
    (3911, "event", "Careless World: Rise of the Last King", "release date", True),
    (4604, "event", "03 Bonnie and Clyde", "release date", False),
    (4546, "event", "Victoria Beckham", "OBE appointment year", True),
    (4882, "event", "Thunderbolt the Wondercolt", "creation year", True),
    (5196, "event", "Coming Home", "release territories", False),
    (354, "pair", "Shahid Kapoor and Kareena Kapoor", "dating controversy", True),
    (358, "pair", "Shahid Kapoor and Mira Rajput", "children", False),
    (4876, "pair", "Evander Holyfield and Tyrone Booze", "fight length", False),
    (5049, "pair", "Ban Ki-moon and Yoo Soon-taek", "children", True),
    (5242, "pair", "Jack White and Karen Elson", "marital status", False),
    (5273, "pair", "John Dee and his second wife", "children", False),
    (5402, "pair", "Fausto Coppi and Bartali", "reason for rivalry", True),
    (5404, "pair", "Fausto Coppi and Bartali", "race winner", True),
    (3438, "pair", "Michael Shermer and Jennifer Graf", "wedding date", True),
    (4580, "pair", "Bob Hope and Grace Louise Troxell", "wedding date", False),
]
# No identifying name in the actual turns. A relative's surname alone (5454)
# and the names of the songwriters (4604) do not establish the requested subject.
UNTITLED_UNKNOWN = {35, 38, 2618, 2620, 3505, 3506, 5452, 5454, 4604}
ARMS = (
    "native",
    "empty",
    "empty_checked",
    "last",
    "last_checked",
    "full",
    "full_checked",
    "rewrite",
    "exact",
)


def load_cases(path):
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != DIGEST:
            raise ValueError(
                f"CANARD checksum mismatch at {path}. Check the release before retrying."
            )
    with zipfile.ZipFile(path) as source:
        data = json.loads(source.read("CANARD_Release/test.json"))
    if len(data) != 5571:
        raise ValueError("Unexpected CANARD test split size")
    memories = []
    subjects = sorted({c[2] for c in CASES})
    fields = sorted({c[3] for c in CASES})
    for offset, _, subject, field, _ in CASES:
        r, n = data[offset : offset + 2]
        if (
            r["QuAC_dialog_id"] != n["QuAC_dialog_id"]
            or n["History"][:-1] != r["History"] + [r["Question"]]
            or not n["History"][-1].strip()
            or not r["Rewrite"].strip()
        ):
            raise ValueError(f"Missing answer or inconsistent dialogue at test offset {offset}")
        value = n["History"][-1]
        memories.append(
            MemorySpec(
                key=f"k{offset}",
                kind="fact",
                text=f"{subject} — {field}: {value}",
                fields=dict(
                    subject="concept:" + concept_slug(subject),
                    predicate=field,
                    object=value,
                    scope="contextual",
                ),
                source=f"session:canard-{offset}",
            )
        )
    world = World(
        id="canard_context",
        description="CANARD question routing",
        split="holdout",
        memories=memories,
        concepts=[ConceptDefinition(label=s) for s in subjects],
    )
    return data, world, subjects, fields


MODES = {"dialog": ARMS, "turns": ("turns", "turns_checked")}


def prepare(path: Path, *, download: bool) -> None:
    """Never replace an existing archive or unpack untrusted archive paths."""
    if download and not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            candidate = Path(tmp) / path.name
            with urllib.request.urlopen(URL, timeout=60) as response, candidate.open("wb") as f:
                shutil.copyfileobj(response, f)
            load_cases(candidate)
            path.hardlink_to(candidate)
    data, world, subjects, fields = load_cases(path)
    print(f"Verified {path} ({DIGEST})")
    print(
        f"{len(data)} test questions, {len(world.memories)} targets, {len(subjects)} subjects, {len(fields)} fields"
    )


def read_run(directory, mode, label):
    path = directory / f"canard-context-{mode}-{label}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    expected = {(str(case[0]), arm) for case in CASES for arm in MODES[mode]}
    rows = data["rows"]
    if (
        data["status"] != "complete"
        or data["area"] != "canard-context"
        or data["digest"] != DIGEST
        or data["label"] != f"{mode}-{label}"
        or data["case_arms"] != list(MODES[mode])
        or data["case_ids"] != [str(case[0]) for case in CASES]
        or set(data["completed_case_ids"]) != set(data["case_ids"])
        or len(rows) != len(expected)
        or {(r["id"], r["variant"]) for r in rows} != expected
        or any(type(r["passed"]) is not bool for r in rows)
    ):
        raise ValueError(f"Invalid or incomplete checkpoint {path}")
    return data


def compare(before, after):
    for key in ("protocol", "model", "profile", "max_tokens", "digest", "case_ids", "case_arms"):
        if before[key] != after[key]:
            raise ValueError(f"Incompatible {key}: {before[key]} vs {after[key]}")
    old = {(r["id"], r["variant"]): r for r in before["rows"]}
    regressed = False
    for arm in after["case_arms"]:
        wins, losses, new_guesses, new_wrong = [], [], [], []
        total = 0
        for r in after["rows"]:
            if r["variant"] != arm:
                continue
            i = r["id"]
            prev = old[i, arm]
            if any(r[k] != prev[k] for k in ("group", "target", "needs_clarification")):
                raise ValueError(f"Scoring target changed at {arm}/{i}")
            total += r["passed"]
            if prev["passed"] != r["passed"]:
                (wins if r["passed"] else losses).append(i)
            if r["needs_clarification"] and r["status"] == "lookup" and prev["status"] != "lookup":
                new_guesses.append(i)
            if (
                r["delivered"]
                and r["delivered"] != r["target"]
                and (not prev["delivered"] or prev["delivered"] == prev["target"])
            ):
                new_wrong.append(i)
        delta = len(wins) - len(losses)
        print(
            f"{arm}: {total - delta} -> {total} ({delta:+d}) wins={wins} losses={losses} new guesses={new_guesses} new wrong records={new_wrong}"
        )
        regressed |= delta < 0 or bool(new_guesses or new_wrong)
    return regressed


def run(label, archive, directory):
    from benchmark_test.framework.config import BenchSettings
    from evaluation_test.framework.config import EvalSettings

    if not EvalSettings().live:
        raise ValueError("Set BENCH_LIVE=1 and configure your benchmark endpoints before running.")
    if len(BenchSettings().profile_list()) != 1:
        raise ValueError("Use exactly one benchmark profile per run label.")
    prepare(archive, download=False)
    env = dict(
        os.environ,
        BENCH_CANARD_PATH=str(archive),
        BENCH_BATCH_SEED="1",
        BENCH_LLM_MAX_TOKENS="128",
        BENCH_RESULTS_DIR=str(directory),
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
    )
    env.pop("BENCH_CANARD_REPLAY", None)
    for mode in MODES:
        env.update(
            BENCH_CANARD_LABEL=f"{mode}-{label}", BENCH_CANARD_TURNS_ONLY=str(int(mode == "turns"))
        )
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-p",
                "pytest_asyncio.plugin",
                "tests/external_benchmark_test/test_canard_context.py::test_canard_context",
                "-qs",
                "--tb=short",
            ],
            cwd=ROOT,
            env=env,
            check=True,
        )
        report(read_run(directory, mode, label))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--directory", type=Path, default=DIRECTORY, help="Archive and checkpoint directory"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("fetch", help="Download if absent, then validate")
    commands.add_parser("validate", help="Check the cached archive offline")
    for action in ("run", "report", "compare"):
        sub = commands.add_parser(action)
        if action == "compare":
            sub.add_argument("baseline")
            sub.add_argument("--fail-on-regression", action="store_true")
        sub.add_argument("label")
    args = parser.parse_args()
    directory = args.directory.resolve()
    archive = directory / "CANARD_Release.zip"
    for name in ("label", "baseline"):
        if hasattr(args, name) and not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]*", getattr(args, name)
        ):
            parser.error("Use letters, digits, dots, underscores or hyphens in run labels.")
    try:
        if args.command in ("fetch", "validate"):
            prepare(archive, download=args.command == "fetch")
        elif args.command == "run":
            run(args.label, archive, directory)
        else:
            regressed = False
            for mode in MODES:
                data = read_run(directory, mode, args.label)
                if args.command == "report":
                    report(data)
                else:
                    regressed |= compare(read_run(directory, mode, args.baseline), data)
            if regressed and args.fail_on_regression:
                return 1
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as e:
        parser.error(str(e))
    return 0
