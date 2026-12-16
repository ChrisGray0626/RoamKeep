"""验证一首推荐曲目从模拟音源进入真实 Navidrome 并随收藏归档。"""
import json
import os
import secrets
import string
import subprocess
import sys
import tempfile
import threading
import time
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

NAVIDROME = "http://navidrome:4533"
USER = "fixture"
PASSWORD = "Fixture-Local-Only83!"
PLAYLIST = "RoamKeep Test"
RECORDING = "93bcd5d2-aab3-48cc-a1d5-59c26e584b0e"
TITLE = "Fixture Track"
ARTIST = "Fixture Artist"
ALBUM = "Fixture Album"
DURATION = 8
LYRICS = "[00:01.00]RoamKeep fixture lyric"
CLI = [sys.executable, "-m", "roamkeep"]


def main():
    admin = post("/auth/createAdmin", {"username": USER, "password": PASSWORD, "name": "Fixture"})
    post("/api/library", {"name": "Archive fixture", "path": "/library"}, admin["token"])
    api_key = "nds_" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(22))
    post("/api/player", {"name": "RoamKeep fixture", "apiKey": api_key,
                         "reportRealPath": True, "scrobbleEnabled": True}, admin["token"])
    nav = partial(subsonic, api_key)
    assert nav("tokenInfo")["tokenInfo"]["username"] == USER

    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        track = work / "fixture.flac"
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"sine=duration={DURATION}",
            "-metadata", f"title={TITLE}", "-metadata", f"artist={ARTIST}",
            "-metadata", f"album={ALBUM}", "-metadata", f"album_artist={ARTIST}", "-metadata", "track=1",
            str(track),
        ], check=True)
        sample = track.read_bytes()
        with mock_upstreams(sample) as upstream:
            server = threading.Thread(target=upstream.serve_forever)
            server.start()
            try:
                url = f"http://127.0.0.1:{upstream.server_port}"
                env = dict(os.environ, NAVIDROME_URL=NAVIDROME, NAVIDROME_API_KEY=api_key,
                           GO_MUSIC_API_URL=url,
                           LISTENBRAINZ_URL=url, LISTENBRAINZ_USER=USER,
                           PLAYLIST_NAME=PLAYLIST, ARCHIVE_SECONDS="1")
                verify_archive(work, env, sample, nav)
            finally:
                upstream.shutdown()
                server.join()
    print("PASS: discovery playlist, favorite archive, lyrics and playback history", flush=True)


def verify_archive(work, env, sample, nav):
    worker_log = work / "worker.log"
    with worker_log.open("w", encoding="utf-8") as output:
        worker = subprocess.Popen([*CLI, "run"], env=env, stdout=output, stderr=output)
    try:
        wait_for_log(worker, worker_log, "published 1 recommendations")
        playlist = next(p for p in nav("getPlaylists")["playlists"]["playlist"] if p["name"] == PLAYLIST)
        entries = nav("getPlaylist", id=playlist["id"])["playlist"]["entry"]
        assert len(entries) == 1, entries
        track_id = entries[0]["id"]
        cached = Path(nav("getSong", id=track_id)["song"]["path"])
        assert cached.is_relative_to("/discovery") and cached.read_bytes() == sample

        nav("scrobble", id=track_id, submission="true")
        nav("star", id=track_id)
        wait_for_log(worker, worker_log, "INFO archived")
        song = nav("getSong", id=track_id)["song"]
        target = Path("/library") / f"{ARTIST} - {ALBUM}" / f"{TITLE}.flac"
        assert Path(song["path"]) == target and song["starred"] and song["playCount"] == 1, song
        assert target.read_bytes() == sample
        assert target.with_suffix(".lrc").read_text(encoding="utf-8").strip() == LYRICS
        assert not cached.exists() and not cached.with_suffix(".lrc").exists()
    except Exception:
        print(worker_log.read_text(encoding="utf-8"), file=sys.stderr)
        raise
    finally:
        worker.terminate()
        worker.wait(timeout=10)

    subprocess.run([*CLI, "refresh"], env=env, check=True, timeout=25)
    assert list(Path("/library").rglob("*.flac")) == [target]
    assert not list(Path("/discovery").rglob("*.flac"))


def mock_upstreams(audio):
    """只模拟外部推荐和音源，扫描、收藏和歌单使用真实 Navidrome。"""
    responses = {
        "/1/user/fixture/playlists/createdfor": {"playlists": [{"playlist": {
            "title": "Weekly Exploration for Fixture",
            "identifier": "https://listenbrainz.org/playlist/ccf95035-d37a-4e0a-b2a9-47144f1f773a",
            "track": [{
                "identifier": [f"https://musicbrainz.org/recording/{RECORDING}"],
                "title": TITLE + " (Live)", "creator": ARTIST,
                "duration": DURATION * 1000, "album": ALBUM,
            }],
        }}]},
        "/api/v1/music/search": {"code": 200, "data": {"songs": [{
            "id": "fixture", "name": TITLE, "artist": ARTIST, "album": ALBUM,
            "source": "netease", "duration": DURATION,
        }]}},
        "/api/v1/music/lyric": {"code": 200, "data": {"lyric": LYRICS}},
    }

    class Upstream(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/api/v1/music/stream":
                body, content_type = audio, "audio/flac"
            elif path in responses:
                body, content_type = json.dumps(responses[path]).encode(), "application/json"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", 0), Upstream)


def post(path, data, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-ND-Authorization"] = f"Bearer {token}"
    request = Request(NAVIDROME + path, data=json.dumps(data).encode(), headers=headers)
    with urlopen(request, timeout=10) as response:
        return json.load(response)


def subsonic(api_key, endpoint, **params):
    form = urlencode(dict(apiKey=api_key, v="1.16.1", c="fixture", f="json", **params))
    request = Request(f"{NAVIDROME}/rest/{endpoint}.view", data=form.encode("ascii"))
    with urlopen(request, timeout=10) as response:
        result = json.load(response)["subsonic-response"]
    assert result["status"] == "ok", result
    return result


def wait_for_log(worker, log, message):
    deadline = time.monotonic() + 25
    while worker.poll() is None and time.monotonic() < deadline:
        if message in log.read_text(encoding="utf-8"):
            return
        time.sleep(0.25)
    raise AssertionError(f"Worker did not report {message!r}")


if __name__ == "__main__":
    main()
