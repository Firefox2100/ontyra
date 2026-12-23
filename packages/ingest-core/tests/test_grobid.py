from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from ontyra_ingest_core.parsers.grobid import GrobidParser, parse_tei

TEI = """<?xml version="1.0" encoding="UTF-8"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
 <teiHeader>
  <fileDesc>
   <titleStmt><title level="a" type="main">Graph Retrieval for Question Answering</title></titleStmt>
   <sourceDesc><biblStruct>
     <analytic><title level="a" type="main">Graph Retrieval for Question Answering</title></analytic>
     <monogr><idno type="DOI">10.18653/v1/2025.emnlp-main.1417</idno></monogr>
     <idno type="arXiv">arXiv:2507.04127v1 [cs.CL]</idno>
   </biblStruct></sourceDesc>
  </fileDesc>
  <profileDesc><abstract><div><p>We introduce a framework that links graph artifacts.</p></div></abstract></profileDesc>
 </teiHeader>
 <text xml:lang="en">
  <body>
   <div><head n="1">Introduction</head>
    <p coords="1,53.0,200.0,240.0,80.0">Agents <ref type="bibr" target="#b0">(Jiang et al., 2024)</ref> are
     sensitive to linking errors.<note place="foot" coords="1,60.0,700.0,200.0,10.0">Code at example.org.</note>
     See <ref type="figure" target="#fig_0">Figure 1</ref>.</p></div>
   <div><p coords="3,1,1,1,1">3 Bring-Your-Own-KG RAG</p><head n="3.4">Graph Query Retrieval</head>
    <p coords="3,53.0,100.0,240.0,80.0">Queries are run with OpenCypher.</p>
    <formula xml:id="formula_0" coords="3,60.0,200.0,100.0,12.0">score = a + b<label>(1)</label></formula></div>
   <div><head>Multi-Retrieval</head><p coords="4,1,1,1,1">Hit rates are reported below.</p></div>
   <div><head>Limitations</head><p coords="6,1,1,1,1">Context may grow long.</p></div>
   <figure xml:id="fig_0" coords="1,300.0,100.0,200.0,150.0"><head>Figure 1</head><label>1</label>
    <figDesc>Agentic retrieval may be prone to errors.</figDesc></figure>
   <figure type="table" xml:id="tab_0" coords="5,60.0,100.0,400.0,90.0"><head>Table 1 :</head><label>1</label>
    <figDesc>Table 1: Hit rate on four benchmarks.</figDesc>
    <table>
     <row><cell>Method</cell><cell>WebQSP</cell><cell>CWQ</cell></row>
     <row><cell>Agent</cell><cell>77.8</cell><cell>57.3</cell></row>
     <row><cell>Ours</cell><cell>80.1</cell><cell>60.2</cell></row>
    </table></figure>
  </body>
  <back>
   <div type="acknowledgement"><div><head>Acknowledgements</head><p>Thanks to everyone.</p></div></div>
   <div type="annex"><div><head>A.1 Text-based Retrieval</head><p coords="9,1,1,1,1">Retrieval by text.</p></div><div><head n="A">Prompts</head><p coords="9,1,1,1,1">The entity extraction prompt.</p></div></div>
   <div type="references"><listBibl><biblStruct><analytic><title>Some cited paper</title></analytic></biblStruct></listBibl></div>
  </back>
 </text>
</TEI>"""


def test_a_paper_becomes_blocks_with_numbered_sections_pages_and_identity() -> None:
    doc = parse_tei(TEI)
    assert doc.title == "Graph Retrieval for Question Answering"
    assert doc.identifiers == {"doi": "10.18653/v1/2025.emnlp-main.1417", "arxiv": "2507.04127"}
    shape = [(b.level, b.page, b.text) for b in doc.blocks]
    assert shape[0] == (1, None, "Graph Retrieval for Question Answering")
    assert (2, None, "Abstract") in shape
    assert (2, None, "1 Introduction") in shape
    assert (3, None, "3.4 Graph Query Retrieval") in shape  # the number sets the depth
    assert (2, 3, "3 Bring-Your-Own-KG RAG") in shape  # a numbered line GROBID left as a paragraph
    # an unnumbered "heading" in a numbered paper is figure text: kept as text, no section
    assert (0, None, "Multi-Retrieval") in shape and (2, None, "Multi-Retrieval") not in shape
    assert (2, None, "Limitations") in shape  # a section papers leave unnumbered
    assert (3, None, "A.1 Text-based Retrieval") in shape  # the number in the text sets the depth
    texts = [b.text for b in doc.blocks]
    # citations and cross references stay as the text a reader sees; the footnote is its own block
    intro = next(b for b in doc.blocks if b.text.startswith("Agents"))
    assert (
        intro.text == "Agents (Jiang et al., 2024) are sensitive to linking errors. See Figure 1."
    )
    assert intro.page == 1
    assert next(b for b in doc.blocks if b.text == "Code at example.org.").page == 1
    assert next(b for b in doc.blocks if b.text.startswith("Queries")).page == 3
    assert "score = a + b(1)" in texts
    assert "Figure 1: Agentic retrieval may be prone to errors." in texts
    # a table is its caption, then one self-describing line per row
    assert "Table 1: Hit rate on four benchmarks." in texts  # the label is not said twice
    # floats sit at the end of their own page, not after the whole text
    assert texts.index("Figure 1: Agentic retrieval may be prone to errors.") < texts.index(
        "3.4 Graph Query Retrieval"
    )
    assert texts.index("Table 1: Hit rate on four benchmarks.") < texts.index("Limitations")
    assert "Method: Agent; WebQSP: 77.8; CWQ: 57.3" in texts
    assert "Method: Ours; WebQSP: 80.1; CWQ: 60.2" in texts
    # the appendix is kept, the acknowledgements and the bibliography are not
    assert "A Prompts" in texts and "The entity extraction prompt." in texts
    assert not any("Thanks to everyone" in t or "Some cited paper" in t for t in texts)


