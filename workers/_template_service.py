"""Template service worker (starter scaffold).

This module is a **template** for building a long-running background *service*
exposed over HTTP (Waitress + Flask) inside a worker process. It is NOT active by
default: the `@register_worker` decorator is commented out.

How to use:
1. Copy this file and rename it (e.g. `service_my_feature.py`).
2. Set `SERVICE_PORT` and `LOCALHOST_ONLY`.
3. Implement `MyServiceBackend` with your business logic.
4. Uncomment `@register_worker(...)` to activate it.
5. Run standalone for development: `python -m workers._template_service`

Conventions:
- Services live in `workers/` alongside regular workers.
- Use `WorkerBootstrap` + `register_worker` with `worker_cycle_time_s=0` for a
  long-running service.
- Keep the leading-underscore template file as a reference; do not delete it.

AI agents / users: treat this file as the canonical starting point for a new
service worker.

See also: `_template_service_multi_endpoint.py` (multiple endpoints, backend
shutdown, request parsing, locking); `_template_service_bat_runner.py`
(supervising external .bat/console programs: delayed starts in a `scheduled`
state with countdown status, Ctrl-C stop with force-kill fallback, control API
+ dashboard route).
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
from flask import Flask

SERVICE_PORT = 8911
LOCALHOST_ONLY = True

def exit_file_watcher(log, exit_flag_func, action):
    while True:
        if exit_flag_func():
            log.info(f"Exit command detected.")
            action()
            break
        time.sleep(1)

class MyServiceBackend(metaclass=Singleton_without_cache):
    def __init__(self):
        pass

    @staticmethod
    def do_something():
        return 'i did a thing'

# @register_worker(worker_cycle_time_s=0,
#                  worker_name=os.path.basename(__file__).replace('.py', ''))
class Worker(WorkerBootstrap):
    def __init__(self):
        super().__init__()

        # get a log instance
        configure_logger(log_name=os.path.join('logs', f'{os.path.basename(__file__)}.log'),
                         backupCount=5,
                         log_level='INFO')
        self._log = getLogger(f'{os.path.basename(__file__)}.log')

    def work(self) -> int:
        '''
        The work to execute each cycle
        Returns: an integer which signifies the success of the worker [0,1]
        1 is a bad response, meaning that the worker could not do its job
        0 is a good response, meaning that the worker accomplished its job
        '''
        try:
            self._log.info('Starting service ...')

            # Create an event to signal the main service thread to exit
            stop_event = threading.Event()

            def handle_shutdown():
                # Optional: notify the backend so it can release resources
                # try:
                #     MyServiceBackend().shutdown()
                # except Exception:
                #     pass
                stop_event.set()  # Signals the loop below to stop

            MyServiceBackend()

            service = Flask(__name__)

            @service.route('/get_some_backend_data')
            def get_some_backend_data():
                return MyServiceBackend().do_something()

            # start exit file watcher
            watcher = threading.Thread(
                target=exit_file_watcher,
                args=(self._log, self.should_exit, handle_shutdown),
                daemon=True
            )
            watcher.start()

            # Start Waitress in a DAEMON thread so it doesn't block the exit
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

            # Keep this thread alive until handle_shutdown is called
            while not stop_event.is_set():
                stop_event.wait(timeout=1.0)

            self._log.info('Service closed successfully')
            return 0
        except:
            self._log.error(f'Service failed:\n{format_exc(chain=False)}')
            return 1

if __name__ == '__main__':
    exit(Worker().work())