"""Template worker: DB read/write + state-change notification (starter scaffold).

Companion to `_template_worker.py`. Shows a worker that queries the DB service,
detects a state change, rate-limits notifications and posts to an ntfy-style
endpoint. It is NOT active by default.

How to use:
1. Copy and rename (e.g. `worker_notify_my_state.py`).
2. Set cycle time / name / timeout in `@register_worker(...)`.
3. Adapt table names, state logic and notification endpoint.

See also: `_template_worker.py`, `_template_worker_config_http.py`,
`_template_worker_api_ingest.py`.
"""

import os
import requests
from ._loader import register_worker
from ._loader import register_worker_prerequisite
from ._bootstrap import WorkerBootstrap
from logging import getLogger
from ag95 import (configure_logger,
                  SqLiteDbWrapperServiceClient)
from traceback import format_exc
from datetime import datetime

# Tunable constants for the example
CONSIDER_OFFLINE_IN_S = 60 * 5
TIME_BETWEEN_NOTIFICATIONS_S = 60 * 30
STARTUP_GRACE_PERIOD_S = 60 * 20
NTFY_ENDPOINT = 'https://ntfy.sh/my_topic'

# @register_worker(worker_cycle_time_s=10 * 60,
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
            now_timestamp = datetime.now().timestamp()

            with SqLiteDbWrapperServiceClient(port=config['db_ops_port']) as client:
                # Rate-limit: skip if a notification was sent too recently
                last_notification = client.get_records(table_name='my_notifications',
                                                       select_values=['notification_timestamp',
                                                                      'notification_state'],
                                                       order='DESC',
                                                       limit=1)
                if last_notification:
                    last_ts = last_notification[0][0]
                    last_state = last_notification[0][1]
                    if now_timestamp - last_ts < TIME_BETWEEN_NOTIFICATIONS_S:
                        self._log.info('Last notification was too recent, skipping.')
                        return 0
                else:
                    last_state = ''

                # Example state computation
                items = client.get_records(table_name='my_items',
                                           select_values=['name', 'value'])
                offline_items = [name for name, value in items if value is None]

                if offline_items:
                    current_state = 'bad:' + ','.join(sorted(offline_items))
                else:
                    current_state = 'ok'

                # First run: record initial state without notifying
                if not last_state:
                    self._log.info(f'First run, storing initial state: {current_state}.')
                    client.insert_record(table_name='my_notifications',
                                         column_names=['notification_timestamp',
                                                       'notification_state'],
                                         column_values=[now_timestamp, current_state])
                    return 0

                # Notify only on state change
                if current_state != last_state:
                    subject = ('ALERT: state changed' if offline_items
                               else 'RECOVERED: state restored')
                    message = f'State changed from {last_state} to {current_state}.'

                    self._log.warning(f'State change: {last_state} -> {current_state}. Notifying...')
                    requests.post(NTFY_ENDPOINT,
                                  data=f'{subject}\n{message}'.encode(encoding='utf-8'),
                                  timeout=10).raise_for_status()

                    client.insert_record(table_name='my_notifications',
                                         column_names=['notification_timestamp',
                                                       'notification_state'],
                                         column_values=[now_timestamp, current_state])
                    self._log.info('Notification sent successfully.')
                else:
                    self._log.info(f'State unchanged: {current_state}.')

            return 0
        except:
            self._log.error(f'worker failed:\n{format_exc(chain=False)}')
            return 1

if __name__ == '__main__':
    exit(Worker().work())
