"""Both blob stores behave alike; the bucket one runs against a server with a folder backend."""

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from ontyra.models import RecordId
from ontyra.models.documents import DocumentVersion, blob_space, document_version_id
from ontyra.ports import Create, Delete
from ontyra.ports.blobs import BlobStore
from ontyra.ports.errors import BlobCorruptError, BlobMissingError, BlobTooLargeError
from ontyra.storage import Database, SchemaManager, SurrealStore, backup, blob_backup
from ontyra.storage.blobs import BucketBlobStore, LocalBlobStore, digest_of, open_blob_store
from ontyra.storage.errors import StorageError

from ..conftest import _surreal_image

BACKEND = "file:/tmp/blobs"
DATA = bytes(range(256)) * 40_000  # about 10 MB


@pytest.fixture(scope="module")
def bucket_server() -> Iterator[str]:
    try:
        container = (
            DockerContainer(_surreal_image())
            .with_env("SURREAL_BUCKET_FOLDER_ALLOWLIST", "/tmp/blobs")
            .with_exposed_ports(8000)
            .with_command("start --user root --pass root --bind 0.0.0.0:8000 memory")
        )
        container.waiting_for(LogMessageWaitStrategy("Started web server").with_startup_timeout(60))
        container.start()
    except Exception as exc:
        pytest.skip(f"SurrealDB container unavailable: {exc}")
    try:
        yield f"{container.get_container_host_ip()}:{container.get_exposed_port(8000)}"
    finally:
        container.stop()


async def _server(host: str, scheme: str = "ws") -> Database:
    url = f"{scheme}://{host}/rpc" if scheme == "ws" else f"{scheme}://{host}"
    return await Database.connect(
        url, namespace="test", database="b" + uuid4().hex[:12], username="root", password="root"
    )


