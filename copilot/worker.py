import logging
import threading

import redis

from copilot.notify import process_entry

log = logging.getLogger(__name__)


def run_worker(r, graph, post, stop: threading.Event, callbacks: list | None = None) -> None:
    have_group = False
    while not stop.is_set():
        try:
            if not have_group:
                try:
                    r.xgroup_create("alerts", "copilot", id="0", mkstream=True)
                except redis.ResponseError as e:
                    if "BUSYGROUP" not in str(e):
                        raise
                have_group = True
            for _, entries in r.xreadgroup("copilot", "worker-1", {"alerts": ">"}, count=1, block=2000) or []:  # block < redis-py default socket_timeout (5s)
                for entry_id, fields in entries:
                    try:
                        process_entry(fields, graph, r, post, callbacks)
                    except Exception:
                        log.exception("entry %r failed", entry_id)
                    finally:
                        r.xack("alerts", "copilot", entry_id)
        except Exception as e:
            if "NOGROUP" in str(e):
                have_group = False  # e.g. redis flushed; recreate
            log.exception("worker error; retrying")
            stop.wait(1)
