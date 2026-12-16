"""解析命令和环境变量，并将工作交给相应任务。"""
import argparse
import logging
import sqlite3
from pathlib import Path

from dotenv import load_dotenv

from . import __version__
from .app import RoamKeep
from .workflow.worker import run_worker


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
        # 用户显式传入的环境变量优先。密码里的 ${...} 按原文读取。
        load_dotenv(Path(".env"), override=False, interpolate=False, encoding="utf-8-sig")
        app = RoamKeep()
        if command == "run":
            run_worker(app)
        elif command == "archive":
            app.archiver.archive(retry_held=True)
        elif command == "cleanup":
            removed = app.cleanup(dry_run=args.dry_run)
            logging.info("%s: %d track(s)", "cleanup preview" if args.dry_run else "cleanup", len(removed))
            if args.dry_run:
                for mbid in removed:
                    row = app.store.track(mbid)
                    print(f"{mbid}  {row['artist']} - {row['title']}  {app.library.local_path(row['cache'])}")
        else:
            app.discovery.refresh()
    except (OSError, KeyError, ValueError, RuntimeError, sqlite3.Error) as exc:
        logging.error("%s", exc)
        return 1
    return 0
