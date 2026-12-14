from pathlib import Path
import sqlite3
import tempfile
import unittest

from roamkeep.recycle import migrate, recycle


class Fixture:
    def __init__(self, root):
        self.cache = root / "cache"
        self.cache.mkdir()
        self.retention_days = 1
        self.nav = self
        self.scanned = 0
        self.fail = ""
        self.responses = {
            "getStarred2": {"starred2": {"song": [{"id": "starred"}]}},
            "getNowPlaying": {"nowPlaying": {"entry": [{"id": "playing"}]}},
            "getPlaylist": {"playlist": {"entry": [{"id": "listed"}]}},
        }
        self.tracks = {x: dict(mbid=x, nav_id=x, cache=f"Cache/Discovery/{x}.ogg",
                               sha="audio", lyrics_sha="lrc", status="cached", cached_at=5)
                       for x in ("expired", "recent", "starred", "playing", "listed", "unknown")}
        self.tracks["recent"]["cached_at"] = 95000
        for row in self.tracks.values():
            self.local_path(row["cache"]).write_text("audio")
            self.local_path(row["cache"]).with_suffix(".lrc").write_text("lrc")

    def api(self, method, **kwargs):
        if self.fail == method:
            raise OSError("offline")
        if method == "getPlaylist":
            assert kwargs["id"] == "managed"
        return self.responses[method]

    def scan(self):
        if self.fail == "scan":
            raise OSError("offline")
        self.scanned += 1

    def scalar(self, query):
        return "managed"

    def rows(self, *statuses):
        return [row for row in self.tracks.values() if row["status"] in statuses]

    def status(self, mbid, status):
        self.tracks[mbid]["status"] = status

    def song_at(self, ident, key):
        return None if ident == "unknown" else {"id": ident}

    def local_path(self, key):
        return self.cache / key.split("/")[-1]

    def remove_with_lyrics(self, path, audio_sha, lyrics_sha):
        if path.exists():
            assert path.read_text() == audio_sha
            path.unlink()
        if self.fail == "lrc":
            raise OSError("interrupted")
        lrc = path.with_suffix(".lrc")
        if lrc.exists():
            assert lrc.read_text() == lyrics_sha
            lrc.unlink()


class RecycleTests(unittest.TestCase):
    def setUp(self):
        work = Path(__file__).resolve().parents[1] / ".working"
        work.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=work, prefix="recycle-test-")
        self.addCleanup(tmp.cleanup)
        self.f = Fixture(Path(tmp.name))

    def test_migrate_preserves_existing_nonzero_age(self):
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE tracks(status TEXT)")
            db.execute("INSERT INTO tracks VALUES('cached')")
            migrate(db)
            self.assertGreater(db.execute("SELECT cached_at FROM tracks").fetchone()[0], 0)
            db.execute("UPDATE tracks SET cached_at=1")
            migrate(db)
            self.assertEqual(db.execute("SELECT cached_at FROM tracks").fetchone(), (1,))

    def test_only_eligible_and_dry_run(self):
        self.assertEqual(recycle(self.f, now=100000, dry_run=True), ["expired"])
        self.assertTrue((self.f.cache / "expired.ogg").exists())
        self.assertEqual(self.f.scanned, 0)
        self.assertEqual(recycle(self.f, now=100000), ["expired"])
        self.assertEqual(self.f.tracks["expired"]["status"], "expired")
        self.assertFalse((self.f.cache / "expired.ogg").exists())
        self.assertFalse((self.f.cache / "expired.lrc").exists())
        self.assertEqual(self.f.scanned, 1)
        self.assertEqual(len(list(self.f.cache.iterdir())), 10)

    def test_missing_server_data_aborts_before_deletion(self):
        self.f.fail = "getNowPlaying"
        with self.assertRaises(OSError):
            recycle(self.f, now=100000)
        self.assertEqual(len(list(self.f.cache.iterdir())), 12)

    def test_finish_interrupted_unlink_and_rescan(self):
        self.f.fail = "lrc"
        with self.assertRaises(OSError):
            recycle(self.f, now=100000)
        self.assertEqual(self.f.tracks["expired"]["status"], "expiring")
        self.assertTrue((self.f.cache / "expired.lrc").exists())
        self.f.fail = "scan"
        with self.assertRaises(OSError):
            recycle(self.f, now=100000)
        self.assertEqual(self.f.tracks["expired"]["status"], "expiring")
        self.f.fail = ""
        self.assertEqual(recycle(self.f, now=100000), ["expired"])
        self.assertEqual(self.f.tracks["expired"]["status"], "expired")

    def test_zero_retention_disables_new_expiry(self):
        self.f.retention_days = 0
        self.assertEqual(recycle(self.f, now=100000), [])
        self.assertEqual(len(list(self.f.cache.iterdir())), 12)


if __name__ == "__main__":
    unittest.main()
