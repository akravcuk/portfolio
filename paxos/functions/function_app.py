"""Stage 8: reacts to each new snapshot blob delivered by Event Grid.

Logs every snapshot. Alerting or auditing hooks go here; the manifest is
written by the exporter itself, so this function is not on the restore path.
"""
import logging

import azure.functions as func

app = func.FunctionApp()


@app.event_grid_trigger(arg_name="event")
def on_backup(event: func.EventGridEvent) -> None:
    data = event.get_json()
    logging.info("snapshot stored: %s (%s bytes)", data.get("url"), data.get("contentLength"))
