"""Run scheduled jobs, or invoke one job on demand."""
import argparse
import logging
import signal
import sqlite3
import threading
import time
from pathlib import Path

from . import __version__
from .config import load_env
from .jobs import Curator, envint


def run_worker(curator):
    stop = threading.Event()

    def request_shutdown(*_args):
        stop.set()

    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)
    jobs = [(curator.archive, envint("ARCHIVE_SECONDS", 60))]
    if curator.lb_user:
        jobs.append((curator.refresh, 60 * envint("REFRESH_MINUTES", 720)))
    if curator.retention_days:
        jobs.append((curator.cleanup, 3600))
    due = [0.0] * len(jobs)
    with curator.job_lock("worker.lock"):
        logging.info("RoamKeep worker started")
        while not stop.is_set():
            for i, (job, interval) in enumerate(jobs):
                if not stop.is_set() and time.monotonic() >= due[i]:
                    try:
                        job()
                    except (OSError, KeyError, RuntimeError, ValueError, sqlite3.Error) as exc:
                        logging.warning("%s: %s", job.__name__, exc)
                    due[i] = time.monotonic() + interval
            stop.wait(max(0.0, min(due) - time.monotonic()))


def main():
    parser = argparse.ArgumentParser(prog="roamkeep")
    parser.add_argument("--version", action="version", version=f"RoamKeep {__version__}")
    parser.add_argument("command", choices=("run", "refresh", "archive", "cleanup"))
    parser.add_argument("--dry-run", action="store_true", help="preview expired discovery files without deleting")
    args = parser.parse_args()
    command = args.command
    if args.dry_run and command != "cleanup":
        parser.error("--dry-run is only valid with cleanup")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        load_env(Path(".env"))
        curator = Curator()
        if command == "run":
            run_worker(curator)
        elif command == "cleanup":
            removed = curator.cleanup(dry_run=args.dry_run)
            logging.info("%s: %d track(s)", "cleanup preview" if args.dry_run else "cleanup", len(removed))
            if args.dry_run:
                for mbid in removed:
                    print(mbid)
        else:
            getattr(curator, command)()
    except (OSError, KeyError, ValueError, RuntimeError, sqlite3.Error) as exc:
        logging.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