def test_a_header_without_identifiers_or_abstract_still_reads() -> None:
    xml = (
        '<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader><fileDesc><titleStmt>'
        "<title>Only a title</title></titleStmt></fileDesc></teiHeader>"
        '<text><body><div><head n="1">Intro</head><p>Hello there.</p></div></body></text></TEI>'
    )
    doc = parse_tei(xml)
    assert doc.identifiers == {} and doc.title == "Only a title"
    assert [b.text for b in doc.blocks] == ["Only a title", "1 Intro", "Hello there."]


async def test_the_service_is_asked_again_while_it_is_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []

    async def no_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr("ontyra_ingest_core.parsers.grobid.asyncio.sleep", no_sleep)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) < 3:
            return httpx.Response(503, text="busy")
        return httpx.Response(200, text=TEI)

    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4 not really")
    parser = GrobidParser(
        "http://grobid:8070/",
        30,
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    doc = await parser.parse(pdf)
    assert len(seen) == 3 and len(sleeps) == 2
    assert str(seen[0].url) == "http://grobid:8070/api/processFulltextDocument"
    body = seen[0].content.decode("latin-1")
    assert 'name="consolidateHeader"' in body and "teiCoordinates" in body
    assert doc.identifiers["arxiv"] == "2507.04127"


async def test_a_refused_or_empty_answer_is_an_error_not_an_empty_document(tmp_path: Path) -> None:
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    for status in (204, 500):
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r, s=status: httpx.Response(s))
        )
        with pytest.raises(RuntimeError, match="GROBID could not"):
            await GrobidParser("http://x", 5, client=client).parse(pdf)


def test_grobid_is_a_parser_choice_that_needs_its_url(tmp_path: Path) -> None:
    from ontyra_ingest_core.options import Options
    from ontyra_ingest_core.parsers import ParserError, choose

    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(b"x")
    with pytest.raises(ParserError, match="GROBID_URL"):
        choose(Options(parser="grobid"), pdf)
    parser = choose(Options(parser="grobid", grobid_url="http://g:8070"), pdf)
    assert parser.name == "grobid" and parser.version != GrobidParser("u", 1, True).version


def test_a_sentence_split_by_a_page_break_is_read_whole() -> None:
    xml = (
        '<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader/><text><body><div>'
        '<head n="3">Paths</head>'
        '<p coords="4,1,1,1,1">Path retrieval also retrieves the shortest paths connecting the extracted entities and the candidate answers of the LLM, using</p>'
        '<p coords="5,1,1,1,1">the Dijkstra algorithm. It then merges them.</p>'
        '<p coords="5,1,1,1,1">A new paragraph starts here.</p>'
        '<p coords="5,1,1,1,1">another one in lower case on the same page.</p>'
        "</div></body></text></TEI>"
    )
    texts = [b.text for b in parse_tei(xml).blocks]
    assert (
        "Path retrieval also retrieves the shortest paths connecting the extracted entities and the candidate answers of the LLM, using the Dijkstra algorithm. It then merges them."
        in texts
    )
    # only across a page break, only after an unfinished sentence
    assert "A new paragraph starts here." in texts
    assert "another one in lower case on the same page." in texts


def test_a_sentence_interrupted_by_a_formula_is_read_whole() -> None:
    xml = (
        '<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader/><text><body><div>'
        '<head n="3">Paths</head>'
        '<p coords="4,1,1,1,1">In addition, we retrieve the shortest paths connecting the extracted entities and candidate answers; we implement a functionality which returns</p>'
        '<formula coords="4,1,1,1,1">P s = Shortest-Paths(E, A, G)<label>(6)</label></formula>'
        '<p coords="5,1,1,1,1">based on the candidates, using the Dijkstra algorithm. Then more text.</p>'
        "</div></body></text></TEI>"
    )
    texts = [b.text for b in parse_tei(xml).blocks]
    assert any(
        t.startswith("In addition, we retrieve the shortest paths")
        and "which returns P s =" in t
        and "using the Dijkstra algorithm" in t
        for t in texts
    )
    assert not any(t.startswith("based on the candidates") for t in texts)


def test_a_comparison_table_flattened_into_prose_is_still_marked_as_a_table() -> None:
    flattened = (
        "Table 1 demonstrates the results. Table 1 also evalu- "
        "--ToG (Sun et al., 2024) 82.6 11.2 67.6 14.3 "
        "EffiQA (Dong et al., 2025) 82.9 4.4 69.5 6.5 "
        "BYOKG-RAG (scoring) 85.4 2 68.7 3 "
        "BYOKG-RAG (agentic) 87.1 4.5 71.1 6.3 ates the variants."
    )
    xml = (
        '<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader/><text><body><div>'
        '<head n="4">Results</head><p coords="7,1,1,1,1">Before the table.</p>'
        f'<p coords="7,1,1,1,1">{flattened}</p>'
        '<p coords="7,1,1,1,1">After the table.</p>'
        "</div></body></text></TEI>"
    )
    doc = parse_tei(xml)
    block = next(b for b in doc.blocks if "ToG" in b.text)
    assert block.table is True

    from ontyra_ingest_core.chunking import chunk

    chunks = chunk(doc.blocks, max_chars=4000, overlap=80)
    table_chunk = next(c for c in chunks if "ToG" in c.text)
    assert "Before the table" not in table_chunk.text
    assert "After the table" not in table_chunk.text
    assert all(value in table_chunk.text for value in ("ToG", "67.6", "85.4", "71.1"))
