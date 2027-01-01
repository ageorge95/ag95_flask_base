# `workers/` — Background Workers & Services

This folder contains **background workers and long-running services** plus their
supporting infrastructure (loader, bootstrap, templates).

## How workers are loaded

- `workers/_loader.py` walks this package (and subpackages) recursively and
  imports every `.py` module.
- Modules decorated with `@register_worker(...)` add a `Worker` class to the
  global `WORKERS` list.
- `@register_worker(...)` also accepts an optional `cold_start_delay_s=N`
  (default 0): with `N > 0` the worker postpones its first start until N
  seconds after the relay started (see "Cold start delay").
- `WORKERS` is consumed by `workers/_relay.py` and by route-level
  prerequisites (`register_worker_prerequisite`).
- Modules whose name starts with `_` are still imported, but do not print a
  "scanned" confirmation line.
- `load_all_workers()` is idempotent per process.

## Contents

- `_bootstrap.py` — `Config` and `WorkerBootstrap` base class (lifecycle,
  config access, graceful exit via `exit_*` files).
- `_loader.py` — discovery + `register_worker` / `register_worker_prerequisite`.
- `_relay.py` — detached execution of workers.
- `_template_worker.py` — **canonical template for new workers** (start here).
- `_template_service.py` — template for HTTP services running inside a worker.
- `_template_prerequsite.py` — template for one-shot prerequisite tasks.
- `_template_worker_config_http.py` — worker example: config reload, role checks, HTTP calls.
- `_template_worker_db_notify_start_end.py` — worker example: DB read/write +
  notifications with a `notification_START` plus a `notification_END` per
  event (rate-limited START, immediate END).
- `_template_worker_db_notify_events.py` — worker example: DB read/write +
  notifications with only the START per event (rate-limited).
- `_template_worker_api_ingest.py` — worker example: fetch external API, parse, store in DB.
- `_template_service_multi_endpoint.py` — service example: multiple endpoints, backend, shutdown, locking.
- `_template_service_bat_runner.py` — service example: run several `.bat` files (one hidden console
  each, listed in its `BATS` dict), store their stdout/stderr in the DB, start / stop (real Ctrl-C) /
  restart each over a localhost control API.
  Companions: `_template_prerequsite_write_bat.py`, `server/routes/_template_route_bat_runner.py`.
- `_template_prerequsite_write_bat.py` — prerequisite example: writes the bats that define `contents` at startup.
- `_worker_backup_db.py` — framework feature: periodic DB backup (must not be
  deleted).
- `_worker_clean_db.py` — framework feature: periodic old-record cleanup (must
  not be deleted).

## Creating a new worker

1. **Start from `workers/_template_worker.py`** — copy and rename
   (e.g. `worker_my_task.py`).
2. Set `worker_cycle_time_s`, `worker_name`, `worker_timeout_s` in
   `@register_worker(...)`. Optionally add `cold_start_delay_s=N`
   (see "Cold start delay" below).
3. Add `@register_worker_prerequisite([...])` if preparation is needed.
4. Implement `work()` (return `0` on success, `1` on failure); respect
   `self.should_exit()`.
5. Run standalone for development: `python -m workers.worker_my_task`.

### Cold start delay

`@register_worker(...)` accepts an optional `cold_start_delay_s=N`
(default `0`). When set to `N > 0`, the worker postpones its first start
(the first launch of its worker process) until `N` seconds have passed
since the relay started; the first start may happen later if the worker
only becomes eligible later. The delay applies only to the first start.
Existing worker templates do not set it, so nothing changes for them.

### Notifications: rate limit per event (START/END or events only)

Two templates, one rule set. The only difference between them is that
`workers/_template_worker_db_notify_start_end.py` has a `notification_START`
plus a `notification_END` per event, while
`workers/_template_worker_db_notify_events.py` has only the START.

Note: the example DB tables used by these workers (`my_items`,
`my_notification_start_end`, `my_notification_events`) are defined
(commented out) in `db/structure.py`; enable them to run a worker against a
real DB. Each template has its own notification table.

Events are **continuous**: an event (e.g. "HDD 1 is offline") is detected
again on every worker cycle for as long as the condition holds.

Rate limit (module constants `EVENTS_PER_INTERVAL` = 5 and
`INTERVAL_s` = 1 h, the same for all events):

- `EVENTS_PER_INTERVAL` must be an integer >= 1 (the worker fails with a
  clear error otherwise); `INTERVAL_s` and the worker cycle time can be
  anything, the rate limit only looks at the timestamps of the notifications
  already sent.
