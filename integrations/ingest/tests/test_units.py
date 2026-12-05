from __future__ import annotations

from pathlib import Path

import pytest

from ontyra_ingest import identity
from ontyra_ingest.chunking import chunk
from ontyra_ingest.config import Settings
from ontyra_ingest.grounding import find_quote
from ontyra_ingest.llm import LlmError, parse_json
from ontyra_ingest.models import Block, ParsedDocument
from ontyra_ingest.parsers import ParserError, choose
from ontyra_ingest.parsers.builtin import BuiltinParser
from ontyra_ingest.parsers.mineru import blocks_from


def test_a_short_quote_is_widened_to_its_line() -> None:
    text = "- GPIO, SPI, LCD interface,\n\nUART, I2C, I2S, remote control,\n\nLED PWM, USB OTG"
    assert find_quote("I2C,", text) == "UART, I2C, I2S, remote control,"
    assert find_quote("nowhere,", text) is None


def test_quote_is_found_across_whitespace_and_returned_literally() -> None:
    text = "Alpha beta\n  gamma delta. Epsilon."
    assert find_quote("beta gamma   delta.", text) == "beta gamma delta."


@pytest.mark.parametrize("quote", ["not here at all", ""])
def test_quote_must_occur_and_be_long_enough(quote: str) -> None:
    assert find_quote(quote, "short text that is here, but not the quote.") is None


def test_quote_too_long_is_refused() -> None:
    long = "word " * 200
    assert find_quote(long, long) is None


def test_chunks_follow_sections_and_carry_the_heading_chain() -> None:
    blocks = [
        Block(text="Intro", level=1),
        Block(text="First paragraph of the intro."),
        Block(text="Methods", level=1),
        Block(text="Sub", level=2),
        Block(text="Text under the subsection.", page=3),
    ]
    chunks = chunk(blocks, max_chars=500, overlap=0)
    assert [c.section for c in chunks] == [["Intro"], ["Methods", "Sub"]]
    assert chunks[1].page == 3 and "p. 3" in chunks[1].locator


def test_long_text_is_split_with_overlap() -> None:
    sentence = "This is a sentence of some length. "
    blocks = [Block(text=sentence * 40)]
    chunks = chunk(blocks, max_chars=300, overlap=60)
    assert len(chunks) > 3
    assert all(len(c.text) <= 300 + 60 + 2 for c in chunks)
    assert chunks[1].text.startswith(chunks[0].text[-60:].lstrip()[:20])


