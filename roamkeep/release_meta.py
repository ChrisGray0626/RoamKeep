"""Resolve published track order from the exact MusicBrainz recording and release."""

from functools import lru_cache
import json
from threading import Lock
import time
import unicodedata
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import UUID

_MAX_EDITIONS = 5
_lock = Lock()
_next_request = 0.0


def _get(url):
    global _next_request
    with _lock:
        time.sleep(max(0, _next_request - time.monotonic()))
        _next_request = time.monotonic() + 1.05
    req = Request(url, headers={
        "User-Agent": "RoamKeep/1.0 (personal Navidrome discovery library)",
        "Accept": "application/json",
    })
    with urlopen(req, timeout=6) as response:
        return json.load(response)


def _album(value):
    return " ".join(unicodedata.normalize("NFC", value).casefold().split()) if isinstance(value, str) else ""


def _mbid(value):
    try:
        return str(UUID(value))
    except (TypeError, ValueError, AttributeError):
        return ""


def _positive(value):
    if isinstance(value, bool):
        return ""
    text = str(value)
    return str(int(text)) if text.isascii() and text.isdecimal() and 0 < int(text) else ""


def _credits(credits):
    if not isinstance(credits, list) or not credits:
        return ""
    names = []
    for credit in credits:
        if not isinstance(credit, dict):
            return ""
        name = credit.get("name") or credit.get("artist", {}).get("name")
        join = credit.get("joinphrase", "")
        if not isinstance(name, str) or not name.strip() or not isinstance(join, str):
            return ""
        names.append(name + join)
    return "".join(names).strip()


def _extract(release, mbid):
    media = release["media"]
    if not isinstance(media, list) or not media:
        return {}
    matches = [(medium, track) for medium in media for track in medium.get("tracks", [])
               if track.get("recording", {}).get("id") == mbid]
    if len(matches) != 1:
        return {}
    medium, track = matches[0]
    # Do not treat the ordinal "position" as the release's printed track number.
    disc_total = _positive(release.get("medium-count", len(media)))
    if int(disc_total or 0) != len(media):
        disc_total = ""
    return {"album_artist": _credits(release.get("artist-credit")),
            "track": _positive(track.get("number")), "disc": _positive(medium.get("position")),
            "disctotal": disc_total}


class ReleaseMetadata:
    def __init__(self, base="https://musicbrainz.org/ws/2", get=None):
        self.base = base.rstrip("/")
        self.get = get or _get
        self._cached = lru_cache(maxsize=128)(self._lookup)

    def _request(self, endpoint, **params):
        return self.get(f"{self.base}/{endpoint}?" + urlencode(dict(fmt="json", **params)))

    def lookup(self, recording_mbid, album_title):
        mbid, title = _mbid(recording_mbid), _album(album_title)
        return dict(self._cached(mbid, title)) if mbid and title else {}

    def _lookup(self, mbid, title):
        try:
            response = self._request("release", recording=mbid, status="official", limit=100)
            total = response["release-count"]
            releases = response["releases"]
            # Read at most two complete pages. A partial result cannot rule out conflicting editions.
            if total > 200 or len(releases) != min(total, 100):
                return {}
            if total > 100:
                tail = self._request("release", recording=mbid, status="official", limit=100, offset=100)
                if tail["release-count"] != total or tail["release-offset"] != 100 or len(tail["releases"]) != total - 100:
                    return {}
                releases += tail["releases"]
            ids = sorted({item.get("id", "") for item in releases
                          if _album(item.get("title")) == title and item.get("status") == "Official"})
            if not ids or len(ids) > _MAX_EDITIONS or any(not _mbid(i) for i in ids):
                return {}
            results = []
            for ident in ids:
                detail = self._request("release/" + ident, inc="recordings+artist-credits")
                if (detail.get("id") != ident or detail.get("status") != "Official"
                        or _album(detail.get("title")) != title):
                    return {}
                fields = _extract(detail, mbid)
                if not fields:
                    return {}
                results.append(fields)
            # One field can agree even if another is edition-dependent.
            return {key: value for key, value in results[0].items()
                    if value and all(result.get(key) == value for result in results[1:])}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}
