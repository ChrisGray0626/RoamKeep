"""Navidrome API、路径映射和曲目身份核对。"""
import hashlib
import re
import secrets
import time
from pathlib import PurePosixPath

from ..constants import DISCOVERY_STATE_PREFIX, LIBRARY_STATE_PREFIX
from .http import json_get


class Navidrome:
    """封装 OpenSubsonic 调用，统一处理认证、响应和接口错误。"""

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

        # 先等其他扫描结束，再触发能看到本轮文件变动的扫描。
        wait_idle()
        self.api("startScan", timeout=120)
        wait_idle()

    def publish_playlist(self, pid, name, ids):
        if not pid:
            return self.api("createPlaylist", name=name, songId=ids)["playlist"]["id"]
        playlist = self.api("getPlaylist", id=pid)["playlist"]
        if playlist["name"] != name:
            # 更新受管理歌单的配置名称，同时保留其 ID。
            self.api("updatePlaylist", playlistId=pid, name=name)
        if [x["id"] for x in playlist.get("entry", [])] != ids:
            self.api("createPlaylist", playlistId=pid, songId=ids)
        return pid


class NavidromeLibrary:
    """映射发现库、正式库的路径，并核对 Navidrome 曲目身份。"""

    def __init__(self, nav, cache, archive, reported_cache, reported_archive):
        self.nav = nav
        self.cache = cache
        # SQLite 保存逻辑路径，例如 Discovery/<录音 ID>/song.flac。
        self.locations = {
            PurePosixPath(DISCOVERY_STATE_PREFIX): (cache, absolute_music_path(reported_cache)),
            PurePosixPath(LIBRARY_STATE_PREFIX): (archive, absolute_music_path(reported_archive)),
        }

    def local_path(self, key):
        """将状态库的逻辑路径转换为 RoamKeep 进程看到的文件路径。"""
        path = PurePosixPath(key)
        if ".." not in path.parts:
            for prefix, (local, _remote) in self.locations.items():
                if path.is_relative_to(prefix):
                    return local.joinpath(*path.relative_to(prefix).parts)
        raise ValueError("unknown music path in RoamKeep state")

    def reported_key(self, song):
        """将 Navidrome 报告的容器路径转换为同一套逻辑路径。"""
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
        """用曲名找到扫描结果，再用路径核对，避免把同名曲目当成本次下载。"""
        found = {s["id"] for s in self.nav.search(track["title"])
                 if s.get("id") and self.reported_key(s) == track["cache"]}
        if len(found) == 1:
            track_id = found.pop()
            if self.song_at(track_id, track["cache"]):
                return track_id
        return None

    def local_id(self, candidate):
        """仅复用 MBID 一致且文件仍在的录音，优先选正式库中的版本。"""
        matches = []
        for song in self.nav.search(candidate.mbid):
            if str(song.get("musicBrainzId") or "").lower() != candidate.mbid or not song.get("id"):
                continue
            key = self.reported_key(song)
            if key and self.local_path(key).is_file():
                matches.append((not PurePosixPath(key).is_relative_to(LIBRARY_STATE_PREFIX), song["id"]))
        return min(matches)[1] if matches else None


class NavidromeError(RuntimeError):
    def __init__(self, method, code):
        self.code = code
        super().__init__(f"Navidrome {method}: code {code}")


def relative_music_path(raw, root):
    # Navidrome 返回的是自身视角下的绝对路径，不是本地绑定挂载路径。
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


def absolute_music_path(value):
    value = value.replace(chr(92), "/")
    path = PurePosixPath(value)
    if not (value.startswith("/") or re.match(r"^[A-Za-z]:/", value)) or ".." in path.parts:
        raise ValueError("Navidrome directory mappings must be absolute")
    return path
