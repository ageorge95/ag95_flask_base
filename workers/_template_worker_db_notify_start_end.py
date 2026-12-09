"""Template worker: DB read/write + notification (START -> END).

Companion to `_template_worker_db_notify_events.py`. Shows a worker that
queries the DB service, detects events, rate-limits the START notifications
per event, sends an END notification when an event is over and posts to an
ntfy-style endpoint. It is NOT active by default.

The only difference from `_template_worker_db_notify_events.py` is that this
one has a START plus an END notification for each event, while the other has
only the START.

Notification principle:
- notification_START: the event is happening, for example "HDD 1 is offline"
  or "HDD 2 has low free space".
- Events are CONTINUOUS: while the event lasts (the HDD stays offline), a
  notification_START is a candidate on every worker cycle, subject to the rate
  limit below.
- notification_END: the event is over (everything is back to normal). It is
  sent immediately, with NO rate limit, and only if a notification_START was
  sent before for that event (the newest notification of the event is a
  START). After the END nothing else is sent for it, until the event
  happens again.

Rate limit for notification_START (EVENTS_PER_INTERVAL / INTERVAL_s):
- A notification_START for an event is sent at most EVENTS_PER_INTERVAL
  times in any INTERVAL_s (sliding window). With the defaults (5 / 1 h): while
  the event continues, a START is sent on each worker cycle until 5 were
  sent, then nothing is sent until the oldest of those 5 is older than 1 h,
  then one more is allowed, and so on.
- Each event type (`event_key`) has its OWN rate limit, independent of the
  others: HDD 1 being offline does not use up the notifications of HDD 2.
- There is no extra state to keep: the rate limit and the "is a START open"
  question are inferred from the rows of the `my_notification_start_end` DB
  table (one row per notification actually sent, START or END). A
  notification that is blocked by the rate limit, or whose sending failed, is
  not stored. So the state survives framework restarts.
- Only START rows count for the rate limit. END rows do not.
- Keep `max_history_s` of the notification table (db/structure.py) larger
  than INTERVAL_s, or the cleanup worker would delete the rows the rate limit
  needs.

ONE NOTIFICATION PER EVENT KEY (never combined):
- Each event key produces its own notifications, with its own rate limit and
  its own START/END pairing. Do not merge several events into one message:
  the rate limit and the END of each event could not be applied
  independently anymore. Two HDDs offline in the same cycle means two START
  notifications.

Structure of the worker:
- `detect_events()` does ALL the reading from the DB and ALL the decisions
  (event detection, rate limit, START/END). It does not write anything and
  returns the list of notifications to send.
- `work()` only sends what `detect_events()` returned and records each
  notification in the DB right after it was sent successfully. A failing
  notification is logged and does not stop the others: it is not recorded, so
  it is tried again in the next cycle (a failed END is retried because the
  newest row of the event is still a START).

Notifying only on state change (instead of on every cycle):
- In this template the events described in the USER SECTION of
  `detect_events()` MUST stay level-based: an event is "active" for as long
  as the condition holds (the HDD IS offline), not only on the cycle in which
  it changed. If the event were reported only on the cycle of the change, it
  would be gone in the next cycle while the HDD is still offline, and the
  worker would send a false END immediately.
- The START -> END pairing is already the state-change information: the START
  says the state became bad, the END says it is back to normal.
- If you really want ONE START per bad period (no repeated START while the
  event continues), do not change how the event is described: skip a new
  START while one is already open. A commented example is in the GENERIC
  SECTION of `detect_events()`.
- For notifications only on change without START/END pairing, use
  `_template_worker_db_notify_events.py`.

How to use:
1. Copy and rename (e.g. `worker_notify_my_state.py`).
2. Set cycle time / name / timeout in `@register_worker(...)`.
3. Set EVENTS_PER_INTERVAL / INTERVAL_s, adapt WATCHED_EVENTS, the table
   names, the USER SECTION of `detect_events()` and the notification endpoint.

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
NOTIFICATION_TABLE = 'my_notification_start_end'

# Rate limit for notification_START: a START for an event is sent at most
# EVENTS_PER_INTERVAL times in any INTERVAL_s. It applies to each event key
# separately. notification_END is never rate limited.
# EVENTS_PER_INTERVAL must be an integer >= 1: 0 would mean "never notify" and
# is not supported (the DB layer ignores limit=0, so the rate limit query would
# break). work() fails with a clear error if it is lower than 1.
# Any value is fine for INTERVAL_s and for the worker cycle time: the rate limit
# only looks at the timestamps of the notifications already sent.
EVENTS_PER_INTERVAL = 5
INTERVAL_s = 60 * 60

# Every event key the worker watches. Each one has its own rate limit and its
# own START/END pairing.
WATCHED_EVENTS = ['hdd_1_offline',
                  'hdd_1_low_space',
                  'hdd_2_offline',
                  'hdd_2_low_space']
LOW_SPACE_GB = 50.0


def _rate_limit_allows(client, event_key, now_ts):
    """Return True if a notification_START for event_key may be sent at now_ts.

    Looks at the last EVENTS_PER_INTERVAL notification_START rows sent for
    this event key. A new one is allowed if fewer than EVENTS_PER_INTERVAL
    were sent, or if the oldest of them is at least INTERVAL_s old (sliding
    window). notification_END rows are not counted.

    Note: where_statement is raw SQL, so event keys must not contain quotes.
    """
    rows = client.get_records(table_name=NOTIFICATION_TABLE,
                              select_values=['TIMESTAMP'],
                              where_statement=f"event_key = '{event_key}' "
                                              f"AND notification_type = 'START'",
                              order='DESC',
                              limit=EVENTS_PER_INTERVAL)
    if len(rows) < EVENTS_PER_INTERVAL:
        return True
    oldest_ts = rows[-1][0]
    return now_ts - oldest_ts >= INTERVAL_s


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

    def detect_events(self, client, now_ts) -> list:
        """Read the DB, detect the events and decide what must be notified.

        Read-only: it does not write anything. Returns a list of
        notifications to send, one dict per event key:
        {'event_key': ..., 'notification_type': 'START' or 'END',
         'subject': ..., 'message': ...}
        """
        # ==================================================================
        # USER SECTION: describe the events (adapt to your use case).
        #
        # Build `active_events`: {event_key: description} for every event
        # that is happening NOW, None for the ones that are not. Every key
        # in WATCHED_EVENTS must be handled: a key that is None is the one
        # that gets its END notification.
        #
        # The events must be LEVEL-based: active for as long as the
        # condition holds, on every cycle (see the module docstring).
        #
        # Example: two HDDs, each with two distinct events. The latest
        # reading of a HDD is its free space in GB, None if it is offline.
        # ==================================================================
        active_events = dict.fromkeys(WATCHED_EVENTS)

        for hdd in ('hdd_1', 'hdd_2'):
            latest = client.get_records(table_name='my_items',
                                        select_values=['value'],
                                        where_statement=f"name = '{hdd}'",
                                        order='DESC',
                                        limit=1)
            if not latest:
                # no reading yet: nothing to judge
                continue
            free_gb = latest[0][0]

            if free_gb is None:
                active_events[f'{hdd}_offline'] = f'{hdd} is offline'
            elif free_gb < LOW_SPACE_GB:
                active_events[f'{hdd}_low_space'] = f'{hdd} has only {free_gb} GB free'

        # ==================================================================
        # GENERIC SECTION: rate limit, START/END decision (usually not
        # edited).
        #
        # ONE NOTIFICATION PER EVENT KEY: every event gets its own
        # notification, rate limit and START/END pairing. Do not combine
        # events.
        # ==================================================================
        notifications = []
        for event_key, description in active_events.items():
            # newest notification of this event: a START means the event is
            # open (a START was sent and no END was sent after it)
            last_rows = client.get_records(table_name=NOTIFICATION_TABLE,
                                           select_values=['notification_type',
                                                          'notification_event'],
                                           where_statement=f"event_key = '{event_key}'",
                                           order='DESC',
                                           limit=1)
            start_is_open = bool(last_rows) and last_rows[0][0] == 'START'

            if description is not None:
                # The event is happening: a notification_START, subject to
                # the rate limit. It is repeated at every cycle while the
                # event continues, as far as the rate limit allows.
                #
                # Commented example, ONE START per bad period (no repeated
                # START while one is already open):
                # if start_is_open:
                #     continue
                if not _rate_limit_allows(client, event_key, now_ts):
                    self._log.info(f'START for {event_key} is blocked by the rate limit '
                                   f'({EVENTS_PER_INTERVAL} per {INTERVAL_s} s).')
                    continue
                notifications.append({'event_key': event_key,
                                      'notification_type': 'START',
                                      'subject': f'ALERT: {event_key}',
                                      'message': description})
            elif start_is_open:
                # The event is over and a START was sent before: a
                # notification_END, immediately, with no rate limit. If no
                # START was ever sent for it, there is nothing to end.
                notifications.append({'event_key': event_key,
                                      'notification_type': 'END',
                                      'subject': f'RECOVERED: {event_key}',
                                      'message': f'Back to normal. Was: {last_rows[0][1]}'})
        return notifications

    def work(self) -> int:
        try:
            # guard: EVENTS_PER_INTERVAL < 1 is a misconfiguration (see the
            # comment at the constant), fail loudly instead of notifying wrongly
            if EVENTS_PER_INTERVAL < 1:
                raise ValueError(f'EVENTS_PER_INTERVAL must be >= 1, got {EVENTS_PER_INTERVAL}')

            config = self.config.get(reload=True)
            now_ts = int(datetime.now().timestamp())

            with SqLiteDbWrapperServiceClient(port=config['db_ops_port']) as client:
                notifications = self.detect_events(client, now_ts)

                if not notifications:
                    self._log.info('No notification to send this cycle.')
                    return 0

                for notification in notifications:
                    event_key = notification['event_key']
                    notification_type = notification['notification_type']
                    # a failing notification must not stop the others: it is
                    # not recorded, so it is tried again in the next cycle
                    try:
                        self._log.warning(f'{notification_type} for {event_key}: '
                                          f'{notification["message"]}. Notifying...')
                        requests.post(NTFY_ENDPOINT,
                                      data=f'{notification["subject"]}\n{notification["message"]}'.encode(encoding='utf-8'),
                                      timeout=10).raise_for_status()

                        # one row per notification actually sent: the rate
                        # limit and the open/closed START are inferred from
                        # these rows
                        client.insert_record(table_name=NOTIFICATION_TABLE,
                                             column_names=['event_key',
                                                           'notification_type',
                                                           'notification_event'],
                                             column_values=[event_key,
                                                            notification_type,
                                                            notification['message']])
                        self._log.info(f'{notification_type} for {event_key} sent successfully.')
                    except Exception:
                        self._log.error(f'{notification_type} for {event_key} failed:\n{format_exc(chain=False)}')

            return 0
        except:
            self._log.error(f'worker failed:\n{format_exc(chain=False)}')
            return 1

if __name__ == '__main__':
    exit(Worker().work())
