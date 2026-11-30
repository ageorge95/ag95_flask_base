# `server/templates/` — Template & Resource Folder

This folder is the **standardized location for template files and small reusable
resources** used by the Flask application. Anything that is a *template* (rendered
or copied) or a *supporting asset* for templates belongs here.

## What goes here

- **Jinja2 / HTML templates** (`.html`, `.jinja`, `.j2`) rendered by Flask via
  `render_template(...)`. Flask's default template loader already points at this
  directory, so `render_template("index.html")` resolves to
  `server/templates/index.html`.
- **Code-generation templates** such as `.cs`, `.py`, `.sql`, `.txt` templates
  used by generators or scaffolding scripts.
- **Partials / includes** (e.g. `_header.html`, `_footer.html`) shared across
  pages.
- **Icons and small image assets** referenced by templates (e.g. favicons,
  inline SVGs, logo files).
- **Any other reusable resource** that is conceptually a "template" rather than
  application code or database logic.

## What does NOT go here

- Python modules / route definitions → `server/routes/`
- Background workers / services → `workers/`
- Database models / migrations → `db/`
- Large or many static assets → consider a dedicated `static/` folder (note:
  `static_folder=None` is set in `server/app.py`, so add one if needed).

## Auto-populated files (do not clobber)

On startup, `server/app.py` calls `ag95.export_html_templates(...)` which copies
bundled HTML templates from the `ag95` package into this folder (currently
`DataTableFull_template.html`). These files are **overwritten on every startup**,
so:

- Do not hand-edit exported templates expecting changes to persist.
- Avoid naming your own templates the same as an exported one, or your version
  will be replaced at the next launch.
- `.gitignore` excludes `/server/templates/*.html` (the exported files), so put
  your own `.html` templates in a **subfolder** (e.g. `bat_runner/bat_runner.html`,
  used by `server/routes/_template_route_bat_runner.py`) to keep them tracked.

## Conventions

- Keep `__init__.py` present (it marks the folder and keeps tooling happy).
- Use lowercase, descriptive filenames; prefix partials/includes with `_`.
- Group related templates in subfolders when the set grows (Flask resolves
  nested paths, e.g. `render_template("admin/dashboard.html")`).
- Prefer referencing assets with relative paths inside templates or via
  `url_for('static', ...)` once a static folder is configured.

## Quick usage

```python
from flask import render_template

# renders server/templates/index.html
return render_template("index.html", title="Home")
```

```html
<!-- server/templates/index.html -->
{% extends "base.html" %}
{% block content %}
  <h1>{{ title }}</h1>
  {% include "_header.html" %}
{% endblock %}
```
