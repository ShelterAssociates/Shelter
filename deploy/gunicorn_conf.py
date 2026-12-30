"""gunicorn settings: a worker that grows past the limit is stopped before it can freeze the server."""
import os
import signal
import threading
import time

MAX_WORKER_MB = int(os.environ.get("MAX_WORKER_MB", "1200"))
PAGE_MB = os.sysconf("SC_PAGE_SIZE") / 1048576.0


def worker_mb():
    with open("/proc/self/statm") as statm:
        return int(statm.read().split()[1]) * PAGE_MB


def post_worker_init(worker):
    def watch():
        while True:
            time.sleep(1)
            used = worker_mb()
            if used > MAX_WORKER_MB:
                worker.log.critical("worker %s uses %d MB, over the %d MB limit: stopped", worker.pid, used, MAX_WORKER_MB)
                os.kill(os.getpid(), signal.SIGKILL)

    threading.Thread(target=watch, daemon=True).start()
