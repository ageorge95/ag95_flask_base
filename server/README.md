# `server/` — Flask Application Package

This folder is the **Flask application package**. It wires together the HTTP
layer (routes), the template/resource folder, and the WSGI server entrypoint.

## Contents

- `app.py` — `Server` class. Creates the Flask app (`static_folder=None`),
  exports bundled HTML templates from `ag95` into `server/templates/`, loads and
  registers all route blueprints, defines the root index route, and serves via
  `waitress`.
- `routes/` — route modules (see `routes/README.md`).
- `templates/` — Jinja2/HTML templates and supporting resources (see
  `templates/README.md`).
- `__init__.py` — package marker.

## How it starts

`START.py` (repo root) constructs `Server()` and calls `serve()`. During
construction:

1. `export_html_templates(...)` copies bundled templates (e.g.
   `DataTableFull_template.html`) into `server/templates/`.
2. `load_all_blueprints()` imports every module under `server/routes/` and
   collects registered blueprints.
3. Each collected blueprint is registered on the Flask app.

## Conventions

- Add new HTTP endpoints as modules in `server/routes/` (start from
  `_template_route.py`), not by editing `app.py`.
- Put templates/resources in `server/templates/`, not next to route modules.
- Keep `static_folder=None`; if you need static assets, configure a static
  folder explicitly in `app.py`.
- Do not remove `routes/` or `templates/` subfolder READMEs; they guide users
  and AI agents.

## Notes for AI agents

- The root index route (`/`) auto-lists all registered routes; useful for
  verifying a new route was loaded.
- Route modules prefixed with `_` are still imported by the loader.
- `configuration.json` (repo root) is read by routes at request time.
