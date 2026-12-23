"""Keep every released artifact on the one version of the project.

The daemon takes its version from the git tag (hatch-vcs; CI passes it to the Docker build). The
plugins and the ingest client state it in their own files, because installers read it there
(Claude Code and Codex install the plugins straight from this repository, npm reads
package.json), so a release first writes the tag's version into all of them, even those whose code
did not change, and the release workflow refuses a tag they disagree with.

    uv run python scripts/sync_versions.py 1.0.0          write 1.0.0 into every file
    uv run python scripts/sync_versions.py --check        every file holds the same version
    uv run python scripts/sync_versions.py --check 1.0.0  ... and it is 1.0.0 (the release workflow)
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEMVER = re.compile(r"^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?$")

#: Every file that states the released version, with the pattern around it (group 1 and 3 kept).
_JSON = re.compile(r'(\n  "version"\s*:\s*")([^"]*)(")')  # a top-level "version" key
FILES: dict[str, re.Pattern[str]] = {
    "integrations/claude-code/.claude-plugin/plugin.json": _JSON,
    "integrations/codex/.codex-plugin/plugin.json": _JSON,
    "integrations/dsh/package.json": _JSON,
    "integrations/ingest/pyproject.toml": re.compile(
        r'(\[project\][^\[]*?\nversion = ")([^"]*)(")'
    ),
    "packages/ingest-core/pyproject.toml": re.compile(
        r'(\[project\][^\[]*?\nversion = ")([^"]*)(")'
    ),
    # the image a checkout's compose file runs, unless ONTYRA_VERSION says otherwise
    "compose.yaml": re.compile(r"(ONTYRA_VERSION:-)([^}]*)(})"),
}


def versions() -> dict[str, str]:
    found: dict[str, str] = {}
    for path, pattern in FILES.items():
        stated = {m[1] for m in pattern.findall((ROOT / path).read_text(encoding="utf-8"))}
        if len(stated) != 1:
            raise SystemExit(f"{path}: expected one version, found {sorted(stated) or 'none'}")
        found[path] = stated.pop()
    return found


def write(version: str) -> None:
    for path, pattern in FILES.items():
        file = ROOT / path
        text = file.read_text(encoding="utf-8")
        updated = pattern.sub(lambda m: m.group(1) + version + m.group(3), text)
        file.write_text(updated, encoding="utf-8")


def check(expected: str | None) -> list[str]:
    found = versions()
    problems: list[str] = []
    distinct = sorted(set(found.values()))
    if len(distinct) > 1:
        problems.append("the files disagree: " + "; ".join(f"{p} is {v}" for p, v in found.items()))
    if expected is not None and distinct != [expected]:
        problems.append(f"expected every file to be {expected}, found {', '.join(distinct)}")
    problems += [f"{p}: {v!r} is not a version" for p, v in found.items() if not SEMVER.match(v)]
    return problems


def main(argv: list[str]) -> int:
    if argv[:1] == ["--check"]:
        problems = check(argv[1] if len(argv) > 1 else None)
        for problem in problems:
            print(problem, file=sys.stderr)
        if not problems:
            print(f"all {len(FILES)} files are at {next(iter(versions().values()))}")
        return 1 if problems else 0
    if len(argv) != 1 or not SEMVER.match(argv[0]):
        print("usage: sync_versions.py VERSION | --check [VERSION]  (no v)", file=sys.stderr)
        return 2
    write(argv[0])
    print(f"wrote {argv[0]} into {len(FILES)} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
