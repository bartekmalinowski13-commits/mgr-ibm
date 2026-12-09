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
- **Everything the parser writes is hostile to the worker.** The worker walks spool -> tenant -> job through
  directory descriptors (`O_DIRECTORY|O_NOFOLLOW`, `dir_fd=` for every open, rename and delete), so swapping a
  directory for a symlink cannot redirect it. Answers are opened `O_NONBLOCK`, checked with `fstat` (regular file,
  size cap) and read with a byte cap: a FIFO or a growing file cannot stall a worker thread or exhaust memory, and the
  job is always discarded. Files are stored by number; names with `..`, absolute paths, NUL or backslash are refused
  (`file.invalid_name`); tenant ids are validated as directory names. Tenants have separate directories, but the
  parser is one process serving all of them: the tenant boundary on the spool is the validated path and the
  tenant/job echo in the answer, not an OS permission (accepted: the parser keeps no tenant data between jobs).
- **Deadlines and quotas.** The parse deadline (sandbox timeout plus 10 s) starts when the parser claims the job
  (`claimed`, `O_EXCL`), so time spent queued behind another parse is not a timeout; an unclaimed job fails after
  `PICKUP_WAIT_S` (300 s). The parser handles one job at a time; the ingest consumer takes one message at a time per
  worker. A job carries at most 256 MiB in and 64 MiB out, the worker refuses a job when the spool volume has less
  than that free, and the compose volume is a size-limited tmpfs (1 GiB, RAM-backed) so a compromised parser cannot
  fill the host disk. The parser refreshes a heartbeat from its own thread (the container health check).
- **seccomp is an allow list derived from Docker's default profile** (moby `v27.3.1`
  `profiles/seccomp/default.json`, Apache-2.0, cited in the file's `_source` field). A custom profile *replaces*
  Docker's default, so the file starts from it and removes what the parser does not need: every capability-gated
  block (the parser has no capabilities), `ptrace` and `process_vm_*`, `name_to_handle_at`, `modify_ldt`. It never
  allowed `unshare`, `setns`, `mount`, `umount2`, `pivot_root`, `bpf`, `keyctl`, `add_key`, `request_key`,
  `userfaultfd`, `perf_event_open` or `io_uring_*` without capabilities; they are absent. `clone` stays allowed
  only without namespace flags (so no `CLONE_NEWUSER`), `clone3` answers `ENOSYS` (glibc falls back to `clone`),
  and `socket` is allowed for `AF_UNIX` only (no IP, netlink, packet or vsock sockets even if a network namespace
  were shared). The old in-process child's `unshare(CLONE_NEWNET)` is therefore refused inside the parser container,
  which has no network anyway. Unverified on a Linux host until the compose job has run; the profile may need a
  syscall added.
- **The parser refuses a credentialed environment**: it exits when any environment variable looks like a credential
  or cloud/database setting (any prefix: `DATABASE_URL`, `PG*`, `AWS_*`, `*_PASSWORD`, `*_KEY`, `*_FILE` of a secret,
  ...) or when `/run/secrets` has files, naming the variable only.
- **The netns check becomes strict in CI:** with `BOMAGENT_REQUIRE_NETNS=1` the sandbox test fails instead of
  skipping when `unshare(CLONE_NEWNET)` is refused. The on-prem compose job proves the `parser` container has only
  the loopback device and no credentials, and that a clean project is parsed through the spool.

## Scope: which paths are isolated
Through the parser service (`BOMAGENT_PARSER_MODE=spool`): the **ingest worker** (file upload parsing) and the
**agent worker's re-parse of design files for a run**, both in the all-in-one `worker`/`all` roles. **Not isolated:**
the **knowledge-base indexer** (`kb` queue) still extracts PDF/datasheet text in a sandboxed child of the worker
container, which holds the database and model credentials and has no usable `unshare`; routing it through the same
service needs a second protocol (document bytes in, text chunks out) and is a follow-up. Standalone AWS services and
every `inprocess` deployment are unchanged.

## Consequences
One more container and volume in the bundle; the worker's memory limit can drop because parsing moved out.
Parsing latency gains the poll interval (about 50 ms). The in-process child keeps its limits as a second layer
inside the parser. Without a running parser, uploads wait `PICKUP_WAIT_S` and fail with `parse.timeout` (the worker's `depends_on`
makes the compose start order safe); the metric `bomagent_parse_total{outcome="failed"}` shows it.

## Alternatives considered
Unix socket or HTTP between worker and parser (more code, a listening endpoint inside the jail); a gVisor/Kata
runtime (strongest, but a host prerequisite many customers do not have); a user-namespace fallback for the old
in-process `unshare` (hands a hijacked child a capability set and more reachable kernel code, rejected in
`_sandbox_child.py`); keeping the best-effort child only (the audit finding).
