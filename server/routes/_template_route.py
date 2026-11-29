"""Template route (starter scaffold).

This file is a **template/scaffold** for creating new Flask routes. It is NOT
active by default: the `@register_route` (and optional
`@register_worker_prerequisite`) decorators are commented out, so importing it
registers nothing.

How to use:
1. Copy this file and rename it (e.g. `route_my_feature.py`).
2. Set `ROUTE_NAME` and `ROUTE_PREFIX` to your route's name and URL prefix.
3. Uncomment `@register_route` (and `@register_worker_prerequisite([...])` if
   the route needs workers to run first).
4. Implement the view logic inside `route_builder()`.

Conventions:
- Each route module exposes `ROUTE_NAME`, `ROUTE_PREFIX` and a `build()`
  function returning a `Blueprint`.
- Routes are auto-discovered by `server/routes/_loader.py` (all `.py` files in
  this package and subpackages are imported).
- Files prefixed with `_` are still imported but do not print a "loaded"
  confirmation line.

AI agents / users: this is THE canonical starting point for any new route.
Always begin by copying/adapting this file. Keep it as a reference and do not
delete it.

See also: `_template_route_render_table.py`, `_template_route_db_client.py`.
"""

import json
from flask import (Blueprint,
                   request,
                   jsonify)
from ._loader import register_route
from ._loader import register_worker_prerequisite

ROUTE_NAME = 'my_route_name'
ROUTE_PREFIX = '/my_route_url_prefix'

# @register_route
# @register_worker_prerequisite(['_worker_template'])
def build():
    bp = Blueprint(ROUTE_NAME, __name__, url_prefix=ROUTE_PREFIX)

    @bp.route("/", methods=["GET", "POST"])
    def route_builder():
        with open('configuration.json', 'r') as f:
            config = json.load(f)

        # merge query-string args and JSON body (if any)
        data = dict(request.args)           # ?a=1&b=2 → {"a":"1","b":"2"}
        if request.is_json:
            data.update(request.get_json(silent=True) or {})
        return jsonify(['I received your call, here are the parameters that you have sent:', data])

    return bp