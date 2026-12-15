import errno
import os
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch
from urllib.parse import parse_qs, urlsplit

from roamkeep.api import (Candidate, DEFAULT_PLAYLIST, Navidrome,
                          absolute_music_path, relative_music_path)
from roamkeep.config import load_env, read_env
from roamkeep.jobs import Curator, rename_new, sha, transfer_file
from roamkeep.sources import GoMusic, Unavailable, probe, source_extension

CANDIDATE = Candidate("93bcd5d2-aab3-48cc-a1d5-59c26e584b0e", "消愁", "毛不易", "平凡的一天", 260)
GOOD = {"id": "test", "name": CANDIDATE.title, "artist": CANDIDATE.artist,
        "album": CANDIDATE.album, "duration": 260, "source": "netease"}


class DiscoveryLimitTests(unittest.TestCase):
    def test_refresh_uses_entire_list_or_explicit_limit(self):
        tracks = [Candidate(str(i), "Song", "Artist", "Album", 180) for i in range(12)]
        for limit, expected in ((0, 12), (5, 5)):
            with self.subTest(limit=limit):
                curator = MagicMock(limit=limit)
                curator.scalar.return_value = None
                curator.local_id.return_value = None
                curator.rows.return_value = []
                with (patch("roamkeep.jobs.candidates", return_value=tracks),
                      patch("roamkeep.jobs.acquire_verified", return_value=MagicMock()),
                      self.assertLogs(level="INFO") as logs):
                    Curator.refresh(curator)
                self.assertEqual(curator.stage.call_count, expected)
                self.assertIn(f"capped={12 - expected}", logs.output[0])


class AudioTests(unittest.TestCase):
    def setUp(self):
        self.provider = GoMusic("http://127.0.0.1:8080", "netease,qq", Path("."))

    def match(self, *rows):
        blob = {"code": 200, "data": {"songs": rows}}
        with patch("roamkeep.sources.json_get", return_value=blob):
            return next(self.provider.matches(CANDIDATE), None)

    def test_unique_provider_recording(self):
        self.assertEqual(self.match(GOOD, GOOD)["id"], "test")
        self.assertEqual(self.match(GOOD, dict(GOOD, id="competing-release", album="Other"))["id"], "test")

    def test_rejects_preview_vip_invalid_and_wrong_meta(self):
        for delta in ({"is_vip": True}, {"is_invalid": True}, {"extra": {"is_preview": "true"}},
                      {"duration": 0}, {"artist": "other"}, {"name": "unrelated"},
                      {"source": "wrong-provider"}):
            with self.subTest(delta=delta):
                self.assertIsNone(self.match(dict(GOOD, **delta)))

    def test_fuzzy_title_same_artist_different_release_and_duration(self):
        row = dict(GOOD, name="消愁（Live）", artist="毛 不易", album="Other", duration=303)
        self.assertEqual(self.match(row), row)
        with patch("roamkeep.sources.json_get", return_value={"code": 200, "data": {"songs": [row]}}):
            incomplete_recommendation = Candidate(CANDIDATE.mbid, "消愁", "毛不易", "", 0)
            self.assertEqual(next(self.provider.matches(incomplete_recommendation)), row)

    def test_corrupt_audio_probe_is_reported_as_a_job_error(self):
        with patch("roamkeep.sources.subprocess.run",
                   side_effect=subprocess.CalledProcessError(1, "ffprobe")):
            with self.assertRaisesRegex(ValueError, r"bad\.flac"):
                probe(Path("bad.flac"))

    def test_rejects_wrong_container(self):
        self.assertEqual(source_extension("flac", ["flac"]), ".flac")
        with self.assertRaises(ValueError):
            source_extension("aac", ["mpegts"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_flac_priority_with_real_audio(self):
        candidate = Candidate(CANDIDATE.mbid, "Fixture Track", "Fixture Artist", "Fixture Album", 8)
        order = ("kuwo", "migu", "netease", "qq")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for ext in ("mp3", "flac"):
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=8",
                                "-metadata", f"title={candidate.title}", "-metadata", f"artist={candidate.artist}",
                                "-metadata", f"album={candidate.album}", str(root / f"fixture.{ext}")], check=True)
            for scenario, expected, requests in (
                    ("flac", "flac", [("kuwo", "lossless"), ("migu", "lossless")]),
                    ("fallback", "mp3", [(source, "lossless") for source in order]),
                    ("retry", "mp3", [("kuwo", "lossless"), ("kuwo", "standard"),
                                      *((source, "lossless") for source in order[1:])]),
            ):
                attempts = []

                class Upstream(BaseHTTPRequestHandler):
                    def log_message(self, *_args):
                        pass

                    def do_GET(self):
                        url = urlsplit(self.path)
                        q = parse_qs(url.query)
                        if url.path.endswith("/search"):
                            source = q["sources"][0]
                            data = json.dumps({"code": 200, "data": {"songs": [{
                                "id": source, "source": source, "name": candidate.title,
                                "artist": candidate.artist, "album": candidate.album,
                                "duration": candidate.duration,
                            }]}}).encode()
                        elif url.path.endswith("/lyric"):
                            self.send_error(404)
                            return
                        else:
                            source, quality = q["source"][0], q["quality"][0]
                            attempts.append((source, quality))
                            if scenario == "retry" and (source, quality) == ("kuwo", "lossless"):
                                self.send_error(404)
                                return
                            ext = "flac" if scenario == "flac" and source == "migu" else "mp3"
                            data = (root / f"fixture.{ext}").read_bytes()
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)

                with self.subTest(scenario=scenario), ThreadingHTTPServer(("127.0.0.1", 0), Upstream) as http:
                    threading.Thread(target=http.serve_forever, daemon=True).start()
                    try:
                        provider = GoMusic(f"http://127.0.0.1:{http.server_port}", ",".join(order), root)
                        audio = provider.acquire(candidate)
                        self.assertTrue(audio.verified)
                        self.assertTrue(audio.name.endswith("." + expected))
                        self.assertEqual(audio.path.read_bytes(), (root / f"fixture.{expected}").read_bytes())
                        self.assertEqual(attempts, requests)
                        audio.cleanup()
                        self.assertEqual({path.name for path in root.iterdir()}, {"fixture.flac", "fixture.mp3"})
                    finally:
                        http.shutdown()


