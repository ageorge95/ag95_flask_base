import importlib
import json
import pkgutil
import time
from pathlib import Path
from flask import jsonify
from ag95 import SqLiteDbWrapperServiceClient
from workers import (WORKERS,
                     DO_NOT_RUN_ANY_WORKER_BOOL)

BLUEPRINTS = []

# How long a route waits for the main-process relay to run a requested worker
# before giving up with a 504.
WORKER_REQUEST_TIMEOUT_S = 30.0
# Polling interval (seconds) while waiting for the relay to run the worker.
WORKER_REQUEST_POLL_INTERVAL_S = 0.3

def register_worker_prerequisite(workers):
    """
    Decorator to tag a route build method with worker prerequisites.
    :param workers: A list of strings identifying the workers
     (e.g., [db_sync', 'cache_warmup'])
    """
    def decorator(f):
        # Attach the list to the function object itself
        f._worker_prerequisites = workers
        return f
    return decorator

def register_route(build_fn):
    """
    Decorator for a *function* that returns a Blueprint.
    The returned blueprint is added to BLUEPRINTS.
    """
    # 1. Execute the builder to get the blueprint
    bp = build_fn()

    # 2. Check if the builder has prerequisites attached
    @bp.before_request
    def check_prerequisites():
        required_workers = getattr(build_fn, '_worker_prerequisites', None)
        if required_workers and not DO_NOT_RUN_ANY_WORKER_BOOL:
            with open('configuration.json', 'r') as f:
                config = json.load(f)
            db_port = config['db_ops_port']

            with SqLiteDbWrapperServiceClient(port=db_port) as client:
                for required_worker in required_workers:
                    # make sure the worker exists before asking the relay to run it
                    registered = [w for w in WORKERS if w.worker_name == required_worker]
                    if not registered:
                        return jsonify({
                                'status': 'error',
                                'message': f'Worker not found.',
                                'missing_workers': required_workers,
                                'existing_workers': [_.worker_name for _ in WORKERS]
                            }), 503

                    # Worker execution is owned exclusively by the main-process
                    # relay: this (waitress) process only records the request and
                    # polls workers_status until the relay has run the worker
                    # after this request was made.
                    requested_at = time.time()
                    client.insert_record(table_name='worker_requests',
                                         column_names=['worker_name', 'requested_at'],
                                         column_values=[required_worker, requested_at])

                    deadline = time.time() + WORKER_REQUEST_TIMEOUT_S
                    while True:
                        records = client.get_records(
                            table_name='workers_status',
                            select_values=['exec_timestamp'],
                            where_statement=(f"worker_name == '{required_worker}' "
                                             f"AND exec_timestamp > {requested_at}"),
                            order='DESC',
                            limit=1)
                        if records:
                            # the relay ran this worker after our request: proceed
                            break
                        if time.time() >= deadline:
                            return jsonify({
                                'status': 'error',
                                'message': (f'Timed out waiting for the relay to execute '
                                            f'worker "{required_worker}".'),
                                'required_worker': required_worker,
                            }), 504
                        time.sleep(WORKER_REQUEST_POLL_INTERVAL_S)

    BLUEPRINTS.append(bp)
    return build_fn

def load_all_blueprints():
    """
    Dynamically import every .py in this package and all subpackages recursively.
    """
    package_name = __name__.rsplit(".", 1)[0]  # root package
    package_path = Path(__file__).parent

    def import_recursive(current_path, current_package):
        for _, name, is_pkg in pkgutil.iter_modules([str(current_path)]):
            full_name = f"{current_package}.{name}"

            if is_pkg:
                # Recursively import subpackage
                subpackage_path = current_path / name
                import_recursive(subpackage_path, full_name)
            else:
                # Import module
                try:
                    importlib.import_module(full_name)
                    if not name.startswith("_"):
                        print(f"✓ Loaded blueprints from: {full_name}")
                except Exception as e:
                    if not name.startswith("_"):
                        print(f"✗ Failed to import {full_name}: {e}")

    import_recursive(package_path, package_name)