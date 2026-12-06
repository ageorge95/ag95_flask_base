"""Template worker (starter scaffold).

This module is the **canonical template** for creating new background workers. It
is NOT active by default: the `@register_worker` (and optional
`@register_worker_prerequisite`) decorators are commented out.

How to use:
1. Copy this file and rename it (e.g. `worker_my_task.py`).
2. Set the worker cycle time, name and timeout in `@register_worker(...)`.
3. Add `@register_worker_prerequisite([...])` if preparation tasks are needed.
4. Implement the `work()` method (return 0 on success, 1 on failure).
5. Run standalone for development: `python -m workers._template_worker`

Conventions:
- Workers live in `workers/` and are auto-loaded by `workers/_loader.py`.
- Use `WorkerBootstrap` for lifecycle, logging and graceful exit handling.
- Read config via `self.config` (provided by `WorkerBootstrap`).

AI agents / users: always start new workers from this file. Keep it as a
reference and do not delete it.

See also: `_template_worker_config_http.py`, `_template_worker_db_notify_start_end.py`,
`_template_worker_db_notify_events.py`, `_template_worker_api_ingest.py`.
"""

import os
import time
from ._loader import register_worker, register_worker_prerequisite
from ._bootstrap import WorkerBootstrap
from logging import getLogger
from ag95 import configure_logger
from traceback import format_exc

# @register_worker(worker_cycle_time_s=5,
#                  worker_name=os.path.basename(__file__).replace('.py', ''),
#                  worker_timeout_s=30 * 60) # 30 minutes timeout
# @register_worker_prerequisite(['_template_prerequsite'])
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
            # simulate a loop with an example of a graceful exit
            for _ in range(5):
                exit_now = self.should_exit()
                self._log.info(f'I did something {_}, should I exit now ? {exit_now}')
                if exit_now:
                    break
                time.sleep(1)

            self._log.info('worker completed successfully')
            return 0
        except:
            self._log.error(f'worker failed:\n{format_exc(chain=False)}')
            return 1

if __name__ == '__main__':
    exit(Worker().work())