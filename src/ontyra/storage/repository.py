"""`Store` implementation on SurrealDB."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, cast

from ontyra.models import Record, RecordId, registry
from ontyra.models.core import Episode, Memory
from ontyra.models.documents import Passage
from ontyra.models.search import RecallTrace, SearchDoc
from ontyra.ports.storage import Hit
from ontyra.ports.writes import (
    Create,
    Delete,
    DropVectors,
    ErasePassages,
    ExpectCurrent,
    ExpectFields,
    PublishPassages,
    Relate,
    Update,
    Upsert,
    Write,
)
from ontyra.storage.codec import decode
from ontyra.storage.database import Database
from ontyra.storage.schema import passage_space_ddl, space_ddl

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _ident(name: str) -> str:
    if not _IDENT.fullmatch(name):
        raise ValueError(f"unsafe identifier: {name!r}")
    return name


def _model(table: str) -> type[Record]:
    return registry.tables[table].model


_SPACE = re.compile(r"vec_[0-9a-f]{12}")


def _space(name: str) -> str:
    """An embedding space's table name (`vec_` and twelve hex digits): it goes into SurrealQL."""
    if not _SPACE.fullmatch(name):
        raise ValueError(f"not an embedding space: {name!r}")
    return name


def _parse(row: dict[str, Any]) -> Record:
    row = decode(row)
    table = RecordId.parse(row["id"]).table
    return _model(table).model_validate(row)


def _passage_vectors(space: str) -> str:
    """The table of a space's passage vectors, beside its memory vectors."""
    return "p" + _space(space)


def _drop_passage_vectors(condition: str) -> str:
    """Filter on the linked passage before deleting it. A nested ID query runs per vector."""
    return (
        "FOR $table IN object::keys((INFO FOR DB).tables) "
        "{ IF string::starts_with($table, 'pvec_') { DELETE type::table($table) "
        f"WHERE {condition} }} }}"
    )


def compile_writes(writes: Sequence[Write]) -> tuple[list[str], dict[str, Any]]:
    """Translate backend-neutral writes into SurrealQL statements plus parameters."""
    stmts: list[str] = []
    params: dict[str, Any] = {}
    # Keep publication atomic without a statement and two bindings per passage.
    batch: list[dict[str, Any]] = []
    for i, w in enumerate(writes):
        if isinstance(w, Create) and w.id.table == "passage":
            if not batch or len(batch) == 500:
                batch = []
                params[f"p{i}"] = batch
                stmts.append(f"INSERT INTO passage $p{i} RETURN NONE")
            batch.append({**w.content, "id": w.id})
            continue
        batch = []
        if isinstance(w, Create):
            params[f"i{i}"], params[f"c{i}"] = w.id, w.content
            stmts.append(f"CREATE $i{i} CONTENT $c{i}")
        elif isinstance(w, Update):
            params[f"i{i}"], params[f"c{i}"] = w.id, w.patch
            stmts.append(f"UPDATE $i{i} MERGE $c{i}")
        elif isinstance(w, Upsert):
            params[f"i{i}"], params[f"c{i}"] = w.id, w.content
            stmts.append(f"UPSERT $i{i} CONTENT $c{i}")
        elif isinstance(w, Delete):
            params[f"i{i}"] = w.id
            stmts.append(f"DELETE $i{i}")
        elif isinstance(w, DropVectors):
            params[f"r{i}"] = w.rev.id
            stmts.append(
                "FOR $space IN (SELECT VALUE record::id(id) FROM embedding_space) "
                f"{{ DELETE type::record($space, $r{i}) }}"
            )
        elif isinstance(w, ErasePassages):
            params[f"d{i}"] = w.document
            of = f"document = $d{i}"
            vectors = f"passage.document = $d{i}"
            if w.version is not None:
                params[f"v{i}"] = w.version
                of += f" AND version = $v{i}"
                vectors += f" AND passage.version = $v{i}"
            stmts += [_drop_passage_vectors(vectors), f"DELETE passage WHERE {of} RETURN NONE"]
        elif isinstance(w, PublishPassages):
            params[f"d{i}"], params[f"v{i}"] = w.document, w.version
            old = f"document = $d{i} AND current = true AND version != $v{i}"
            stmts += [
                _drop_passage_vectors(
                    f"passage.document = $d{i} AND passage.current = true "
                    f"AND passage.version != $v{i}"
                ),
                f"UPDATE passage SET current = false WHERE {old} RETURN NONE",
                f"UPDATE passage SET current = true WHERE document = $d{i} "
                f"AND version = $v{i} RETURN NONE",
            ]
        elif isinstance(w, Relate):
            spec = registry.tables.get(w.edge)
            if spec is None or spec.edge is None:
                raise ValueError(f"not an edge table: {w.edge!r}")
            params[f"s{i}"], params[f"t{i}"], params[f"c{i}"] = w.source, w.target, w.content
            stmts.append(f"RELATE $s{i}->{_ident(w.edge)}->$t{i} CONTENT $c{i}")
        elif isinstance(w, ExpectCurrent):
            params[f"m{i}"], params[f"e{i}"] = w.memory, w.revision
            stmts.append(
                f"LET $g{i} = (SELECT VALUE current FROM ONLY $m{i}); "
                f"IF $g{i} != $e{i} {{ THROW 'ontyra:conflict {w.memory}' }}"
            )
        else:
            assert isinstance(w, ExpectFields)
            params[f"i{i}"] = w.id
            checks: list[str] = []
            for n, (field, expected) in enumerate(w.expected.items()):
                name = _ident(field)
                params[f"e{i}_{n}"] = expected
                checks.append(f"$g{i}.{name} != $e{i}_{n}")
            condition = " OR ".join(checks) or "false"
            stmts.append(
                f"LET $g{i} = (SELECT * FROM ONLY $i{i}); "
                f"IF {condition} {{ THROW 'ontyra:conflict {w.id}' }}"
            )
    return stmts, params


