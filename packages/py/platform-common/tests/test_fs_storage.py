from __future__ import annotations

import asyncio
import io
import os
import stat
import uuid
from pathlib import Path
from typing import Any

import pytest

from bomagent_common.config import ServiceSettings
from bomagent_common.fs_storage import FileObjectStore
from bomagent_common.storage import (
    InvalidObjectKeyError,
    PresignUnsupportedError,
    S3ObjectStore,
    make_object_store,
    tenant_key,
)
from bomagent_common.tenancy import MissingTenantContextError, TenantContext, tenant_scope


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "objects"


@pytest.fixture
def store(root: Path) -> FileObjectStore:
    return FileObjectStore(root, "files", enforce_tenant=False)


async def test_put_get_roundtrip(store: FileObjectStore) -> None:
    await store.put("a/b/c.bin", b"hello")
    assert await store.get("a/b/c.bin") == b"hello"
    await store.put("a/b/c.bin", b"replaced")
    assert await store.get("a/b/c.bin") == b"replaced"


async def test_get_missing_raises_file_not_found(store: FileObjectStore) -> None:
    with pytest.raises(FileNotFoundError):
        await store.get("nope")
    with pytest.raises(FileNotFoundError):
        await store.get("no/such/dir/file")


async def test_put_file_streams_without_reading_all(store: FileObjectStore) -> None:
    payload = os.urandom(1024) * 5000  # about 5 MiB
    body = io.BytesIO(payload)
    body.seek(100)  # put_file stores from the start, like the S3 store
    await store.put_file("big.bin", body)
    assert await store.get("big.bin") == payload


async def test_key_outside_tenant_refused(root: Path) -> None:
    store = FileObjectStore(root, "files")
    me, other = uuid.uuid4(), uuid.uuid4()
    with tenant_scope(TenantContext(tenant_id=me, actor_id="u")):
        await store.put(tenant_key(me, "a.txt"), b"x")
        assert await store.get(tenant_key(me, "a.txt")) == b"x"
        for key in (tenant_key(other, "a.txt"), "plain.txt"):
            with pytest.raises(InvalidObjectKeyError):
                await store.put(key, b"x")
            with pytest.raises(InvalidObjectKeyError):
                await store.put_file(key, io.BytesIO(b"x"))
            with pytest.raises(InvalidObjectKeyError):
                await store.get(key)
            with pytest.raises(InvalidObjectKeyError):
                await store.delete(key)


@pytest.mark.parametrize(
    "key",
    [
        "../x",
        "a/../../x",
        "a/..",
        "a/./b",
        "a//b",
        "",
        "a/",
        "x\0y",
        "a\\b",
        "..\\x",
    ],
)
async def test_parent_traversal_and_odd_keys_refused(
    store: FileObjectStore, root: Path, key: str
) -> None:
    with pytest.raises(InvalidObjectKeyError):
        await store.put(key, b"x")
    with pytest.raises(InvalidObjectKeyError):
        await store.get(key)
    with pytest.raises(InvalidObjectKeyError):
        await store.delete(key)
    assert not (root.parent / "x").exists()


async def test_traversal_refused_even_with_tenant_prefix(root: Path) -> None:
    store = FileObjectStore(root, "files")
    me = uuid.uuid4()
    with (
        tenant_scope(TenantContext(tenant_id=me, actor_id="u")),
        pytest.raises(InvalidObjectKeyError),
    ):
        await store.put(f"tenants/{me}/../../escape", b"x")
    assert not (root / "escape").exists()


async def test_absolute_key_refused(store: FileObjectStore, tmp_path: Path) -> None:
    target = tmp_path / "abs.txt"
    with pytest.raises(InvalidObjectKeyError):
        await store.put(str(target), b"x")
    assert not target.exists()
    with pytest.raises(InvalidObjectKeyError):
        await store.get("/etc/passwd")