class ConfigTests(unittest.TestCase):
    def test_project_env_is_loaded_without_overriding_explicit_values(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            fixture = root / ".env"
            fixture.write_text("ROAMKEEP_TEST_PORT=18787 # comment\n" +
                               'ROAMKEEP_TEST_VALUE="text # stays"\n' +
                               "ROAMKEEP_TEST_EMPTY=\n", encoding="utf-8")
            with patch.dict(os.environ, {"ROAMKEEP_TEST_PORT": "19000"}, clear=True):
                load_env(fixture)
                self.assertEqual(os.environ["ROAMKEEP_TEST_PORT"], "19000")
                self.assertEqual(os.environ["ROAMKEEP_TEST_VALUE"], "text # stays")
                self.assertEqual(read_env(fixture)["ROAMKEEP_TEST_EMPTY"], "")


class PathTests(unittest.TestCase):
    def test_relative_path_only_maps_the_configured_server_root(self):
        linux = absolute_music_path("/srv/music")
        self.assertEqual(relative_music_path("/srv/music/Inbox/track.flac", linux).as_posix(), "Inbox/track.flac")
        for path in ("/srv/music-backup/track.flac", "/srv/music/../other.flac",
                     "Artist/Album/Track.flac", "/srv/music"):
            self.assertIsNone(relative_music_path(path, linux))
        windows = absolute_music_path("D:/Music")
        self.assertEqual(relative_music_path(r"d:\music\Saved\song.flac", windows).as_posix(), "Saved/song.flac")


class PlaylistTests(unittest.TestCase):
    def test_creates_with_default_or_custom_name(self):
        nav = Navidrome("http://localhost", "user", "password")
        self.assertEqual(DEFAULT_PLAYLIST, "RoamKeep·Discovery")
        for name in (DEFAULT_PLAYLIST, "My Discovery"):
            with self.subTest(name=name), patch.object(
                nav, "api", return_value={"playlist": {"id": "managed"}}
            ) as api:
                self.assertEqual(nav.publish_playlist(None, name, ["song"]), "managed")
                api.assert_called_once_with("createPlaylist", name=name, songId=["song"])

    def test_renames_managed_playlist_in_place(self):
        nav = Navidrome("http://localhost", "user", "password")
        for old, new in (("RoamKeep · 发现", DEFAULT_PLAYLIST),
                         ("Music Curator · 发现", DEFAULT_PLAYLIST),
                         (DEFAULT_PLAYLIST, "My Discovery")):
            with self.subTest(old=old, new=new), patch.object(
                nav, "api", return_value={"playlist": {"name": old, "entry": [{"id": "song"}]}}
            ) as api:
                self.assertEqual(nav.publish_playlist("managed", new, ["song"]), "managed")
                self.assertEqual(api.call_args_list, [
                    call("getPlaylist", id="managed"),
                    call("updatePlaylist", playlistId="managed", name=new),
                ])


class MoveTests(unittest.TestCase):
    def test_no_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d, "a"), Path(d, "b")
            src.write_bytes(b"cache")
            dst.write_bytes(b"existing")
            with self.assertRaises(FileExistsError):
                rename_new(src, dst)
            self.assertEqual(src.read_bytes(), b"cache")
            self.assertEqual(dst.read_bytes(), b"existing")

    def test_transfer_across_mounts_and_resume_without_overwriting(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d, "a.flac"), Path(d, "b.flac")
            src.write_bytes(b"original audio")
            expected = sha(src)
            with patch("roamkeep.jobs.rename_new", side_effect=OSError(errno.EXDEV, "different mounts")):
                actual_unlink = Path.unlink
                def interrupt(path, *args, **kwargs):
                    if path == src:
                        raise InterruptedError("test interrupted at source removal")
                    return actual_unlink(path, *args, **kwargs)
                with patch.object(Path, "unlink", interrupt), self.assertRaises(InterruptedError):
                    transfer_file(src, dst, expected)
                self.assertEqual(src.read_bytes(), dst.read_bytes())
                transfer_file(src, dst, expected)
            self.assertFalse(src.exists())
            self.assertEqual(sha(dst), expected)
            self.assertEqual(list(Path(d).iterdir()), [dst])
            src.write_bytes(dst.read_bytes())
            with self.assertRaises(FileExistsError):
                transfer_file(src, dst, expected)
            self.assertTrue(src.exists())


if __name__ == "__main__":
    unittest.main()
