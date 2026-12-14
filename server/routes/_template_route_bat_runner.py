"""Template route: dashboard + control for the bat-runner service (starter scaffold).

Companion to `workers/_template_service_bat_runner.py` (one service, several
bats). It is NOT active by default: `@register_route` is commented out.

Endpoints (prefix `/bat_runner`):
    GET  /                               -> HTML page: all bats with Start / Stop (Ctrl-C) / Restart
                                            buttons, plus the live output and runs of the selected bat
    GET  /status                         -> JSON status of all bats, proxied from the service control API
    POST /action/<bat_name>/<action>     -> start | stop | restart, proxied to the service control API
    GET  /output?bat=<name>&after_id=N   -> JSON output lines from the DB (newest `limit` lines with ID > N)
                                            optional: &run_id=<id> &limit=<n, max 2000>
    GET  /runs?bat=<name>                -> JSON run history from the DB

How to use:
1. Activate the service first (see its docstring), then uncomment `@register_route`.
2. Bats are added in the service's `BATS`; this route needs no change.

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
                                                  DB_TABLE_RUNS,
                                                  DB_TABLE_OUTPUT,
                                                  get_bat_settings)

ROUTE_NAME = 'bat_runner'
ROUTE_PREFIX = '/bat_runner'

CONTROL_URL = f'http://127.0.0.1:{CONTROL_PORT}'

# @register_route
def build():
    bp = Blueprint(ROUTE_NAME, __name__, url_prefix=ROUTE_PREFIX)

    bat_settings = get_bat_settings()

    def load_config():
        with open('configuration.json', 'r') as f:
            return json.load(f)

    def unknown_bat(bat_name):
        return jsonify({'ok': False, 'message': f'unknown bat {bat_name!r}'}), 404

    @bp.route("/", methods=["GET"])
    def route_builder():
        config = load_config()
        return render_template('bat_runner/bat_runner.html',
                               page_title=f"{config['framework_title']} -> bat runner",
                               bat_names=list(bat_settings),
                               status_url=url_for(f'{ROUTE_NAME}.status'),
                               action_url=url_for(f'{ROUTE_NAME}.action', bat_name='BAT', action='ACTION'),
                               output_url=url_for(f'{ROUTE_NAME}.output'),
                               runs_url=url_for(f'{ROUTE_NAME}.runs'))

    @bp.route("/status", methods=["GET"])
    def status():
        try:
            response = requests.get(f'{CONTROL_URL}/bats', timeout=3)
            response.raise_for_status()
            return jsonify(response.json())
        except requests.RequestException as e:
            return jsonify({'service_unreachable': True,
                            'error': str(e),
                            'bats': [{'name': name, 'state': 'service_unreachable',
                                      'next_start_at': None, 'starts_in_s': None, 'scheduled_reason': None}
                                     for name in bat_settings]})

    @bp.route("/action/<bat_name>/<action>", methods=["POST"])
    def action(bat_name, action):
        if bat_name not in bat_settings:
            return unknown_bat(bat_name)
        if action not in ('start', 'stop', 'restart'):
            return jsonify({'ok': False, 'message': f'unknown action {action}'}), 400
        try:
            # a stop may take up to stop_grace_s (+ the forced kill)
            response = requests.post(f'{CONTROL_URL}/bats/{bat_name}/{action}',
                                     timeout=bat_settings[bat_name]['stop_grace_s'] + 30)
            return jsonify(response.json()), response.status_code
        except requests.RequestException as e:
            return jsonify({'ok': False, 'message': f'service unreachable: {e}'}), 503

    @bp.route("/output", methods=["GET"])
    def output():
        bat_name = request.args.get('bat', '')
        if bat_name not in bat_settings:
            return unknown_bat(bat_name)
        after_id = request.args.get('after_id', 0, type=int)
        limit = min(request.args.get('limit', 500, type=int), 2000)
        run_id = request.args.get('run_id', '')

        where_statement = f"bat_name == '{bat_name}' AND ID > {after_id}"
        if run_id:
            if not run_id.isalnum():
                return jsonify({'ok': False, 'message': 'invalid run_id'}), 400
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
        bat_name = request.args.get('bat', '')
        if bat_name not in bat_settings:
            return unknown_bat(bat_name)
        limit = min(request.args.get('limit', 20, type=int), 500)
        columns = ['run_id', 'bat_path', 'start_timestamp', 'end_timestamp', 'return_code', 'stop_reason']
        with SqLiteDbWrapperServiceClient(port=load_config()['db_ops_port']) as client:
            records = client.get_records(table_name=DB_TABLE_RUNS,
                                         select_values=columns,
                                         where_statement=f"bat_name == '{bat_name}'",
                                         order='DESC',
                                         limit=limit)
        return jsonify([dict(zip(columns, record)) for record in records])

    return bp
