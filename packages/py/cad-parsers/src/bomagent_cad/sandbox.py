"""Run ``parse_files`` in a resource-limited child process.

Customer files are untrusted (CLAUDE.md rule 5). Size, entry and decompression limits live in
the parsers; this adds the last line of defence: the parse runs in a separate interpreter
(``python -I``) with ``RLIMIT_AS`` (memory), ``RLIMIT_CPU``, a wall-clock timeout and a
minimal environment. The child runs as the same user, so the worker makes itself
non-dumpable first (``harden_parent``: its ``/proc/<pid>/environ`` is then readable by root
only) - a child taken over by a hostile file cannot read the worker's secrets from there.
The child also sets ``no_new_privs``, a small descriptor table, no regular-file writes
(``RLIMIT_FSIZE`` 0) and, where the kernel allows ``unshare``, leaves the network namespace
(best effort and reported in the log; a parser app without network access is the real jail,
audit SEC-01). This is a resource and secrets boundary, not a complete jail.
``ProjectSize`` bounds what a worker loads for one project before anything is read from
storage. A child that is
killed, times out or exceeds a limit is a ``ParseError`` (``parse.resource_limit`` /
``parse.timeout``): the worker marks the file failed instead of crashing and redelivering
the message forever.

Limits come from ``SandboxLimits`` (defaults overridable with ``BOMAGENT_PARSE_MEMORY_MB``,
``BOMAGENT_PARSE_CPU_SECONDS``, ``BOMAGENT_PARSE_TIMEOUT_SECONDS``). Setting
``BOMAGENT_PARSE_SANDBOX=inprocess`` runs in the calling process (unit tests only).
``run_sandboxed`` is the generic runner: other untrusted-input work (knowledge-base
extraction in the kb-indexer) uses it with its own child module built on
``_sandbox_child.serve``.
Memory and CPU limits need the POSIX ``resource`` module; elsewhere only the timeout applies.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from bomagent_bom.model import ParsedDesign
from bomagent_cad.base import FileRef, ParseError
from bomagent_cad.registry import parse_files

MiB = 1024 * 1024
#: cap on the child's reply: about 600 bytes per component at MAX_COMPONENTS; anything bigger
#: is a misbehaving child (the parent has no memory limit of its own)
MAX_REPLY_BYTES = 64 * MiB
_ENV_KEEP = ("LANG", "LC_ALL", "TZ")
log = logging.getLogger(__name__)
_reported: set[tuple[bool, bool]] = set()


def _report_hardening(reply: Mapping[str, object]) -> None:
    """Log what the child could apply, once per distinct outcome (best effort varies by host)."""
    raw = reply.get("hardening")
    if not isinstance(raw, dict):
        return
    state = (bool(raw.get("no_new_privs")), bool(raw.get("network_isolated")))
    if state in _reported:
        return
    _reported.add(state)
    if state == (True, True):
        log.info("parse sandbox: no_new_privs, empty network namespace")
    else:
        log.warning(
            "parse sandbox: not fully isolated (no_new_privs=%s, network_isolated=%s); "
            "run the parser in a process group without network access (SEC-01)",
            *state,
        )


#: per-project bounds (the parent holds all files of a project in memory before parsing)
MAX_PROJECT_FILES = 50
MAX_PROJECT_BYTES = 256 * MiB


@dataclass
class ProjectSize:
    """Running check of a project's files; raises ``project.too_large`` before loading more."""

    max_files: int = MAX_PROJECT_FILES
    max_bytes: int = MAX_PROJECT_BYTES
    files: int = 0
    total: int = 0

    def add(self, name: str, size: int) -> None:
        self.files += 1
        self.total += size
        if self.files > self.max_files or self.total > self.max_bytes:
            raise ParseError(
                f"the project is too large to parse at {name!r} (at most {self.max_files}"
                f" files and {self.max_bytes // MiB} MiB per project)",
                code="project.too_large",
            )


_hardened = False


def harden_parent() -> None:
    """Make this process non-dumpable (Linux ``PR_SET_DUMPABLE`` = 0), once.

    Its ``/proc`` entries (environ, mem) become root-owned, so a same-user child cannot
    read the worker's environment (database password, container credential URI).
    """
    global _hardened  # noqa: PLW0603 - process-wide, idempotent
    if _hardened or not sys.platform.startswith("linux"):
        return
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_DUMPABLE, 0) failed")
    _hardened = True


