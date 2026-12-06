"""Prepare a release: one version in every artifact and the changelog, then check that the
release workflow will be able to publish. It commits, tags and pushes nothing.

    uv run python scripts/release.py 1.0.0
    uv run python scripts/release.py 1.0.0 --offline   skip the registry and secret checks

Then review `git diff`, commit, and push the tag `v1.0.0`: the tag is what starts the release
workflow (Docker image to Docker Hub, the DSH plugin to npm, a GitHub release).

What it checks before you tag, so the workflow does not fail halfway:
- the files agree on the version and the changelog has notes for it;
- the DSH package packs with everything it needs and names this repository (npm verifies
  provenance against it);
- npm already knows `dsh-ontyra-memory` (trusted publishing cannot create a package: publish
  the first version by hand, then add this repository's `release.yml` as its trusted publisher);
- the repository has the Docker Hub secrets.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HERE = ROOT / "scripts"
PACKAGE = "dsh-ontyra-memory"


def run(*args: str, cwd: Path = ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(args), cwd=cwd, check=False, text=True, capture_output=True)


def step(*args: str) -> bool:
    done = subprocess.run([sys.executable, *args], cwd=ROOT, check=False)
    return done.returncode == 0


def pack_check(version: str) -> bool:
    with tempfile.TemporaryDirectory() as out:
        packed = run("npm", "pack", "--pack-destination", out, cwd=ROOT / "integrations/dsh")
        if packed.returncode != 0:
            print(packed.stderr, file=sys.stderr)
            return False
        tarball = next(Path(out).glob("*.tgz"))
        return step(str(HERE / "check_npm_package.py"), str(tarball), version)


def preflight() -> list[str]:
    blockers: list[str] = []
    if run("npm", "view", PACKAGE, "name").returncode != 0:
        blockers.append(
            f"npm has no package {PACKAGE} yet: trusted publishing cannot create one. Publish "
            "the first version by hand (`cd integrations/dsh && npm publish --access public`), "
            "then add Firefox2100/ontyra, workflow release.yml, as its trusted publisher."
        )
    secrets = run("gh", "secret", "list")
    if secrets.returncode != 0:
        blockers.append(f"cannot list the repository secrets: {secrets.stderr.strip()}")
    else:
        names = {line.split()[0] for line in secrets.stdout.splitlines() if line.strip()}
        missing = {"DOCKERHUB_USERNAME", "DOCKERHUB_TOKEN"} - names
        if missing:
            blockers.append(
                "repository secrets missing: "
                + ", ".join(sorted(missing))
                + " (a Docker Hub token with push rights to firefox2100/ontyra)"
            )
    return blockers


def main(argv: list[str]) -> int:
    offline = "--offline" in argv
    args = [a for a in argv if a != "--offline"]
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    version = args[0].removeprefix("v")
    for script, *rest in (
        ("sync_versions.py", version),
        ("changelog.py", "release", version),
        ("sync_versions.py", "--check", version),
        ("changelog.py", "check", version),
    ):
        if not step(str(HERE / script), *rest):
            return 1
    if not pack_check(version):
        return 1
    blockers = [] if offline else preflight()
    for blocker in blockers:
        print(f"BLOCKER: {blocker}", file=sys.stderr)
    if blockers:
        print("\nThe files are prepared, but the release workflow would fail: fix the above first.")
        return 1
    tag = f"v{version}"
    print(f"\nReady. Review `git diff`, commit, then: git tag {tag} && git push origin {tag}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
