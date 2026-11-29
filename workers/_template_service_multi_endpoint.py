"""Template service: multi-endpoint Waitress/Flask service (starter scaffold).

Companion to `_template_service.py`. Shows a long-running service with a
singleton backend, multiple HTTP endpoints, request argument parsing, a lock
for shared resources, and graceful shutdown. It is NOT active by default.

How to use:
1. Copy and rename (e.g. `service_my_backend.py`).
2. Set `SERVICE_PORT` and `LOCALHOST_ONLY`.
3. Implement `MyServiceBackend` with your business logic.
4. Uncomment `@register_worker(...)` to activate it.
5. Run standalone for development: `python -m workers._template_service_multi_endpoint`

See also: `_template_service.py`.
"""

import os
import threading
import time
from ._loader import register_worker
from ._bootstrap import WorkerBootstrap
from logging import getLogger
from ag95 import (configure_logger,
                  Singleton_without_cache)
from traceback import format_exc
from waitress import serve
from flask import (Flask,
                   request)

SERVICE_PORT = 8912
LOCALHOST_ONLY = True


def exit_file_watcher(log, exit_flag_func, action):
    while True:
        if exit_flag_func():
            log.info('Exit command detected.')
            action()
            break
        time.sleep(1)


class MyServiceBackend(metaclass=Singleton_without_cache):
    def __init__(self):
        self._log = getLogger(f'{os.path.basename(__file__)}.log')
        self._lock = threading.Lock()
        self._ready = False
        self._value = 0
        self._ready = True

    def get_value(self):
        with self._lock:
            if not self._ready:
                return {'status': 'not_ready'}
            return {'value': self._value}

    def set_value(self, value):
        with self._lock:
            if not self._ready:
                return {'status': 'not_ready'}
            self._value = value
            return {'status': 'ok', 'value': self._value}

    def shutdown(self):
        self._log.info('Shutting down backend...')
        self._ready = False


# @register_worker(worker_cycle_time_s=0,
#                  worker_name=os.path.basename(__file__).replace('.py', ''))
class Worker(WorkerBootstrap):
    def __init__(self):
        super().__init__()

        configure_logger(log_name=os.path.join('logs', f'{os.path.basename(__file__)}.log'),
                         backupCount=5,
                         log_level='INFO')
        self._log = getLogger(f'{os.path.basename(__file__)}.log')

    def work(self) -> int:
        try:
            self._log.info('Starting service ...')

            stop_event = threading.Event()

            def handle_shutdown():
                MyServiceBackend().shutdown()
                stop_event.set()

            MyServiceBackend()

            service = Flask(__name__)

            @service.route('/get_value')
            def get_value():
                return MyServiceBackend().get_value()

            @service.route('/set_value')
            def set_value():
                value = request.args.get('value', type=int)
                if value is None and request.is_json:
                    value = (request.get_json(silent=True) or {}).get('value')
                return MyServiceBackend().set_value(value)

            watcher = threading.Thread(
                target=exit_file_watcher,
                args=(self._log, self.should_exit, handle_shutdown),
                daemon=True
            )
            watcher.start()

            server_thread = threading.Thread(
                target=serve,
                kwargs={
                    'app': service,
                    'host': '127.0.0.1' if LOCALHOST_ONLY else '0.0.0.0',
                    'port': SERVICE_PORT,
                    'threads': 5
                },
                daemon=True
            )
            server_thread.start()

            while not stop_event.is_set():
                stop_event.wait(timeout=1.0)

            self._log.info('Service closed successfully')
            return 0
        except:
            self._log.error(f'Service failed:\n{format_exc(chain=False)}')
            return 1

if __name__ == '__main__':
    exit(Worker().work())
