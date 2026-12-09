"""Filesystem object store for single-host installs: a directory on a volume instead of S3.

Layout: ``<object_store_dir>/<bucket>/<key>``. Tenant isolation is the same key check the
other stores use (``tenants/{id}/...``); on top of it no key can leave the bucket directory:

- keys with ``..``/``.``/empty segments, a leading ``/``, a backslash or a NUL are refused;
- every path component is opened relative to its parent directory descriptor with
  ``O_NOFOLLOW``, so a symlink anywhere below the bucket directory (a directory, or the file
  itself) is refused and cannot be swapped in between a check and the open. Only the
  configured root itself may be a symlink (an operator's volume mount).

Writes go to a temp file in the target directory and are moved into place with ``os.replace``
(readers never see a partial object); files are ``0o600``, directories ``0o700``. Presigned URLs
cannot exist for a filesystem store.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import os
import shutil
import stat
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

from bomagent_common.storage import (
    _SAFE_SEGMENT,
    InvalidObjectKeyError,
    PresignUnsupportedError,
    _check,
)

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
_CHUNK = 1024 * 1024
_MAX_NAME = 255
_NO_PRESIGN = (
    "the filesystem object store cannot issue presigned URLs; use an S3-compatible store "
    "(unset BOMAGENT_OBJECT_STORE_DIR) for features that hand out download or upload links"
)


def _split(key: str) -> list[str]:
    if (
        not key
        or "\0" in key
        or "\\" in key
        or key.startswith("/")
        or any(seg in {"", ".", ".."} for seg in key.split("/"))
    ):
        raise InvalidObjectKeyError("unsafe object key")
    try:
        key.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise InvalidObjectKeyError("object key is not valid text") from exc
    return key.split("/")


def _too_long(exc: OSError) -> InvalidObjectKeyError:
    return InvalidObjectKeyError("object key segment is too long")


def _refused() -> InvalidObjectKeyError:
    return InvalidObjectKeyError(
        "object key resolves outside the store (symlink or not a directory)"
    )


class FileObjectStore:
    def __init__(
        self, root_dir: str | os.PathLike[str], bucket: str, *, enforce_tenant: bool = True
    ) -> None:
        if not _SAFE_SEGMENT.fullmatch(bucket) or bucket in {".", ".."}:
            raise InvalidObjectKeyError(f"unsafe bucket name: {bucket!r}")
        self._root = Path(root_dir) / bucket
        self._enforce = enforce_tenant

    @contextlib.contextmanager
    def _open_dir(self, parts: list[str], *, create: bool) -> Iterator[int | None]:
        """Directory descriptor for ``parts`` below the bucket directory (``None`` if absent
        and not ``create``). Each step uses ``O_NOFOLLOW`` relative to the previous one."""
        opened: list[int] = []
        try:
            if create:
                self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                fd = os.open(self._root, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0))
            except FileNotFoundError:
                yield None
                return
            opened.append(fd)
            for seg in parts:
                if create:
                    with contextlib.suppress(FileExistsError):
                        os.mkdir(seg, 0o700, dir_fd=fd)
                try:
                    fd = os.open(seg, _DIR_FLAGS, dir_fd=fd)
                except FileNotFoundError:
                    yield None
                    return
                except OSError as exc:
                    if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
                        raise _refused() from exc
                    if exc.errno == errno.ENAMETOOLONG:
                        raise _too_long(exc) from exc
                    raise
                opened.append(fd)
            yield fd
        finally:
            for fd in reversed(opened):
                os.close(fd)

    def _write(self, key: str, body: BinaryIO | bytes) -> None:
        parts = _split(key)
        name = parts[-1]
        with self._open_dir(parts[:-1], create=True) as dfd:
            assert dfd is not None  # create=True
            if len(name.encode()) > _MAX_NAME:
                raise InvalidObjectKeyError("object key segment is too long")
            tmp = f".tmp-{uuid.uuid4().hex}"
            fd = os.open(
                tmp,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0),
                0o600,
                dir_fd=dfd,
            )
            try:
                with os.fdopen(fd, "wb") as out:
                    if isinstance(body, bytes):
                        out.write(body)
                    else:
                        shutil.copyfileobj(body, out, _CHUNK)
                    out.flush()
                    os.fsync(out.fileno())
                # replaces a final-component symlink itself; it never follows it
                os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
                with contextlib.suppress(OSError):  # best effort: some filesystems refuse it
                    os.fsync(dfd)
            except BaseException:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(tmp, dir_fd=dfd)
                raise

    def _read(self, key: str) -> bytes:
        parts = _split(key)
        with self._open_dir(parts[:-1], create=False) as dfd:
            if dfd is None:
                raise FileNotFoundError(key)
            try:
                fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
            except FileNotFoundError as exc:
                raise FileNotFoundError(key) from exc
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise _refused() from exc
                if exc.errno == errno.ENAMETOOLONG:
                    raise _too_long(exc) from exc
                if exc.errno in {errno.ENXIO, errno.ENOTDIR}:
                    raise FileNotFoundError(key) from exc
                raise
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):  # directory, FIFO, device: not an object
                    raise FileNotFoundError(key)
            except BaseException:
                os.close(fd)
                raise
            with os.fdopen(fd, "rb") as fh:
                return fh.read()

    def _delete(self, key: str) -> None:
        parts = _split(key)
        with self._open_dir(parts[:-1], create=False) as dfd:
            if dfd is None:
                return
            try:
                os.unlink(parts[-1], dir_fd=dfd)  # a symlink is removed itself, never followed
            except (FileNotFoundError, IsADirectoryError, PermissionError):
                pass  # missing, or a directory (macOS: EPERM): nothing to delete
            except OSError as exc:
                if exc.errno == errno.ENAMETOOLONG:
                    raise _too_long(exc) from exc
                if exc.errno not in {errno.EISDIR, errno.ENOTDIR}:
                    raise

    async def put(
        self, key: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> None:
        _check(key, self._enforce)
        await asyncio.to_thread(self._write, key, data)

    async def put_file(
        self, key: str, body: BinaryIO, content_type: str = "application/octet-stream"
    ) -> None:
        _check(key, self._enforce)
        body.seek(0)
        await asyncio.to_thread(self._write, key, body)

    async def get(self, key: str) -> bytes:
        _check(key, self._enforce)
        return await asyncio.to_thread(self._read, key)

    async def delete(self, key: str) -> None:
        _check(key, self._enforce)
        await asyncio.to_thread(self._delete, key)

    async def presign_put(self, key: str, expires: int = 900) -> str:
        _check(key, self._enforce)
        raise PresignUnsupportedError(_NO_PRESIGN)

    async def presign_get(self, key: str, expires: int = 900) -> str:
        _check(key, self._enforce)
        raise PresignUnsupportedError(_NO_PRESIGN)
