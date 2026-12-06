"""Template worker: fetch an API, parse and store in the DB (starter scaffold).

Companion to `_template_worker.py`. Shows an HTTP GET to an external API,
parsing of the JSON response and upsert-like storage (delete stale rows then
insert fresh ones) via the DB service. It is NOT active by default.

How to use:
1. Copy and rename (e.g. `worker_fetch_my_data.py`).
2. Set cycle time / name / timeout in `@register_worker(...)`.
3. Adapt URL, parsing and table schema.

See also: `_template_worker.py`, `_template_worker_config_http.py`,
`_template_worker_db_notify_start_end.py`, `_template_worker_db_notify_events.py`.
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

# @register_worker(worker_cycle_time_s=60 * 60,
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
            db_port = config['db_ops_port']

            # Example: iterate over a list of zones/locations from config
            for location in config.get('locations', []):
                api_url = (f"https://api.example.com/data"
                           f"?lat={location['latitude']}"
                           f"&lon={location['longitude']}")
                response = requests.get(api_url, timeout=30)
                response.raise_for_status()
                payload = response.json()

                # Parse the payload into a list of row dicts (example)
                rows = []
                for item in payload.get('data', []):
                    rows.append({
                        'timestamp': item['timestamp'],
                        'latitude': location['latitude'],
                        'longitude': location['longitude'],
                        'value': item['value'],
                    })

                with SqLiteDbWrapperServiceClient(port=db_port) as client:
                    # Remove stale rows for this location that are in the new range
                    if rows:
                        existing = client.get_records(table_name='my_data',
                                                      select_values=['ID'],
                                                      where_statement=(f"data_for_timestamp >= {rows[0]['timestamp']} "
                                                                       f"AND latitude == {location['latitude']} "
                                                                       f"AND longitude == {location['longitude']}"))
                        for (record_id,) in existing:
                            client.delete_record(table_name='my_data', record_ID=record_id)

                        self._log.info(f"{location['name']}: removed {len(existing)} stale rows.")

                    # Insert fresh rows
                    for row in rows:
                        client.insert_record(table_name='my_data',
                                             column_names=['data_for_timestamp',
                                                           'latitude',
                                                           'longitude',
                                                           'value'],
                                             column_values=[row['timestamp'],
                                                            row['latitude'],
                                                            row['longitude'],
                                                            row['value']])

                    self._log.info(f"{location['name']}: inserted {len(rows)} rows.")

            self._log.info('worker completed successfully')
            return 0
        except:
            self._log.error(f'worker failed:\n{format_exc(chain=False)}')
            return 1

if __name__ == '__main__':
    exit(Worker().work())
