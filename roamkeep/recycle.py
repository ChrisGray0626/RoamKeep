"""Expiry of unstarred, unused discovery recordings."""

from pathlib import PurePosixPath
import time


def migrate(db):
    if "cached_at" not in {row[1] for row in db.execute("PRAGMA table_info(tracks)")}:
        db.execute("ALTER TABLE tracks ADD COLUMN cached_at INTEGER NOT NULL DEFAULT 0")
    # Older installations have no reliable per-file cache age. Give them a fresh TTL.
    db.execute("UPDATE tracks SET cached_at=? WHERE status='cached' AND cached_at=0",
               (int(time.time()),))


def _ids(response, container, children):
    data = response[container]
    if not isinstance(data, dict):
        raise ValueError(f"invalid Navidrome {container}")
    entries = data.get(children, [])
    if not isinstance(entries, list):
        raise ValueError(f"invalid Navidrome {container}.{children}")
    ids = set()
    for entry in entries:
        ident = entry["id"]
        if not isinstance(ident, str) or not ident:
            raise ValueError(f"missing ID in Navidrome {container}.{children}")
        ids.add(ident)
    return ids


def _protected(curator):
    nav = curator.nav
    ids = _ids(nav.api("getStarred2"), "starred2", "song")
    ids |= _ids(nav.api("getNowPlaying"), "nowPlaying", "entry")
    pid = curator.scalar("SELECT val FROM settings WHERE key='playlist'")
    if pid:
        ids |= _ids(nav.api("getPlaylist", id=pid), "playlist", "entry")
    return ids


def recycle(curator, *, now=None, dry_run=False):
    """Return eligible (dry run) or removed recording MBIDs. Caller holds job lock."""
    deadline = (time.time() if now is None else now) - curator.retention_days * 86400
    candidates = [
        t for t in curator.rows("cached", "expiring")
        if t["status"] == "expiring" or (
            curator.retention_days > 0 and 0 < t["cached_at"] <= deadline
        )
    ]
    if not candidates:
        return []
    protected = _protected(curator)
    prefix = PurePosixPath("Cache/Discovery")
    removed = []
    try:
        for t in candidates:
            key = PurePosixPath(t["cache"])
            if key == prefix or not key.is_relative_to(prefix):
                raise ValueError("expiry may only remove discovery files")
            path = curator.local_path(t["cache"])
            if not path.resolve().is_relative_to(curator.cache.resolve()):
                raise ValueError("expiry path escapes discovery directory")
            # A pending row whose audio disappeared has already passed the
            # deletion checks; finish the sidecar and scanner even after a crash.
            pending = t["status"] == "expiring"
            gone = pending and not path.exists()
            if not gone:
                if not t["nav_id"] or t["nav_id"] in protected:
                    continue
                song = curator.song_at(t["nav_id"], t["cache"])
                if not song or song.get("starred"):
                    continue
            if dry_run:
                removed.append(t["mbid"])
                continue
            curator.status(t["mbid"], "expiring")
            curator.remove_with_lyrics(path, t["sha"], t["lyrics_sha"])
            removed.append(t["mbid"])
    finally:
        if removed and not dry_run:
            curator.nav.scan()
            for mbid in removed:
                curator.status(mbid, "expired")
    return removed