def _reference_clause(reference: bool | None) -> str:
    if reference is None:
        return ""
    return " AND scope = 'reference'" if reference else " AND scope != 'reference'"


class SurrealStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def get(self, id: RecordId) -> Record | None:
        rows = (await self.db.query("SELECT * FROM ONLY $id", {"id": id}))[0]
        return _parse(rows) if rows else None

    async def select(
        self,
        table: str,
        where: Mapping[str, Any] | None = None,
        *,
        where_in: Mapping[str, Sequence[Any]] | None = None,
        where_any: Mapping[str, Any] | None = None,
        limit: int | None = 100,
        order_by: str | None = None,
        descending: bool = False,
    ) -> list[Record]:
        _ident(table)
        params: dict[str, Any] = {}
        clauses: list[str] = []
        for n, (key, value) in enumerate((where or {}).items()):
            params[f"w{n}"] = value
            clauses.append(f"{_ident(key)} = $w{n}")
        for n, (key, values) in enumerate((where_in or {}).items()):
            params[f"wi{n}"] = list(values)
            clauses.append(f"{_ident(key)} IN $wi{n}")
        any_clauses: list[str] = []
        for n, (key, value) in enumerate((where_any or {}).items()):
            params[f"wa{n}"] = value
            any_clauses.append(f"{_ident(key)} = $wa{n}")
        if any_clauses:
            clauses.append("(" + " OR ".join(any_clauses) + ")")
        sql = f"SELECT * FROM {table}"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        if order_by:
            sql += f" ORDER BY {_ident(order_by)} {'DESC' if descending else 'ASC'}"
        if limit is not None:
            params["limit"] = limit
            sql += " LIMIT $limit"
        rows = (await self.db.query(sql, params))[0]
        return [_model(table).model_validate(decode(r)) for r in rows]

    async def count(self, table: str, where: Mapping[str, Any] | None = None) -> int:
        _ident(table)
        params: dict[str, Any] = {}
        clauses: list[str] = []
        for n, (key, value) in enumerate((where or {}).items()):
            params[f"w{n}"] = value
            clauses.append(f"{_ident(key)} = $w{n}")
        sql = f"SELECT count() AS n FROM {table}"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        rows = (await self.db.query(sql + " GROUP ALL", params))[0]
        return int(rows[0]["n"]) if rows else 0

    async def revisions(self, memory: RecordId) -> list[Record]:
        mem = await self.get(memory)
        if not isinstance(mem, Memory):
            return []
        table = registry.kinds[mem.kind].table
        return await self.select(table, {"memory": memory}, limit=10_000, order_by="seq")

    async def active_memories(
        self, kind: str, owners: Sequence[RecordId], limit: int = 500
    ) -> list[tuple[Memory, Record]]:
        rows = (
            await self.db.query(
                "SELECT * FROM memory WHERE kind = $k AND status = 'active' "
                "AND owner IN $owners LIMIT $limit",
                {"k": kind, "owners": list(owners), "limit": limit},
            )
        )[0]
        memories = [Memory.model_validate(decode(r)) for r in rows]
        pointers: list[tuple[Memory, RecordId]] = []
        for m in memories:
            if m.current is not None:
                pointers.append((m, m.current))
        if not pointers:
            return []
        revs = {
            RecordId.parse(r["id"]): _parse(r)
            for r in (await self.db.query("SELECT * FROM $ids", {"ids": [c for _, c in pointers]}))[
                0
            ]
        }
        return [(m, revs[c]) for m, c in pointers if c in revs]

    async def dependents(self, rev: RecordId) -> list[RecordId]:
        rows = (
            await self.db.query("SELECT VALUE in FROM derived_from WHERE out = $r", {"r": rev})
        )[0]
        return [RecordId.parse(r) for r in rows]

    async def get_many(self, ids: Sequence[RecordId]) -> dict[RecordId, Record]:
        if not ids:
            return {}
        rows = (await self.db.query("SELECT * FROM $ids", {"ids": list(dict.fromkeys(ids))}))[0]
        return {RecordId.parse(r["id"]): _parse(r) for r in rows}

    async def search_text(
        self,
        query: str,
        owners: Sequence[RecordId],
        *,
        kinds: Sequence[str] = (),
        reference: bool | None = False,
        limit: int = 50,
    ) -> list[Hit]:
        if not query.strip():
            return []
        kind_clause = (" AND kind IN $kinds" if kinds else "") + _reference_clause(reference)
        rows = (
            await self.db.query(
                "SELECT rev, search::score(0) AS score FROM search_doc "
                f"WHERE text @0,OR@ $q AND owner IN $owners{kind_clause} "
                "ORDER BY score DESC LIMIT $limit",
                {"q": query, "owners": list(owners), "kinds": list(kinds), "limit": limit},
            )
        )[0]
        return [Hit(RecordId.parse(r["rev"]), float(r["score"])) for r in rows]

    async def search_vector(
        self,
        vector: Sequence[float],
        owners: Sequence[RecordId],
        *,
        space: str,
        kinds: Sequence[str] = (),
        reference: bool | None = False,
        limit: int = 50,
    ) -> list[Hit]:
        t = _space(space)
        k, ef = int(limit), max(int(limit) * 3, 100)
        kind_clause = (" AND kind IN $kinds" if kinds else "") + _reference_clause(reference)
        rows = (
            await self.db.query(
                f"SELECT rev, vector::distance::knn() AS dist FROM {t} "
                f"WHERE vector <|{k},{ef}|> $v AND owner IN $owners{kind_clause} "
                "ORDER BY dist LIMIT $limit",
                {"v": list(vector), "owners": list(owners), "kinds": list(kinds), "limit": k},
            )
        )[0]
        return [Hit(RecordId.parse(r["rev"]), 1.0 - float(r["dist"])) for r in rows]

    async def search_passages_text(
        self, query: str, owner: RecordId, *, limit: int = 50
    ) -> list[Hit]:
        if not query.strip():
            return []
        rows = (
            await self.db.query(
                "SELECT id, search::score(0) AS score FROM passage "
                "WHERE search_text @0,OR@ $q AND owner = $owner AND current = true "
                "ORDER BY score DESC LIMIT $limit",
                {"q": query, "owner": owner, "limit": limit},
            )
        )[0]
        return [Hit(RecordId.parse(r["id"]), float(r["score"])) for r in rows]

    async def search_passages_vector(
        self, vector: Sequence[float], owner: RecordId, *, space: str, limit: int = 50
    ) -> list[Hit]:
        t = _passage_vectors(space)
        k, ef = int(limit), max(int(limit) * 3, 100)
        rows = (
            await self.db.query(
                f"SELECT passage, vector::distance::knn() AS dist FROM {t} "
                f"WHERE vector <|{k},{ef}|> $v AND owner = $owner ORDER BY dist LIMIT $limit",
                {"v": list(vector), "owner": owner, "limit": k},
            )
        )[0]
        return [Hit(RecordId.parse(r["passage"]), 1.0 - float(r["dist"])) for r in rows]

    async def unembedded_passages(self, space: str, limit: int = 64) -> list[Passage]:
        t = _passage_vectors(space)
        rows = (
            await self.db.query(
                "SELECT * FROM passage WHERE current = true "
                f"AND id NOT IN (SELECT VALUE passage FROM {t}) LIMIT $limit",
                {"limit": limit},
            )
        )[0]
        return [Passage.model_validate(decode(r)) for r in rows]

    async def put_passage_vectors(
        self, space: str, rows: Sequence[tuple[Passage, Sequence[float]]], now: datetime
    ) -> None:
        t = _passage_vectors(space)
        if not rows:
            return
        statements: list[str] = []
        params: dict[str, Any] = {}
        for i, (passage, vector) in enumerate(rows):
            assert passage.id is not None
            params[f"id{i}"] = RecordId(t, passage.id.id)
            params[f"c{i}"] = {
                "passage": passage.id,
                "owner": passage.owner,
                "vector": list(vector),
                "created_at": now,
            }
            # A reparse can reuse this ID while an embedding request is in flight.
            params[f"p{i}"], params[f"text{i}"] = passage.id, passage.search_text
            statements.append(
                f"IF $p{i}.current AND $p{i}.search_text = $text{i} "
                f"{{ UPSERT $id{i} CONTENT $c{i} }}"
            )
        await self.db.run_atomic(statements, params)

    async def define_space(self, space: str, dimension: int) -> None:
        await self.db.run_atomic(
            space_ddl(_space(space), dimension)
            + passage_space_ddl(_passage_vectors(space), dimension)
        )

    async def drop_space(self, space: str) -> None:
        await self.db.query(f"REMOVE TABLE IF EXISTS {_space(space)}")
        await self.db.query(f"REMOVE TABLE IF EXISTS {_passage_vectors(space)}")

    async def put_vectors(
        self, space: str, rows: Sequence[tuple[SearchDoc, Sequence[float]]], now: datetime
    ) -> None:
        t = _space(space)
        if not rows:
            return
        statements: list[str] = []
        params: dict[str, Any] = {}
        for i, (doc, vector) in enumerate(rows):
            assert doc.rev is not None
            params[f"id{i}"] = RecordId(t, doc.rev.id)
            params[f"c{i}"] = {
                "rev": doc.rev,
                "owner": doc.owner,
                "kind": doc.kind,
                "scope": doc.scope,
                "vector": list(vector),
                "created_at": now,
            }
            statements.append(f"UPSERT $id{i} CONTENT $c{i}")
        await self.db.run_atomic(statements, params)

    async def vectors(self, space: str, revs: Sequence[RecordId]) -> dict[RecordId, list[float]]:
        t = _space(space)
        if not revs:
            return {}
        rows = (
            await self.db.query(
                "SELECT rev, vector FROM $ids", {"ids": [RecordId(t, r.id) for r in revs]}
            )
        )[0]
        return {RecordId.parse(str(decode(r)["rev"])): list(r["vector"]) for r in rows}

    async def count_vectors(self, space: str) -> int:
        rows = (await self.db.query(f"SELECT count() AS n FROM {_space(space)} GROUP ALL"))[0]
        return int(rows[0]["n"]) if rows else 0

    async def count_docs(self) -> int:
        rows = (await self.db.query("SELECT count() AS n FROM search_doc GROUP ALL"))[0]
        return int(rows[0]["n"]) if rows else 0

    async def docs(
        self,
        owners: Sequence[RecordId],
        *,
        fact_subject: RecordId | None = None,
        fact_predicates: Sequence[str] = (),
        kinds: Sequence[str] = (),
        anchors: Sequence[str] | None = None,
        unanchored: bool = False,
        about: Sequence[RecordId] | None = None,
        sources: Sequence[str] | None = None,
        expires_before: datetime | None = None,
        reference: bool | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[SearchDoc]:
        params: dict[str, Any] = {"owners": list(owners), "limit": limit, "offset": offset}
        selectors: list[str] = []
        if anchors:
            selectors.append("anchors CONTAINSANY $anchors")
            params["anchors"] = list(anchors)
        if unanchored:
            selectors.append("array::len(anchors) = 0")
        if about:
            selectors.append("about CONTAINSANY $about")
            params["about"] = list(about)
        if sources:
            selectors.append("sources CONTAINSANY $sources")
            params["sources"] = list(sources)
        sql = "SELECT * FROM search_doc WHERE owner IN $owners"
        if kinds:
            sql += " AND kind IN $kinds"
            params["kinds"] = list(kinds)
        sql += _reference_clause(reference)
        if fact_subject is not None:
            sql += " AND kind = 'fact' AND rev.subject = $subject"
            params["subject"] = fact_subject
            if fact_predicates:
                sql += " AND rev.predicate IN $predicates"
                params["predicates"] = list(fact_predicates)
        if expires_before is not None:
            sql += " AND expires_at != NONE AND expires_at < $expires_before"
            params["expires_before"] = expires_before
        if selectors:
            sql += " AND (" + " OR ".join(selectors) + ")"
        elif anchors is not None or about is not None or sources is not None:
            return []  # selectors were requested but all were empty: nothing can match
        sql += " ORDER BY created_at DESC, id LIMIT $limit START $offset"
        rows = (await self.db.query(sql, params))[0]
        return [SearchDoc.model_validate(decode(r)) for r in rows]

    async def doc_counts(self, owners: Sequence[RecordId]) -> dict[str, int]:
        rows = (
            await self.db.query(
                "SELECT kind, count() AS n FROM search_doc WHERE owner IN $owners GROUP BY kind",
                {"owners": list(owners)},
            )
        )[0]
        return {str(r["kind"]): int(r["n"]) for r in rows}

    async def memory_edges(self, edge: str, memories: Sequence[RecordId]) -> list[dict[str, Any]]:
        spec = registry.tables.get(edge)
        if spec is None or spec.edge is None:
            raise ValueError(f"not an edge table: {edge!r}")
        if not memories:
            return []
        rows = (
            await self.db.query(
                f"SELECT *, in.memory AS in_memory, out.memory AS out_memory FROM {_ident(edge)} "
                "WHERE in.memory IN $m OR out.memory IN $m LIMIT 5000",
                {"m": list(memories)},
            )
        )[0]
        return [decode(r) for r in rows]

    async def recent_episodes(
        self, owners: Sequence[RecordId], since: datetime, limit: int
    ) -> list[Episode]:
        rows = (
            await self.db.query(
                "SELECT * FROM episode WHERE owner IN $owners AND occurred_at >= $since "
                "ORDER BY occurred_at DESC LIMIT $limit",
                {"owners": list(owners), "since": since, "limit": limit},
            )
        )[0]
        return [Episode.model_validate(decode(r)) for r in rows]

    async def uncited_episodes(self, before: datetime, limit: int) -> list[RecordId]:
        rows = (
            await self.db.query(
                "SELECT id FROM episode WHERE occurred_at < $before "
                "AND count(<-derived_from) = 0 LIMIT $limit",
                {"before": before, "limit": limit},
            )
        )[0]
        return [decode(r)["id"] for r in rows]

    async def episodes_in_waiting_proposals(self, candidates: Sequence[RecordId]) -> set[RecordId]:
        if not candidates:
            return set()
        rows = (
            await self.db.query(
                "SELECT ops FROM proposal WHERE status IN ['pending', 'changes_requested']",
                {},
            )
        )[0]
        wanted = set(candidates)
        found: set[RecordId] = set()
        for raw in rows:
            row = decode(raw)
            operations = row.get("ops", [])
            if not isinstance(operations, list):
                continue
            for raw_op in cast("list[Any]", operations):
                op = cast("dict[str, Any]", raw_op) if isinstance(raw_op, dict) else None
                if not isinstance(op, dict):
                    continue
                raw_evidence: Any = op.get("evidence")
                if raw_evidence is None:
                    evidence: list[Any] = []
                elif isinstance(raw_evidence, list):
                    evidence = cast("list[Any]", raw_evidence)
                else:
                    continue
                for raw_item in evidence:
                    item = cast("dict[str, Any]", raw_item) if isinstance(raw_item, dict) else None
                    if not isinstance(item, dict) or not item.get("episode"):
                        continue
                    try:
                        episode = RecordId.parse(str(item["episode"]))
                    except ValueError:
                        continue
                    if episode in wanted:
                        found.add(episode)
        return found

    async def revision_states_at(self, at: datetime, limit: int) -> list[RecordId]:
        rows = (
            await self.db.query(
                "SELECT id FROM rev_state WHERE state = 'committed' AND valid_from <= $at "
                "AND (valid_to = NONE OR valid_to > $at) "
                "AND (retracted_at = NONE OR retracted_at > $at) LIMIT $limit",
                {"at": at, "limit": limit},
            )
        )[0]
        return [decode(r)["id"] for r in rows]

    async def recent_turns(
        self, owner: RecordId, actor: RecordId, session: str
    ) -> list[RecallTrace]:
        """Last two actual recalls, so tied timestamps can be detected."""
        rows = (
            await self.db.query(
                "SELECT * FROM recall_trace WHERE owner = $owner AND actor = $actor "
                "AND session = $sid AND path = 'recall' AND request.preview != true "
                "ORDER BY created_at DESC LIMIT 2",
                {"owner": owner, "actor": actor, "sid": session},
            )
        )[0]
        return [RecallTrace.model_validate(decode(row)) for row in rows]

    async def uncited_traces(self, before: datetime, limit: int) -> list[RecordId]:
        rows = (
            await self.db.query(
                "SELECT id FROM recall_trace WHERE created_at < $before "
                "AND id NOT IN (SELECT VALUE trace FROM feedback WHERE trace != NONE) "
                "LIMIT $limit",
                {"before": before, "limit": limit},
            )
        )[0]
        return [decode(r)["id"] for r in rows]

    async def unembedded(self, space: str, limit: int = 64) -> list[SearchDoc]:
        t = _space(space)
        rows = (
            await self.db.query(
                f"SELECT * FROM search_doc WHERE rev NOT IN (SELECT VALUE rev FROM {t}) "
                "LIMIT $limit",
                {"limit": limit},
            )
        )[0]
        return [SearchDoc.model_validate(decode(r)) for r in rows]

    async def edges(
        self,
        edge: str,
        *,
        source: RecordId | None = None,
        target: RecordId | None = None,
        sources: Sequence[RecordId] | None = None,
        targets: Sequence[RecordId] | None = None,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        spec = registry.tables.get(edge)
        if spec is None or spec.edge is None:
            raise ValueError(f"not an edge table: {edge!r}")
        clauses: list[str] = []
        params: dict[str, Any] = {"limit": limit}
        if source is not None:
            clauses.append("in = $s")
            params["s"] = source
        if target is not None:
            clauses.append("out = $t")
            params["t"] = target
        if sources is not None:
            clauses.append("in IN $ss")
            params["ss"] = list(sources)
        if targets is not None:
            clauses.append("out IN $ts")
            params["ts"] = list(targets)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = (await self.db.query(f"SELECT * FROM {_ident(edge)}{where} LIMIT $limit", params))[0]
        return [decode(r) for r in rows]

    async def apply(self, writes: Sequence[Write]) -> None:
        if not writes:
            return
        stmts, params = compile_writes(writes)
        await self.db.run_atomic(stmts, params)
