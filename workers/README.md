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
  state-change notifications (the `notification_START` / `notification_END`
  variant).
- `_template_worker_db_notify_events.py` — worker example: DB read/write +
  event notifications (an event can repeat on every cycle; the staggered
  delays throttle the notifications).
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

### Notification START/END and staggered delays

`workers/_template_worker_db_notify_start_end.py` implements the notification
principle:

Note: the example DB tables used by these workers (`my_items`,
`my_notification_start_end`, `my_notification_events`) are defined
(commented out) in `db/structure.py`; enable them to run a worker against a
real DB. Each template has its own notification table.

- `notification_START`: the start of something to be notified of, like a
  low temperature, or an offline device.
- `notification_END`: the recovery of that notification, where everything
  is back to normal.

Rules:

- A `notification_END` can be sent with 0 delay (immediately) once a
  `notification_START` was sent for the current bad period.
- After a `notification_START` is sent, another `notification_START`
  cannot be sent until the delay conditions are met. The delay sequence is
  `[30 min, 1 h, 2 h, 4 h, 6 h, then 6 h repeated]`.
- A new `notification_START` that happens within the grace period
  (`GRACE_TIME_S` = 15 min) after the current delay window is allowed
  and advances the delay sequence to the next step; a new
  `notification_START` that happens later resets the sequence to 30 min.
- The delay state (timestamp of the last `notification_START` and the
  current delay index) is stored in the `my_notification_start_end` table
  (columns `notification_start_ts` and `notification_delay_idx`), so it
  survives framework restarts.
- Only `ok` ↔ `bad` transitions start/end a notification: a change
  inside a bad period (e.g. another device goes offline while one is
  already offline) does not trigger a new `notification_START`. A bad
  period whose `notification_START` was blocked (not sent) and is then
  followed by recovery is dropped silently.

### Notification events only (repeating events)

`workers/_template_worker_db_notify_events.py` implements the events-only
variant: an event is anything worth notifying about and it does not have to
change between cycles. There is no `notification_START` / `notification_END`
pairing and no state memory: every cycle in which the event is detected is a
new notification event, so an endlessly repeating event keeps producing
notifications. The staggered delay is what throttles them: after a
notification is sent, another notification cannot be sent until the delay
conditions are met (the delay sequence is
`[30 min, 1 h, 2 h, 4 h, 6 h, then 6 h repeated]`; a new notification
within the grace period after the current delay window elapsed advances
the sequence to the next step, later ones reset it). The first
notification is sent immediately. The delay state is stored in the
`my_notification_events` table (columns `notification_timestamp` and
`notification_delay_idx`).

## Creating a new service

Start from `workers/_template_service.py` (Waitress + Flask inside a worker).

## Running external console programs (.bat)

Start from `workers/_template_service_bat_runner.py`. A single service
supervises **all** the bats listed in its `BATS` dict: each runs in its own
hidden console, every output line is stored in the DB (keyed by bat name), it is
stopped with a real Ctrl-C (force-kill fallback), and the service exposes
`GET /bats` and `POST /bats/<name>/<start|stop|restart>` on a localhost port.
`server/routes/_template_route_bat_runner.py` provides the web page with the
buttons. Adding a bat = adding an entry to `BATS` (pre-written bat: `bat_path`
only; generated bat: `bat_path` + `contents`). Do not copy the service per bat.
Activation steps are listed in the module docstring (worker + route decorators
and the DB tables in `db/structure.py`).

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
