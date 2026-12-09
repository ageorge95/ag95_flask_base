from ag95 import SqLiteColumnDef

database_structure = [
    {'table_name': 'workers_status',
     'max_history_s': 2*24*60*60,
     'columns_def': [SqLiteColumnDef(column_name='worker_name',
                                     column_type='TEXT'),
                     SqLiteColumnDef(column_name='exec_timestamp',
                                     column_type='INTEGER'),
                     SqLiteColumnDef(column_name='exec_return_code',
                                     column_type='INTEGER'),
                     SqLiteColumnDef(column_name='exec_duration_s',
                                     column_type='INTEGER')]},
    {'table_name': 'worker_requests',
     'max_history_s': 1 * 24 * 60 * 60,
     'columns_def': [SqLiteColumnDef(column_name='worker_name',
                                     column_type='TEXT'),
                     SqLiteColumnDef(column_name='requested_at',
                                     column_type='REAL'),
                     SqLiteColumnDef(column_name='fulfilled_at',
                                     column_type='REAL')]}
]

# ===========================================================================
# EXAMPLE TABLES (commented out) — copy/adapt when you add a feature.
# Table names below match the placeholder names used in the template files
# (server/routes/_template_route_db_client.py, _template_route_render_table.py,
#  workers/_template_worker_db_notify_start_end.py,
#  workers/_template_worker_db_notify_events.py,
#  workers/_template_worker_api_ingest.py,
#  workers/_template_service_bat_runner.py).
# Column types commonly used: 'TEXT', 'INTEGER', 'REAL', 'JSON' (JSON text).
# ===========================================================================
# database_structure_example = [
#     # Used by _template_route_db_client.py / _template_route_render_table.py
#     {'table_name': 'my_table',
#      'max_history_s': 7 * 24 * 60 * 60,
#      'columns_def': [SqLiteColumnDef(column_name='TIMESTAMP',
#                                      column_type='INTEGER'),
#                      SqLiteColumnDef(column_name='value',
#                                      column_type='REAL')]},
#     # Used by _template_worker_db_notify_start_end.py and
#     # _template_worker_db_notify_events.py
#     # one row per reading, e.g. name='hdd_1', value=free GB (NULL = offline)
#     {'table_name': 'my_items',
#      'max_history_s': 7 * 24 * 60 * 60,
#      'columns_def': [SqLiteColumnDef(column_name='name',
#                                      column_type='TEXT'),
#                      SqLiteColumnDef(column_name='value',
#                                      column_type='REAL')]},
#     # Used by _template_worker_db_notify_start_end.py
#     # one row per notification actually sent (START or END); the auto
#     # TIMESTAMP column is the time of the notification.
#     # max_history_s MUST stay larger than the worker's INTERVAL_s, or the
#     # cleanup worker deletes the rows the rate limit is inferred from.
#     {'table_name': 'my_notification_start_end',
#      'max_history_s': 90 * 24 * 60 * 60,
#      'columns_def': [SqLiteColumnDef(column_name='event_key',
#                                      column_type='TEXT'),
#                      SqLiteColumnDef(column_name='notification_type',
#                                      column_type='TEXT'),
#                      SqLiteColumnDef(column_name='notification_event',
#                                      column_type='TEXT')]},
#     # Used by _template_worker_db_notify_events.py
#     # one row per notification actually sent; same max_history_s rule as above
#     {'table_name': 'my_notification_events',
#      'max_history_s': 90 * 24 * 60 * 60,
#      'columns_def': [SqLiteColumnDef(column_name='event_key',
#                                      column_type='TEXT'),
#                      SqLiteColumnDef(column_name='notification_event',
#                                      column_type='TEXT')]},
#     # Used by _template_worker_api_ingest.py
#     {'table_name': 'my_data',
#      'max_history_s': 5 * 365 * 24 * 60 * 60,
#      'columns_def': [SqLiteColumnDef(column_name='data_for_timestamp',
#                                      column_type='INTEGER'),
#                      SqLiteColumnDef(column_name='latitude',
#                                      column_type='INTEGER'),
#                      SqLiteColumnDef(column_name='longitude',
#                                      column_type='INTEGER'),
#                      SqLiteColumnDef(column_name='value',
#                                      column_type='REAL')]},
#     # Used by workers/_template_service_bat_runner.py / server/routes/_template_route_bat_runner.py
#     # one record per launch of a bat
#     {'table_name': 'bat_runner_runs',
#      'max_history_s': 30 * 24 * 60 * 60,
#      'columns_def': [SqLiteColumnDef(column_name='bat_name',
#                                      column_type='TEXT'),
#                      SqLiteColumnDef(column_name='run_id',
#                                      column_type='TEXT'),
#                      SqLiteColumnDef(column_name='bat_path',
#                                      column_type='TEXT'),
#                      SqLiteColumnDef(column_name='start_timestamp',
#                                      column_type='REAL'),
#                      SqLiteColumnDef(column_name='end_timestamp',
#                                      column_type='REAL'),
#                      SqLiteColumnDef(column_name='return_code',
#                                      column_type='INTEGER'),
#                      SqLiteColumnDef(column_name='stop_reason',
#                                      column_type='TEXT')]},
#     # one record per output line of a bat (stream = 'stdout' / 'stderr')
#     {'table_name': 'bat_runner_output',
#      'max_history_s': 5 * 24 * 60 * 60,
#      'columns_def': [SqLiteColumnDef(column_name='bat_name',
#                                      column_type='TEXT'),
#                      SqLiteColumnDef(column_name='run_id',
#                                      column_type='TEXT'),
#                      SqLiteColumnDef(column_name='stream',
#                                      column_type='TEXT'),
#                      SqLiteColumnDef(column_name='line',
#                                      column_type='TEXT')]}
# ]
