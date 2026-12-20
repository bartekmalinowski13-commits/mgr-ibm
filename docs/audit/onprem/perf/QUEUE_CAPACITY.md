# Postgres queue capacity: polling vs LISTEN/NOTIFY (T-38)

Indicative numbers only. They come from one developer machine (Apple M2, 16 GB RAM, macOS,
PostgreSQL 17 + pgvector in a local container, application and database on the same host, no
network latency, other processes running). Re-run on the target hardware before sizing an install.

## What is measured

`tools/perf/queue_capacity.py` runs N simulated designers (producers, one tenant, `PostgresQueue.send`
with the application role) and M consumers (`receive` + `ack` with the platform role) against a scratch
database it creates and drops itself. Latency = enqueue (sender clock) to receive (consumer clock) on
the same host. The tool needs an explicit `--admin-url`, has no default, refuses non-local hosts unless
`--allow-remote-host` is given, and never touches an existing database.

Poll interval 1 s (the production default `BOMAGENT_QUEUE_POLL_INTERVAL_S`); consumers long-poll with a
1 s window. `notify=off` is today's polling. `notify=on` is `BOMAGENT_QUEUE_NOTIFY=true`: `send` calls
`pg_notify('bomagent_queue', <queue name>)` and waiting receivers wake on it. Polling stays as the fallback.

## Results

Run 1, default parameters: `uv run python tools/perf/queue_capacity.py --admin-url postgresql+psycopg://postgres@localhost:54329/postgres`
(10 designers, 2 consumers, 200 messages, about 200 ms between one designer's messages).

| notify | messages | msg/s | p50 ms | p95 ms | p99 ms | max ms |
|---|---|---|---|---|---|---|
| off | 200 | 37.7 | 565.6 | 1001.3 | 1011.3 | 1014.0 |
| on | 200 | 42.1 | 3.4 | 12.1 | 31.7 | 33.6 |

Run 2: `--designers 50 --consumers 4 --messages 1000 --send-interval-ms 500`.

| notify | messages | msg/s | p50 ms | p95 ms | p99 ms | max ms |
|---|---|---|---|---|---|---|
| off | 1000 | 84.2 | 525.9 | 1004.4 | 1087.7 | 1117.5 |
| on | 1000 | 83.7 | 6.4 | 41.1 | 341.9 | 372.9 |

Run 3, saturation: `--designers 10 --consumers 4 --messages 2000 --send-interval-ms 0` (producers flat out).

| notify | messages | msg/s | p50 ms | p95 ms | p99 ms | max ms |
|---|---|---|---|---|---|---|
| off | 2000 | 227.6 | 3617 | 6411 | 6424 | 6434 |
| on | 2000 | 204.2 | 3839 | 5066 | 5073 | 5086 |

## Reading the numbers

- With idle consumers, polling adds up to one poll interval (median about half of it); NOTIFY brings the
  median to a few milliseconds. Throughput is set by the producers' pace in runs 1 and 2, so it is equal.
- Run 3 builds a backlog (producers outrun four consumers, each message needs its own round trips), so
  latency is queue wait, not wake-up delay, and NOTIFY neither helps nor hurts materially; the difference in
  msg/s between the two rows is within run-to-run noise. Capacity is bounded by consumers and database
  round trips, not by the wake-up mechanism. Scale with more consumers (workers) in that regime.
- The p99 of run 2 with NOTIFY (342 ms) is a few slow wake-ups under 54 concurrent connections on a
  laptop; the worst case is still bounded by the poll interval because polling remains active.

## Operational notes

- The LISTEN connection is one extra dedicated Postgres connection per consumer process (worker or
  all-in-one) and database, outside the SQLAlchemy pool and shared by all queues of that process
  (the registry is keyed by the connection URL); budget `max_connections` accordingly: pools plus one
  per worker process.
- A notification wakes every waiter of that queue in every process, each of which runs one
  `FOR UPDATE SKIP LOCKED` query; fine at a few consumers, a thundering herd at tens of consumers.
- It needs a direct connection to PostgreSQL. Transaction poolers (PgBouncer in transaction mode,
  Supabase Supavisor) break LISTEN, so the setting is off by default and off for the Supabase pilot.
  The on-prem compose bundle turns it on (`BOMAGENT_QUEUE_NOTIFY=true`).
- A lost connection or a missed notification never loses work: receivers fall back to the poll interval,
  the listener reconnects with back-off (0.5 s to 30 s) and wakes all receivers when it is back.
- The NOTIFY payload is the queue name; it carries no tenant id or message content.
