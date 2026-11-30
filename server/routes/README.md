# `server/routes/` — Flask Route Modules

This folder contains the **HTTP route definitions** of the application. Each
module here typically defines a `ROUTE_NAME`, a `ROUTE_PREFIX` and a `build()`
function that returns a Flask `Blueprint`. Routes are auto-discovered and
registered at startup.

## How routing is loaded

- `server/routes/_loader.py` walks this package (and subpackages) recursively and
  imports every `.py` module.
- Any module that calls `@register_route` on its `build()` function contributes a
  blueprint to `BLUEPRINTS`, which `server/app.py` registers on the Flask app.
- `@register_worker_prerequisite([...])` can tag a route so required background
  workers run (detached) before each request.
- Modules whose name starts with `_` are still imported, but do not print a
  "loaded" confirmation line.

## What goes here

- One module per logical route/feature (e.g. `route_users.py`,
  `route_dashboard.py`).
- Subpackages for grouping related routes (the loader recurses into them).
- Templates/scaffolds such as `_template_route.py` (keep them).
- `_template_route_render_table.py` — route example: DB query + plots + DataTableFull render.
- `_template_route_db_client.py` — route example: DB get/insert/delete behind JSON.
- `_template_route_bat_runner.py` — route example: HTML page listing every bat of
  `workers/_template_service_bat_runner.py` with Start / Stop (Ctrl-C) / Restart buttons, plus the
  live output tail and run history of the selected bat; proxies the service's control API and reads
  the output from the DB. Page: `server/templates/bat_runner/bat_runner.html`.

## What does NOT go here

- HTML/Jinja2 templates and icons → `server/templates/`
- Background workers / services → `workers/`
- Database models / migrations → `db/`
- Plain helper utilities → keep next to their consumer or in a shared utils
  module.

## Creating a new route

1. **Start from `server/routes/_template_route.py`** — copy it and rename
   (e.g. `route_my_feature.py`).
2. Set `ROUTE_NAME` and `ROUTE_PREFIX`.
3. Uncomment `@register_route` (and `@register_worker_prerequisite([...])` if
   workers are required).
4. Implement the view inside `build()` → `route_builder()`.

> Do not use `server/routes/_route_workers_history.py` as the first template; it
> is a framework-provided feature route (worker execution history dashboard) that
> must not be deleted, only used as a secondary example.

## Framework-provided routes

- `_route_workers_history.py` — worker execution history dashboard. Must not be
  deleted. Safe to read as an additional example of DB + plotting usage.

## Conventions

- Keep the `build()` / `Blueprint` pattern so the loader can register the route.
- Read config via `json.load(open('configuration.json'))` as shown in templates.
- Use `render_template(...)` for HTML; templates live in `server/templates/`.
- Avoid side effects at import time except where a feature route requires it
  (see `_route_workers_history.py` calling `load_all_workers()`).
