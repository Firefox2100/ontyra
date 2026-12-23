"""GROBID: scholarly PDFs read into sections, paragraphs, formulas, captions and tables.

GROBID (https://github.com/kermitt2/grobid, a service) segments a paper the way a reader would:
header, abstract, numbered sections, figure and table captions, formulas, footnotes, appendix, and
a bibliography that is set apart so it is never mistaken for content. Its answer is TEI XML; this
module reads it into blocks. The header also carries the paper's DOI or arXiv id, which makes the
source identity independent of the file's name and of which version of the paper it is.
"""

from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx

from ontyra_ingest_core.models import Block, ParsedDocument
from ontyra_ingest_core.parsers.mineru import row_lines

NS = "{http://www.tei-c.org/ns/1.0}"
_ARXIV = re.compile(r"(\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})", re.I)
_BACK_KEPT = {
    "annex",
    "availability",
}  # the appendix; acknowledgements, funding and references are not
_COORDS = ["head", "p", "figure", "formula", "note"]  # what carries a page number


def _tag(element: ET.Element) -> str:
    return element.tag.removeprefix(NS)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _page(element: ET.Element) -> int | None:
    """The page of the first box in a `coords` attribute (`page,x,y,w,h;page,x,y,w,h`)."""
    coords = element.get("coords") or ""
    first = coords.split(";", 1)[0].split(",", 1)[0]
    return int(first) if first.isdigit() else None


def _text(element: ET.Element, notes: list[tuple[str, int | None]] | None = None) -> str:
    """The text of an element, without its footnotes (they become blocks of their own)."""
    out: list[str] = []

    def walk(node: ET.Element) -> None:
        if node.text:
            out.append(node.text)
        for child in node:
            if _tag(child) == "note" and notes is not None:
                notes.append((_flat("".join(child.itertext())), _page(child)))
            else:
                walk(child)
            if child.tail:
                out.append(child.tail)

    walk(element)
    return _flat("".join(out))


_LEADING = re.compile(r"^([A-Z]|\d+)(\.\d+)*\.?\s")
# A short numbered line that GROBID left as a paragraph: "3 Bring-Your-Own-KG RAG", "4 Setup".
_NUMBERED_LINE = re.compile(r"^\d+(\.\d+)*\s+[A-Z][^.!?]{2,85}$")
# Sections a paper leaves unnumbered; any other unnumbered "heading" in a numbered paper is text
# from a figure that GROBID took for one, and would break the section chain.
_UNNUMBERED = re.compile(
    r"^(abstract|conclusions?|limitations?|ethic\w*|acknowledge?ments?|appendix|references|"
    r"discussion|broader impacts?|reproducibility|supplementary)\b",
    re.IGNORECASE,
)
# Occasionally GROBID puts a whole comparison table inside a paragraph: prose, then several
# method/value rows flattened onto one line, then prose again. Keep that block isolated like a
# real table so the extractor does not read the rows as incidental citations. Two row-shaped
# runs plus a table reference is deliberately conservative; ordinary prose with numbers stays prose.
_FLAT_ROW = re.compile(
    r"(?:--|\s)(?:\+\s*)?[A-Z][\w-]*(?:\s+[A-Z][\w-]*){0,3}"
    r"(?:\s+\([^)]{1,80}\))?\s+\d+(?:\.\d+)?(?:%|\u00d7)?\s+\d+(?:\.\d+)?"
)
_TABLE_REF = re.compile(r"\bTable\s+\d+\b", re.I)


def _flattened_table(text: str) -> bool:
    return bool(_TABLE_REF.search(text) and len(_FLAT_ROW.findall(text)) >= 2)


def _level(number: str | None) -> int:
    """Depth of a heading from its number ("3.4" is deeper than "3"); unnumbered: a section."""
    return 2 + number.strip(". ").count(".") if number else 2


def _caption(head: str, desc: str) -> str:
    """GROBID gives a caption's label ("Table 1 :") and its text, which often repeats the label."""
    label = head.rstrip(" :")
    if desc.casefold().startswith(label.casefold()):
        return desc
    return f"{label}: {desc}" if label and desc else label or desc


