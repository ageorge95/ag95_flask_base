"""Template worker: config-driven HTTP calls (starter scaffold).

Companion to `_template_worker.py`. Shows a worker that reloads config each
cycle, checks the computer role, iterates server addresses and makes HTTP
requests with timeouts. It is NOT active by default.

How to use:
1. Copy and rename (e.g. `worker_my_http_task.py`).
2. Set cycle time / name / timeout in `@register_worker(...)`.
3. Adapt config keys, endpoints and success criteria.

See also: `_template_worker.py`, `_template_worker_db_notify_start_end.py`,
`_template_worker_db_notify_events.py`, `_template_worker_api_ingest.py`.
"""

import os
import requests
from ._loader import register_worker
from ._loader import register_worker_prerequisite
from ._bootstrap import WorkerBootstrap
from logging import getLogger
from ag95 import configure_logger
from traceback import format_exc

# @register_worker(worker_cycle_time_s=60,
#                  worker_name=os.path.basename(__file__).replace('.py', ''),
#                  worker_timeout_s=30 * 60)
# @register_worker_prerequisite(['_template_prerequsite'])
class Worker(WorkerBootstrap):
    def __init__(self):
        super().__init__()

        configure_logger(log_name=os.path.join('logs', f'{os.path.basename(__file__)}.log'),
                         backupCount=5,
                         log_level='INFO')
        self._log = getLogger(f'{os.path.basename(__file__)}.log')

    def work(self) -> int:
        try:
            config = self.config.get(reload=True)

            computer_name = os.environ.get('COMPUTERNAME', '').lower()
            my_role = config.get('computers', {}).get(computer_name, {}).get('role')

            # Example: only run on clients, skip on the server
            if my_role == 'server':
                self._log.info('This computer is the server, skipping.')
                return 0

            endpoints = config.get('server_addresses', [])
            if not endpoints:
                self._log.error('No endpoints configured.')
                return 1

            success = False
            for endpoint in endpoints:
                url = f"{endpoint['url']}/my_endpoint?computer_name={computer_name}"
                try:
                    response = requests.get(url, timeout=10)
                    self._log.info(f"{endpoint['description']} @ {endpoint['url']} -> "
                                   f"{response.status_code}: {response.text.strip()}")
                    success = True
                    break
                except Exception:
                    self._log.warning(f"Failed to reach {endpoint['description']} @ {endpoint['url']}")

            if not success:
                self._log.error('All endpoints failed.')
                return 1

            return 0
        except:
            self._log.error(f'worker failed:\n{format_exc(chain=False)}')
            return 1

if __name__ == '__main__':
    exit(Worker().work())
