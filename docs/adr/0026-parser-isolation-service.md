# ADR-0026: Parser isolation service without network

Status: Proposed · 2026-12-09 (night audit `docs/audit/onprem/`, finding ONP-07; pending acceptance)

## Context
Customer files are untrusted (CLAUDE.md rule 5, ADR-0009). Today the worker starts a resource-limited child
(`python -I`, `RLIMIT_*`, `no_new_privs`, a wall clock) and the child tries `unshare(CLONE_NEWNET)` to lose the
network. That call needs `CAP_SYS_ADMIN`, which a stock unprivileged container does not have, so on-prem the
isolation silently does not apply (the child reports `network_isolated=false`), and its test skips instead of
failing. In the all-in-one image the parser also shares a container with the database credentials and the model
key of the worker. A parser flaw is therefore a path to the customer's data and network.

## Decision
- **A separate `parser` process, normally a separate container**, is the jail: no network interface at all
  (`network_mode: none`), no secrets, no mounts except one spool volume, read-only root, tmpfs `/tmp`, all
  capabilities dropped, `no-new-privileges`, a seccomp profile (`deploy/onprem/seccomp/parser.json`), and memory
  and process limits. It is the all-in-one image started with `BOMAGENT_ROLE=parser`; it needs no database URL, queue
  or key and refuses to start when one is present in its environment.
- **Spool directory, not a socket or HTTP.** `BOMAGENT_PARSER_MODE=inprocess|spool` (default `inprocess`: today's
  behaviour, so `just demo`, the Supabase pilot and AWS are unchanged). In `spool` mode the worker writes each job
  (numbered files plus a manifest) into `BOMAGENT_PARSER_SPOOL_DIR/<tenant>/<random job>/` (0700), the parser runs the
  existing `parse_files_sandboxed` unchanged and answers with an atomically renamed `result.json`. A container
  without network can still share a volume; a Unix socket on the volume would work as well but needs a protocol,
  framing and connection handling, while a directory is trivially testable and its failure modes (crash, timeout,
  stale job) are plain files.
- **The result is untrusted input to the worker.** It is validated like the subprocess reply: `ParsedDesign`
  schema, the `MAX_REPLY_BYTES` cap, and the answer must name its own tenant and job. The worker waits for the
  existing sandbox deadline plus a pick-up allowance, maps the outcome to the same `ParseError` codes, and deletes the
  job in every case; the parser removes stale jobs of a crashed worker.
- **Paths are never built from content.** Files are stored by number; names with `..`, absolute paths, NUL or
  backslash are refused (`file.invalid_name`); symlinks are refused on both sides (`O_NOFOLLOW`, regular files
  only); tenant ids are validated as directory names. Tenants have separate directories, but the parser is one
  process serving all of them: the tenant boundary on the spool is the validated path and the tenant/job echo in the
  answer, not an OS permission (accepted: the parser holds no tenant data between jobs).
- **seccomp is a deny list on top of the container's other controls**, refusing IP, netlink and packet sockets
  (AF_UNIX stays) and escape-prone syscalls (ptrace, mount, namespaces, bpf, io_uring, keyctl, ...). An allow list
  is stricter but cannot be verified without a Linux runtime; tightening it from a traced CI parse is a follow-up.
- **The netns check becomes strict in CI:** with `BOMAGENT_REQUIRE_NETNS=1` the sandbox test fails instead of
  skipping when `unshare(CLONE_NEWNET)` is refused. The on-prem compose job proves the `parser` container has only
  the loopback device and no credentials, and that a clean project is parsed through the spool.

## Consequences
One more container and volume in the bundle; the worker's memory limit can drop because parsing moved out.
Parsing latency gains the poll interval (about 50 ms). The in-process child keeps its limits as a second layer
inside the parser. Without a running parser, uploads wait and fail with `parse.timeout` (the worker's `depends_on`
makes the compose start order safe); the metric `bomagent_parse_total{outcome="failed"}` shows it.

## Alternatives considered
Unix socket or HTTP between worker and parser (more code, a listening endpoint inside the jail); a gVisor/Kata
runtime (strongest, but a host prerequisite many customers do not have); a user-namespace fallback for the old
in-process `unshare` (hands a hijacked child a capability set and more reachable kernel code, rejected in
`_sandbox_child.py`); keeping the best-effort child only (the audit finding).