class _Reader:
    def __init__(self) -> None:
        self.blocks: list[Block] = []
        self.floats: list[list[Block]] = []  # captions and tables, which GROBID puts last
        self.numbered = False

    def add(
        self, text: str, level: int = 0, page: int | None = None, *, table: bool = False
    ) -> None:
        if text:
            self.blocks.append(
                Block(
                    text=text,
                    level=level,
                    page=page,
                    table=table or (level == 0 and _flattened_table(text)),
                )
            )

    def heading(self, child: ET.Element) -> None:
        number = child.get("n")
        title = _text(child)
        if not number and (m := _LEADING.match(title)):
            number = m.group(0).strip()  # "A.1 Text-based Retrieval" carries its number in the text
        if number:
            self.numbered = True
            text = title if title.startswith(number) else f"{number} {title}"
            self.add(text, _level(number), _page(child))
        elif _UNNUMBERED.match(title) or not self.numbered:
            self.add(title, _level(None), _page(child))
        else:
            self.add(title, 0, _page(child))  # figure text: kept as text, opens no section

    def children(self, parent: ET.Element) -> None:
        for child in parent:
            tag = _tag(child)
            if tag == "head":
                self.heading(child)
            elif tag == "p":
                notes: list[tuple[str, int | None]] = []
                text = _text(child, notes)
                if _NUMBERED_LINE.match(text):  # a heading GROBID did not recognise
                    number = text.split()[0]
                    self.numbered = True
                    self.add(text, _level(number), _page(child))
                    continue
                self.add(text, 0, _page(child))
                for note, page in notes:
                    self.add(note, 0, page)
            elif tag == "formula":
                self.add(_text(child), 0, _page(child))
            elif tag == "figure":
                self.figure(child)
            elif tag in ("list", "div"):
                self.children(child)
            elif tag == "item":
                self.add(_text(child), 0, _page(child))

    def figure(self, figure: ET.Element) -> None:
        page = _page(figure)
        head = next((_text(e) for e in figure if _tag(e) == "head"), "")
        desc = next((_text(e) for e in figure if _tag(e) == "figDesc"), "")
        is_table = figure.get("type") == "table"
        group = (
            [Block(text=_caption(head, desc), page=page, table=is_table)] if head or desc else []
        )
        for table in (e for e in figure if _tag(e) == "table"):
            rows = [
                [_text(cell) for cell in row if _tag(cell) == "cell"]
                for row in table
                if _tag(row) == "row"
            ]
            group += [Block(text=line, page=page, table=True) for line in row_lines(rows)]
        if group:
            self.floats.append(group)

    def join_split_paragraphs(self) -> None:
        """A sentence that runs over a page break, or round a displayed formula, comes back as
        separate paragraphs, the later one starting in lower case. Joined (the formula in its
        place), the sentence is read whole and quoted whole."""
        joined: list[Block] = []
        for block in self.blocks:
            if block.level == 0 and not block.table and block.text[:1].islower():
                k = len(joined) - 1
                while k >= 0 and k > len(joined) - 3 and _short(joined[k]):
                    k -= 1  # up to two formulas or fragments between the halves
                anchor = joined[k] if k >= 0 else None
                if (
                    anchor is not None
                    and anchor.level == 0
                    and not anchor.table
                    and len(anchor.text) > _SHORT
                    and anchor.text[-1:] not in ".!?:;)"
                    and (
                        anchor.page is None
                        or block.page is None
                        or 0 <= block.page - anchor.page <= 1
                    )
                ):
                    parts = [anchor.text, *(b.text for b in joined[k + 1 :]), block.text]
                    anchor.text = " ".join(parts)
                    del joined[k + 1 :]
                    continue
            joined.append(block)
        self.blocks = joined

    def place_floats(self) -> list[Block]:
        """Each caption and table at the end of its own page, where a reader meets it, instead of
        after the whole text (which would file it under the last section)."""
        out = list(self.blocks)
        for group in self.floats:
            page = group[0].page
            at = len(out)
            if page is not None:
                seen = [i for i, b in enumerate(out) if b.page is not None and b.page <= page]
                at = seen[-1] + 1 if seen else len(out)
            out[at:at] = group
        return out


_SHORT = 80  # a block this short, between two halves of a sentence, is a formula or a label


def _short(block: Block) -> bool:
    return block.level == 0 and not block.table and len(block.text) <= _SHORT


def _kids(element: ET.Element | None) -> list[ET.Element]:
    return list(element) if element is not None else []


