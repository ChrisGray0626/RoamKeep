"""Acquire and validate complete recordings before publishing them to Navidrome."""
import json
import logging
import re
import subprocess
import tempfile
import unicodedata
from difflib import SequenceMatcher
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener, urlopen

from .api import json_get
from .metadata import add_album_artist, add_cover, lyrics_for, public_cover_url

MAX_AUDIO = 120 << 20
GO_MUSIC_PROVIDERS = {"qq", "netease", "kugou", "kuwo", "migu"}
STREAM_IDS = {
    "migu": ("content_id", "copyright_id", "song_id", "album_id"),
    "kugou": ("hash", "album_audio_id", "audio_id", "album_id"),
}
EXTS = {".flac", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".alac"}


class Unavailable(Exception):
    """No uniquely matched, downloadable full recording."""


@dataclass
class Audio:
    path: Path
    name: str
    attested: bool = False
    duration: int = 0
    temporary: bool = False
    verified: bool = False
    lyrics: str = ""

    def cleanup(self):
        if self.temporary:
            self.path.unlink(missing_ok=True)


def norm(text):
    return " ".join((text or "").split()).casefold()


def artist_key(text):
    """Normalize display punctuation and credits without accepting a different artist."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", text or "").casefold() if ch.isalnum())


_VERSION_SUFFIX = re.compile(r"\s*(?:[\(\[]([^)\]]+)[)\]]|\s+[-–—]\s+(.+))\s*$")
_VERSION_WORD = re.compile(
    r"\b(?:live|acoustic|remaster(?:ed)?|radio edit|album version|single version|feat\.?|ft\.?|bonus track|"
    r"clean version|explicit|instrumental|demo|remix|mono|stereo|deluxe)\b|现场|現場|演唱会|演唱會|不插电|重制|伴奏",
    re.IGNORECASE,
)


def title_base(text):
    text = unicodedata.normalize("NFKC", text or "")
    suffix = _VERSION_SUFFIX.search(text)
    if suffix and _VERSION_WORD.search(suffix.group(1) or suffix.group(2)):
        return artist_key(text[:suffix.start()])
    return artist_key(text)


def title_score(expected, found):
    one, two = artist_key(expected), artist_key(found)
    if one and one == two:
        return 3.0
    one, two = title_base(expected), title_base(found)
    if one and one == two:
        return 2.0
    if min(len(one), len(two)) >= 5:
        score = SequenceMatcher(None, one, two, autojunk=False).ratio()
        if score >= 0.90:
            return score
    return 0.0


def near(a, b):
    return abs(a - b) <= 3


def segment(text):
    part = re.sub(r'[/\\:\x00-\x1f]', "_", text).strip()
    return part if part not in ("", ".", "..") else "_"


def require_http(url):
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
        raise ValueError("expected an HTTP(S) URL without credentials")
    return parsed


def probe(path):
    try:
        result = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                 "stream=codec_type,codec_name:stream_tags:format=duration,format_name:format_tags",
                                 "-of", "json", str(path)], capture_output=True, timeout=30, check=True)
    except subprocess.SubprocessError as exc:
        raise ValueError(f"could not read audio metadata: {Path(path).name}") from exc
    info = json.loads(result.stdout)
    audio = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), {})
    fmt = info.get("format", {})
    # Vorbis/Opus typically keep tags on the audio stream, not the container.
    tags = {k.lower().replace(" ", "_"): v for group in (fmt.get("tags", {}), audio.get("tags", {}))
            for k, v in group.items()}
    return audio.get("codec_name", ""), fmt.get("format_name", "").split(","), int(float(fmt.get("duration", 0)) + .5), tags


def verify_audio(material, candidate):
    codec, _, duration, tags = probe(material.path)
    mbid = (tags.get("musicbrainz_trackid") or tags.get("musicbrainz_recording_id")
            or tags.get("musicbrainz_recordingid") or "")
    if not codec or duration <= 0:
        raise ValueError("no complete audio stream")
    if (mbid and mbid.lower() != candidate.mbid) or (not mbid and not material.attested):
        raise ValueError("MusicBrainz recording ID mismatch or missing recording attestation")
    if any(norm(tags.get(k)) != norm(getattr(candidate, k)) for k in ("title", "artist")):
        raise ValueError("embedded title or artist does not match")
    expected = candidate.duration or material.duration
    if (expected and not near(duration, expected)) or (not expected and duration < 60 and not mbid):
        raise ValueError("recording duration does not match")
    decode_audio(material.path)


def decode_audio(path):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path),
                    "-map", "0:a:0", "-f", "null", "-"], capture_output=True, timeout=180, check=True)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def fetch(inbox, url, *, provider=False):
    require_http(url)
    opener = build_opener(NoRedirect()).open if provider else urlopen
    try:
        response = opener(url, timeout=90)
    except HTTPError as exc:
        if exc.code in (401, 402, 403, 404):
            raise Unavailable() from None
        raise ValueError(f"audio download HTTP {exc.code}") from None
    with response:
        size = response.headers.get("Content-Length")
        if provider and "preview" in response.headers.get("X-Audio-Quality", "").lower():
            raise Unavailable()
        if response.status != 200 or (size and int(size) > MAX_AUDIO):
            raise ValueError("audio download failed or exceeds 120 MiB")
        count = 0
        with tempfile.NamedTemporaryFile(dir=inbox, prefix=".download-", suffix=".part",
                                         delete=False) as out:
            path = Path(out.name)
            try:
                while chunk := response.read(1 << 16):
                    count += len(chunk)
                    if count > MAX_AUDIO:
                        raise ValueError("audio download exceeds 120 MiB")
                    out.write(chunk)
                if not count or (size and count != int(size)):
                    raise ValueError("audio download incomplete")
            except BaseException:
                out.close()
                path.unlink(missing_ok=True)
                raise
    return path


def approved_url(inbox, url, name, duration):
    path = require_http(url).path
    name = name or Path(path).name
    if name != segment(name) or Path(name).suffix.lower() not in EXTS:
        raise ValueError("approved filename must have a supported audio extension")
    return Audio(fetch(inbox, url), name, True, duration, True)


class Inbox:
    def __init__(self, path):
        self.path = path

    def acquire(self, c):
        folder = self.path / c.mbid
        if folder.is_dir() and not folder.is_symlink():
            files = [p for p in folder.iterdir()
                     if p.is_file() and not p.is_symlink() and p.suffix.lower() in EXTS]
            if len(files) != 1:
                raise ValueError(f"Inbox {c.mbid} needs exactly one audio file")
            return Audio(files[0], files[0].name, True)
        for p in sorted(self.path.iterdir()):
            if (p.is_file() and not p.is_symlink() and p.suffix.lower() in EXTS
                    and p.stem.lower() == c.mbid):
                return Audio(p, p.name)
        metadata = self.path / "sources.json"
        if not metadata.is_file():
            raise Unavailable()
        row = json.loads(metadata.read_text(encoding="utf-8")).get(c.mbid)
        if row is None:
            raise Unavailable()
        row = {k.lower(): v for k, v in row.items()}
        duration = int(row.get("duration", 0))
        if norm(row.get("title")) != norm(c.title) or norm(row.get("artist")) != norm(c.artist) or duration <= 0:
            raise ValueError("approved source metadata mismatch")
        return approved_url(self.path, row["url"], row.get("filename"), duration)


class Jamendo:
    def __init__(self, url, client_id, inbox):
        self.url, self.client_id, self.inbox = url.rstrip("/"), client_id, inbox

    def acquire(self, c):
        if not c.album or not c.duration:
            raise Unavailable()
        result = json_get(self.url + "/v3.0/tracks/", {
            "client_id": self.client_id, "format": "json", "limit": 30,
            "namesearch": c.title, "audiodlformat": "mp32",
        })
        if result.get("headers", {}).get("status") != "success":
            raise RuntimeError("Jamendo search failed")
        matches = [row for row in result.get("results", [])
                   if row.get("audiodownload_allowed") is True and row.get("audiodownload")
                   and norm(row.get("name")) == norm(c.title)
                   and norm(row.get("artist_name")) == norm(c.artist)
                   and norm(row.get("album_name")) == norm(c.album)
                   and near(int(row.get("duration", 0)), c.duration)]
        if len(matches) != 1:
            raise Unavailable()
        row = matches[0]
        return approved_url(self.inbox, row["audiodownload"],
                            segment(f"{c.artist} - {c.title}") + ".mp3", int(row["duration"]))


def source_extension(codec, formats):
    if codec in ("mp3", "flac") and codec in formats:
        return "." + codec
    if codec in ("aac", "alac") and "m4a" in formats:
        return ".m4a"
    if codec in ("opus", "vorbis") and "ogg" in formats:
        return ".ogg"
    if codec.startswith("pcm_") and "wav" in formats:
        return ".wav"
    raise ValueError("unsupported audio container")


class GoMusic:
    def __init__(self, url, providers, inbox):
        parsed = require_http(url)
        if parsed.query or parsed.fragment:
            raise ValueError("GO_MUSIC_API_URL must be a base URL")
        self.url, self.inbox = url.rstrip("/"), inbox
        self.providers = list(dict.fromkeys(k.strip().lower() for k in providers.split(",")))
        self.album_artists = {}
        if set(self.providers) - GO_MUSIC_PROVIDERS:
            allowed = ", ".join(sorted(GO_MUSIC_PROVIDERS))
            raise ValueError(f"GO_MUSIC_SOURCES must explicitly list supported providers: {allowed}")

    def matches(self, c):
        for provider in self.providers:
            # An upstream search hanging on one provider must not hide results
            # from another. Query each provider separately.
            try:
                result = json_get(self.url + "/api/v1/music/search", {
                    "q": f"{c.artist} {c.title}", "type": "song", "sources": [provider],
                }, 15)
                if result.get("code") != 200:
                    raise RuntimeError("go-music-api search failed")
            except (OSError, ValueError, RuntimeError):
                logging.info("go-music-api %s: search unavailable for %s", provider, c.title)
                continue
            matches = {}
            for x in (result.get("data") or {}).get("songs") or []:
                rejected = any(str((x.get("extra") or {}).get(k, "")).strip().lower()
                               in ("true", "1", "yes") for k in
                               ("preview_only", "only_vip_playable", "is_preview", "requires_vip",
                                "is_drm", "drm", "is_encrypted", "encrypted"))
                duration = int(x.get("duration") or 0)
                title = title_score(c.title, x.get("name"))
                if (x.get("source") == provider and x.get("id") and not rejected and duration > 0
                        and not x.get("is_vip") and not x.get("is_invalid")
                        and title and artist_key(x.get("artist")) == artist_key(c.artist)
                        and artist_key(c.artist)):
                    # Album and ListenBrainz duration break ties, never disqualify a full recording.
                    score = (title, bool(c.album and artist_key(x.get("album")) == artist_key(c.album)),
                             -abs(duration - c.duration) if c.duration else 0)
                    if x["id"] not in matches or score > matches[x["id"]][0]:
                        matches[x["id"]] = (score, x)
            for _, match in sorted(matches.values(), key=lambda row: row[0], reverse=True):
                yield match

    def acquire(self, c):
        fallback = None
        try:
            for match in self.matches(c):
                # The API can downgrade silently. Keep the earliest verified fallback,
                # but continue checking later providers for an actual FLAC stream.
                qualities = ("lossless",) if fallback is not None else ("lossless", "standard")
                for quality in qualities:
                    audio = None
                    try:
                        audio = self.download(match, quality)
                        decode_audio(audio.path)
                    except (Unavailable, OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                        if audio is not None:
                            audio.cleanup()
                        logging.info("go-music-api %s: no verified %s audio for %s",
                                     match["source"], quality, c.title)
                        continue
                    audio.verified = True
                    if audio.name.endswith(".flac"):
                        return self.enrich(audio, match)
                    if fallback is None:
                        fallback = (audio, match)
                    else:
                        audio.cleanup()
                    break
            if fallback is None:
                raise Unavailable()
            (audio, match), fallback = fallback, None
            return self.enrich(audio, match)
        finally:
            if fallback is not None:
                fallback[0].cleanup()

    @staticmethod
    def song_params(x):
        params = {k: x.get(k) or "" for k in ("id", "source", "name", "artist", "album", "album_id", "duration")}
        # Preserve only the upstream catalogue identifiers needed to resolve this
        # recording. Never forward a raw playback URL, access token or DRM data.
        metadata = x.get("extra") or {}
        ids = {k: str(metadata[k]) for k in STREAM_IDS.get(x["source"], ())
               if metadata.get(k) and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", str(metadata[k]))}
        if ids:
            params["extra"] = json.dumps(ids, separators=(",", ":"))
        return params

    def album_artist_for(self, match):
        source = match["source"]
        album_id = str(match.get("album_id") or "")
        album = match.get("album") or ""
        if not album_id or not album:
            return ""
        key = (source, album_id, norm(album))
        if key not in self.album_artists:
            try:
                response = json_get(self.url + "/api/v1/music/search", {
                    "q": album, "type": "album", "sources": [source],
                }, 6)
                if response.get("code") != 200:
                    return ""
                rows = (response.get("data") or {}).get("albums") or []
                # QQ Album.ID here is the MID, not the numeric extra.album_id.
                artists = {row["creator"].strip() for row in rows if isinstance(row, dict)
                           and row.get("source") == source and str(row.get("id")) == album_id
                           and isinstance(row.get("name"), str) and norm(row["name"]) == key[2]
                           and isinstance(row.get("creator"), str) and row["creator"].strip()
                           and not re.search(r"[\x00-\x1f]", row["creator"])}
                self.album_artists[key] = next(iter(artists)) if len(artists) == 1 else ""
            except (OSError, ValueError, RuntimeError, AttributeError):
                return ""
        return self.album_artists[key]

    def enrich(self, audio, match):
        # Fetch side metadata only for the selected, verified full recording.
        def open_cover(url, *, timeout):
            require_http(url)
            return build_opener(NoRedirect()).open(url, timeout=timeout)

        extension = Path(audio.name).suffix
        if extension in (".flac", ".mp3") and match.get("album_id"):
            try:
                tags = probe(audio.path)[3]
            except (OSError, ValueError, subprocess.SubprocessError):
                tags = None
            if tags is not None and not any(tags.get(alias) for alias in ("album_artist", "albumartist")):
                audio.path = add_album_artist(audio.path, extension, self.album_artist_for(match))
        audio.lyrics = lyrics_for(self.url, self.song_params(match))
        cover_url = public_cover_url(match["source"], match.get("cover"))
        audio.path = add_cover(audio.path, extension, cover_url, open_cover)
        return audio

    def download(self, x, quality):
        params = self.song_params(x)
        params["quality"] = quality
        temp = fetch(self.inbox, self.url + "/api/v1/music/stream?" + urlencode(params), provider=True)
        final = temp
        try:
            codec, formats, duration, tags = probe(temp)
            expected = int(x["duration"])
            if duration <= 0 or not near(duration, expected):
                raise Unavailable()
            ext = source_extension(codec, formats)
            missing = []
            # Validate the downloaded version against its own catalogue entry,
            # not the release or duration suggested by ListenBrainz.
            if tags.get("title") and not title_score(tags["title"], x["name"]):
                raise Unavailable()
            if tags.get("artist") and artist_key(tags["artist"]) != artist_key(x["artist"]):
                raise Unavailable()
            for key, field in (("title", "name"), ("artist", "artist"), ("album", "album")):
                value = x.get(field)
                if value and not tags.get(key):
                    flag = "-metadata:s:a:0" if ext == ".ogg" else "-metadata"
                    missing.extend((flag, f"{key}={value}"))
            # The API exposes a provider album ID, not a MusicBrainz release ID.
            # Keep the original provider namespace and do not synthesize disc/track/date.
            album_id = str(x.get("album_id") or "")
            album_key = x["source"] + "_album_id"
            if (ext == ".flac" and not tags.get(album_key)
                    and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", album_id)):
                missing.extend(("-metadata", f"{album_key}={album_id}"))
            if missing:
                # Only populate missing tags; stream-copy retains the original audio.
                final = temp.with_suffix(ext)
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-n", "-i", str(temp), "-map",
                                "0", "-map_metadata", "0", "-c", "copy", *missing, str(final)],
                               capture_output=True, timeout=60, check=True)
                temp.unlink()
            return Audio(final, segment(f"{x['artist']} - {x['name']}") + ext, True, expected, True)
        except BaseException:
            final.unlink(missing_ok=True)
            temp.unlink(missing_ok=True)
            raise


def acquire_verified(sources, candidate):
    for source in sources:
        material = None
        try:
            material = source.acquire(candidate)
            if not material.verified:
                verify_audio(material, candidate)
            return material
        except Unavailable:
            pass
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            logging.warning("%s skipped %s (%s)", type(source).__name__, candidate.title,
                            type(exc).__name__)
        if material is not None:
            material.cleanup()
    return None
