"""Template route: query/modify the DB service and return JSON (starter scaffold).

Companion to `_template_route.py`. Shows common `SqLiteDbWrapperServiceClient`
patterns (get_records, insert_record, delete_record) behind a JSON endpoint.
It is NOT active by default.

How to use:
1. Copy and rename (e.g. `route_my_data.py`).
2. Set `ROUTE_NAME` / `ROUTE_PREFIX`.
3. Uncomment `@register_route`.
4. Adapt table names, columns and filters.

See also: `_template_route.py`, `_template_route_render_table.py`.
"""

import json
import time
from flask import (Blueprint,
                   request,
                   jsonify)
from ._loader import register_route
from ag95 import SqLiteDbWrapperServiceClient

ROUTE_NAME = 'my_db_route'
ROUTE_PREFIX = '/my_db_route'

# @register_route
def build():
    bp = Blueprint(ROUTE_NAME, __name__, url_prefix=ROUTE_PREFIX)

    @bp.route("/", methods=["GET", "POST"])
    def route_builder():
        with open('configuration.json', 'r') as f:
            config = json.load(f)

        # merge query-string args and JSON body (if any)
        data = dict(request.args)
        if request.is_json:
            data.update(request.get_json(silent=True) or {})

        with SqLiteDbWrapperServiceClient(port=config['db_ops_port']) as client:
            # Read example
            records = client.get_records(table_name='my_table',
                                         select_values=['ID', 'TIMESTAMP', 'value'],
                                         where_statement="value > 0",
                                         order='DESC',
                                         limit=20)

            # Insert example (only when explicitly requested)
            if data.get('insert') == '1':
                client.insert_record(table_name='my_table',
                                     column_names=['TIMESTAMP', 'value'],
                                     column_values=[time.time(),
                                                    float(data.get('value', 0))])

            # Delete example (by record id)
            if data.get('delete_id'):
                client.delete_record(table_name='my_table',
                                     record_ID=int(data['delete_id']))

        return jsonify({'received': data,
                        'records': records})

    return bp
