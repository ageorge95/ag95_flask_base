# `workers/` — Background Workers & Services

This folder contains **background workers and long-running services** plus their
supporting infrastructure (loader, bootstrap, templates).

## How workers are loaded

- `workers/_loader.py` walks this package (and subpackages) recursively and
  imports every `.py` module.
- Modules decorated with `@register_worker(...)` add a `Worker` class to the
  global `WORKERS` list.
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
- `_template_worker_db_notify.py` — worker example: DB read/write + state-change notifications.
- `_template_worker_api_ingest.py` — worker example: fetch external API, parse, store in DB.
- `_template_service_multi_endpoint.py` — service example: multiple endpoints, backend, shutdown, locking.
- `_template_service_bat_runner.py` — service example: run a `.bat` (hidden console), store its
  stdout/stderr in the DB, start / stop (real Ctrl-C) / restart it over a localhost control API.
  Companions: `_template_prerequsite_write_bat.py`, `server/routes/_template_route_bat_runner.py`.
- `_template_prerequsite_write_bat.py` — prerequisite example: (re)writes the `.bat` at startup.
- `_worker_backup_db.py` — framework feature: periodic DB backup (must not be
  deleted).
- `_worker_clean_db.py` — framework feature: periodic old-record cleanup (must
  not be deleted).

## Creating a new worker

1. **Start from `workers/_template_worker.py`** — copy and rename
   (e.g. `worker_my_task.py`).
2. Set `worker_cycle_time_s`, `worker_name`, `worker_timeout_s` in
   `@register_worker(...)`.
3. Add `@register_worker_prerequisite([...])` if preparation is needed.
4. Implement `work()` (return `0` on success, `1` on failure); respect
   `self.should_exit()`.
5. Run standalone for development: `python -m workers.worker_my_task`.

## Creating a new service

Start from `workers/_template_service.py` (Waitress + Flask inside a worker).

## Running an external console program (.bat)

Start from `workers/_template_service_bat_runner.py`. It launches the `.bat` in
a hidden console, stores every output line in the DB, stops it with a real
Ctrl-C (force-kill fallback) and exposes `/status`, `/start`, `/stop`,
`/restart` on a localhost port. `server/routes/_template_route_bat_runner.py`
provides the web page with the buttons. Activation steps are listed in the
module docstring (worker + route decorators and the DB tables in
`db/structure.py`).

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
