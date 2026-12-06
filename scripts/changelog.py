"""Read and rotate CHANGELOG.md (https://keepachangelog.com).

uv run python scripts/changelog.py check 1.0.0     the changelog has a non-empty 1.0.0 section
uv run python scripts/changelog.py notes 1.0.0     print it (the GitHub release's notes)
uv run python scripts/changelog.py release 1.0.0   turn "Unreleased" into 1.0.0, dated today
"""

from __future__ import annotations

import datetime as dt
import re
import sys
from pathlib import Path

CHANGELOG = Path(__file__).resolve().parent.parent / "CHANGELOG.md"
HEADING = re.compile(r"^## \[(?P<name>[^\]]+)\](?: - (?P<date>.+))?$", re.MULTILINE)


def sections(text: str) -> dict[str, str]:
    """Each version's body, keyed by the name in its heading (`Unreleased`, `1.0.0`)."""
    found = list(HEADING.finditer(text))
    return {
        m["name"]: text[m.end() : found[i + 1].start() if i + 1 < len(found) else len(text)].strip()
        for i, m in enumerate(found)
    }


def notes(version: str, text: str | None = None) -> str:
    body = sections(CHANGELOG.read_text(encoding="utf-8") if text is None else text).get(version)
    if body is None:
        raise SystemExit(f"CHANGELOG.md has no section for {version}: run `release {version}`")
    body = re.split(r"\n\[[^\]]+\]: ", body)[0].strip()  # link definitions are not notes
    if not body:
        raise SystemExit(f"the {version} section of CHANGELOG.md is empty")
    return body


def release(version: str, today: dt.date | None = None) -> str:
    text = CHANGELOG.read_text(encoding="utf-8")
    if version in sections(text):
        raise SystemExit(f"CHANGELOG.md already has a section for {version}")
    if not sections(text).get("Unreleased"):
        raise SystemExit("the Unreleased section is empty: there is nothing to release")
    heading = f"## [{version}] - {(today or dt.date.today()).isoformat()}"
    return text.replace("## [Unreleased]", f"## [Unreleased]\n\n{heading}", 1)


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("check", "notes", "release"):
        print(__doc__, file=sys.stderr)
        return 2
    command, version = argv
    if command == "release":
        CHANGELOG.write_text(release(version), encoding="utf-8")
        print(f"CHANGELOG.md: Unreleased is now {version}")
    elif command == "notes":
        print(notes(version))
    else:
        notes(version)
        print(f"CHANGELOG.md has notes for {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
