"""运行收藏轮询、缓存清理和推荐刷新。推荐请求在独立线程中执行。"""
import logging
import os
import signal
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from ..constants import DEFAULT_ARCHIVE_INTERVAL_SECONDS, DEFAULT_REFRESH_INTERVAL_MINUTES


def run_worker(app):
    stop = threading.Event()

    def request_shutdown(*_args):
        stop.set()

    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)
    jobs = [(app.archiver.archive, envint("ARCHIVE_SECONDS", DEFAULT_ARCHIVE_INTERVAL_SECONDS))]
    if app.retention_days:
        jobs.append((app.cleanup, 60 * 60))

    def schedule(tasks):
        due = [0.0] * len(tasks)
        while not stop.is_set():
            for i, (job, interval) in enumerate(tasks):
                if not stop.is_set() and time.monotonic() >= due[i]:
                    try:
                        job()
                    except (OSError, KeyError, RuntimeError, ValueError, sqlite3.Error) as exc:
                        logging.warning("%s: %s", job.__name__, exc)
                    due[i] = time.monotonic() + interval
            stop.wait(max(0.0, min(due) - time.monotonic()))

    with app.store.job_lock("worker.lock"), ThreadPoolExecutor(max_workers=1) as pool:
        logging.info("RoamKeep worker started")
        if app.discovery.recommendations is None:
            return schedule(jobs)
        minutes = envint("REFRESH_MINUTES", DEFAULT_REFRESH_INTERVAL_MINUTES)
        # 音源请求和解码由独立线程处理，收藏轮询无需等整轮刷新。
        refresh = pool.submit(schedule, [(app.discovery.refresh, minutes * 60)])
        refresh.add_done_callback(request_shutdown)
        try:
            schedule(jobs)
        finally:
            stop.set()
        refresh.result()


def envint(key, default):
    value = os.environ.get(key, str(default))
    if not value.isdecimal() or int(value) < 1:
        raise ValueError(f"{key} must be a positive integer")
    return int(value)
