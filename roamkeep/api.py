"""Navidrome and ListenBrainz HTTP interfaces."""
import hashlib
import json
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

DEFAULT_PLAYLIST = "RoamKeep · 发现"
LEGACY_PLAYLIST = "Music Curator · 发现"
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def json_get(base, params=(), timeout=20):
    url = base + ("?" + urlencode(params, doseq=True) if params else "")
    try:
        with urlopen(Request(url, headers={"User-Agent": "RoamKeep/0.2"}), timeout=timeout) as response:
            raw = response.read(32 << 20)
            try:
                return json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                host = urlsplit(base).hostname
                raise RuntimeError(f"{host} returned non-JSON; verify network/API access") from None
    except HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}") from None
    except URLError as exc:
        raise RuntimeError(f"upstream request failed: {exc.reason}") from None


class NavidromeError(RuntimeError):
    def __init__(self, method, code):
        self.code = code
        super().__init__(f"Navidrome {method}: code {code}")


def absolute_music_path(value):
    value = value.replace(chr(92), "/")
    path = PurePosixPath(value)
    if not (value.startswith("/") or re.match(r"^[A-Za-z]:/", value)) or ".." in path.parts:
        raise ValueError("Navidrome directory mappings must be absolute")
    return path


def relative_music_path(raw, root):
    # Navidrome reports its own absolute path, not the local bind mount.
    value = str(raw or "").replace(chr(92), "/")
    try:
        parts = absolute_music_path(value).parts
    except ValueError:
        return None
    base = root.parts
    windows = bool(re.match(r"^[A-Za-z]:/", root.as_posix()) or root.as_posix().startswith("//"))
    comparable = tuple(p.casefold() for p in parts[:len(base)]) if windows else parts[:len(base)]
    compare_root = tuple(p.casefold() for p in base) if windows else base
    suffix = parts[len(base):]
    if comparable != compare_root or not suffix or any(":" in part for part in suffix):
        return None
    return PurePosixPath(*suffix)


class Navidrome:
    def __init__(self, url, user, password):
        self.url, self.user, self.password = url.rstrip("/"), user, password

    def api(self, method, *, timeout=20, **params):
        salt = secrets.token_hex(12)
        token = hashlib.md5((self.password + salt).encode(), usedforsecurity=False).hexdigest()
        result = json_get(f"{self.url}/rest/{method}.view", {
            **params, "u": self.user, "t": token, "s": salt,
            "v": "1.16.1", "c": "roamkeep", "f": "json",
        }, timeout).get("subsonic-response", {})
        if result.get("status") != "ok":
            error = result.get("error", {})
            raise NavidromeError(method, error.get("code"))
        return result

    def song(self, track_id, *, timeout=20):
        song = self.api("getSong", id=track_id, timeout=timeout).get("song", {})
        if song.get("id") != track_id:
            raise RuntimeError("Navidrome returned a different song ID")
        return song

    def starred(self):
        return {x["id"] for x in self.api("getStarred2").get("starred2", {}).get("song", [])}

    def search(self, query, *, count=100):
        return self.api("search3", query=query, artistCount=0, albumCount=0,
                        songCount=count).get("searchResult3", {}).get("song", [])

    def scan(self):
        def wait_idle():
            end = time.monotonic() + 120
            while time.monotonic() < end:
                if not self.api("getScanStatus")["scanStatus"]["scanning"]:
                    return
                time.sleep(1)
            raise RuntimeError("Navidrome scan timed out")

        # A background scan can make startScan return without visiting our paths.
        wait_idle()
        self.api("startScan", timeout=120)
        wait_idle()

    def publish_playlist(self, pid, name, ids):
        if not pid:
            return self.api("createPlaylist", name=name, songId=ids)["playlist"]["id"]
        playlist = self.api("getPlaylist", id=pid)["playlist"]
        if playlist["name"] != name:
            if name != DEFAULT_PLAYLIST or playlist["name"] != LEGACY_PLAYLIST:
                raise RuntimeError("managed playlist renamed; refusing to overwrite")
            # Migrate only the recorded managed playlist, keeping its ID intact.
            self.api("updatePlaylist", playlistId=pid, name=name)
        if [x["id"] for x in playlist.get("entry", [])] != ids:
            self.api("createPlaylist", playlistId=pid, songId=ids)
        return pid


@dataclass(frozen=True)
class Candidate:
    mbid: str
    title: str
    artist: str
    album: str
    duration: int


def last_path(uri):
    return uri.rstrip("/").rsplit("/", 1)[-1]


def candidates(base, user):
    url = base.rstrip("/") + "/1"
    playlists = json_get(f"{url}/user/{quote(user, safe='')}/playlists/createdfor",
                         {"count": 50}).get("playlists", [])
    playlist = next((p["playlist"] for p in playlists
                     if "weekly exploration" in p["playlist"].get("title", "").lower()
                     and p["playlist"].get("identifier")), None)
    if not playlist:
        raise RuntimeError("ListenBrainz has no Weekly Exploration playlist yet")
    if not playlist.get("track"):
        pid = last_path(playlist["identifier"])
        if not UUID.fullmatch(pid):
            raise RuntimeError("invalid ListenBrainz playlist ID")
        playlist = json_get(f"{url}/playlist/{pid}")["playlist"]
    seen = set()
    for row in playlist.get("track", []):
        identifiers = row.get("identifier") or []
        if isinstance(identifiers, str):
            identifiers = [identifiers]
        for raw in identifiers:
            mbid = last_path(raw).lower()
            if UUID.fullmatch(mbid) and mbid not in seen and row.get("title") and row.get("creator"):
                seen.add(mbid)
                yield Candidate(mbid, row["title"], row["creator"], row.get("album") or "",
                                int(row.get("duration") or 0) // 1000)
                break
