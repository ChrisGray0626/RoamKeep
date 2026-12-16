import os
import signal
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from roamkeep.workflow.worker import run_worker
from roamkeep.discovery.types import Audio, Candidate
from roamkeep.app import RoamKeep


class JobTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = root / "discovery"
        self.library = root / "library"
        self.cache.mkdir()
        self.library.mkdir()
        self.enterContext(patch.dict(os.environ, {
            "DISCOVERY_DIR": str(self.cache), "LIBRARY_DIR": str(self.library),
            "DATA_DIR": str(root / "data"), "LISTENBRAINZ_USER": "fixture",
            "NAVIDROME_USER": "fixture", "NAVIDROME_PASSWORD": "fixture",
            "NAVIDROME_URL": "http://localhost", "GO_MUSIC_API_URL": "",
        }, clear=True))
        self.nav = Mock()
        self.app = RoamKeep(nav=self.nav)
        self.nav.search.return_value = []
        self.nav.publish_playlist.return_value = "playlist"
        self.candidate = Candidate("rec", "Title", "Artist", "Album", 100)
        self.audio = Audio(root / "source.flac", "song.flac", lyrics="lyrics")
        self.audio.path.write_bytes(b"recording")
        for module in ("discovery.task", "archive.task"):
            self.enterContext(patch(f"roamkeep.{module}.probe", return_value=("flac", [], 100, {})))

    def cached(self, status):
        self.app.discovery.stage(self.candidate, self.audio)
        with patch.object(self.app.library, "staged_id", return_value="id"):
            self.assertEqual(self.app.discovery.finish_staging(), 0)
        self.app.store.set_status("rec", status)
        self.nav.starred.return_value = {"id"}
        self.nav.song.side_effect = lambda *a, **kw: {
            "id": "id", "starred": True, "path": str(next(self.cache.rglob("*.flac"), self.target))
        }

    @property
    def target(self):
        return self.library / "Artist - Unknown Album/Title.flac"

    def test_star_after_interrupted_expiry(self):
        self.cached("expiring")
        self.app.archiver.archive()
        self.assertEqual(self.target.read_bytes(), b"recording")
        self.assertEqual(self.target.with_suffix(".lrc").read_text(), "lyrics\n")
        self.assertTrue(self.app.store.tracks_by_status("archived"))

    def test_lyrics_collision_skips_both_files(self):
        self.cached("cached")
        self.target.parent.mkdir()
        lyrics = self.target.with_suffix(".lrc")
        lyrics.write_text("existing")
        with self.assertLogs(level="WARNING"):
            self.app.archiver.archive()
        self.assertEqual(lyrics.read_text(), "existing")
        self.assertTrue(self.app.store.tracks_by_status("conflict"))
        self.assertFalse(self.target.exists())

    def test_archive_during_download(self):
        self.cached("cached")
        downloading = threading.Event()
        archived = threading.Event()
        handlers = {}
        second = Candidate("two", "Other", "Artist", "Album", 120)

        def acquire(*args):
            downloading.set()
            self.assertTrue(archived.wait(5))
            handlers[signal.SIGTERM]()
            return None

        original = self.app.archiver.archive

        def poll():
            self.assertTrue(downloading.wait(5))
            original()
            archived.set()

        with (patch("roamkeep.workflow.worker.signal.signal", side_effect=handlers.__setitem__),
              patch.object(self.app.discovery, "recommendations", return_value=[second]),
              patch("roamkeep.discovery.task.acquire_verified", side_effect=acquire),
              patch.object(self.app.archiver, "archive", poll)):
            run_worker(self.app)
        self.assertTrue(self.target.exists())
