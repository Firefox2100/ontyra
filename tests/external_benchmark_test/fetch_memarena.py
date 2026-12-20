"""Download the pinned subset of MemArena-L used by Ontyra's external profiles."""

from __future__ import annotations

import argparse
from pathlib import Path

from external_benchmark_test.fetch import fetch

REVISION = "8deca669d70d9e845faff4e15483fa1d17de9f8c"
BASE = f"https://huggingface.co/datasets/dereksodo/memarena-l/resolve/{REVISION}"
FILES = {
    "corpus_sessions.jsonl.gz": "f9c373ed1f52f09e4d1f3690603092154bd0ddfbdeda6bee9d6699ef757c2c8b",
    "ego_session_map.json": "8165ab65912221e794bf9cb683cdded8ef30a19568451fa2b6db2f0d9d8311f5",
    "eval_instances/d1_conflict.jsonl": "f108a43b0f09caf25735472178fc7b0004160cb93fa8e83282d211b8414e66d6",
    "eval_instances/d4_permission.jsonl": "f1e5d0dbb8b3629112f9444a2db8827ba2e2a81af431f45aef4fccbde6f68488",
    "eval_instances/d10_counterfactual.jsonl": "d47ca9a6de296ab7f3f5a7b518671827076da998cbc574596a2de5de6d6608c3",
}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "destination",
        nargs="?",
        type=Path,
        default=Path(".benchmark-data/memarena"),
    )
    args = parser.parse_args()
    for relative, checksum in FILES.items():
        fetch(f"{BASE}/{relative}", args.destination / relative, checksum)
    print(args.destination)


if __name__ == "__main__":
    main()