@dataclass(frozen=True)
class SandboxLimits:
    memory_bytes: int = 1024 * MiB
    cpu_seconds: int = 60
    timeout_seconds: float = 90.0

    @classmethod
    def from_env(
        cls, env: Mapping[str, str] | None = None, *, prefix: str = "BOMAGENT_PARSE_"
    ) -> SandboxLimits:
        env = os.environ if env is None else env
        d = cls()
        return cls(
            memory_bytes=int(env.get(f"{prefix}MEMORY_MB", d.memory_bytes // MiB)) * MiB,
            cpu_seconds=int(env.get(f"{prefix}CPU_SECONDS", d.cpu_seconds)),
            timeout_seconds=float(env.get(f"{prefix}TIMEOUT_SECONDS", d.timeout_seconds)),
        )


def child_env(parent: Mapping[str, str] | None = None) -> dict[str, str]:
    """Minimal environment for the child: no DB URLs, cloud credentials or tokens."""
    parent = os.environ if parent is None else parent
    env = {k: parent[k] for k in _ENV_KEEP if k in parent}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _encode(files: list[FileRef]) -> bytes:
    header = json.dumps({"files": [{"name": f.name, "size": len(f.data)} for f in files]})
    return header.encode() + b"\n" + b"".join(f.data for f in files)


def killed_error(returncode: int, stderr: bytes) -> ParseError:
    """Map an abnormal child exit (SIGXCPU/SIGKILL/SIGSEGV from the limits or the OOM killer)."""
    if returncode < 0 and -returncode in {int(s) for s in signal.Signals}:
        detail = signal.Signals(-returncode).name
    else:
        detail = f"exit {returncode}"
    tail = stderr[-300:].decode("utf-8", "replace")
    if "MemoryError" in tail or "Cannot allocate" in tail:
        return ParseError("parsing exceeded its memory limit", code="parse.resource_limit")
    return ParseError(
        f"parsing exceeded its resource limits ({detail})", code="parse.resource_limit"
    )


def netns_required(env: Mapping[str, str] | None = None) -> bool:
    """``BOMAGENT_REQUIRE_NETNS=1``: the network-isolation test must fail instead of skipping
    when the host refuses ``unshare`` (CI sets it; no effect on the running application)."""
    env = os.environ if env is None else env
    return env.get("BOMAGENT_REQUIRE_NETNS", "").lower() in {"1", "true"}


def sandbox_disabled() -> bool:
    """``BOMAGENT_PARSE_SANDBOX=inprocess``: run in the calling process (unit tests only)."""
    return os.environ.get("BOMAGENT_PARSE_SANDBOX", "").lower() == "inprocess"


def run_sandboxed(module: str, payload: bytes, limits: SandboxLimits) -> dict[str, Any]:
    """Run ``python -I -m <module> <memory> <cpu>`` under ``limits`` with ``payload`` on
    stdin and return its JSON reply (see ``_sandbox_child.serve``). A child that is killed,
    times out, exceeds a limit or answers garbage is a ``ParseError``
    (``parse.resource_limit`` / ``parse.timeout`` / ``parse.internal``)."""
    harden_parent()
    cmd = [sys.executable, "-I", "-m", module, str(limits.memory_bytes), str(limits.cpu_seconds)]
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            cmd,
            input=payload,
            capture_output=True,
            timeout=limits.timeout_seconds,
            env=child_env(),
            cwd="/",
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ParseError(
            f"parsing took longer than {limits.timeout_seconds:g} s", code="parse.timeout"
        ) from exc
    except OSError as exc:  # fork/exec failure (e.g. EAGAIN under a process limit)
        raise ParseError(
            f"the parser could not be started ({type(exc).__name__})", code="parse.resource_limit"
        ) from exc
    if proc.returncode != 0 or not proc.stdout or len(proc.stdout) > MAX_REPLY_BYTES:
        raise killed_error(proc.returncode, proc.stderr)
    try:
        reply = json.loads(proc.stdout.splitlines()[-1])
    except Exception as exc:
        raise ParseError(
            f"the parser returned an invalid reply ({type(exc).__name__})", code="parse.internal"
        ) from exc
    if not isinstance(reply, dict) or not isinstance(reply.get("ok"), bool):
        raise ParseError("the parser returned an invalid reply", code="parse.internal")
    _report_hardening(reply)
    return reply


def parse_files_sandboxed(
    files: list[FileRef], limits: SandboxLimits | None = None
) -> ParsedDesign:
    if sandbox_disabled():
        return parse_files(files)
    reply = run_sandboxed(
        "bomagent_cad._sandbox_child", _encode(files), limits or SandboxLimits.from_env()
    )
    try:
        failure = (
            None
            if reply["ok"]
            else ParseError(str(reply["message"])[:500], code=str(reply["code"]))
        )
        design = ParsedDesign.model_validate(reply["design"]) if failure is None else None
    except Exception as exc:
        raise ParseError(
            f"the parser returned an invalid reply ({type(exc).__name__})", code="parse.internal"
        ) from exc
    if failure is not None:
        raise failure
    assert design is not None
    return design