def test_parse_json_tolerates_fences_and_reasoning() -> None:
    assert parse_json('<think>hmm</think>```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json('Here you go: {"a": [1]} done') == {"a": [1]}
    with pytest.raises(LlmError):
        parse_json("no json")


def test_mineru_structured_content_becomes_blocks() -> None:
    pages = [
        {"page_idx": 0, "blocks": [
            {"type": "doc_title", "content": "Datasheet"},
            {"type": "page_number", "content": "1"},
            {"type": "header", "content": "Running head"},
        ]},
        {"page_idx": 1, "blocks": [
            {"type": "paragraph_title", "content": "4 Electrical"},
            {"type": "paragraph_title", "content": "4.5.3 Wi-Fi RX"},
            {"type": "paragraph_title", "content": "Note:"},
            {"type": "text", "content": "Body."},
            {"type": "index", "content": "- 1 Intro 2"},
            {"type": "image", "content": "", "captions": [{"content": "Figure 3: Layout"}]},
            {"type": "table", "content": "", "captions": [{"content": "Table 1."}]},
        ]},
    ]  # fmt: skip
    blocks = blocks_from(pages)
    assert [(b.text, b.level, b.page) for b in blocks] == [
        ("Datasheet", 1, 1), ("4 Electrical", 2, 2), ("4.5.3 Wi-Fi RX", 4, 2), ("Note:", 0, 2),
        ("Body.", 0, 2), ("Figure 3: Layout", 0, 2), ("Table 1.", 0, 2),
    ]  # fmt: skip


async def test_builtin_reads_markdown_and_html(tmp_path: Path) -> None:
    md = tmp_path / "a.md"
    md.write_text("# Title\n\nFirst line\ncontinues here.\n\n## Part\n\nSecond.\n")
    doc = await BuiltinParser().parse(md)
    assert doc.title == "Title"
    assert [(b.text, b.level) for b in doc.blocks] == [
        ("Title", 1), ("First line continues here.", 0), ("Part", 2), ("Second.", 0),
    ]  # fmt: skip
    page = tmp_path / "a.html"
    page.write_text(
        "<html><head><title>T</title><style>x{}</style></head><body>"
        "<h1>Head</h1><p>Some <b>bold</b> text.</p><script>no()</script></body></html>"
    )
    html = await BuiltinParser().parse(page)
    assert html.title == "T"
    assert [(b.text, b.level) for b in html.blocks] == [("Head", 1), ("Some bold text.", 0)]


def test_parser_choice(tmp_path: Path) -> None:
    pdf, txt = tmp_path / "a.pdf", tmp_path / "a.txt"
    assert choose(Settings(), pdf).name == "builtin"
    assert choose(Settings(mineru_url="http://m"), pdf).name == "mineru"
    assert choose(Settings(mineru_url="http://m"), txt).name == "builtin"
    with pytest.raises(ParserError):
        choose(Settings(parser="mineru"), pdf)
    with pytest.raises(ParserError):
        choose(Settings(parser="nope"), pdf)
    with pytest.raises(ParserError):
        choose(Settings(parser="mineru", mineru_url="http://m"), txt)


def test_identity_prefers_doi_then_arxiv() -> None:
    doc = ParsedDocument(
        blocks=[Block(text="Paper. https://doi.org/10.1234/Abc.5. More arXiv:2401.01234v2")]
    )
    ids = identity.basic(doc)
    assert ids == {"doi": "10.1234/Abc.5", "arxiv": "2401.01234"}
    assert identity.uri_for(ids, "file:///x") == "doi:10.1234/abc.5"
    assert identity.uri_for({}, "file:///x") == "file:///x"


def test_mineru_table_rows_are_self_describing() -> None:
    html = (
        "<table><tr><td>Name</td><td>No.</td><td>Function</td></tr>"
        "<tr><td>GND</td><td>1</td><td>Ground</td></tr>"
        "<tr><td>EN</td><td>3</td><td></td></tr></table>"
    )
    blocks = blocks_from([{"page_idx": 4, "blocks": [{"type": "table", "content": html}]}])
    assert [b.text for b in blocks] == [
        "Name: GND; No.: 1; Function: Ground",
        "Name: EN; No.: 3",
    ]
    assert blocks[0].page == 5


def test_parse_json_repairs_stray_backslashes() -> None:
    assert parse_json(r'{"a": "VDD\_SPI and \alpha", "b": "tab\there"}') == {
        "a": r"VDD\_SPI and \alpha",
        "b": "tab\there",
    }


def test_quote_tolerates_spacing_and_case_and_returns_the_documents_words() -> None:
    text = "The module   draws 240 µA in\nLight-sleep mode."
    assert find_quote("the module draws 240 µa in light-sleep mode.", text) == (
        "The module draws 240 µA in Light-sleep mode."
    )
    assert find_quote("the module draws 250 µA in light-sleep mode.", text) is None


def test_a_spanned_cell_is_repeated_under_every_row_it_covers() -> None:
    from ontyra_ingest.parsers.mineru import table_lines

    html = (
        "<table><tr><td>Mode</td><td>MHz</td><td>mA</td></tr>"
        "<tr><td rowspan=2>Sleep</td><td>40</td><td>13</td></tr>"
        "<tr><td>80</td><td>22</td></tr>"
        "<tr><td>Idle</td><td colspan=2>0</td></tr></table>"
    )
    assert table_lines(html) == [
        "Mode: Sleep; MHz: 40; mA: 13",
        "Mode: Sleep; MHz: 80; mA: 22",
        "Mode: Idle; MHz: 0; mA: 0",
    ]


def test_mineru_formulas_become_plain_text() -> None:
    from ontyra_ingest.parsers.mineru import plain_math

    assert plain_math(r"Min: $0 . 7 5 \times \mathsf { V D D } ^ { 1 }$") == "Min: 0.75×VDD^1"
    assert plain_math(r"$\mathsf { V } _ { I H }$") == "V_IH"
    assert plain_math("no formula") == "no formula"


def test_label_headings_do_not_open_sections() -> None:
    page = {"page_idx": 0, "blocks": [
        {"type": "paragraph_title", "content": "4.1 Limits"},
        {"type": "paragraph_title", "content": "Note:"},
        {"type": "text", "content": "Mind the limit."},
    ]}  # fmt: skip
    assert [(b.text, b.level) for b in blocks_from([page])] == [
        ("4.1 Limits", 3), ("Note:", 0), ("Mind the limit.", 0),
    ]  # fmt: skip


def test_a_markdown_table_becomes_one_line_per_row() -> None:
    from ontyra_ingest.parsers.mineru import table_lines

    md = (
        "| Symbol | Parameter | Min | Max | Unit |\n| --- | --- | --- | --- | --- |\n"
        "| VDD33 | Power supply voltage | -0.3 | 3.6 | V |\n"
        "| T<sub>STORE</sub> | Storage temperature | -40 | 105 | \u00b0C |"
    )
    assert table_lines(md) == [
        "Symbol: VDD33; Parameter: Power supply voltage; Min: -0.3; Max: 3.6; Unit: V",
        "Symbol: TSTORE; Parameter: Storage temperature; Min: -40; Max: 105; Unit: \u00b0C",
    ]
    assert table_lines("| Boot | GPIO0 |\n| --- | --- |\n| Download Boot<sup>1</sup> | 0 |") == [
        "Boot: Download Boot^1; GPIO0: 0"
    ]


def test_a_chunks_saved_result_follows_its_text_not_its_position() -> None:
    from ontyra_ingest.config import Settings
    from ontyra_ingest.models import Chunk
    from ontyra_ingest.pipeline import chunk_key
    from ontyra_ingest.profiles import all_profiles

    s = Settings()
    profile = all_profiles()["claims"]
    a = Chunk(index=3, text="Flash up to 16 MB", section=["Overview"], page=1)
    moved = a.model_copy(update={"index": 4, "page": 2})  # new pages ahead of it shifted both
    edited = a.model_copy(update={"text": "Flash up to 16 MB, PSRAM up to 8 MB"})
    assert chunk_key(profile, a, s) == chunk_key(profile, moved, s)
    assert chunk_key(profile, a, s) != chunk_key(profile, edited, s)
    # a new prompt, model or usefulness cut asks again; another profile's results are its own
    reworded = profile.__class__(profile.name, profile.system + " Be brief.", profile.read)
    assert chunk_key(reworded, a, s) != chunk_key(profile, a, s)
    assert chunk_key(profile, a, s.model_copy(update={"llm_model": "other"})) != chunk_key(
        profile, a, s
    )


def test_a_parser_fix_does_not_reuse_results_saved_with_the_old_reading() -> None:
    from ontyra_ingest.parsers.mineru import MinerUParser

    assert MinerUParser("http://x", "basic", 1).version != MinerUParser("http://x", None, 1).version
    assert MinerUParser("http://x", "basic", 1).version.startswith(MinerUParser.reading + ":")


def test_a_number_the_excerpt_never_contains_is_unsupported() -> None:
    from ontyra_ingest.grounding import unsupported_numbers

    excerpt = "Table 11: DC Characteristics (3.3 V, 25 C)\nVIL: Min -0.3; Max 0.25; Unit: V"
    assert unsupported_numbers("At 3.3 V and 25 C, VIL has a minimum of -0.3 V.", excerpt) == []
    assert unsupported_numbers("At 3.3 V, VIL has a maximum of 0.35 V.", excerpt) == ["0.35"]
    # digits inside a name are not values; a minus sign (or the Unicode one) is not part of one
    assert unsupported_numbers("The ESP32-S3-WROOM-1 module", "ESP32-S3-WROOM-1U") == []
    assert unsupported_numbers("from \u22120.3 V", "min -0.3") == []


def test_audit_finds_sources_that_moved_changed_or_went(tmp_path: Path) -> None:
    from ontyra_ingest.audit import audit
    from ontyra_ingest.state import Store, file_hash

    store = Store(tmp_path / "state")
    kept, edited, moved, gone = (
        tmp_path / n for n in ("kept.md", "edited.md", "moved.md", "gone.md")
    )
    for path, text in ((kept, "one"), (edited, "two"), (moved, "three"), (gone, "four")):
        path.write_text(text)
        store.remember(path.as_uri(), file_hash(path), str(path))
    edited.write_text("two, revised")
    archive = tmp_path / "archive"
    archive.mkdir()
    moved.rename(archive / "renamed.md")
    gone.unlink()

    states = {Path(f.path).name: f for f in audit(store, [archive], frozenset({".md"}))}
    assert {n: f.state for n, f in states.items()} == {
        "kept.md": "ok", "edited.md": "changed", "moved.md": "moved", "gone.md": "missing",
    }  # fmt: skip
    assert states["moved.md"].now == str((archive / "renamed.md").resolve())
    # without a folder to look in, a moved file is simply missing
    assert {f.state for f in audit(store) if f.path.endswith("moved.md")} == {"missing"}


def test_a_table_is_a_chunk_of_its_own() -> None:
    blocks = [
        Block(text="Results", level=2),
        Block(text="Hit rates are reported in Table 2.", page=7),
        Block(text="Table 2: Hit rate and LLM calls.", page=7, table=True),
        Block(text="Method: ToG; Hit: 82.6; Calls: 11.2", page=7, table=True),
        Block(text="Method: Ours; Hit: 87.1; Calls: 4.5", page=7, table=True),
        Block(text="The best method is ours.", page=7),
    ]
    chunks = chunk(blocks, max_chars=2000, overlap=40)
    assert [c.text.count("Method:") for c in chunks] == [0, 2, 0]
    assert "Table 2" in chunks[1].text and "Hit rates" not in chunks[1].text
    assert "ToG" not in chunks[2].text  # no overlap carried from the table into the prose after it
    assert {tuple(c.section) for c in chunks} == {("Results",)}


def _grounded(text: str, quote: str, profile: str = "claims"):  # type: ignore[no-untyped-def]
    from ontyra_ingest.models import Candidate, Grounded

    candidate = Candidate(text=text, subject="Widget", predicate="p", object="o", quote=quote)
    return Grounded(candidate=candidate, quote=quote, chunk=0, locator="", profile=profile)


def test_a_claim_worded_again_keeps_its_memory_but_a_new_value_does_not(tmp_path: Path) -> None:
    from ontyra_ingest.pipeline import claim_key, reconcile
    from ontyra_ingest.state import DocState

    uri = "file:///w.md"
    quote = "must not be used above 80 degrees Celsius"
    sent = _grounded("A widget must not be used above 80 degrees Celsius.", quote)
    run = DocState(tmp_path / "doc.json")
    run.claims[claim_key(uri, sent)] = {
        "proposal": "proposal:1", "text": sent.candidate.text, "quote": quote, "profile": "claims",
    }  # fmt: skip

    again = _grounded("The widget must not be used above 80 degrees Celsius.", quote)
    assert reconcile(run, uri, [again]) == 1
    assert list(run.claims) == [claim_key(uri, again)]  # the memory follows the new wording's key
    assert run.claims[claim_key(uri, again)]["proposal"] == "proposal:1"
    assert run.claims[claim_key(uri, again)]["text"] == sent.candidate.text  # what was stored

    other = DocState(tmp_path / "other.json")
    other.claims[claim_key(uri, sent)] = dict(run.claims[claim_key(uri, again)])
    changed = _grounded("A widget must not be used above 90 degrees Celsius.", quote)
    elsewhere = _grounded(
        "The widget must not be used above 80 degrees Celsius.", "another passage"
    )
    datasets = _grounded("The widget must not be used above 80 degrees Celsius.", quote, "datasets")
    unrelated = _grounded("Widgets are blue and round and shiny.", quote)
    for g in (changed, elsewhere, datasets, unrelated):
        assert reconcile(other, uri, [g]) == 0, g.candidate.text


def test_a_restatement_may_drop_a_table_number_or_turn_a_row_into_a_sentence() -> None:
    from ontyra_ingest.pipeline import restates

    quote = "Rate: 802.11 n, HT40, MCS 0, @18.5 dBm; Min (dB): -; Typ (dB): -25.0; SL^1(dB): -5"
    old = {
        "profile": "claims", "quote": quote,
        "text": "The module 802.11 n HT40 MCS 0 TX EVM at 18.5 dBm is listed in Table 17 as " + quote,
    }  # fmt: skip
    sentence = (
        "For the module EVM test 1, the typical EVM at 802.11 n, HT40, MCS 0, @18.5 dBm is -25.0 dB "
        "and the standard limit is -5 dB."
    )
    assert restates(old, sentence, quote, "claims") is not None
    other_value = sentence.replace("-25.0", "-26.0")
    assert restates(old, other_value, quote, "claims") is None
    assert restates(old, sentence, quote, "datasets") is None
    assert restates(old, sentence, "Rate: 802.11 n, HT40, MCS 7, @17 dBm", "claims") is None
    # one quote cut shorter than the other is the same passage, with a stricter word test
    longer = {
        "profile": "claims",
        "quote": "Name: GND; No.: 40; Type: P; Function: GND",
        "text": "Pin GND is pin 40.",
    }
    assert (
        restates(longer, "Pin GND is pin 40.", "Name: GND; No.: 40; Type: P", "claims") is not None
    )
    assert restates(longer, "Ground is on 40.", "Name: GND; No.: 40; Type: P", "claims") is None


def test_each_earlier_claim_keeps_one_new_wording_at_most(tmp_path: Path) -> None:
    from ontyra_ingest.pipeline import claim_key, reconcile
    from ontyra_ingest.state import DocState

    uri, quote = "file:///w.md", "must not be used above 80 degrees Celsius"
    sent = _grounded("A widget must not be used above 80 degrees Celsius.", quote)
    run = DocState(tmp_path / "doc.json")
    run.claims[claim_key(uri, sent)] = {
        "proposal": "proposal:1", "text": sent.candidate.text, "quote": quote, "profile": "claims",
    }  # fmt: skip
    close = _grounded("The widget must not be used above 80 degrees Celsius.", quote)
    far = _grounded("Widgets must never be used above 80 degrees Celsius in use.", quote)
    assert reconcile(run, uri, [far, close]) == 1
    assert run.claims[claim_key(uri, close)]["proposal"] == "proposal:1"  # the closer one wins
    assert claim_key(uri, far) not in run.claims


def test_a_memory_that_supersedes_two_others_does_so_in_separate_proposals() -> None:
    from ontyra_ingest.pipeline import _rounds  # pyright: ignore[reportPrivateUsage]

    ops = [(k, {"new": new, "target": k}) for k, new in [("a", "m1"), ("b", "m1"), ("c", "m2")]]
    rounds = _rounds(ops, size=2)
    assert [[k for k, _ in r] for r in rounds] == [["a", "c"], ["b"]]
