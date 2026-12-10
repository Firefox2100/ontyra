"""Behavioral checks for workspace parity and the isolated DSH development profile."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(
    os.name == "nt",
    reason="runs the POSIX sh hooks and the bash dev-home wrapper; the Linux CI job covers them",
)


def _fake_curl(tmp_path: Path) -> tuple[Path, Path]:
    bindir = tmp_path / "bin"
    bindir.mkdir(parents=True)
    capture = tmp_path / "curl-arguments"
    curl = bindir / "curl"
    curl.write_text(
        "#!/bin/sh\n"
        'printf \'%s\\0\' "$@" >> "$HOOK_CAPTURE"\n'
        'case " $* " in\n'
        "  *\"/v1/proposals?\"*) printf '[]' ;;\n"
        '  *) printf \'{"silent":true,"rendered":""}\' ;;\n'
        "esac\n",
        encoding="utf-8",
    )
    curl.chmod(0o755)
    return bindir, capture


def _workspace_body(hook: Path, cwd: Path, tmp_path: Path) -> dict[str, Any]:
    bindir, capture = _fake_curl(tmp_path)
    env = os.environ | {
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "HOOK_CAPTURE": str(capture),
        "TMPDIR": str(tmp_path),
        "ONTYRA_CAPTURE": "0",
        "ONTYRA_LOG_EPISODES": "0",
    }
    result = subprocess.run(
        ["bash", str(hook)],
        input=json.dumps(
            {
                "hook_event_name": "SessionStart",
                "cwd": str(cwd),
                "session_id": "workspace-test",
                "source": "startup",
            }
        ),
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    for argument in capture.read_bytes().split(b"\0"):
        try:
            value = json.loads(argument)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(value, dict) and "context" in value:
            return value
    raise AssertionError("the hook did not send a recall/briefing body")


def _host() -> str:
    folded = re.sub(r"[^a-z0-9.-]", "-", socket.gethostname().lower()).strip("-")
    return folded or "localhost"


@pytest.mark.parametrize("plugin", ["claude-code", "codex"])
def test_shell_harness_workspace_is_the_git_root(plugin: str, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    nested = repo / "src" / "package"
    nested.mkdir(parents=True)
    hook = ROOT / "integrations" / plugin / "hooks" / "ontyra-hook.sh"
    body = _workspace_body(hook, nested, tmp_path / "run")
    assert body["context"]["workspace"] == f"file://{_host()}{repo}"
    assert set(body["context"]["uris"]) == {
        f"file://{_host()}{nested}",
        f"file://{_host()}{repo}",
    }


@pytest.mark.parametrize("plugin", ["claude-code", "codex"])
def test_shell_harness_workspace_falls_back_to_cwd(plugin: str, tmp_path: Path) -> None:
    cwd = tmp_path / "outside-git"
    cwd.mkdir()
    hook = ROOT / "integrations" / plugin / "hooks" / "ontyra-hook.sh"
    body = _workspace_body(hook, cwd, tmp_path / "run")
    assert body["context"]["workspace"] == f"file://{_host()}{cwd}"
    assert body["context"]["uris"] == [f"file://{_host()}{cwd}"]


def test_dsh_dev_wrapper_sets_an_isolated_home_and_refuses_normal_home(tmp_path: Path) -> None:
    wrapper = ROOT / "integrations/dsh/scripts/with-dev-home.sh"
    dev_home = tmp_path / "dsh-dev-home"
    env = os.environ | {"DSH_DEV_HOME": str(dev_home)}
    got = subprocess.run(
        [str(wrapper), "sh", "-c", 'printf "%s" "$DSH_HOME"'],
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    assert got.stdout == str(dev_home) and dev_home.is_dir()

    refused = subprocess.run(
        [str(wrapper), "true"],
        text=True,
        capture_output=True,
        env=os.environ | {"DSH_DEV_HOME": str(Path.home() / ".dsh")},
        check=False,
    )
    assert refused.returncode == 2 and "refusing unsafe DSH dev home" in refused.stderr


def _prompt_calls(tmp_path: Path, prompt: str) -> list[str]:
    """Run the shell hook on one prompt with a fake curl; returns every argument curl got."""
    hook = ROOT / "integrations/claude-code/hooks/ontyra-hook.sh"
    bindir, capture = _fake_curl(tmp_path)
    env = os.environ | {
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "HOOK_CAPTURE": str(capture),
        "TMPDIR": str(tmp_path),
    }
    result = subprocess.run(
        ["bash", str(hook)],
        input=json.dumps(
            {
                "hook_event_name": "UserPromptSubmit",
                "cwd": str(tmp_path),
                "session_id": "notification-test",
                "prompt": prompt,
            }
        ),
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    if not capture.exists():
        return []
    return [a.decode("utf-8", "replace") for a in capture.read_bytes().split(b"\0") if a]


NOTIFICATION = (
    "<task-notification>\n<task-id>b1</task-id>\n<summary>Monitor event: build</summary>\n"
    "<event>done</event>\n</task-notification>"
)


def test_the_hook_ignores_a_harness_notification(tmp_path: Path) -> None:
    assert _prompt_calls(tmp_path / "one", NOTIFICATION) == []
    assert _prompt_calls(tmp_path / "two", NOTIFICATION + "\n" + NOTIFICATION) == []


def test_the_hook_still_recalls_a_prompt_that_quotes_a_notification(tmp_path: Path) -> None:
    calls = _prompt_calls(tmp_path, NOTIFICATION + "\nwhy did the build fail?")
    assert any(a.endswith("/v1/recall") for a in calls)


def test_every_hook_call_says_it_is_a_push(tmp_path: Path) -> None:
    calls = _prompt_calls(tmp_path, "deploy the staging server")
    posts = [a for a in calls if a.startswith("http")]
    assert posts and calls.count("X-Ontyra-Via: hook") == len(posts)
