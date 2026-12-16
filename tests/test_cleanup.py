from pathlib import Path
import tempfile
import unittest

from roamkeep.common.files import sha
from roamkeep.cleanup.task import cleanup_expired


class Fixture:
    def __init__(self, root):
        self.cache = root / "cache"
        self.cache.mkdir()
        self.retention_days = 1
        self.nav = self
        self.scanned = 0
        self.responses = {
            "getStarred2": {"starred2": {"song": [{"id": "starred"}]}},
            "getNowPlaying": {"nowPlaying": {"entry": [{"id": "playing"}]}},
            "getPlaylist": {"playlist": {"entry": [{"id": "listed"}]}},
        }
        self.tracks = {x: dict(mbid=x, nav_id=x, cache=f"Discovery/{x}.ogg",
                               sha="", lyrics_sha="", status="cached", cached_at=5)
                       for x in ("expired", "recent", "starred", "playing", "listed", "unknown")}
        self.tracks["recent"]["cached_at"] = 95000
        for row in self.tracks.values():
            audio = self.local_path(row["cache"])
            lyrics = audio.with_suffix(".lrc")
            audio.write_text("audio")
            lyrics.write_text("lrc")
            row.update(sha=sha(audio), lyrics_sha=sha(lyrics))

    def api(self, method, **kwargs):
        if method == "getPlaylist":
            assert kwargs["id"] == "managed"
        return self.responses[method]

    def scan(self):
        self.scanned += 1

    def playlist_id(self):
        return "managed"

    def tracks_by_status(self, *statuses):
        return [row for row in self.tracks.values() if row["status"] in statuses]

    def set_status(self, mbid, status):
        self.tracks[mbid]["status"] = status

    def song_at(self, ident, key):
        return None if ident == "unknown" else {"id": ident}

    def local_path(self, key):
        return self.cache / key.split("/")[-1]


class CleanupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.f = Fixture(Path(tmp.name))

    def test_only_eligible_and_dry_run(self):
        self.assertEqual(cleanup_expired(self.f, self.f, 1, now=100000, dry_run=True), ["expired"])
        self.assertTrue((self.f.cache / "expired.ogg").exists())
        self.assertEqual(self.f.scanned, 0)
        self.assertEqual(cleanup_expired(self.f, self.f, 1, now=100000), ["expired"])
        self.assertEqual(self.f.tracks["expired"]["status"], "expired")
        self.assertFalse((self.f.cache / "expired.ogg").exists())
        self.assertFalse((self.f.cache / "expired.lrc").exists())
        self.assertEqual(self.f.scanned, 1)
        self.assertEqual(len(list(self.f.cache.iterdir())), 10)


if __name__ == "__main__":
    unittest.main()
