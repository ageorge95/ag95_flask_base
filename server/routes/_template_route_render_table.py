"""Template route: render a DataTableFull page with plots (starter scaffold).

Companion to `_template_route.py`. This scaffold shows how to build a route that
reads records from the DB service, builds `ag95` plots and renders the
`DataTableFull_template.html` page. It is NOT active by default.

How to use:
1. Copy and rename (e.g. `route_my_dashboard.py`).
2. Set `ROUTE_NAME` / `ROUTE_PREFIX`.
3. Uncomment `@register_route` (and `@register_worker_prerequisite([...])` if needed).
4. Adapt the DB table / plot / table columns to your feature.

See also: `_template_route.py` (minimal JSON echo), `_template_route_db_client.py`.
"""

import json
import os
from datetime import datetime
from flask import (Blueprint,
                   render_template)
from ._loader import register_route
from ._loader import register_worker_prerequisite
from ag95 import (SinglePlot,
                  ScatterPlotDef,
                  SqLiteDbWrapperServiceClient)

ROUTE_NAME = 'my_table_route'
ROUTE_PREFIX = '/my_table_route'

# @register_route
# @register_worker_prerequisite(['_template_prerequsite'])
def build():
    bp = Blueprint(ROUTE_NAME, __name__, url_prefix=ROUTE_PREFIX)

    @bp.route("/", methods=["GET", "POST"])
    def route_builder():
        with open('configuration.json', 'r') as f:
            config = json.load(f)

        report_data = []
        with SqLiteDbWrapperServiceClient(port=config['db_ops_port']) as client:
            # Example: fetch the latest N records for a table
            db_data = client.get_records(table_name='my_table',
                                         select_values=['TIMESTAMP', 'value'],
                                         order='DESC',
                                         limit=50)

            for record in db_data or []:
                ts, value = record[0], record[1]
                report_data.append({'timestamp': datetime.fromtimestamp(ts),
                                    'value': value})

        # Example plot built from the collected data
        x_axis = [row['timestamp'] for row in report_data]
        y_axis = [row['value'] for row in report_data]
        if x_axis:
            fig = SinglePlot(ScatterPlotDef(x_axis=[x_axis],
                                            y_axis=[y_axis],
                                            force_show_until_current_datetime=True,
                                            grey_out_missing_data_until_current_datetime=True))
            plot_html = fig.return_html_ScatterPlot()
        else:
            plot_html = 'NO_PLOT_DATA'

        return render_template(template_name_or_list='DataTableFull_template.html',
                               page_title=f"{config['framework_title']} -> My Table Route ({os.environ['COMPUTERNAME']})",
                               generated_at=datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                               footer=f"{config['framework_title']} -> My Table Route ({os.environ['COMPUTERNAME']}) | Generated with ag95",
                               tables=[{'table_id': 'ID_0',
                                        'table_title': (f"{os.environ.get('COMPUTERNAME', '')} -> "
                                                       f"{config.get('framework_title', '')} -> My Table Route"),
                                        'headers': ['Timestamp', 'Value', 'Plot'],
                                        'restrict_width_columns': str([0, 1]),
                                        'rows': [[
                                            {'text_color': 'black', 'text': str(row['timestamp'])},
                                            {'text_color': 'black', 'text': str(row['value'])},
                                            {'text_color': 'black', 'text': plot_html},
                                        ] for row in report_data],
                                        'order': {'columnID': 0, 'direction': 'desc'},
                                        'pageLength': 50}])

    return bp
