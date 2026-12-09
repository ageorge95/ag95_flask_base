"""Template worker: DB read/write + event notification (events only).

Companion to `_template_worker_db_notify_start_end.py`. Shows a worker that
queries the DB service, detects events, rate-limits the notifications per
event and posts to an ntfy-style endpoint. It is NOT active by default.

Notification principle (events only):
- An event is anything the worker decides is worth notifying about, for
  example "HDD 1 is offline" or "HDD 2 has low free space".
- Events are CONTINUOUS: the same event may be detected again on every worker
  cycle (a HDD that stays offline is an event on every cycle). The worker does
  not compare the current situation with the previous one. Every cycle in
  which an event is detected is a candidate notification.
- There is no START/END pairing. See `_template_worker_db_notify_start_end.py`
  for that variant.

Rate limit (EVENTS_PER_INTERVAL / INTERVAL_s):
- A notification for an event is sent at most EVENTS_PER_INTERVAL times in
  any INTERVAL_s (sliding window). With the defaults (5 / 1 h): while the
  event continues, a notification is sent on each worker cycle until 5 were
  sent, then nothing is sent until the oldest of those 5 is older than 1 h,
  then one more is allowed, and so on.
- Each event type (`event_key`) has its OWN rate limit, independent of the
  others: HDD 1 being offline does not use up the notifications of HDD 2.
- There is no extra state to keep: the rate limit is inferred from the rows
  of the `my_notification_events` DB table (one row per notification that was
  actually sent). A notification that is blocked by the rate limit, or whose
  sending failed, is not stored. So the state survives framework restarts.
- Keep `max_history_s` of the notification table (db/structure.py) larger
  than INTERVAL_s, or the cleanup worker would delete the rows the rate limit
  needs.

ONE NOTIFICATION PER EVENT KEY (never combined):
- Each event key produces its own notification, with its own rate limit. Do
  not merge several events into one message: the rate limit of each event
  could not be applied independently anymore. Two HDDs offline in the same
  cycle means two notifications.

Structure of the worker:
- `detect_events()` does ALL the reading from the DB and ALL the decisions
  (event detection + rate limit). It does not write anything and returns the
  list of notifications to send.
- `work()` only sends what `detect_events()` returned and records each
  notification in the DB right after it was sent successfully. A failing
  notification is logged and does not stop the others: it is not recorded, so
  it is tried again in the next cycle.

Notifying only on state change (instead of on every cycle):
- This is controlled ONLY by how events are described in the USER SECTION of
  `detect_events()`. The rate limit does not change. If an event is reported
  only on the cycle in which the state changed (e.g. "HDD 1 went offline"),
  and not while the state just stays the same, you get a notification only on
  state change. A commented example is in the USER SECTION.

How to use:
1. Copy and rename (e.g. `worker_notify_my_events.py`).
2. Set cycle time / name / timeout in `@register_worker(...)`.
3. Set EVENTS_PER_INTERVAL / INTERVAL_s, adapt WATCHED_EVENTS, the table
   names, the USER SECTION of `detect_events()` and the notification endpoint.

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
NOTIFICATION_TABLE = 'my_notification_events'

# Rate limit: a notification for an event is sent at most EVENTS_PER_INTERVAL
# times in any INTERVAL_s. It applies to each event key separately.
# EVENTS_PER_INTERVAL must be an integer >= 1: 0 would mean "never notify" and
# is not supported (the DB layer ignores limit=0, so the rate limit query would
# break). work() fails with a clear error if it is lower than 1.
# Any value is fine for INTERVAL_s and for the worker cycle time: the rate limit
# only looks at the timestamps of the notifications already sent.
EVENTS_PER_INTERVAL = 5
INTERVAL_s = 60 * 60

# Every event key the worker watches. Each one has its own rate limit.
WATCHED_EVENTS = ['hdd_1_offline',
                  'hdd_1_low_space',
                  'hdd_2_offline',
                  'hdd_2_low_space']
LOW_SPACE_GB = 50.0


def _rate_limit_allows(client, event_key, now_ts):
    """Return True if a notification for event_key may be sent at now_ts.

    Looks at the last EVENTS_PER_INTERVAL notifications sent for this event
    key. A new one is allowed if fewer than EVENTS_PER_INTERVAL were sent, or
    if the oldest of them is at least INTERVAL_s old (sliding window).

    Note: where_statement is raw SQL, so event keys must not contain quotes.
    """
    rows = client.get_records(table_name=NOTIFICATION_TABLE,
                              select_values=['TIMESTAMP'],
                              where_statement=f"event_key = '{event_key}'",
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
        {'event_key': ..., 'subject': ..., 'message': ...}
        """
        # ==================================================================
        # USER SECTION: describe the events (adapt to your use case).
        #
        # Build `active_events`: {event_key: description} for every event
        # that is happening NOW, None for the ones that are not. Every key
        # in WATCHED_EVENTS must be handled.
        #
        # Example: two HDDs, each with two distinct events. The latest
        # reading of a HDD is its free space in GB, None if it is offline.
        # The events are continuous: a HDD that stays offline is reported on
        # every cycle.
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

            # --------------------------------------------------------------
            # STATE-CHANGE-ONLY variant (commented example): report the
            # event only on the cycle in which the state changed, so a HDD
            # that stays offline is NOT reported again. Replace the offline
            # check above with a comparison of the latest two readings
            # (needs one new `my_items` row per cycle):
            #
            # last_two = client.get_records(table_name='my_items',
            #                               select_values=['value'],
            #                               where_statement=f"name = '{hdd}'",
            #                               order='DESC',
            #                               limit=2)
            # if len(last_two) == 2 and last_two[0][0] is None and last_two[1][0] is not None:
            #     active_events[f'{hdd}_offline'] = f'{hdd} went offline'
            #
            # Nothing else changes: the rate limit below still applies.
            # --------------------------------------------------------------

        # ==================================================================
        # GENERIC SECTION: rate limit and decision (usually not edited).
        #
        # ONE NOTIFICATION PER EVENT KEY: every event gets its own
        # notification and its own rate limit. Do not combine events.
        # ==================================================================
        notifications = []
        for event_key, description in active_events.items():
            if description is None:
                continue
            if not _rate_limit_allows(client, event_key, now_ts):
                self._log.info(f'Event {event_key} is blocked by the rate limit '
                               f'({EVENTS_PER_INTERVAL} per {INTERVAL_s} s).')
                continue
            notifications.append({'event_key': event_key,
                                  'subject': f'ALERT: {event_key}',
                                  'message': description})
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
                    # a failing notification must not stop the others: it is
                    # not recorded, so it is tried again in the next cycle
                    try:
                        self._log.warning(f'Event {event_key}: {notification["message"]}. Notifying...')
                        requests.post(NTFY_ENDPOINT,
                                      data=f'{notification["subject"]}\n{notification["message"]}'.encode(encoding='utf-8'),
                                      timeout=10).raise_for_status()

                        # one row per notification actually sent: the rate
                        # limit is inferred from these rows
                        client.insert_record(table_name=NOTIFICATION_TABLE,
                                             column_names=['event_key',
                                                           'notification_event'],
                                             column_values=[event_key,
                                                            notification['message']])
                        self._log.info(f'Notification for {event_key} sent successfully.')
                    except Exception:
                        self._log.error(f'Notification for {event_key} failed:\n{format_exc(chain=False)}')

            return 0
        except:
            self._log.error(f'worker failed:\n{format_exc(chain=False)}')
            return 1

if __name__ == '__main__':
    exit(Worker().work())
