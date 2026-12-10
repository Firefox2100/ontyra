"""The console's translations are complete, extracted and compiled (scripts/i18n.py check)."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]


def test_every_console_string_is_translated_and_compiled() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/i18n.py"), "check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_compiled_catalogue_ships_inside_the_package() -> None:
    mo = ROOT / "src/ontyra/transports/web/locale/zh_Hans/LC_MESSAGES/messages.mo"
    assert mo.is_file() and mo.stat().st_size > 0
