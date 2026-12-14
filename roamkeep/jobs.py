"""Discovery and archival jobs using Navidrome HTTP APIs and local paths."""
import ctypes
import errno
import hashlib
import logging
import os
import shutil
import sqlite3
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from .api import (DEFAULT_PLAYLIST, Navidrome, NavidromeError, absolute_music_path,
                  candidates, relative_music_path)
from .layout import ArchiveLayout, DEFAULT_ARCHIVE_PATH, album_artist, has_track
from .recycle import migrate as migrate_recycle, recycle
from .sources import GoMusic, Inbox, Jamendo, acquire_verified, near, norm, probe, segment

CACHE = "Cache/Discovery"
LIBRARY = "Library"
SCHEMA = """
CREATE TABLE IF NOT EXISTS tracks (
 mbid TEXT PRIMARY KEY, title TEXT NOT NULL, artist TEXT NOT NULL,
 cache TEXT NOT NULL, target TEXT NOT NULL, sha TEXT NOT NULL, temp TEXT NOT NULL,
 status TEXT NOT NULL, nav_id TEXT NOT NULL DEFAULT '', plays INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY,val TEXT NOT NULL);
"""


def envint(key, default):
    try:
        return max(1, int(os.environ[key]))
    except (KeyError, ValueError):
        return default


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def sync_dir(path):
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def rename_new(src, dst):
    # Plain POSIX rename would overwrite a song. Retain an atomic, no-replace move.
    if os.name == "nt":
        os.rename(src, dst)
        return
    call = ctypes.CDLL(None, use_errno=True).renameat2
    call.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    if call(-100, os.fsencode(src), -100, os.fsencode(dst), 1) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(dst))


class MoveIdentityError(RuntimeError):
    pass


def transfer_marker(dst):
    return dst.with_name("." + hashlib.sha256(dst.name.encode()).hexdigest()[:24] + ".transfer")


def transfer_file(src, dst, expected):
    """Move bytes without overwrite, even across two mount points."""
    marker = transfer_marker(dst)
    if not src.exists():
        if not dst.is_file() or sha(dst) != expected:
            raise RuntimeError("transferred recording missing or changed")
        if marker.exists() and marker.samefile(dst):
            marker.unlink()
            sync_dir(dst.parent)
        return
    if sha(src) != expected:
        raise RuntimeError("source recording changed")
    if dst.exists():
        if not marker.is_file() or not marker.samefile(dst) or sha(dst) != expected:
            raise FileExistsError(f"destination exists: {dst}")
    else:
        try:
            rename_new(src, dst)
        except OSError as exc:
            if exc.errno != errno.EXDEV and getattr(exc, "winerror", None) != 17:
                raise
        else:
            sync_dir(dst.parent)
            sync_dir(src.parent)
            return
        # Keep the staging inode until the original is gone. If interrupted
        # after publication, samefile identifies this copy on the next run.
        with src.open("rb") as original, marker.open("wb") as copy:
            shutil.copyfileobj(original, copy, length=1 << 20)
            copy.flush()
            os.fsync(copy.fileno())
        shutil.copystat(src, marker)
        if sha(marker) != expected:
            raise RuntimeError("cross-filesystem copy did not match")
        try:
            os.link(marker, dst)
        except FileExistsError:
            marker.unlink()
            raise
        sync_dir(dst.parent)
    src.unlink()
    sync_dir(src.parent)
    marker.unlink()
    sync_dir(dst.parent)


