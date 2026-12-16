"""读取 ListenBrainz 每周探索歌单并生成候选曲目。"""
import re
from urllib.parse import quote

from ...common.http import json_get
from ..types import Candidate

UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def candidates(base, user):
    """读取每周探索歌单，按录音 MBID 去重并保持原有推荐顺序。"""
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


def last_path(uri):
    return uri.rstrip("/").rsplit("/", 1)[-1]
