import logging
import threading
import time
from collections.abc import Callable

import redis

from copilot.approvals import sweep_expired
from copilot.notify import process_entry

log = logging.getLogger(__name__)


def run_worker(r, graph, post, stop: threading.Event, callbacks: list | None = None,
               approval_timeout_s: int = 1800, resume_fn: Callable[[str], None] | None = None) -> None:
    have_group, start = False, "0"  # "0": first re-read our own unacked entries, then ">"
    while not stop.is_set():
        try:
            if not have_group:
                try:
                    r.xgroup_create("alerts", "copilot", id="0", mkstream=True)
                except redis.ResponseError as e:
                    if "BUSYGROUP" not in str(e):
                        raise
                have_group = True
            for iid in sweep_expired(r, time.time()) if resume_fn else []:  # no resume_fn: leave them for one that has it
                try:
                    resume_fn(iid)
                except Exception:
                    log.exception("timeout resume failed for %s", iid)
            res = r.xreadgroup("copilot", "worker-1", {"alerts": start}, count=1, block=2000) or []  # block < redis-py default socket_timeout (5s)
            if start == "0" and not any(e for _, e in res):
                start = ">"
            for _, entries in res:
                for entry_id, fields in entries:
                    try:
                        process_entry(fields, graph, r, post, callbacks, approval_timeout_s, entry_id=entry_id)
                    except Exception:
                        log.exception("entry %r failed", entry_id)
                    finally:
                        r.xack("alerts", "copilot", entry_id)
        except Exception as e:
            if "NOGROUP" in str(e):
                have_group, start = False, "0"  # e.g. redis flushed; recreate
            log.exception("worker error; retrying")
            stop.wait(1)
