import logging
import threading
import time

import redis

from copilot.notify import process_entry

log = logging.getLogger(__name__)


def run_worker(r, graph, post, stop: threading.Event, callbacks: list | None = None) -> None:
    try:
        r.xgroup_create("alerts", "copilot", id="0", mkstream=True)
    except redis.ResponseError as e:
        if "BUSYGROUP" not in str(e):
            raise
    while not stop.is_set():
        try:
            for _, entries in r.xreadgroup("copilot", "worker-1", {"alerts": ">"}, count=1, block=5000) or []:
                for entry_id, fields in entries:
                    process_entry(fields, graph, r, post, callbacks)  # never raises
                    r.xack("alerts", "copilot", entry_id)
        except redis.RedisError:
            log.exception("redis error in worker; retrying")
            time.sleep(1)