async def test_symlink_escape_refused(store: FileObjectStore, root: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_bytes(b"top secret")
    await store.put("seed", b"x")  # creates root/files
    bucket = root / "files"

    # a directory symlink inside the root pointing outside
    (bucket / "link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(InvalidObjectKeyError):
        await store.get("link/secret.txt")
    with pytest.raises(InvalidObjectKeyError):
        await store.put("link/new.txt", b"x")
    with pytest.raises(InvalidObjectKeyError):
        await store.delete("link/secret.txt")
    assert not (outside / "new.txt").exists()
    assert (outside / "secret.txt").exists()

    # a symlink as the final component
    (bucket / "file-link").symlink_to(outside / "secret.txt")
    with pytest.raises(InvalidObjectKeyError):
        await store.get("file-link")
    # writing over it replaces the link itself and never touches its target
    await store.put("file-link", b"mine")
    assert (outside / "secret.txt").read_bytes() == b"top secret"
    assert not (bucket / "file-link").is_symlink()
    assert await store.get("file-link") == b"mine"

    # deleting a symlink removes the link only
    (bucket / "del-link").symlink_to(outside / "secret.txt")
    await store.delete("del-link")
    assert not (bucket / "del-link").is_symlink()
    assert (outside / "secret.txt").read_bytes() == b"top secret"


async def test_write_is_atomic_and_private(store: FileObjectStore, root: Path) -> None:
    await store.put("d1/d2/f.bin", b"x")
    bucket = root / "files"
    assert stat.S_IMODE((bucket / "d1/d2/f.bin").stat().st_mode) == 0o600
    assert stat.S_IMODE((bucket / "d1/d2").stat().st_mode) == 0o700
    assert stat.S_IMODE((bucket / "d1").stat().st_mode) == 0o700
    assert stat.S_IMODE(bucket.stat().st_mode) == 0o700
    await store.put_file("d1/g.bin", io.BytesIO(b"y"))
    assert stat.S_IMODE((bucket / "d1/g.bin").stat().st_mode) == 0o600
    # no temp files are left behind
    assert sorted(p.name for p in (bucket / "d1/d2").iterdir()) == ["f.bin"]


async def test_failed_write_leaves_old_content_and_no_temp(
    store: FileObjectStore, root: Path
) -> None:
    await store.put("f.bin", b"old")

    class Broken(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            raise OSError("disk on fire")

    with pytest.raises(OSError, match="disk on fire"):
        await store.put_file("f.bin", Broken(b"new"))
    assert await store.get("f.bin") == b"old"
    assert [p.name for p in (root / "files").iterdir()] == ["f.bin"]


async def test_delete_missing_is_noop(store: FileObjectStore) -> None:
    await store.delete("missing")
    await store.delete("no/such/dir/file")
    await store.put("k", b"x")
    await store.delete("k")
    with pytest.raises(FileNotFoundError):
        await store.get("k")


async def test_presign_is_unsupported(store: FileObjectStore) -> None:
    with pytest.raises(PresignUnsupportedError, match="S3-compatible"):
        await store.presign_get("k")
    with pytest.raises(PresignUnsupportedError):
        await store.presign_put("k")
    assert issubclass(PresignUnsupportedError, NotImplementedError)


async def test_tenant_check_runs_before_presign_error(root: Path) -> None:
    store = FileObjectStore(root, "files")
    me = uuid.uuid4()
    with (
        tenant_scope(TenantContext(tenant_id=me, actor_id="u")),
        pytest.raises(InvalidObjectKeyError),
    ):
        await store.presign_get("other")


def test_bucket_name_must_be_a_safe_segment(root: Path) -> None:
    for bad in ("..", "", "a/b", "x\0"):
        with pytest.raises(InvalidObjectKeyError):
            FileObjectStore(root, bad)


def _settings(**kw: Any) -> ServiceSettings:
    return ServiceSettings(environment="test", **kw)


def test_factory_picks_fs_when_dir_set(tmp_path: Path) -> None:
    made = make_object_store(_settings(object_store_dir=str(tmp_path / "obj")), "files")
    assert isinstance(made, FileObjectStore)
    assert type(made).__name__ == "FileObjectStore"


def test_factory_keeps_s3_by_default() -> None:
    made = make_object_store(_settings(), "files")
    assert isinstance(made, S3ObjectStore)


async def test_factory_fs_store_enforces_tenant(tmp_path: Path) -> None:
    made = make_object_store(_settings(object_store_dir=str(tmp_path / "o")), "files")
    with pytest.raises(MissingTenantContextError):
        await made.put("tenants/x/y", b"1")


async def test_fifo_is_treated_as_missing_and_does_not_block(
    store: FileObjectStore, root: Path
) -> None:
    await store.put("seed", b"x")
    os.mkfifo(root / "files" / "pipe")
    with pytest.raises(FileNotFoundError):
        await asyncio.wait_for(store.get("pipe"), timeout=5)


async def test_directory_key_get_missing_delete_noop(store: FileObjectStore, root: Path) -> None:
    await store.put("d/inner", b"x")
    with pytest.raises(FileNotFoundError):
        await store.get("d")
    await store.delete("d")
    assert await store.get("d/inner") == b"x"


async def test_overlong_segment_and_unencodable_key_refused(store: FileObjectStore) -> None:
    for key in ("a" * 300, "ok/" + "b" * 300, "bad\ud800key"):
        with pytest.raises(InvalidObjectKeyError):
            await store.put(key, b"x")
        with pytest.raises(InvalidObjectKeyError):
            await store.get(key)
        await_delete = store.delete(key)
        with pytest.raises(InvalidObjectKeyError):
            await await_delete


async def test_parent_directory_is_fsynced_after_replace(
    store: FileObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    synced: list[bool] = []
    real = os.fsync

    def spy(fd: int) -> None:
        synced.append(stat.S_ISDIR(os.fstat(fd).st_mode))
        real(fd)

    monkeypatch.setattr(os, "fsync", spy)
    await store.put("k", b"x")
    assert synced == [False, True]  # the file, then its directory