class Curator:
    def __init__(self):
        e = os.environ
        self.cache = Path(e.get("DISCOVERY_DIR") or e.get("DISCOVERY_HOST_DIR", ""))
        self.archive_dir = Path(e.get("LIBRARY_DIR") or e.get("LIBRARY_HOST_DIR", ""))
        self.inbox = Path(e.get("INBOX_DIR", "/inbox"))
        self.state = Path(e.get("STATE_DIR", "/state"))
        if not all(p.is_absolute() for p in (self.cache, self.archive_dir, self.inbox, self.state)):
            raise ValueError("DISCOVERY_DIR, LIBRARY_DIR, INBOX_DIR and STATE_DIR must be absolute")
        if not self.cache.is_dir() or not self.archive_dir.is_dir():
            raise ValueError("DISCOVERY_DIR and LIBRARY_DIR must be existing writable music directories")
        cache, archive = self.cache.resolve(), self.archive_dir.resolve()
        if cache.is_relative_to(archive) or archive.is_relative_to(cache):
            raise ValueError("DISCOVERY_DIR and LIBRARY_DIR must not overlap")
        # The fixed prefixes are journal keys, not physical directory names.
        self.locations = {
            PurePosixPath(CACHE): (cache, absolute_music_path(
                e.get("NAVIDROME_DISCOVERY_DIR") or self.cache.as_posix())),
            PurePosixPath(LIBRARY): (archive, absolute_music_path(
                e.get("NAVIDROME_LIBRARY_DIR") or self.archive_dir.as_posix())),
        }
        self.nav = Navidrome(e["NAVIDROME_URL"], e["NAVIDROME_USER"], e["NAVIDROME_PASSWORD"])
        self.lb_url = e.get("LISTENBRAINZ_URL", "https://api.listenbrainz.org")
        self.lb_user = e.get("LISTENBRAINZ_USER", "")
        self.limit = int(e.get("DISCOVERY_LIMIT") or "0")
        if self.limit < 0:
            raise ValueError("DISCOVERY_LIMIT must be 0 or a positive integer")
        self.archive_layout = ArchiveLayout(e.get("ARCHIVE_PATH_FORMAT") or DEFAULT_ARCHIVE_PATH)
        self.archive_lookup = e.get("ARCHIVE_LOOKUP_RELEASE", "0") == "1"
        self.release_meta = None
        self.retention_days = int(e.get("DISCOVERY_RETENTION_DAYS") or "7")
        if self.retention_days < 0:
            raise ValueError("DISCOVERY_RETENTION_DAYS must be 0 or a positive integer")
        self.playlist = e.get("PLAYLIST_NAME") or DEFAULT_PLAYLIST
        # An existing deployment keeps its SQLite journal and playlist ID.
        current, previous = self.state / "roamkeep.db", self.state / "curator.db"
        self.state_db = previous if previous.is_file() and not current.exists() else current
        for p in (self.inbox, self.state):
            p.mkdir(parents=True, exist_ok=True)
        self.sources = []
        if e.get("GO_MUSIC_API_URL"):
            self.sources.append(GoMusic(e["GO_MUSIC_API_URL"], e.get("GO_MUSIC_SOURCES", ""), self.inbox))
        if e.get("JAMENDO_CLIENT_ID"):
            self.sources.append(Jamendo(e.get("JAMENDO_URL", "https://api.jamendo.com"),
                                        e["JAMENDO_CLIENT_ID"], self.inbox))
        self.sources.append(Inbox(self.inbox))
        with self.db() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(SCHEMA)
            connection.execute("BEGIN IMMEDIATE")
            if "lyrics_sha" not in {column[1] for column in connection.execute("PRAGMA table_info(tracks)")}:
                connection.execute("ALTER TABLE tracks ADD COLUMN lyrics_sha TEXT NOT NULL DEFAULT ''")
                connection.execute("ALTER TABLE tracks ADD COLUMN lyrics_temp TEXT NOT NULL DEFAULT ''")
            migrate_recycle(connection)
            connection.commit()

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.state_db, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA synchronous=FULL")
            yield db
        finally:
            db.close()

    def query(self, sql, *params):
        with self.db() as db:
            return db.execute(sql, params).fetchall()

    def scalar(self, sql, *params):
        rows = self.query(sql, *params)
        return rows[0][0] if rows else None

    @contextmanager
    def job_lock(self, name="job.lock"):
        # Serialize manual commands and scheduled jobs, including across processes.
        with (self.state / name).open("a+b") as lock:
            if os.name == "nt":
                import msvcrt
                if lock.tell() == 0:
                    lock.write(b"\0")
                    lock.flush()
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def local_path(self, key):
        path = PurePosixPath(key)
        if ".." not in path.parts:
            for prefix, (local, _remote) in self.locations.items():
                if path.is_relative_to(prefix):
                    return local.joinpath(*path.relative_to(prefix).parts)
        raise ValueError("unknown music path in RoamKeep state")

    def reported_key(self, song):
        for prefix, (_local, remote) in self.locations.items():
            rel = relative_music_path(song.get("path"), remote)
            if rel is not None:
                return (prefix / rel).as_posix()
        return None

    def song_at(self, track_id, key, *, timeout=20):
        try:
            song = self.nav.song(track_id, timeout=timeout)
        except NavidromeError as exc:
            if exc.code == 70:
                return None
            raise
        return song if self.reported_key(song) == key else None

    def staged_id(self, track):
        found = {s["id"] for s in self.nav.search(track["title"])
                 if s.get("id") and self.reported_key(s) == track["cache"]}
        if len(found) == 1:
            track_id = found.pop()
            if self.song_at(track_id, track["cache"]):
                return track_id
        return None

    def local_id(self, candidate):
        matches = []
        for song in self.nav.search(candidate.mbid):
            if str(song.get("musicBrainzId") or "").lower() != candidate.mbid or not song.get("id"):
                continue
            key = self.reported_key(song)
            if key and self.local_path(key).is_file():
                matches.append((not PurePosixPath(key).is_relative_to(LIBRARY), song["id"]))
        return min(matches)[1] if matches else None

    def rows(self, *statuses):
        values = ",".join("?" for _ in statuses)
        return self.query(f"SELECT * FROM tracks WHERE status IN ({values}) ORDER BY rowid DESC", *statuses)

    def status(self, mbid, status):
        self.query("UPDATE tracks SET status=? WHERE mbid=?", status, mbid)

    def archive_target(self, audio_path, title, artist, album="", *, extension=None):
        _, _, _, tags = probe(audio_path)
        release_title = tags.get("album") or album
        # The recommendation ID is a journal key, not proof of the selected recording.
        mbid = (tags.get("musicbrainz_trackid") or tags.get("musicbrainz_recording_id")
                or tags.get("musicbrainz_recordingid"))
        if mbid and self.archive_lookup and release_title and (not album_artist(tags) or not has_track(tags)):
            from .release_meta import ReleaseMetadata
            if self.release_meta is None:
                self.release_meta = ReleaseMetadata()
            verified = self.release_meta.lookup(mbid, release_title) or {}
            # Native file tags win. Keep verified track/disc from the same edition together.
            if not album_artist(tags) and verified.get("album_artist"):
                tags["album_artist"] = verified["album_artist"]
            embedded_disc = next((str(tags[k]).split("/")[0].strip().lstrip("0")
                                  for k in ("disc", "discnumber", "disc_number") if tags.get(k)), "")
            verified_disc = str(verified.get("disc") or "").lstrip("0")
            if not has_track(tags) and verified.get("track") and (
                    not embedded_disc or not verified_disc or embedded_disc == verified_disc):
                tags["track"] = verified["track"]
                if not embedded_disc and verified_disc:
                    tags["disc"] = verified["disc"]
                if verified.get("disctotal") and not any(tags.get(k) for k in ("disctotal", "totaldiscs", "disc_total")):
                    tags["disctotal"] = verified["disctotal"]
        return self.archive_layout.path(tags, extension or audio_path.suffix,
                                        title=title, artist=artist, album=album)

    def stage(self, c, audio):
        name = audio.name
        if name != Path(name).name or name != segment(name):
            raise ValueError("audio filename is not a safe path component")
        cache = Path(CACHE, c.mbid, name)
        tags = probe(audio.path)[3]
        title, artist = tags.get("title") or c.title, tags.get("artist") or c.artist
        album = tags.get("album") or ("" if audio.verified else c.album)
        target = self.archive_target(audio.path, title, artist, album,
                                     extension=Path(audio.name).suffix)
        folder = self.local_path(cache.parent.as_posix())
        folder.mkdir(parents=True, exist_ok=True)
        staged_paths = []

        def stage_file(copy):
            with tempfile.NamedTemporaryFile(dir=folder, prefix=".roamkeep-", suffix=".part",
                                             delete=False) as staged:
                path = Path(staged.name)
                staged_paths.append(path)
                copy(staged)
                staged.flush()
                os.fsync(staged.fileno())
            path.chmod(0o644)
            return path

        try:
            with audio.path.open("rb") as original:
                temp = stage_file(lambda staged: shutil.copyfileobj(original, staged, length=1 << 20))
            lyrics = audio.lyrics.strip()
            lyric = stage_file(lambda staged: staged.write((lyrics + "\n").encode("utf-8"))) if lyrics else None
            sync_dir(folder)
            self.query("INSERT INTO tracks(mbid,title,artist,cache,target,sha,temp,status,lyrics_sha,lyrics_temp) "
                       "VALUES(?,?,?,?,?,?,?,'staging',?,?)", c.mbid, title, artist,
                       cache.as_posix(), target, sha(temp),
                       (cache.parent / temp.name).as_posix(), sha(lyric) if lyric else "",
                       (cache.parent / lyric.name).as_posix() if lyric else "")
        except BaseException:
            for temp in staged_paths:
                temp.unlink(missing_ok=True)
            raise

    def finish_staging(self):
        staged = self.rows("staging")
        if not staged:
            return
        for t in staged:
            tmp, dest = self.local_path(t["temp"]), self.local_path(t["cache"])
            if tmp.exists():
                rename_new(tmp, dest)
                sync_dir(dest.parent)
            # An interrupted scan may leave the audio already at its final cache path.
            if sha(dest) != t["sha"]:
                raise RuntimeError(f"staged file mismatch: {t['title']}")
            if t["lyrics_sha"]:
                transfer_file(self.local_path(t["lyrics_temp"]), dest.with_suffix(".lrc"), t["lyrics_sha"])
        self.nav.scan()
        ids = {t["mbid"]: self.staged_id(t) for t in staged}
        if not all(ids.values()):
            self.nav.scan()
        for t in staged:
            track_id = ids[t["mbid"]] or self.staged_id(t)
            if not track_id:
                raise RuntimeError(f"Navidrome API did not report {t['cache']}; "
                                   "check Report Real Path and the configured Navidrome directory")
            self.query("UPDATE tracks SET nav_id=?,status='cached',temp='',lyrics_temp='',cached_at=? WHERE mbid=?",
                       track_id, int(time.time()), t["mbid"])

    def refresh(self):
        if not self.lb_user:
            raise ValueError("set LISTENBRAINZ_USER")
        with self.job_lock():
            self.finish_staging()
            tracks = list(candidates(self.lb_url, self.lb_user))
            if not tracks:
                raise RuntimeError("recommendation playlist has no identified recordings")
            indexed, count = {}, 0
            known = reused = duplicates = capped = unavailable = failed = 0
            for c in tracks:
                if self.scalar("SELECT 1 FROM tracks WHERE mbid=?", c.mbid):
                    known += 1
                    continue
                local = self.local_id(c)
                if local:
                    indexed[c.mbid] = local
                    reused += 1
                    continue
                if self.limit and count >= self.limit:
                    capped += 1
                    continue
                # Similar names suppress likely duplicates, but only a recording MBID
                # lets us reuse a local file as the exact recommendation.
                if any(norm(s.get("title")) == norm(c.title) and norm(s.get("artist")) == norm(c.artist)
                       and (not c.duration or not s.get("duration") or near(s["duration"], c.duration))
                       for s in self.nav.search(c.title)):
                    duplicates += 1
                    continue
                audio = acquire_verified(self.sources, c)
                if audio:
                    try:
                        self.stage(c, audio)
                        count += 1
                    except (OSError, ValueError) as exc:
                        failed += 1
                        logging.warning("could not stage %s: %s", c.title, exc)
                    finally:
                        audio.cleanup()
                else:
                    unavailable += 1
            self.finish_staging()
            logging.info("refresh: candidates=%d known=%d reused=%d duplicates=%d capped=%d "
                         "no_audio=%d staging_failed=%d new=%d", len(tracks), known, reused,
                         duplicates, capped, unavailable, failed, count)
            for t in self.rows("cached", "archived"):
                indexed[t["mbid"]] = t["nav_id"]
            ids = list(dict.fromkeys(indexed[c.mbid] for c in tracks if indexed.get(c.mbid)))
            if ids:
                pid = self.scalar("SELECT val FROM settings WHERE key='playlist'")
                pid = self.nav.publish_playlist(pid, self.playlist, ids)
                self.query("INSERT OR REPLACE INTO settings VALUES('playlist',?)", pid)
                logging.info("published %d recommendations (%d new)", len(ids), count)
            else:
                logging.info("no indexed recommendations; no playlist changed")

    def cleanup(self, *, dry_run=False):
        with self.job_lock():
            return recycle(self, dry_run=dry_run)

    @staticmethod
    def remove_with_lyrics(path, expected_audio_sha, lyrics_sha=""):
        paths = [(path, expected_audio_sha)]
        if lyrics_sha:
            paths.insert(0, (path.with_suffix(".lrc"), lyrics_sha))
        # Validate both before deleting either; a missing file can mean an interrupted clean-up.
        for f, expected in paths:
            if f.is_symlink() or (f.exists() and (not f.is_file() or sha(f) != expected)):
                raise RuntimeError(f"managed file changed; not deleting {f.name}")
        for f, _ in paths:
            f.unlink(missing_ok=True)
        if path.parent.is_dir():
            sync_dir(path.parent)

    @staticmethod
    def move_with_lyrics(src, dst, expected_audio_sha, lyrics_sha=""):
        if lyrics_sha:
            lrc_src, lrc_dst = src.with_suffix(".lrc"), dst.with_suffix(".lrc")
            existing = lrc_src if lrc_src.is_file() else lrc_dst
            if not existing.is_file() or sha(existing) != lyrics_sha:
                raise RuntimeError("managed lyrics file is missing or changed")
            marker = transfer_marker(lrc_dst)
            if lrc_src.exists() and lrc_dst.exists() and (not marker.is_file() or not marker.samefile(lrc_dst)):
                raise FileExistsError(f"lyrics destination exists: {lrc_dst}")
        transfer_file(src, dst, expected_audio_sha)
        if lyrics_sha:
            transfer_file(lrc_src, lrc_dst, lyrics_sha)

    def verify_move(self, track, song):
        if not song:
            raise MoveIdentityError("Navidrome did not report the original song ID at the destination")
        if song.get("playCount", 0) < track["plays"]:
            raise MoveIdentityError("scan did not preserve play count")
        if track["status"] == "moving" and not song.get("starred"):
            logging.warning("star no longer set after moving %s; original ID retained", track["title"])

    def rollback(self, track, src, dst):
        self.move_with_lyrics(dst, src, track["sha"], track["lyrics_sha"])
        self.nav.scan()
        self.verify_move(track, self.song_at(track["nav_id"], track["cache"]))
        self.status(track["mbid"], "held")

    def promote(self, track):
        src, dst = (self.local_path(track[k]) for k in ("cache", "target"))
        if track["status"] == "rollback":
            self.rollback(track, src, dst)
            return
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.move_with_lyrics(src, dst, track["sha"], track["lyrics_sha"])
        except FileExistsError:
            if src.exists():
                self.status(track["mbid"], "held")
            raise
        self.nav.scan()
        # A scan that began just before the move can finish without seeing the
        # destination. Give the scanner one fresh pass before rolling back.
        song = self.song_at(track["nav_id"], track["target"])
        if not song:
            self.nav.scan()
            song = self.song_at(track["nav_id"], track["target"])
        try:
            self.verify_move(track, song)
        except MoveIdentityError:
            self.status(track["mbid"], "rollback")
            self.rollback(track, src, dst)
            raise
        self.status(track["mbid"], "archived")
        logging.info("archived %s → %s", track["title"], track["target"])

    def archive(self):
        with self.job_lock():
            stars = self.nav.starred()
            errors = []
            for row in self.rows("cached", "moving", "rollback"):
                track = dict(row)
                try:
                    if track["status"] == "cached":
                        if track["nav_id"] not in stars:
                            continue
                        song = self.song_at(track["nav_id"], track["cache"])
                        if not song:
                            raise MoveIdentityError("Navidrome cache path or song ID changed; "
                                                    "check Report Real Path")
                        if not song.get("starred"):
                            continue
                        # Persist before moving so the next run can resume if it
                        # starts after the file moved but before the scan finished.
                        target = self.archive_target(self.local_path(track["cache"]), track["title"],
                                                     track["artist"], song.get("album", ""))
                        track.update(status="moving", plays=song.get("playCount", 0), target=target)
                        self.query("UPDATE tracks SET status='moving',plays=?,target=? WHERE mbid=?",
                                   track["plays"], track["target"], track["mbid"])
                    self.promote(track)
                except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
                    errors.append(f"{track['title']}: {exc}")
            if errors:
                raise RuntimeError("; ".join(errors))