@pytest.fixture(params=["local", "memory", "ws"])
async def store(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[BlobStore]:
    kind: str = request.param
    if kind == "local":
        yield LocalBlobStore(tmp_path / "blobs")
        return
    if kind == "memory":
        db = await Database.connect("mem://", namespace="test", database="blobs")
        backend = "memory"
    else:
        db = await _server(request.getfixturevalue("bucket_server"))
        backend = BACKEND
    try:
        yield await BucketBlobStore.open(db, backend)
    finally:
        await db.close()


async def test_round_trip_is_content_addressed_and_kept_apart_by_space(store: BlobStore) -> None:
    digest = await store.put("alice", DATA)
    assert digest == digest_of(DATA)
    assert await store.put("alice", DATA) == digest  # storing again is harmless
    assert await store.get("alice", digest) == DATA
    assert await store.exists("alice", digest)
    assert not await store.exists("bob", digest)
    with pytest.raises(BlobMissingError):
        await store.get("bob", digest)

    await store.put("bob", DATA)
    await store.delete("alice", digest)
    await store.delete("alice", digest)  # already gone
    assert not await store.exists("alice", digest)
    assert await store.get("bob", digest) == DATA


@pytest.mark.parametrize(
    ("space", "digest"),
    [("../x", digest_of(b"")), ("a/b", digest_of(b"")), ("a", "sha256:../../etc/passwd")],
)
async def test_only_blob_addresses_are_accepted(tmp_path: Path, space: str, digest: str) -> None:
    with pytest.raises(ValueError, match="not a blob address"):
        await LocalBlobStore(tmp_path).get(space, digest)


async def test_over_http_a_large_file_is_refused_with_the_reason(bucket_server: str) -> None:
    db = await _server(bucket_server, "http")
    try:
        store = await BucketBlobStore.open(db, BACKEND)
        assert await store.get("a", await store.put("a", b"small")) == b"small"
        with pytest.raises(BlobTooLargeError, match="SURREAL_HTTP_MAX_RPC_BODY_SIZE"):
            await store.put("a", DATA)
    finally:
        await db.close()


async def test_local_files_are_private_and_checked_when_read(tmp_path: Path) -> None:
    store = LocalBlobStore(tmp_path / "blobs")
    digest = await store.put("alice", b"original")
    (path,) = [p for p in (tmp_path / "blobs").rglob("*") if p.is_file()]
    assert path.stat().st_mode & 0o077 == 0
    path.write_bytes(b"changed")
    with pytest.raises(BlobCorruptError):
        await store.get("alice", digest)


async def test_an_embedded_database_keeps_its_files_beside_itself(tmp_path: Path) -> None:
    db = await Database.connect(f"surrealkv://{tmp_path}/db", namespace="test", database="t")
    try:
        store = await open_blob_store(db, backend=None, directory=None)
        assert isinstance(store, LocalBlobStore)
        assert store.root == tmp_path / "db.blobs"
        with pytest.raises(StorageError, match="needs a SurrealDB server"):
            await open_blob_store(db, backend="memory", directory=None)
    finally:
        await db.close()


async def test_a_server_stores_files_only_where_it_is_told_and_stays_there(
    bucket_server: str,
) -> None:
    db = await _server(bucket_server)
    try:
        assert await open_blob_store(db, backend=None, directory=None) is None
        with pytest.raises(StorageError, match="embedded"):
            await open_blob_store(db, backend=None, directory="/somewhere")
        await SchemaManager(db).apply()
        store = await open_blob_store(db, backend=BACKEND, directory=None)
        assert isinstance(store, BucketBlobStore)
        await open_blob_store(db, backend=BACKEND, directory=None)  # a restart
        with pytest.raises(StorageError, match="another place"):
            await open_blob_store(db, backend="file:/tmp/blobs/elsewhere", directory=None)
        assert await SchemaManager(db).drift() == []  # the bucket is not reported as drift
    finally:
        await db.close()


async def test_files_come_back_with_an_export(bucket_server: str, tmp_path: Path) -> None:
    """The export holds the records, the copy beside it the bytes; a restore needs both."""
    auth: dict[str, Any] = {"username": "root", "password": "root"}
    url = f"ws://{bucket_server}/rpc"
    source = await _server(bucket_server)
    name = "r" + uuid4().hex[:12]
    target: Database | None = None
    try:
        await SchemaManager(source).apply()
        blobs = await BucketBlobStore.open(source, BACKEND)
        owner = RecordId("owner", "global")
        digest = await blobs.put(blob_space(owner), DATA)
        version = DocumentVersion(
            document=RecordId("document", "d1"), owner=owner, seq=1, digest=digest,
            size=len(DATA), media_type="text/plain", filename="a, owner: owner:other } ].txt",
            created_at=datetime(2026, 1, 1, tzinfo=UTC), created_by=RecordId("actor", "a"),
        )  # fmt: skip
        ident = document_version_id(version.document, 1)
        await SurrealStore(source).apply([Create.of(ident, version)])

        assert await blob_backup.copy_out(source, blobs, tmp_path) == 1
        assert await blob_backup.copy_out(source, blobs, tmp_path) == 0  # already there
        namespace = str((await source.query("RETURN session::db()"))[0])
        dump = await backup.export_sql(url, namespace="test", database=namespace, **auth)
        await blob_backup.verify_export(dump, tmp_path)
        saved = next((tmp_path / blob_backup.FOLDER).rglob(digest.removeprefix("sha256:")))
        saved.write_bytes(b"broken")
        with pytest.raises(StorageError, match="corrupt"):
            await blob_backup.verify_export(dump, tmp_path)
        assert await blob_backup.copy_out(source, blobs, tmp_path) == 1
        assert saved.read_bytes() == DATA
        await SurrealStore(source).apply([Delete(ident)])
        missing = tmp_path / "missed-between-scans"
        assert await blob_backup.copy_out(source, blobs, missing) == 0
        await LocalBlobStore(missing / blob_backup.FOLDER).put(
            blob_space(RecordId("owner", "other")), DATA
        )
        with pytest.raises(StorageError, match="missing a document file"):
            await blob_backup.verify_export(dump, missing)
        (tmp_path / "ontyra-1.surql").write_text(dump, encoding="utf-8")
        assert blob_backup.prune(tmp_path) == 0  # the export names it

        await blobs.delete(blob_space(owner), digest)
        target = await Database.connect(url, namespace="test", database=name, **auth)
        await backup.import_sql(url, dump, namespace="test", database=name, **auth)
        restored = await BucketBlobStore.open(target, BACKEND)
        assert await blob_backup.copy_in(restored, tmp_path) == 1
        assert await restored.get(blob_space(owner), digest) == DATA

        (tmp_path / "ontyra-1.surql").unlink()
        assert blob_backup.prune(tmp_path) == 1  # nothing names it any more
    finally:
        await source.close()
        if target is not None:
            await target.close()


async def test_upgrade_exports_folder_bucket_before_migrating(
    bucket_server: str, tmp_path: Path
) -> None:
    from pydantic import SecretStr

    from ontyra.app import create_application
    from ontyra.config import Settings
    from ontyra.storage.migrations import Migrator

    def exports() -> list[Path]:
        return list(tmp_path.glob("*.surql"))

    db = await _server(bucket_server)
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    settings.db.url = f"ws://{bucket_server}/rpc"
    settings.db.namespace = "test"
    settings.backup.dir = str(tmp_path)
    settings.blobs.backend = SecretStr(BACKEND)
    try:
        settings.db.database = str((await db.query("RETURN session::db()"))[0])
        old = Migrator(db)
        old.migrations = [m for m in old.migrations if m.revision <= "0013"]
        await old.upgrade(version="1.2.0")
        owner = RecordId("owner", "global")
        blobs = await BucketBlobStore.open(db, BACKEND)
        data = b"pre-upgrade"
        digest = await blobs.put(blob_space(owner), data)
        version = DocumentVersion(
            document=RecordId("document", "old"),
            owner=owner,
            seq=1,
            digest=digest,
            size=len(data),
            media_type="text/plain",
            filename="example.txt",
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
            created_by=RecordId("actor", "a"),
        )
        await SurrealStore(db).apply([Create.of(document_version_id(version.document, 1), version)])
        await blobs.delete(blob_space(owner), digest)
        with pytest.raises(StorageError, match="could not be backed up"):
            await create_application(settings)
        assert (await Migrator(db).status()).current == "0013"
        assert not exports()
        await blobs.put(blob_space(owner), data)
    finally:
        await db.close()

    app = await create_application(settings)
    try:
        assert (await app.migrator().status()).state == "current"
        (dump,) = exports()
        assert dump.name.startswith("upgrade-0013-")
        await blob_backup.verify_export(dump.read_text(), tmp_path)
        assert (
            await LocalBlobStore(tmp_path / blob_backup.FOLDER).get(blob_space(owner), digest)
            == data
        )
    finally:
        await app.close()
