"""保存曲目处理进度与歌单 ID，并协调访问同一数据目录的任务。"""
import os
import sqlite3
import time
from contextlib import contextmanager

# 先记录 staging、moving、rollback 等未完成操作，再修改文件或触发扫描。
# held 表示回滚成功后等待手动归档。conflict 表示重名，跳过后续归档。
SCHEMA = """
CREATE TABLE IF NOT EXISTS tracks (
 mbid TEXT PRIMARY KEY, title TEXT NOT NULL, artist TEXT NOT NULL,
 cache TEXT NOT NULL, target TEXT NOT NULL, sha TEXT NOT NULL, temp TEXT NOT NULL,
 status TEXT NOT NULL, nav_id TEXT NOT NULL DEFAULT '', plays INTEGER NOT NULL DEFAULT 0,
 lyrics_sha TEXT NOT NULL DEFAULT '', lyrics_temp TEXT NOT NULL DEFAULT '',
 cached_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY,val TEXT NOT NULL);
"""


class TrackStore:
    def __init__(self, directory):
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.state_db = directory / "roamkeep.db"
        with self.db() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(SCHEMA)

    @contextmanager
    def job_lock(self, name="job.lock"):
        # job.lock 等待当前扫描和文件操作完成。worker.lock 和 refresh.lock 用来阻止重复启动。
        with (self.directory / name).open("a+b") as lock:
            if os.name == "nt":
                import msvcrt
                if lock.tell() == 0:
                    lock.write(b"\0")
                    lock.flush()
                lock.seek(0)
                mode = msvcrt.LK_LOCK if name == "job.lock" else msvcrt.LK_NBLCK
                msvcrt.locking(lock.fileno(), mode, 1)
            else:
                import fcntl
                flags = fcntl.LOCK_EX if name == "job.lock" else fcntl.LOCK_EX | fcntl.LOCK_NB
                fcntl.flock(lock.fileno(), flags)
            yield

    def track(self, mbid):
        return self._query("SELECT * FROM tracks WHERE mbid=?", mbid)[0]

    def tracks_by_status(self, *statuses):
        values = ",".join("?" for _ in statuses)
        return self._query(f"SELECT * FROM tracks WHERE status IN ({values}) ORDER BY rowid DESC", *statuses)

    def tracks_by_mbid(self, recording_ids):
        placeholders = ",".join("?" for _ in recording_ids)
        rows = self._query(f"SELECT * FROM tracks WHERE mbid IN ({placeholders})", *recording_ids)
        return {t["mbid"]: t for t in rows}

    def record_staging(self, mbid, title, artist, cache, digest, temp, lyrics_digest, lyrics_temp):
        # 过期录音重新下载时复用 MBID，清空旧的 Navidrome ID 和归档路径。
        self._query(
            "INSERT OR REPLACE INTO tracks(mbid,title,artist,cache,target,sha,temp,status,lyrics_sha,lyrics_temp) "
            "VALUES(?,?,?,?,'',?,?,'staging',?,?)",
            mbid, title, artist, cache, digest, temp, lyrics_digest, lyrics_temp,
        )

    def mark_cached(self, mbid, nav_id):
        self._query(
            "UPDATE tracks SET nav_id=?,status='cached',temp='',lyrics_temp='',cached_at=? WHERE mbid=?",
            nav_id, int(time.time()), mbid,
        )

    def record_move(self, mbid, plays, target):
        self._query("UPDATE tracks SET status='moving',plays=?,target=? WHERE mbid=?", plays, target, mbid)

    def set_status(self, mbid, status):
        self._query("UPDATE tracks SET status=? WHERE mbid=?", status, mbid)

    def playlist_id(self):
        return self._scalar("SELECT val FROM settings WHERE key='playlist'")

    def save_playlist_id(self, playlist_id):
        self._query("INSERT OR REPLACE INTO settings VALUES('playlist',?)", playlist_id)

    @contextmanager
    def db(self):
        """与后台刷新线程各用独立连接，共享同一个 SQLite 状态库。"""
        db = sqlite3.connect(self.state_db, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA synchronous=FULL")
            yield db
        finally:
            db.close()

    def _query(self, sql, *params):
        with self.db() as db:
            return db.execute(sql, params).fetchall()

    def _scalar(self, sql, *params):
        rows = self._query(sql, *params)
        return rows[0][0] if rows else None
