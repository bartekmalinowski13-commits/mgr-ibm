"""Parser service without network: untrusted files go through a spool directory (ADR-0026).

``BOMAGENT_PARSER_MODE=inprocess`` (default) keeps today's behaviour: the worker starts the
resource-limited parse child itself. ``spool`` moves the parse into a separate ``parser``
process (all-in-one role ``parser``; in the on-prem bundle a container with ``network_mode:
none``, no secrets, a read-only root, all capabilities dropped and a seccomp profile). The two
sides share one directory, ``BOMAGENT_PARSER_SPOOL_DIR``, and nothing else:

``<spool>/<tenant>/<job>/``  ``manifest.json``, ``files/<index>`` (input), ``claimed``,
``result.json`` (output). ``<tenant>`` is the message's tenant (mode 0700), ``<job>`` is 32 random
hex characters (mode 0700), written under ``.tmp-<job>`` and renamed so the parser never sees a
half-written job. The parser claims a job (``claimed``, ``O_EXCL``), runs the **same**
``parse_files_sandboxed`` the worker runs in ``inprocess`` mode (so outputs are identical),
and writes ``result.json`` atomically (temp file + ``os.replace``). The worker waits for the
parse deadline (which starts when the parser claims the job; a job nobody claims times out after
``PICKUP_WAIT_S``), validates the answer like the subprocess
reply (``ParsedDesign``; size cap ``MAX_REPLY_BYTES``; the answer must name its own tenant and
job), and deletes the job in every case. Stale jobs (a crashed worker) are removed by the parser.

File names are metadata only: stored files are numbered, so a name can never become a path.
Names with ``..`` segments, absolute paths, NUL or backslash escapes are refused anyway
(``file.invalid_name``). Every open uses ``O_NOFOLLOW`` and checks for a regular file; symlinks
are refused on both sides. Everything the parser side writes is hostile to the worker: the walk
spool -> tenant -> job uses directory descriptors (no path is re-resolved), answers are opened
non-blocking (a FIFO cannot stall a worker thread), checked with ``fstat`` and read with a byte
cap. Quotas: at most ``max_job_bytes`` in, ``MAX_REPLY_BYTES`` out, and no new job when the
volume cannot hold both. Error messages carry types and codes, never file content.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import secrets
import shutil
import signal
import stat
import sys
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from bomagent_bom.model import ParsedDesign
from bomagent_cad.base import FileRef, ParseError
from bomagent_cad.sandbox import (
    MAX_PROJECT_BYTES,
    MAX_PROJECT_FILES,
    MAX_REPLY_BYTES,
    SandboxLimits,
    parse_files_sandboxed,
)

log = logging.getLogger(__name__)

ParserMode = Literal["inprocess", "spool"]
ENV_MODE = "BOMAGENT_PARSER_MODE"
ENV_SPOOL_DIR = "BOMAGENT_PARSER_SPOOL_DIR"
INVALID_NAME = "file.invalid_name"

_TENANT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_JOB = re.compile(r"^[0-9a-f]{32}$")
MAX_NAME_CHARS = 255
MAX_MANIFEST_BYTES = 1024 * 1024
#: how long a job may wait for the parser to pick it up (the queue behind other parses)
PICKUP_WAIT_S = 300.0
#: after the parser claimed a job: the sandbox deadline plus this
ANSWER_SLACK_S = 10.0
#: the parser removes jobs older than this (the worker crashed before collecting the answer)
STALE_AFTER_S = 3600.0
HEARTBEAT = ".heartbeat"


def valid_file_name(name: str) -> bool:
    """A file name that is safe to record: non-empty, bounded, no NUL or backslash, not absolute
    and without ``..`` segments (sub-directory names of a project are fine)."""
    if not name or len(name) > MAX_NAME_CHARS or "\x00" in name or "\\" in name:
        return False
    path = PurePosixPath(name)
    return not path.is_absolute() and ".." not in path.parts


def ensure_parser_configured(mode: str, spool_dir: str | None) -> None:
    """Start-up gate: ``spool`` needs the shared directory (names the settings, no values)."""
    if mode == "spool" and not spool_dir:
        raise ValueError(
            f"{ENV_MODE}=spool needs {ENV_SPOOL_DIR} (the directory shared with the parser)"
        )


def client_from_settings(mode: str, spool_dir: str | None) -> SpoolClient | None:
    """``None`` = today's in-process behaviour; a client for ``spool`` mode."""
    ensure_parser_configured(mode, spool_dir)
    if mode == "spool":
        assert spool_dir is not None
        return SpoolClient(Path(spool_dir))
    return None


