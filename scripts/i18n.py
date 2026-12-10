"""Maintain the operator console's translations (Babel is a development dependency; the daemon
reads the compiled `.mo` with the standard library).

    uv run python scripts/i18n.py extract   # find the strings, update every language's .po
    uv run python scripts/i18n.py compile   # write the .mo files the daemon reads
    uv run python scripts/i18n.py check     # fail if a .mo is stale or a string is untranslated

Translate by editing `src/ontyra/transports/web/locale/<language>/LC_MESSAGES/messages.po`, then
compile and commit both files. A unit test runs `check`.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from io import BytesIO
from pathlib import Path

from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "src" / "ontyra" / "transports" / "web"
LOCALE = WEB / "locale"
POT = LOCALE / "messages.pot"
LANGUAGES = ("zh_Hans",)
KEYWORDS = ("-k", "_", "-k", "_n", "-k", "gettext_", "-k", "ngettext_:1,2")


def babel(*args: str) -> None:
    subprocess.run([sys.executable, "-m", "babel.messages.frontend", *args], cwd=ROOT, check=True)


def extract() -> None:
    babel(
        "extract", "-F", "babel.cfg", *KEYWORDS, "--no-location", "--sort-output",
        "--omit-header", "-o", str(POT), str(WEB),
    )  # fmt: skip
    for language in LANGUAGES:
        target = LOCALE / language / "LC_MESSAGES" / "messages.po"
        if target.exists():
            babel("update", "-i", str(POT), "-d", str(LOCALE), "-l", language,
                  "--no-fuzzy-matching", "--ignore-obsolete")  # fmt: skip
        else:
            babel("init", "-i", str(POT), "-d", str(LOCALE), "-l", language)


def compiled(language: str) -> bytes:
    with (LOCALE / language / "LC_MESSAGES" / "messages.po").open("rb") as handle:
        catalogue = read_po(handle, locale=language)
    out = BytesIO()
    write_mo(out, catalogue)
    return out.getvalue()


def compile_all() -> None:
    for language in LANGUAGES:
        (LOCALE / language / "LC_MESSAGES" / "messages.mo").write_bytes(compiled(language))
        print(f"compiled {language}")


def missing(language: str) -> list[str]:
    with (LOCALE / language / "LC_MESSAGES" / "messages.po").open("rb") as handle:
        catalogue = read_po(handle, locale=language)
    out: list[str] = []
    for m in catalogue:
        if not m.id:
            continue
        strings = m.string if isinstance(m.string, (list, tuple)) else [m.string]
        if m.fuzzy or not all(strings):
            out.append(m.id if isinstance(m.id, str) else m.id[0])
    return out


def unextracted() -> list[str]:
    """Strings in the templates or code that the catalogue does not hold (extract not run):
    the sources are extracted afresh into a temporary file and compared."""
    with tempfile.TemporaryDirectory() as folder:
        fresh = Path(folder) / "fresh.pot"
        subprocess.run(
            [sys.executable, "-m", "babel.messages.frontend", "extract", "-F", "babel.cfg",
             *KEYWORDS, "--no-location", "-o", str(fresh), str(WEB)],
            cwd=ROOT, check=True, capture_output=True,
        )  # fmt: skip
        with fresh.open("rb") as handle:
            wanted = {_key(m.id) for m in read_po(handle) if m.id}
    with LOCALE.joinpath(LANGUAGES[0], "LC_MESSAGES", "messages.po").open("rb") as handle:
        held = {_key(m.id) for m in read_po(handle) if m.id}
    return sorted(wanted - held)


def _key(message_id: str | tuple[str, ...]) -> str:
    return message_id if isinstance(message_id, str) else message_id[0]


def check() -> int:
    bad = 0
    for language in LANGUAGES:
        mo = LOCALE / language / "LC_MESSAGES" / "messages.mo"
        if not mo.exists() or mo.read_bytes() != compiled(language):
            print(f"{language}: messages.mo is stale; run `scripts/i18n.py compile`")
            bad = 1
        for message in missing(language):
            print(f"{language}: not translated: {message[:80]!r}")
            bad = 1
    for message in unextracted():
        print(f"not in the catalogues: {message[:80]!r}; run `scripts/i18n.py extract`")
        bad = 1
    return bad


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) == 2 else ""
    if command == "extract":
        extract()
    elif command == "compile":
        compile_all()
    elif command == "check":
        raise SystemExit(check())
    else:
        print(__doc__, file=sys.stderr)
        raise SystemExit(2)
