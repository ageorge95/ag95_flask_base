"""Template worker: DB read/write + event notification (events only).

Companion to `_template_worker_db_notify_start_end.py`. Shows a worker that
queries the DB service, detects events, applies a staggered delay to
notification events and posts to an ntfy-style endpoint. It is NOT active by
default.

Notification principle (events only):
- An event is anything the worker decides is worth notifying about. It is
  NOT a state transition, and it does NOT have to differ from the previous
  cycle: the same event may happen again on every worker cycle (e.g. "a
  device is still offline", "the temperature is still too low", "the API
  failed again"). Every cycle in which the event is detected is a new
  notification event.
- There is no START/END pairing and no state memory: the worker never
  compares the current situation with the previous one.
- Every detected event is notified immediately, unless the staggered delay
  blocks the notification (see below).

Staggered delay:
- After a notification is sent, another notification cannot be sent until
  the delay conditions are met. The delay sequence is
  [30 min, 1 h, 2 h, 4 h, 6 h, then 6 h repeated].
- A new notification event that happens within the grace period
  (GRACE_TIME_S) after the current delay window elapsed is allowed and
  advances the sequence to the next step; a new notification event that
  happens later resets the sequence to 30 min.
- This is what turns an endlessly repeating event into a bounded number of
  notifications: the first one is sent immediately, then the wait grows up
  to 6 h and stays there for as long as the event keeps happening. Once the
  event stops for longer than the current window plus the grace period, the
  next occurrence goes back to the 30 min step.

The delay state (timestamp of the last notification and the current delay
index) is kept in the `my_notification_events` DB table, so it survives restarts
of the framework.

How to use:
1. Copy and rename (e.g. `worker_notify_my_events.py`).
2. Set cycle time / name / timeout in `@register_worker(...)`.
3. Adapt table names, event detection and notification endpoint.

See also: `_template_worker_db_notify_start_end.py`, `_template_worker.py`,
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

# Staggered delay sequence for notification events (seconds):
# 30 min, 1 h, 2 h, 4 h, 6 h, then 6 h repeated.
NOTIFICATION_DELAY_SEQUENCE_S = [30 * 60,
                                 60 * 60,
                                 2 * 60 * 60,
                                 4 * 60 * 60,
                                 6 * 60 * 60]
# Grace period (seconds) after the current delay window has elapsed.
# A new notification event that happens within this window is allowed
# and advances the delay sequence to the next step; a new
# notification event that happens later resets the sequence to 30 min.
GRACE_TIME_S = 15 * 60


def _advance_delay_index(delay_idx):
    """Return the next index in the delay sequence (it repeats 6 h after 6 h)."""
    if delay_idx < len(NOTIFICATION_DELAY_SEQUENCE_S) - 1:
        return delay_idx + 1
    return delay_idx


def _event_allowed(last_notification_ts, delay_idx, now_ts):
    """Return True if a notification event may be sent at now_ts.

    A notification event is blocked while now_ts is before
    last_notification_ts + the current delay in the sequence.
    """
    if last_notification_ts is None:
        # no notification was ever sent: immediately allowed
        return True
    required_ts = last_notification_ts + NOTIFICATION_DELAY_SEQUENCE_S[delay_idx]
    return now_ts >= required_ts


def _delay_index_after_event(last_notification_ts, delay_idx, now_ts):
    """Return the delay index to use after a notification event sent at now_ts.

    If the new notification event happened within the grace period
    (GRACE_TIME_S) after the current delay window elapsed, the delay
    sequence advances to the next step; otherwise it resets to the
    first step (30 min).
    """
    if last_notification_ts is None:
        return 0
    required_ts = last_notification_ts + NOTIFICATION_DELAY_SEQUENCE_S[delay_idx]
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
                # get the last notification (if any): its timestamp is the
                # start of the current delay window
                last_notification = client.get_records(table_name='my_notification_events',
                                                       select_values=['notification_timestamp',
                                                                      'notification_delay_idx'],
                                                       order='DESC',
                                                       limit=1)
                if last_notification:
                    last_notification_ts, last_delay_idx = last_notification[0]
                    if last_delay_idx is None:
                        last_delay_idx = 0
                else:
                    last_notification_ts = None
                    last_delay_idx = 0

                # ----------------------------------------------------------
                # Event detection (adapt to your use case).
                #
                # An event is anything worth notifying about. It does not
                # have to differ from the previous cycle: here every item
                # whose value is None is reported again on every cycle, so
                # the same event keeps happening until the item is back.
                # Other examples: 'temperature below threshold', 'an API
                # returned an error', 'a new row appeared', 'a cron-style
                # reminder is due'.
                # ----------------------------------------------------------
                items = client.get_records(table_name='my_items',
                                           select_values=['name', 'value'])
                events = [f'item {name} is offline'
                          for name, value in items if value is None]

                if not events:
                    self._log.info('No event this cycle.')
                    return 0

                event_description = ', '.join(sorted(events))

                # An event happened: notify it, unless the staggered delay
                # blocks the notification. A blocked event is not stored:
                # the delay state always refers to the last notification
                # that was actually sent.
                if not _event_allowed(last_notification_ts,
                                       last_delay_idx,
                                       now_timestamp):
                    self._log.info(f'Event "{event_description}" is blocked '
                                    f'by the delay rules.')
                    return 0

                # the notification is allowed: compute the delay index to
                # use after it
                new_delay_idx = _delay_index_after_event(last_notification_ts,
                                                          last_delay_idx,
                                                          now_timestamp)

                subject = 'ALERT: event'
                message = event_description

                self._log.warning(f'Event: {event_description}. Notifying...')
                requests.post(NTFY_ENDPOINT,
                              data=f'{subject}\n{message}'.encode(encoding='utf-8'),
                              timeout=10).raise_for_status()

                # keep the delay state: this notification is the start of
                # the next delay window (notification_timestamp doubles as
                # the window start; notification_event holds the description
                # of the notified event)
                client.insert_record(table_name='my_notification_events',
                                     column_names=['notification_timestamp',
                                                   'notification_event',
                                                   'notification_delay_idx'],
                                     column_values=[now_timestamp,
                                                    event_description,
                                                    new_delay_idx])
                self._log.info('Notification sent successfully.')

            return 0
        except:
            self._log.error(f'worker failed:\n{format_exc(chain=False)}')
            return 1

if __name__ == '__main__':
    exit(Worker().work())
