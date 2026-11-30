"""Template route: dashboard + control for the bat-runner service (starter scaffold).

Companion to `workers/_template_service_bat_runner.py`. It is NOT active by
default: `@register_route` is commented out.

Endpoints (prefix `/bat_runner`):
    GET  /                    -> HTML page: status, Start / Stop (Ctrl-C) / Restart buttons, live output
    GET  /status              -> JSON status, proxied from the service control API
    POST /action/<action>     -> start | stop | restart, proxied to the service control API
    GET  /output?after_id=N   -> JSON output lines from the DB (newest `limit` lines with ID > N)
                                 optional: &run_id=<id> &limit=<n, max 2000>
    GET  /runs                -> JSON run history from the DB

How to use:
1. Activate the service first (see its docstring), then uncomment `@register_route`.
2. When copying, rename `ROUTE_NAME` / `ROUTE_PREFIX` and import the settings
   from your copy of the service module.

See also: `_template_route.py`, `_template_route_db_client.py`.
"""

import json
import requests
from flask import (Blueprint,
                   request,
                   jsonify,
                   render_template,
                   url_for)
from ._loader import register_route
from ag95 import SqLiteDbWrapperServiceClient
from workers._template_service_bat_runner import (CONTROL_PORT,
                                                  STOP_GRACE_S,
                                                  DB_TABLE_RUNS,
                                                  DB_TABLE_OUTPUT)

ROUTE_NAME = 'bat_runner'
ROUTE_PREFIX = '/bat_runner'

CONTROL_URL = f'http://127.0.0.1:{CONTROL_PORT}'

# @register_route
def build():
    bp = Blueprint(ROUTE_NAME, __name__, url_prefix=ROUTE_PREFIX)

    def load_config():
        with open('configuration.json', 'r') as f:
            return json.load(f)

    @bp.route("/", methods=["GET"])
    def route_builder():
        config = load_config()
        return render_template('bat_runner/bat_runner.html',
                               page_title=f"{config['framework_title']} -> bat runner",
                               status_url=url_for(f'{ROUTE_NAME}.status'),
                               action_url=url_for(f'{ROUTE_NAME}.action', action='ACTION'),
                               output_url=url_for(f'{ROUTE_NAME}.output'),
                               runs_url=url_for(f'{ROUTE_NAME}.runs'))

    @bp.route("/status", methods=["GET"])
    def status():
        try:
            response = requests.get(f'{CONTROL_URL}/status', timeout=3)
            response.raise_for_status()
            return jsonify(response.json())
        except requests.RequestException as e:
            return jsonify({'state': 'service_unreachable', 'last_error': str(e)})

    @bp.route("/action/<action>", methods=["POST"])
    def action(action):
        if action not in ('start', 'stop', 'restart'):
            return jsonify({'ok': False, 'message': f'unknown action {action}'}), 400
        try:
            # a stop may take up to STOP_GRACE_S (+ the forced kill)
            response = requests.post(f'{CONTROL_URL}/{action}', timeout=STOP_GRACE_S + 30)
            response.raise_for_status()
            return jsonify(response.json())
        except requests.RequestException as e:
            return jsonify({'ok': False, 'message': f'service unreachable: {e}'}), 503

    @bp.route("/output", methods=["GET"])
    def output():
        after_id = request.args.get('after_id', 0, type=int)
        limit = min(request.args.get('limit', 500, type=int), 2000)
        run_id = request.args.get('run_id', '')

        where_statement = f'ID > {after_id}'
        if run_id:
            if not run_id.isalnum():
                return jsonify({'error': 'invalid run_id'}), 400
            where_statement += f" AND run_id == '{run_id}'"

        with SqLiteDbWrapperServiceClient(port=load_config()['db_ops_port']) as client:
            records = client.get_records(table_name=DB_TABLE_OUTPUT,
                                         select_values=['ID', 'TIMESTAMP', 'run_id', 'stream', 'line'],
                                         where_statement=where_statement,
                                         order='DESC',
                                         limit=limit)

        # newest `limit` lines, returned oldest -> newest
        return jsonify([dict(zip(['id', 'timestamp', 'run_id', 'stream', 'line'], record))
                        for record in reversed(records)])

    @bp.route("/runs", methods=["GET"])
    def runs():
        limit = min(request.args.get('limit', 20, type=int), 500)
        with SqLiteDbWrapperServiceClient(port=load_config()['db_ops_port']) as client:
            records = client.get_records(table_name=DB_TABLE_RUNS,
                                         select_values=['run_id', 'bat_path', 'start_timestamp',
                                                        'end_timestamp', 'return_code', 'stop_reason'],
                                         order='DESC',
                                         limit=limit)
        return jsonify([dict(zip(['run_id', 'bat_path', 'start_timestamp',
                                  'end_timestamp', 'return_code', 'stop_reason'], record))
                        for record in records])

    return bp