- A `notification_START` for an event is sent at most `EVENTS_PER_INTERVAL`
  times in any `INTERVAL_s` (sliding window), and not more often than that.
  While the event continues, a notification is sent on each worker cycle
  until the limit is reached, then the worker waits until the oldest of the
  last notifications is older than `INTERVAL_s`.
- Each event type (`event_key`, e.g. `hdd_1_offline`, `hdd_2_low_space`) has
  its **own** rate limit, independent of the others.
- **One notification per event key**: events are never combined in a single
  message, so each one keeps its own rate limit (and its own START/END).
- The rate limit is inferred from the notification table: one row per
  notification actually sent (columns `event_key`, `notification_event`, plus
  `notification_type` = `START`/`END` in the START/END template; the time is
  the automatic `TIMESTAMP` column). There is no other state. A notification
  blocked by the rate limit, or whose sending failed, is not stored.
- `max_history_s` of the notification table must stay larger than
  `INTERVAL_s`, or the cleanup worker deletes the rows the rate limit needs.

START/END template only:

- `notification_END` is sent immediately, with no rate limit, when an event
  is over and the newest notification of that event is a `notification_START`
  (a START was sent before). After the END nothing more is sent for it.
- Only START rows count for the rate limit.

Structure of both workers:

- `detect_events()` reads the DB and makes all the decisions (event
  detection, rate limit, START/END). It writes nothing and returns the
  notifications to send. Its USER SECTION is where the events are described;
  the GENERIC SECTION (rate limit, START/END) is not meant to be edited.
- `work()` sends the notifications returned and records each one in the DB
  right after it was sent. A failing notification is logged, does not stop
  the others and is retried in the next cycle.

Notifying only on state change is done by how the event is described in the
USER SECTION of `detect_events()` (events template: commented example in the
file). In the START/END template the events must stay level-based, otherwise a
false END is sent in the next cycle; see the module docstring for the
"one START per bad period" alternative.

## Creating a new service

Start from `workers/_template_service.py` (Waitress + Flask inside a worker).

## Running external console programs (.bat)

Start from `workers/_template_service_bat_runner.py`. A single service
supervises **all** the bats listed in its `BATS` dict: each runs in its own
hidden console, every output line is stored in the DB (keyed by bat name), it is
stopped with a real Ctrl-C (force-kill fallback), and the service exposes
`GET /bats` and `POST /bats/<name>/<start|stop|restart>` on a localhost port.
Per-bat `start_delay_s` (staggered cold starts) and `auto_restart_delay_s` put
the bat into state `scheduled` meanwhile: its status carries `next_start_at` /
`starts_in_s` and the dashboard shows a live countdown; Start begins it
immediately, Stop cancels the pending start.
`server/routes/_template_route_bat_runner.py` provides the web page with the
buttons. Adding a bat = adding an entry to `BATS` (pre-written bat: `bat_path`
only; generated bat: `bat_path` + `contents`). Do not copy the service per bat.
Activation steps are listed in the module docstring (worker + route decorators
and the DB tables in `db/structure.py`).

Console output reading: the bat stdout/stderr pipes are read with
`iter_pipe_lines()` — `stream.read1(4096)` plus a CR/LF splitter. Do **not**
use `stream.read(4096)`: on Windows a `BufferedReader.read(n)` blocks until n
bytes or EOF, so all output would appear only when the bat exits (e.g. on
Stop/Restart). Splitting on bare CR as well makes console progress bars that
rewrite the current line with `\r` (e.g. PoCX miner on each scan) display live;
plain `readline()` would hold those lines until the next `\n`/EOF. A leading
bare CR run (not followed by LF) is ignored rather than treated as an empty
line, because some programs prefix each record with `\r` to clear a progress
bar. Genuine empty lines still use CRLF/LF, so programs without CR progress
output are unaffected.

## Creating a new prerequisite

Start from `workers/_template_prerequsite.py`. Prerequisites are one-shot tasks
that run before a worker and are referenced by name; they are never registered
in `WORKERS`.

## Framework-provided workers (do not delete)

- `_worker_backup_db.py` — periodic SQLite backup to `db_backup_path`.
- `_worker_clean_db.py` — trims tables per `max_history_s` in `db/structure.py`.

## Conventions

- One module per worker/service/prerequisite.
- Use `WorkerBootstrap` for config and graceful shutdown.
- Log to `logs/<module>.log` via `configure_logger`.
- Read config from `configuration.json` (repo root).
- Do not delete the `_template_*` files or the framework `_worker_*` files.
- Modules prefixed with `_` are still imported by the loader.
