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
from unittest.mock import MagicMock, call, patch
from urllib.parse import parse_qs, urlsplit

from roamkeep.app import RoamKeep
from roamkeep.common.navidrome import (Navidrome,
                          absolute_music_path, relative_music_path)
from roamkeep.constants import DEFAULT_PLAYLIST_NAME
from roamkeep.discovery.types import Candidate
from roamkeep.discovery.task import Discovery
from roamkeep.common.files import sha, transfer_file
from roamkeep.discovery.download.go_music import GoMusic

CANDIDATE = Candidate("93bcd5d2-aab3-48cc-a1d5-59c26e584b0e", "消愁", "毛不易", "平凡的一天", 260)
GOOD = {"id": "test", "name": CANDIDATE.title, "artist": CANDIDATE.artist,
        "album": CANDIDATE.album, "duration": 260, "source": "netease"}


class DiscoveryLimitTests(unittest.TestCase):
    def test_refresh_uses_entire_list_or_explicit_limit(self):
        tracks = [Candidate(str(i), "Song", "Artist", "Album", 180) for i in range(12)]
        for limit, expected in ((0, 12), (5, 5)):
            with self.subTest(limit=limit):
                discovery = MagicMock(limit=limit)
                discovery.store.playlist_id.return_value = None
                discovery.library.local_id.return_value = None
                discovery.store.tracks_by_mbid.return_value = {}
                discovery.finish_staging.return_value = 0
                discovery.recommendations.return_value = tracks
                with (patch("roamkeep.discovery.task.acquire_verified", return_value=MagicMock()),
                      self.assertLogs(level="INFO") as logs):
                    Discovery.refresh(discovery)
                self.assertEqual(discovery.stage.call_count, expected)
                self.assertIn(f"capped={12 - expected}", logs.output[0])


class AudioTests(unittest.TestCase):
    def setUp(self):
        self.provider = GoMusic("http://127.0.0.1:8080", "netease,qq", Path("."))

    def match(self, *rows):
        blob = {"code": 200, "data": {"songs": rows}}
        with patch("roamkeep.discovery.download.go_music.json_get", return_value=blob):
            return next(self.provider.matches(CANDIDATE), None)

    def test_rejects_preview_vip_invalid_and_wrong_meta(self):
        for delta in ({"is_vip": True}, {"is_invalid": True}, {"extra": {"is_preview": "true"}},
                      {"duration": 0}, {"artist": "other"}, {"name": "unrelated"},
                      {"source": "wrong-provider"}):
            with self.subTest(delta=delta):
                self.assertIsNone(self.match(dict(GOOD, **delta)))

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
                        self.assertTrue(audio.name.endswith("." + expected))
                        self.assertEqual(audio.path.read_bytes(), (root / f"fixture.{expected}").read_bytes())
                        self.assertEqual(attempts, requests)
                        audio.cleanup()
                        self.assertEqual({path.name for path in root.iterdir()}, {"fixture.flac", "fixture.mp3"})
                    finally:
                        http.shutdown()


class PathTests(unittest.TestCase):
    def test_relative_path_only_maps_the_configured_server_root(self):
        linux = absolute_music_path("/srv/music")
        self.assertEqual(relative_music_path("/srv/music/Album/track.flac", linux).as_posix(), "Album/track.flac")
        for path in ("/srv/music-backup/track.flac", "/srv/music/../other.flac",
                     "Artist/Album/Track.flac", "/srv/music"):
            self.assertIsNone(relative_music_path(path, linux))
        windows = absolute_music_path("D:/Music")
        self.assertEqual(relative_music_path(r"d:\music\Saved\song.flac", windows).as_posix(), "Saved/song.flac")


class PlaylistTests(unittest.TestCase):
    def test_renames_managed_playlist_in_place(self):
        nav = Navidrome("http://localhost", "fixture-key")
        playlist = {"name": DEFAULT_PLAYLIST_NAME, "entry": [{"id": "song"}]}
        with patch.object(nav, "api", return_value={"playlist": playlist}) as api:
            self.assertEqual(nav.publish_playlist("managed", "My Discovery", ["song"]), "managed")
            self.assertEqual(api.call_args_list, [
                call("getPlaylist", id="managed"),
                call("updatePlaylist", playlistId="managed", name="My Discovery"),
            ])


class NavidromeAuthenticationTests(unittest.TestCase):
    def test_requires_api_key(self):
        for env in ({}, {"NAVIDROME_API_KEY": "  "}):
            with self.subTest(env=env), self.assertRaisesRegex(ValueError, "NAVIDROME_API_KEY"):
                RoamKeep(env)

    def test_posts_only_api_key_with_playlist_form_parameters(self):
        nav = Navidrome("http://localhost/navidrome/", "fixture-key")
        with patch("roamkeep.common.http.urlopen") as urlopen:
            response = urlopen.return_value.__enter__.return_value
            response.read.return_value = b'{"subsonic-response":{"status":"ok","playlist":{"id":"new"}}}'
            self.assertEqual(nav.publish_playlist(None, "My Discovery", ["first", "second"]), "new")

        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url, "http://localhost/navidrome/rest/createPlaylist.view")
        self.assertEqual(parse_qs(request.data.decode("ascii")), {
            "apiKey": ["fixture-key"], "v": ["1.16.1"], "c": ["roamkeep"], "f": ["json"],
            "name": ["My Discovery"], "songId": ["first", "second"],
        })


class MoveTests(unittest.TestCase):
    def test_transfer_across_mounts_and_resume_without_overwriting(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d, "a.flac"), Path(d, "b.flac")
            src.write_bytes(b"original audio")
            expected = sha(src)
            link = os.link

            def cross_volume(source, target):
                if source == src:
                    raise OSError(errno.EXDEV, "different mounts")
                link(source, target)

            with patch("roamkeep.common.files.os.link", side_effect=cross_volume):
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
