"""The console's language: one per request, chosen by a cookie, then the browser, then English.

Strings are written in English in the templates (`{% trans %}`, `_()`) and in Python (`gettext_`,
`ngettext_`), and a gettext catalogue per language translates them; a string with no translation
shows as written. Only text the console itself writes is translated: memory text, concept labels,
quotes, rules and anything else a person or agent wrote never is. Codes the services return
(finding codes, task kinds, states) are shown through `label`, which translates the known ones and
leaves the rest as they are.

Maintain the catalogues with `scripts/i18n.py` (extract, compile, check).
"""

from __future__ import annotations

import gettext
from collections.abc import Awaitable, Callable, MutableMapping
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any

LOCALES = Path(__file__).parent / "locale"
DEFAULT = "en"
# language code -> its name written in that language (English needs no catalogue)
LANGUAGES = {"en": "English", "zh_Hans": "简体中文"}
HTML_LANG = {"en": "en", "zh_Hans": "zh-Hans"}
COOKIE = "ontyra_lang"

_current: ContextVar[str] = ContextVar("ui_language", default=DEFAULT)
_catalogues: dict[str, gettext.NullTranslations] = {}


def catalogue(language: str) -> gettext.NullTranslations:
    if language not in _catalogues:
        _catalogues[language] = gettext.translation(
            "messages", LOCALES, languages=[language], fallback=True
        )
    return _catalogues[language]


def current() -> str:
    return _current.get()


def html_lang() -> str:
    return HTML_LANG[current()]


def use(language: str) -> Token[str]:
    """Make `language` the one for the rest of this request; returns the token for `reset`."""
    return _current.set(language if language in LANGUAGES else DEFAULT)


def reset(token: Token[str]) -> None:
    _current.reset(token)


def gettext_(message: str) -> str:
    return catalogue(current()).gettext(message)


def ngettext_(singular: str, plural: str, n: int) -> str:
    return catalogue(current()).ngettext(singular, plural, n)


_ = gettext_


def _n(message: str) -> str:
    """Mark a string for the catalogue without translating it where it stands."""
    return message


# Codes the services return that the console shows as words. The code itself stays the key, so
# a code missing here is shown as it is (an agent-facing name is still better than nothing).
LABELS: dict[str, str] = {
    # memory kinds
    "fact": _n("fact"),
    "directive": _n("directive"),
    "decision": _n("decision"),
    "lesson": _n("lesson"),
    "procedure": _n("procedure"),
    "event": _n("event"),
    "task": _n("task"),
    # directive strength
    "must": _n("must"),
    "should": _n("should"),
    "prefer": _n("prefer"),
    # proposal and task states
    "pending": _n("pending"),
    "committed": _n("committed"),
    "rejected": _n("rejected"),
    "withdrawn": _n("withdrawn"),
    "changes_requested": _n("changes requested"),
    "approved": _n("approved"),
    "applied": _n("applied"),
    "open": _n("open"),
    "claimed": _n("claimed"),
    "done": _n("done"),
    "deferred": _n("deferred"),
    "obsolete": _n("obsolete"),
    # lifecycle
    "active": _n("active"),
    "superseded": _n("superseded"),
    "retracted": _n("retracted"),
    "expired": _n("expired"),
    "deprecated": _n("deprecated"),
    # actor kinds and vetting
    "human": _n("human"),
    "agent": _n("agent"),
    "vetted": _n("vetted"),
    "auto": _n("auto"),
    # feedback labels
    "helpful": _n("helpful"),
    "missed": _n("missed"),
    "irrelevant": _n("irrelevant"),
    "outdated": _n("outdated"),
    "wrong": _n("wrong"),
    # maintenance task kinds
    "consolidate": _n("consolidate"),
    "review_contradiction": _n("review contradiction"),
    "review_stale_dependent": _n("review stale dependent"),
    "review_feedback": _n("review feedback"),
    "review_source": _n("review source"),
    "review_proposal": _n("review proposal"),
    "review_ontology_change": _n("review ontology change"),
    "expire_check": _n("expiry check"),
    # scopes
    "contextual": _n("contextual"),
    "universal": _n("universal"),
    "topical": _n("topical"),
    "reference": _n("reference"),
    # finding severities
    "error": _n("error"),
    "warning": _n("warning"),
    "info": _n("info"),
    # task states and decisions
    "parked": _n("parked"),
    "merge": _n("merge"),
    "supersede": _n("supersede"),
    "retract": _n("retract"),
    "revise": _n("revise"),
    "distinct": _n("distinct"),
    "keep": _n("keep"),
    "defer": _n("defer"),
    "off": _n("off"),
    # source checks
    "ok": _n("ok"),
    "changed": _n("changed"),
    "missing": _n("missing"),
}


def label(code: object) -> str:
    """A code as a word in the reader's language; an unknown code as it is."""
    text = str(code)
    known = LABELS.get(text)
    return gettext_(known) if known is not None else text


def choose(cookie: str | None, accept: str | None) -> str:
    """The cookie if it names a language we have, else the first one in `Accept-Language` we
    have (Simplified Chinese for `zh`, except the Traditional regions), else English."""
    if cookie in LANGUAGES:
        return cookie
    ranked: list[tuple[float, int, str]] = []
    for index, part in enumerate((accept or "").split(",")):
        tag, _sep, rest = part.strip().partition(";")
        weight = 1.0
        if rest.strip().startswith("q="):
            try:
                weight = float(rest.strip()[2:])
            except ValueError:
                weight = 0.0
        if tag and weight > 0:
            ranked.append((-weight, index, tag.lower()))
    for _weight, _index, tag in sorted(ranked):
        if tag == "zh" or (
            tag.startswith("zh-") and "-hant" not in tag and tag not in ("zh-tw", "zh-hk", "zh-mo")
        ):
            return "zh_Hans"
        if tag == "en" or tag.startswith("en-"):
            return DEFAULT
    return DEFAULT


Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]


class LanguageMiddleware:
    """Sets the request's language for everything under `/ui` (plain ASGI, so the context
    variable reaches the handlers and templates)."""

    def __init__(self, app: Callable[[Scope, Receive, Send], Awaitable[None]]) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not str(scope.get("path", "")).startswith("/ui"):
            await self.app(scope, receive, send)
            return
        cookie_header = ""
        accept = ""
        for key, value in scope.get("headers", []):
            name = key.decode("latin-1").lower()
            if name == "cookie":
                cookie_header = value.decode("latin-1")
            elif name == "accept-language":
                accept = value.decode("latin-1")
        cookies: dict[str, str] = {}
        for pair in cookie_header.split(";"):
            name, _sep, value = pair.strip().partition("=")
            cookies[name] = value
        token = use(choose(cookies.get(COOKIE), accept))
        try:
            await self.app(scope, receive, send)
        finally:
            reset(token)
