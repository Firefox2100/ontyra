"""Download pinned external benchmark inputs without putting them in the repository."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

import httpx

LONGMEMEVAL_URL = (
    "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/"
    "98d7416c24c778c2fee6e6f3006e7a073259d48f/longmemeval_oracle.json"
)
LONGMEMEVAL_SHA256 = "821a2034d219ab45846873dd14c14f12cfe7776e73527a483f9dac095d38620c"


def fetch(url: str, destination: Path, expected: str) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".part")
    digest = hashlib.sha256()
    with httpx.stream("GET", url, follow_redirects=True, timeout=120) as response:
        response.raise_for_status()
        with temporary.open("wb") as handle:
            for block in response.iter_bytes():
                handle.write(block)
                digest.update(block)
    if digest.hexdigest() != expected:
        temporary.unlink(missing_ok=True)
        raise ValueError(f"checksum mismatch: got {digest.hexdigest()}, expected {expected}")
    temporary.replace(destination)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "destination",
        nargs="?",
        type=Path,
        default=Path(".benchmark-data/longmemeval/longmemeval_oracle.json"),
    )
    args = parser.parse_args()
    fetch(LONGMEMEVAL_URL, args.destination, LONGMEMEVAL_SHA256)
    print(args.destination)


if __name__ == "__main__":
    main()
