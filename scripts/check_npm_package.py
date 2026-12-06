"""Check a packed DeepSeek Harness package before it may be published (run in CI on every push
and again in the release workflow, on the very tarball that is published).

    python3 scripts/check_npm_package.py dsh-ontyra-memory-1.0.0.tgz [VERSION]

It must carry the expected version, the files the plugin loads, the shared skill, a license, and
a `repository.url` naming this GitHub repository: npm verifies trusted-publishing provenance
against it and rejects the upload otherwise (E422; this is what failed dsh-beancount 1.1.0).
"""

from __future__ import annotations

import json
import re
import sys
import tarfile
from pathlib import Path

REPOSITORY = "github.com/Firefox2100/ontyra"
NAME = "dsh-ontyra-memory"
REQUIRED = [
    "package/package.json",
    "package/README.md",
    "package/LICENSE",
    "package/lib/index.js",
    "package/lib/client.js",
    "package/locale/en.json",
    "package/skills/ontyra-memory/SKILL.md",
    "package/cordis.patch.yml",
]


def normalised(url: str) -> str:
    return re.sub(r"^(git\+)?(https?|git|ssh)://(git@)?", "", url).removesuffix(".git").rstrip("/")


def problems(tarball: Path, version: str | None) -> list[str]:
    found: list[str] = []
    with tarfile.open(tarball, "r:gz") as archive:
        names = set(archive.getnames())
        found += [f"{name} is missing from the package" for name in REQUIRED if name not in names]
        member = archive.extractfile("package/package.json")
        manifest = json.loads(member.read()) if member else {}
    if manifest.get("name") != NAME:
        found.append(f"the package is named {manifest.get('name')!r}, expected {NAME!r}")
    if version is not None and manifest.get("version") != version:
        found.append(f"the package is {manifest.get('version')}, expected {version}")
    repository = manifest.get("repository")
    url = repository.get("url", "") if isinstance(repository, dict) else str(repository or "")
    if normalised(url) != REPOSITORY:
        found.append(
            f"repository.url is {url!r}: npm provenance needs it to name https://{REPOSITORY}"
        )
    if "workspace:" in json.dumps(manifest):
        found.append("package.json still has a workspace: dependency")
    return found


def main(argv: list[str]) -> int:
    if not 1 <= len(argv) <= 2:
        print(__doc__, file=sys.stderr)
        return 2
    found = problems(Path(argv[0]), argv[1] if len(argv) == 2 else None)
    for problem in found:
        print(f"::error::{problem}")
    if not found:
        print(f"{argv[0]}: complete, and publishable from {REPOSITORY}")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
