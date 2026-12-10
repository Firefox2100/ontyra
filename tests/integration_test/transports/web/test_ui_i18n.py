"""The console in the reader's language: English by default, Simplified Chinese when asked."""

import re
from collections.abc import AsyncIterator

import httpx
import pytest

from ontyra.app import Application
from ontyra.transports.rest import create_app
from ontyra.transports.web import ROUTERS, i18n

AGENT = {"X-Ontyra-Actor": "claude", "X-Ontyra-Actor-Kind": "agent"}
TEXT = "Always run the linter before committing"
PAGES = [
    "/ui/",
    "/ui/review",
    "/ui/tasks",
    "/ui/feedback",
    "/ui/knowledge",
    "/ui/memories",
    "/ui/deliveries",
    "/ui/concepts",
    "/ui/recall?query=linter",
    "/ui/ontology/history",
    "/ui/ontology/check",
    "/ui/ontology/new?op=define",
    "/ui/login",
]


@pytest.fixture
async def ui(review_app: Application) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(review_app, extra_routers=ROUTERS, ui_actor="owner")
    app.add_middleware(i18n.LanguageMiddleware)  # as `create_rest_app` does
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8787",
        headers={"Origin": "http://127.0.0.1:8787"},
    ) as client:
        yield client


def chinese(text: str) -> bool:
    return re.search(r"[一-鿿]", text) is not None


async def test_english_by_default_and_the_browser_language_otherwise(
    ui: httpx.AsyncClient,
) -> None:
    assert '<html lang="en">' in (await ui.get("/ui/")).text
    zh = (await ui.get("/ui/", headers={"Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"})).text
    assert '<html lang="zh-Hans">' in zh and "概览" in zh and "常用操作" in zh
    fr = (await ui.get("/ui/", headers={"Accept-Language": "fr-FR,fr;q=0.9"})).text
    assert '<html lang="en">' in fr
    tw = (await ui.get("/ui/", headers={"Accept-Language": "zh-TW,zh-HK;q=0.9"})).text
    assert '<html lang="en">' in tw  # Traditional Chinese is not offered


async def test_the_switcher_sets_a_cookie_that_beats_the_browser(ui: httpx.AsyncClient) -> None:
    done = await ui.post("/ui/language", data={"language": "zh_Hans", "next": "/ui/tasks"})
    assert done.status_code == 303 and done.headers["location"] == "/ui/tasks"
    cookie = done.headers["set-cookie"]
    assert "ontyra_lang=zh_Hans" in cookie and "Path=/ui" in cookie
    assert "维护任务" in (await ui.get("/ui/tasks", headers={"Accept-Language": "en"})).text
    await ui.post("/ui/language", data={"language": "en", "next": "/ui/"})
    assert '<html lang="en">' in (await ui.get("/ui/", headers={"Accept-Language": "zh"})).text


async def test_the_switcher_ignores_an_unknown_language_and_an_outside_address(
    ui: httpx.AsyncClient,
) -> None:
    done = await ui.post("/ui/language", data={"language": "xx", "next": "https://evil.example/"})
    assert done.headers["location"] == "/ui/" and "set-cookie" not in done.headers
    assert (
        await ui.post("/ui/language", data={"language": "zh_Hans", "next": "//evil.example/"})
    ).headers["location"] == "/ui/"
    cross = await ui.post(
        "/ui/language", data={"language": "en"}, headers={"Origin": "https://evil.example"}
    )
    assert cross.status_code == 403


@pytest.mark.parametrize("path", PAGES)
async def test_every_page_renders_in_chinese(ui: httpx.AsyncClient, path: str) -> None:
    ui.cookies.set(i18n.COOKIE, "zh_Hans", domain="127.0.0.1", path="/ui")
    page = await ui.get(path)
    assert page.status_code == 200, path
    assert '<html lang="zh-Hans">' in page.text and chinese(page.text), path


async def test_the_consoles_words_are_translated_but_memory_text_is_not(
    ui: httpx.AsyncClient,
) -> None:
    proposal = {
        "ops": [
            {
                "op": "add",
                "kind": "directive",
                "fields": {"text": TEXT, "rule": "lint", "strength": "must", "scope": "universal"},
            }
        ]
    }
    pid = (await ui.post("/v1/proposals", json=proposal, headers=AGENT)).json()["proposal"]
    ui.cookies.set(i18n.COOKIE, "zh_Hans", domain="127.0.0.1", path="/ui")
    page = (await ui.get(f"/ui/proposals/{pid.split(':', 1)[1]}")).text
    assert TEXT in page  # what an agent wrote stays as written
    assert "提案" in page and "待审核" in page and "必须" in page  # labels are translated
    assert "批准" in page and "要求修改" in page
    note = await ui.post("/ui/tasks/detect", follow_redirects=True)
    assert "新增" in note.text  # a note the router wrote, in the reader's language


def test_choose_reads_the_cookie_then_the_browser() -> None:
    assert i18n.choose("zh_Hans", "en") == "zh_Hans"
    assert i18n.choose("xx", "zh-CN,en;q=0.5") == "zh_Hans"
    assert i18n.choose(None, "en-GB,zh;q=0.8") == "en"
    assert i18n.choose(None, "zh-Hant-TW,zh-CN;q=0.5") == "zh_Hans"
    assert i18n.choose(None, "zh;q=0,en;q=0.5") == "en"
    assert i18n.choose(None, None) == "en"
    assert i18n.label("changes_requested") == "changes requested"
    assert i18n.label("not_a_code") == "not_a_code"