def _find(root: ET.Element, *names: str) -> ET.Element | None:
    """The first element reached by walking `names` through direct children."""
    node: ET.Element | None = root
    for name in names:
        node = next((c for c in node if _tag(c) == name), None) if node is not None else None
    return node


def _identifiers(header: ET.Element) -> dict[str, str]:
    found: dict[str, str] = {}
    source = _find(header, "fileDesc", "sourceDesc")
    for idno in list(source.iter(f"{NS}idno")) if source is not None else []:
        kind = (idno.get("type") or "").casefold()
        value = _flat("".join(idno.itertext()))
        if kind == "doi" and value:
            found.setdefault("doi", value.removeprefix("doi:").strip())
        elif kind == "arxiv" and (m := _ARXIV.search(value)):
            found.setdefault("arxiv", m.group(1))
    return found


def parse_tei(xml: str) -> ParsedDocument:
    """A paper's TEI as blocks: title (level 1), the abstract, then the body's sections with
    paragraphs, formulas, captions and table rows, then the appendix."""
    root = ET.fromstring(xml)
    header = _find(root, "teiHeader")
    reader = _Reader()
    title: str | None = None
    identifiers: dict[str, str] = {}
    if header is not None:
        identifiers = _identifiers(header)
        node = _find(header, "fileDesc", "titleStmt")
        main = next((t for t in _kids(node) if _tag(t) == "title"), None)
        title = _text(main) if main is not None else None
        reader.add(title or "", 1)
        abstract = _find(header, "profileDesc", "abstract")
        if abstract is not None and _text(abstract):
            reader.add("Abstract", 2)
            reader.children(abstract)
    text = _find(root, "text")
    body = _find(text, "body") if text is not None else None
    if body is not None:
        reader.children(body)
    back = _find(text, "back") if text is not None else None
    for div in _kids(back):
        if _tag(div) == "div" and div.get("type") in _BACK_KEPT:
            reader.children(div)
    reader.join_split_paragraphs()
    return ParsedDocument(
        blocks=reader.place_floats(), title=title or None, identifiers=identifiers
    )


class GrobidParser:
    name = "grobid"
    suffixes = frozenset({".pdf"})
    # 3: split paragraphs around page breaks/formulas joined; 4: flattened comparison tables marked
    # as table material. This version is part of the parse-cache key.
    reading = "4"

    def __init__(
        self,
        url: str,
        timeout: float,
        consolidate: bool = False,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._client = client
        self._url = url.rstrip("/")
        self._timeout = timeout
        self._consolidate = consolidate
        self.version = f"{self.reading}:{'consolidated' if consolidate else 'plain'}"

    async def parse(self, path: Path) -> ParsedDocument:
        data = await asyncio.to_thread(path.read_bytes)
        fields: dict[str, str | list[str]] = {
            # consolidation asks external services (Crossref) about the header and citations
            "consolidateHeader": "1" if self._consolidate else "0",
            "consolidateCitations": "0",
            "segmentSentences": "0",
            "teiCoordinates": _COORDS,
        }
        client = self._client or httpx.AsyncClient(timeout=self._timeout)
        try:
            response = await self._post(client, path.name, data, fields)
        finally:
            if self._client is None:
                await client.aclose()
        if response.status_code == 204:
            raise RuntimeError(f"GROBID could not read {path.name}: no content")
        if response.status_code >= 400:
            raise RuntimeError(
                f"GROBID could not parse {path.name}: {response.status_code} {response.text[:200]}"
            )
        try:
            return parse_tei(response.text)
        except ET.ParseError as exc:
            raise RuntimeError(f"GROBID gave unreadable TEI for {path.name}: {exc}") from exc

    async def _post(
        self,
        client: httpx.AsyncClient,
        name: str,
        data: bytes,
        fields: dict[str, str | list[str]],
    ) -> httpx.Response:
        """The document sent to GROBID, again after a pause while every worker is busy (503)."""
        attempt = 0
        while True:
            response = await client.post(
                f"{self._url}/api/processFulltextDocument",
                files={"input": (name, data, "application/pdf")},
                data=fields,
            )
            attempt += 1
            if response.status_code != 503 or attempt >= 6:
                return response
            wait = int(response.headers.get("retry-after", "") or 0) or 5 * attempt
            await asyncio.sleep(min(wait, 60))