def _internal(message: str) -> ParseError:
    return ParseError(message, code="parse.internal")


_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
_NEW_FILE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
#: never block on what the (untrusted) parser side put in a directory: a FIFO opened for reading
#: without O_NONBLOCK waits for a writer forever
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)


def _read_fd(fd: int, max_bytes: int, what: str) -> bytes:
    """Read an already opened descriptor: regular files only, at most ``max_bytes``."""
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        raise _internal(f"the spool {what} is not a regular file")
    if st.st_size > max_bytes:
        raise ParseError(f"the spool {what} is too large", code="parse.resource_limit")
    chunks: list[bytes] = []
    total = 0
    while total <= max_bytes:  # the file may grow while it is read: the cap still holds
        chunk = os.read(fd, min(1024 * 1024, max_bytes + 1 - total))
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)
        total += len(chunk)
    raise ParseError(f"the spool {what} is too large", code="parse.resource_limit")


def _read_regular(path: Path, max_bytes: int, what: str, *, dir_fd: int | None = None) -> bytes:
    """Read a regular file without following symlinks or blocking, refusing > ``max_bytes``."""
    try:
        fd = os.open(path, _READ_FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        raise _internal(f"the spool {what} could not be opened ({type(exc).__name__})") from exc
    try:
        return _read_fd(fd, max_bytes, what)
    except OSError as exc:
        raise _internal(f"the spool {what} could not be read ({type(exc).__name__})") from exc
    finally:
        os.close(fd)


def _write_new(path: str | Path, data: bytes, *, dir_fd: int | None = None) -> None:
    fd = os.open(path, _NEW_FILE, 0o600, dir_fd=dir_fd)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def _open_private_dir(parent_fd: int, name: str) -> int:
    """Open (creating, 0700) the sub-directory ``name`` of ``parent_fd`` without following a
    symlink; it must belong to this user. Returns the directory descriptor."""
    with contextlib.suppress(FileExistsError):
        os.mkdir(name, 0o700, dir_fd=parent_fd)
    fd = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
    try:
        st = os.fstat(fd)
        if st.st_uid != os.getuid():
            raise _internal("a spool directory belongs to another user")  # noqa: TRY301
        if stat.S_IMODE(st.st_mode) != 0o700:
            os.fchmod(fd, 0o700)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _discard(tenant_fd: int, job: str) -> None:
    """Delete a job: rename first (atomic; the parser no longer sees a job), then remove it
    relative to the directory descriptor (``rmtree`` with ``dir_fd`` does not follow symlinks)."""
    graveyard = f".done-{job}"
    with contextlib.suppress(OSError):
        os.rename(job, graveyard, src_dir_fd=tenant_fd, dst_dir_fd=tenant_fd)
    for name in (graveyard, job, f".tmp-{job}"):
        shutil.rmtree(name, ignore_errors=True, dir_fd=tenant_fd)


class SpoolClient:
    """Worker side: write a job, wait for the parser's answer, validate it, delete the job.

    Everything under the spool is hostile once the parser holds a file in it: the walk is
    spool -> tenant -> job through directory descriptors (``O_NOFOLLOW``, ``dir_fd=``), answers
    are opened without blocking and size-capped, and the job is always discarded."""

    def __init__(
        self,
        spool_dir: Path,
        *,
        poll_interval_s: float = 0.05,
        pickup_wait_s: float = PICKUP_WAIT_S,
        answer_slack_s: float = ANSWER_SLACK_S,
        max_job_bytes: int = MAX_PROJECT_BYTES,
    ) -> None:
        self.spool_dir = spool_dir
        self.poll_interval_s = poll_interval_s
        self.pickup_wait_s = pickup_wait_s
        self.answer_slack_s = answer_slack_s
        self.max_job_bytes = max_job_bytes

    def _expected(self, tenant: str, job: str) -> tuple[str, str]:
        return tenant, job

    def _tenant_opened(self, path: Path) -> None:
        """Test seam: called with the tenant directory's path right after it was opened."""

    def parse(
        self, tenant_id: str | uuid.UUID, files: list[FileRef], limits: SandboxLimits | None = None
    ) -> ParsedDesign:
        limits = limits or SandboxLimits.from_env()
        tenant = str(tenant_id)
        if not _TENANT.match(tenant):
            raise _internal("the tenant id is not usable as a spool directory name")
        if any(not valid_file_name(f.name) for f in files):
            raise ParseError("a file name is not accepted", code=INVALID_NAME)
        total = sum(len(f.data) for f in files)
        if total > self.max_job_bytes:
            raise ParseError(
                f"the project is too large for the parser spool (at most "
                f"{self.max_job_bytes // (1024 * 1024)} MiB)",
                code="project.too_large",
            )
        job = secrets.token_hex(16)
        root_fd = tenant_fd = job_fd = -1
        try:
            try:
                root_fd = os.open(self.spool_dir, _DIR_FLAGS)  # a symlinked spool is refused
                self._check_space(root_fd, total)
                tenant_fd = _open_private_dir(root_fd, tenant)
                self._tenant_opened(self.spool_dir / tenant)
                self._write_job(tenant_fd, tenant, job, files)
                job_fd = os.open(job, _DIR_FLAGS, dir_fd=tenant_fd)
            except OSError as exc:
                raise ParseError(
                    f"the parser spool is not usable ({type(exc).__name__})",
                    code="parse.resource_limit",
                ) from exc
            reply = self._wait_for_result(job_fd, limits.timeout_seconds)
            return self._decode(reply, *self._expected(tenant, job))
        finally:
            if job_fd >= 0:
                os.close(job_fd)
            if tenant_fd >= 0:
                _discard(tenant_fd, job)
                os.close(tenant_fd)
            if root_fd >= 0:
                os.close(root_fd)

    @staticmethod
    def _check_space(root_fd: int, needed: int) -> None:
        """Refuse a job when the volume cannot hold it plus the largest answer."""
        vfs = os.statvfs(root_fd)
        if vfs.f_bavail * vfs.f_frsize < needed + MAX_REPLY_BYTES:
            raise ParseError("the parser spool volume is full", code="parse.resource_limit")

    def _write_job(self, tenant_fd: int, tenant: str, job: str, files: list[FileRef]) -> None:
        tmp = f".tmp-{job}"
        os.mkdir(tmp, 0o700, dir_fd=tenant_fd)
        tmp_fd = os.open(tmp, _DIR_FLAGS, dir_fd=tenant_fd)
        try:
            os.mkdir("files", 0o700, dir_fd=tmp_fd)
            files_fd = os.open("files", _DIR_FLAGS, dir_fd=tmp_fd)
            try:
                entries = []
                for index, f in enumerate(files):
                    _write_new(str(index), f.data, dir_fd=files_fd)
                    entries.append({"name": f.name, "size": len(f.data)})
            finally:
                os.close(files_fd)
            manifest = {"tenant": tenant, "job": job, "files": entries}
            _write_new("manifest.json", json.dumps(manifest).encode(), dir_fd=tmp_fd)
        finally:
            os.close(tmp_fd)
        os.rename(tmp, job, src_dir_fd=tenant_fd, dst_dir_fd=tenant_fd)  # atomic: all or nothing

    def _wait_for_result(self, job_fd: int, timeout_s: float) -> dict[str, Any]:
        """Wait for ``result.json``. Time in the parser's queue does not count: the parse
        deadline (``timeout_s`` + slack) starts when the parser has claimed the job; a job nobody
        claims within ``pickup_wait_s`` times out. Whatever the parser left is never trusted."""
        started = time.monotonic()
        answer_deadline: float | None = None
        while True:
            try:
                found = os.stat("result.json", dir_fd=job_fd, follow_symlinks=False)
            except FileNotFoundError:
                found = None
            if found is not None:
                if not stat.S_ISREG(found.st_mode):
                    raise _internal("the spool result is not a regular file")
                raw = _read_regular(Path("result.json"), MAX_REPLY_BYTES, "result", dir_fd=job_fd)
                try:
                    reply = json.loads(raw)
                except ValueError as exc:
                    raise _internal(
                        "the parser returned an invalid reply (JSONDecodeError)"
                    ) from exc
                if not isinstance(reply, dict):
                    raise _internal("the parser returned an invalid reply")
                return reply
            now = time.monotonic()
            if answer_deadline is None:
                with contextlib.suppress(FileNotFoundError):
                    os.stat("claimed", dir_fd=job_fd, follow_symlinks=False)
                    answer_deadline = now + timeout_s + self.answer_slack_s
            if answer_deadline is None and now - started >= self.pickup_wait_s:
                raise ParseError(
                    "parsing did not start in time (no parser picked the job up)",
                    code="parse.timeout",
                )
            if answer_deadline is not None and now >= answer_deadline:
                raise ParseError(f"parsing took longer than {timeout_s:g} s", code="parse.timeout")
            time.sleep(self.poll_interval_s)

    @staticmethod
    def _decode(reply: dict[str, Any], tenant: str, job: str) -> ParsedDesign:
        """Same validation as the subprocess reply, plus: the answer names this tenant and job."""
        if (
            not isinstance(reply.get("ok"), bool)
            or reply.get("tenant") != tenant
            or reply.get("job") != job
        ):
            raise _internal("the parser returned an invalid reply")
        try:
            failure = (
                None
                if reply["ok"]
                else ParseError(str(reply["message"])[:500], code=str(reply["code"]))
            )
            design = ParsedDesign.model_validate(reply["design"]) if failure is None else None
        except Exception as exc:
            raise _internal(f"the parser returned an invalid reply ({type(exc).__name__})") from exc
        if failure is not None:
            raise failure
        assert design is not None
        return design


class _BadJobError(Exception):
    """The job directory is not what a worker writes (never echoes content)."""


class SpoolServer:
    """Parser side: pick up jobs, run the sandboxed parse, answer atomically."""

    def __init__(
        self,
        spool_dir: Path,
        *,
        limits: SandboxLimits | None = None,
        parse: Callable[[list[FileRef], SandboxLimits | None], Any] | None = None,
        poll_interval_s: float = 0.2,
        stale_after_s: float = STALE_AFTER_S,
        heartbeat_interval_s: float = 5.0,
    ) -> None:
        self.spool_dir = spool_dir
        self.limits = limits
        self._parse = parse
        self.poll_interval_s = poll_interval_s
        self.stale_after_s = stale_after_s
        self.heartbeat_interval_s = heartbeat_interval_s
        spool_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not stat.S_ISDIR(spool_dir.lstat().st_mode):
            raise _internal("BOMAGENT_PARSER_SPOOL_DIR is not a directory")
        spool_dir.chmod(0o700)

    def serve_forever(self, stop: threading.Event) -> None:
        # the heartbeat has its own thread: a long parse must not make the container unhealthy
        def beat() -> None:
            while not stop.is_set():
                self._heartbeat()
                stop.wait(self.heartbeat_interval_s)

        threading.Thread(target=beat, daemon=True).start()
        while not stop.is_set():
            try:
                handled = self.run_once()
            except Exception as exc:  # the loop must outlive one bad directory
                log.error(  # noqa: TRY400 - the type only: a traceback could quote file content
                    "parser_spool_loop_error", extra={"error": type(exc).__name__}
                )
                handled = 0
            if not handled:
                stop.wait(self.poll_interval_s)

    def _heartbeat(self) -> None:
        with contextlib.suppress(OSError):
            (self.spool_dir / HEARTBEAT).touch()

    def run_once(self) -> int:
        """Handle every pending job once; returns how many were answered."""
        handled = 0
        now = time.time()
        for tenant_entry in _dirs(self.spool_dir, _TENANT):
            for job_entry in _dirs(
                Path(tenant_entry.path), re.compile(r"^(\.tmp-|\.done-)?[0-9a-f]{32}$")
            ):
                job_dir = Path(job_entry.path)
                if now - job_entry.stat(follow_symlinks=False).st_mtime > self.stale_after_s:
                    shutil.rmtree(job_dir, ignore_errors=True)
                    continue
                if job_entry.name.startswith((".tmp-", ".done-")) or not self._claim(job_dir):
                    continue
                self._answer(tenant_entry.name, job_entry.name, job_dir)
                handled += 1
        return handled

    @staticmethod
    def _claim(job_dir: Path) -> bool:
        if os.path.lexists(job_dir / "result.json"):
            return False
        try:
            fd = os.open(
                job_dir / "claimed", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
        except OSError:
            return False
        os.close(fd)
        return True

    def _answer(self, tenant: str, job: str, job_dir: Path) -> None:
        try:
            files = self._load(tenant, job, job_dir)
            parse = self._parse or parse_files_sandboxed
            design = parse(files, self.limits)
            payload: dict[str, Any] = {"ok": True, "design": design.model_dump(mode="json")}
        except ParseError as exc:
            payload = {"ok": False, "code": exc.code, "message": str(exc)[:500]}
        except _BadJobError:
            payload = {"ok": False, "code": "parse.internal", "message": "the spool job is invalid"}
        except Exception as exc:
            payload = {
                "ok": False,
                "code": "parse.internal",
                "message": f"the file could not be read ({type(exc).__name__})",
            }
        payload.update(tenant=tenant, job=job)
        data = json.dumps(payload).encode()
        if len(data) > MAX_REPLY_BYTES:
            data = json.dumps(
                {
                    "ok": False,
                    "code": "parse.resource_limit",
                    "message": "the parse result is too large",
                    "tenant": tenant,
                    "job": job,
                }
            ).encode()
        tmp = job_dir / "result.json.tmp"
        try:
            _write_new(tmp, data)
            os.replace(tmp, job_dir / "result.json")  # atomic; fails if the worker gave up
        except OSError:
            log.info("parser_spool_job_gone")

    def _load(self, tenant: str, job: str, job_dir: Path) -> list[FileRef]:
        try:
            manifest = json.loads(
                _read_regular(job_dir / "manifest.json", MAX_MANIFEST_BYTES, "manifest")
            )
        except (ParseError, ValueError) as exc:
            raise _BadJobError from exc
        entries = manifest.get("files") if isinstance(manifest, dict) else None
        if (
            manifest.get("tenant") != tenant
            or manifest.get("job") != job
            or not isinstance(entries, list)
            or len(entries) > MAX_PROJECT_FILES
        ):
            raise _BadJobError
        files_dir = job_dir / "files"
        try:
            if not stat.S_ISDIR(files_dir.lstat().st_mode):
                raise _BadJobError
            present = {e.name for e in os.scandir(files_dir)}
        except OSError as exc:
            raise _BadJobError from exc
        if present != {str(i) for i in range(len(entries))}:
            raise _BadJobError
        total = 0
        files: list[FileRef] = []
        for index, entry in enumerate(entries):
            name, size = (
                entry.get("name") if isinstance(entry, dict) else None,
                (entry.get("size") if isinstance(entry, dict) else None),
            )
            if not isinstance(name, str) or not valid_file_name(name) or not isinstance(size, int):
                raise _BadJobError
            total += size
            if size < 0 or total > MAX_PROJECT_BYTES:
                raise _BadJobError
            try:
                data = _read_regular(files_dir / str(index), size, "file")
            except ParseError as exc:
                raise _BadJobError from exc
            if len(data) != size:
                raise _BadJobError
            files.append(FileRef(name, data))
        return files


def _dirs(parent: Path, pattern: re.Pattern[str]) -> list[os.DirEntry[str]]:
    """Real directories (never symlinks) of ``parent`` whose names match ``pattern``."""
    try:
        with os.scandir(parent) as it:
            return [e for e in it if pattern.match(e.name) and e.is_dir(follow_symlinks=False)]
    except OSError:
        return []


# ---------------------------------------------------------------- the parser process

_SENSITIVE = re.compile(
    r"(DATABASE|PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|(^|_)KEY($|_)|CREDENTIAL|PRIVATE|CLAMD"
    r"|GATEWAY|^PG[A-Z_]*$|^(AWS|AZURE|GOOGLE|GCP|ANTHROPIC|OPENAI|MISTRAL)_)"
)
#: settings that only look sensitive (a number of days, a limit), and what the official
#: python base image sets (GPG_KEY is the public fingerprint used to verify the Python build)
_HARMLESS = re.compile(
    r"^BOMAGENT_(PARSER_|PARSE_)|_(DAYS|MB|SECONDS|MAX)$|^BOMAGENT_ROLE$"
    r"|^(GPG_KEY|PYTHON_VERSION|PYTHON_SHA256|PYTHON_GET_PIP_SHA256)$"
)


def forbidden_env(env: Mapping[str, str]) -> list[str]:
    """Names (never values) of environment variables that look like credentials, keys, database
    or cloud settings: the parser must not be given any, whatever their prefix."""
    return sorted(k for k in env if _SENSITIVE.search(k.upper()) and not _HARMLESS.search(k))


def mounted_secrets(secrets_dir: Path) -> bool:
    """Whether a secrets directory with entries is mounted (the parser gets none)."""
    try:
        return any(True for _ in os.scandir(secrets_dir))
    except OSError:
        return False


def healthy(spool_dir: Path, max_age_s: float = 30.0) -> bool:
    """Container health check: the parser loop touched the heartbeat file recently."""
    try:
        return time.time() - (spool_dir / HEARTBEAT).stat().st_mtime <= max_age_s
    except OSError:
        return False


def main(
    argv: list[str] | None = None,
    env: Mapping[str, str] | None = None,
    *,
    secrets_dir: Path = Path("/run/secrets"),
) -> int:
    """``python -m bomagent_ingest.parser_spool [--healthcheck]`` (all-in-one role ``parser``)."""
    args = sys.argv[1:] if argv is None else argv
    env = os.environ if env is None else env
    spool = env.get(ENV_SPOOL_DIR)
    if not spool:
        sys.stderr.write(f"{ENV_SPOOL_DIR} is required\n")
        return 2
    if args[:1] == ["--healthcheck"]:
        return 0 if healthy(Path(spool)) else 1
    bad = forbidden_env(env)
    if bad:  # the parser side never gets credentials or keys
        sys.stderr.write(f"the parser must not be given: {', '.join(bad)}\n")
        return 2
    if mounted_secrets(secrets_dir):
        sys.stderr.write(
            "the parser must not be given mounted secrets (a secrets directory has files)\n"
        )
        return 2
    server = SpoolServer(Path(spool), limits=SandboxLimits.from_env(env))
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    log.info("parser_spool_started")
    server.serve_forever(stop)
    return 0


if __name__ == "__main__":
    sys.exit(main())
