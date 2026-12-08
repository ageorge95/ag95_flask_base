"""Template worker: DB read/write + state-change notification (START -> END).

Companion to `_template_worker.py`. Shows a worker that queries the DB service,
detects a state change, applies a staggered delay to notification_START events
and posts to an ntfy-style endpoint. It is NOT active by default.

Notification principle:
- notification_START: the start of something to be notified of, like a low
  temperature, or an offline device.
- notification_END: the recovery of that notification, where everything is
  back to normal.
- A notification_END can be sent with 0 delay (immediately) once a
  notification_START was sent for the current bad period.
- After a notification_START is sent, another notification_START cannot be
  sent until the delay conditions are met. The delay sequence is
  [30 min, 1 h, 2 h, 4 h, 6 h, then 6 h repeated]. A new notification_START
  that happens within the grace period (GRACE_TIME_S) after the current
  delay window is allowed and advances the sequence to the next step; a
  new notification_START that happens later resets the sequence to 30 min.

The delay state (timestamp of the last notification_START and the current
delay index) is kept in the `my_notification_start_end` DB table, so it survives
restarts of the framework.

This is the START -> END variant. For a variant that notifies on events
that may repeat on every cycle (no START/END pairing, no state memory), see
`_template_worker_db_notify_events.py`.

How to use:
1. Copy and rename (e.g. `worker_notify_my_state.py`).
2. Set cycle time / name / timeout in `@register_worker(...)`.
3. Adapt table names, state logic and notification endpoint.

See also: `_template_worker.py`, `_template_worker_db_notify_events.py`,
`_template_worker_config_http.py`, `_template_worker_api_ingest.py`.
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
NTFY_ENDPOINT = 'https://ntfy.sh/my_topic'

# Staggered delay sequence for notification_START events (seconds):
# 30 min, 1 h, 2 h, 4 h, 6 h, then 6 h repeated.
NOTIFICATION_DELAY_SEQUENCE_S = [30 * 60,
                                 60 * 60,
                                 2 * 60 * 60,
                                 4 * 60 * 60,
                                 6 * 60 * 60]
# Grace period (seconds) after the current delay window has elapsed.
# A new notification_START that happens within this window is allowed
# and advances the delay sequence to the next step; a new
# notification_START that happens later resets the sequence to 30 min.
GRACE_TIME_S = 15 * 60


def _advance_delay_index(delay_idx):
    """Return the next index in the delay sequence (it repeats 6 h after 6 h)."""
    if delay_idx < len(NOTIFICATION_DELAY_SEQUENCE_S) - 1:
        return delay_idx + 1
    return delay_idx


def _notification_start_allowed(last_start_ts, delay_idx, now_ts):
    """Return True if a new notification_START may be sent at now_ts.

    A new notification_START is blocked while now_ts is before
    last_start_ts + the current delay in the sequence.
    """
    if last_start_ts is None:
        # no notification_START was ever sent: immediately allowed
        return True
    required_ts = last_start_ts + NOTIFICATION_DELAY_SEQUENCE_S[delay_idx]
    return now_ts >= required_ts


def _delay_index_after_start(last_start_ts, delay_idx, now_ts):
    """Return the delay index to use after a notification_START sent at now_ts.

    If the new notification_START happened within the grace period
    (RECOVERY_TIME_S) after the current delay window elapsed, the delay
    sequence advances to the next step; otherwise it resets to the
    first step (30 min).
    """
    if last_start_ts is None:
        return 0
    required_ts = last_start_ts + NOTIFICATION_DELAY_SEQUENCE_S[delay_idx]
    if now_ts < required_ts + GRACE_TIME_S:
        return _advance_delay_index(delay_idx)
    return 0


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
                # get the last notification record (if any)
                last_notification = client.get_records(table_name='my_notification_start_end',
                                                       select_values=['notification_timestamp',
                                                                      'notification_event',
                                                                      'notification_start_ts',
                                                                      'notification_delay_idx'],
                                                       order='DESC',
                                                       limit=1)
                if last_notification:
                    last_state = last_notification[0][1]
                    last_start_ts = last_notification[0][2]
                    last_delay_idx = last_notification[0][3]
                    if last_delay_idx is None:
                        last_delay_idx = 0
                else:
                    last_state = None
                    last_start_ts = None
                    last_delay_idx = 0

                # Example state computation
                items = client.get_records(table_name='my_items',
                                           select_values=['name', 'value'])
                offline_items = [name for name, value in items if value is None]

                if offline_items:
                    current_state = 'bad:' + ','.join(sorted(offline_items))
                else:
                    current_state = 'ok'

                # First run: record initial state without notifying
                if last_state is None:
                    self._log.info(f'First run, storing initial state: {current_state}.')
                    client.insert_record(table_name='my_notification_start_end',
                                         column_names=['notification_timestamp',
                                                       'notification_event',
                                                       'notification_start_ts',
                                                       'notification_delay_idx'],
                                         column_values=[now_timestamp,
                                                        current_state,
                                                        None,
                                                        0])
                    return 0

                # Only ok <-> bad transitions matter: a change inside the bad
                # period (e.g. another item goes offline) is not a new
                # notification_START.
                if current_state.startswith('bad') == last_state.startswith('bad'):
                    self._log.info(f'State unchanged: {current_state}.')
                    return 0

                if current_state.startswith('bad'):
                    # Transition ok -> bad: a notification_START is needed.
                    # It is subject to the staggered delay: after a
                    # notification_START is sent, another notification_START
                    # cannot be sent until the current delay has elapsed.
                    if not _notification_start_allowed(last_start_ts,
                                                        last_delay_idx,
                                                        now_timestamp):
                        self._log.info(f'Notification_START for state {current_state} '
                                        f'is blocked by the delay rules.')
                        return 0

                    # the new notification_START is allowed: compute the
                    # delay index to use after it
                    new_delay_idx = _delay_index_after_start(last_start_ts,
                                                              last_delay_idx,
                                                              now_timestamp)

                    subject = 'ALERT: state changed'
                    message = f'State changed from {last_state} to {current_state}.'

                    self._log.warning(f'State change: {last_state} -> {current_state}. Notifying...')
                    requests.post(NTFY_ENDPOINT,
                                  data=f'{subject}\n{message}'.encode(encoding='utf-8'),
                                  timeout=10).raise_for_status()

                    client.insert_record(table_name='my_notification_start_end',
                                         column_names=['notification_timestamp',
                                                       'notification_event',
                                                       'notification_start_ts',
                                                       'notification_delay_idx'],
                                         column_values=[now_timestamp,
                                                        current_state,
                                                        now_timestamp,
                                                        new_delay_idx])
                    self._log.info('Notification sent successfully.')
                else:
                    # Transition bad -> ok: a notification_END (recovery)
                    # is needed. It can be sent at any time, with 0 delay,
                    # as long as a notification_START was sent prior.
                    if last_start_ts is None:
                        # no notification_START was ever sent for this bad
                        # period: the bad period is dropped
                        self._log.info(f'State changed from {last_state} to {current_state} '
                                        f'without any notification_START. Dropping.')
                        return 0

                    subject = 'RECOVERED: state restored'
                    message = f'State changed from {last_state} to {current_state}.'

                    self._log.info(f'State recovered: {last_state} -> {current_state}. Notifying...')
                    requests.post(NTFY_ENDPOINT,
                                  data=f'{subject}\n{message}'.encode(encoding='utf-8'),
                                  timeout=10).raise_for_status()

                    # keep the delay state (last notification_START and
                    # the current delay index) unchanged
                    client.insert_record(table_name='my_notification_start_end',
                                         column_names=['notification_timestamp',
                                                       'notification_event',
                                                       'notification_start_ts',
                                                       'notification_delay_idx'],
                                         column_values=[now_timestamp,
                                                        current_state,
                                                        last_start_ts,
                                                        last_delay_idx])
                    self._log.info('Notification sent successfully.')

            return 0
        except:
            self._log.error(f'worker failed:\n{format_exc(chain=False)}')
            return 1

if __name__ == '__main__':
    exit(Worker().work())
