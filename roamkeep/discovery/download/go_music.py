"""按音源目录匹配推荐并获取完整录音。"""
import json
import logging
import re
import subprocess
import tempfile
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from ...common.audio import probe
from ...common.http import json_get
from ..types import Audio, Unavailable
from .downloader import decode_audio, near, norm, segment, source_extension
from .track_metadata import add_album_artist, add_cover, lyrics_for, public_cover_url


MAX_AUDIO = 120 << 20
STREAM_IDS = {
    "migu": ("content_id", "copyright_id", "song_id", "album_id"),
    "kugou": ("hash", "album_audio_id", "audio_id", "album_id"),
}

_VERSION_SUFFIX = re.compile(r"\s*(?:[\(\[]([^)\]]+)[)\]]|\s+[-–—]\s+(.+))\s*$")
_VERSION_WORD = re.compile(
    r"\b(?:live|acoustic|remaster(?:ed)?|radio edit|album version|single version|feat\.?|ft\.?|bonus track|"
    r"clean version|explicit|instrumental|demo|remix|mono|stereo|deluxe)\b|现场|現場|演唱会|演唱會|不插电|重制|伴奏",
    re.IGNORECASE,
)


class GoMusic:
    """使用 go-music-api 的目录条目挑选音源，并按该版本的信息校验下载结果。"""

    def __init__(self, url, providers, download_dir):
        parsed = require_http(url)
        if parsed.query or parsed.fragment:
            raise ValueError("GO_MUSIC_API_URL must be a base URL")
        self.url, self.download_dir = url.rstrip("/"), download_dir
        self.providers = list(dict.fromkeys(
            provider for item in providers.split(",") if (provider := item.strip().lower())
        ))
        self.album_artists = {}

    def acquire(self, c):
        fallback = None
        try:
            for match in self.matches(c):
                # API 可能静默降低音质。保留最早通过校验的备选结果，
                # 同时继续查询后续来源，寻找真正的 FLAC 音流。
                qualities = ("lossless",) if fallback is not None else ("lossless", "standard")
                for quality in qualities:
                    audio = None
                    try:
                        audio = self.download(match, quality)
                        decode_audio(audio.path)
                    except (Unavailable, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                        if audio is not None:
                            audio.cleanup()
                        logging.info("go-music-api %s: %s audio for %s rejected: %s",
                                     match["source"], quality, c.title, exc)
                        continue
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

    def matches(self, c):
        """按配置的平台顺序匹配曲名和艺人，排除试听、付费限制及无效条目。"""
        for provider in self.providers or [None]:
            # 指定来源时逐个查询；未指定时使用 go-music-api 自身的聚合默认行为。
            try:
                params = {"q": f"{c.artist} {c.title}", "type": "song"}
                if provider:
                    params["sources"] = [provider]
                result = json_get(self.url + "/api/v1/music/search", params, 15)
                if result.get("code") != 200:
                    raise RuntimeError("go-music-api search failed")
            except (OSError, ValueError, RuntimeError) as exc:
                logging.warning("go-music-api %s: search failed for %s: %s",
                                provider or "default sources", c.title, exc)
                continue
            matches = {}
            for x in (result.get("data") or {}).get("songs") or []:
                source = x.get("source")
                if not source or (provider and source != provider):
                    continue
                rejected = any(str((x.get("extra") or {}).get(k, "")).strip().lower()
                               in ("true", "1", "yes") for k in
                               ("preview_only", "only_vip_playable", "is_preview", "requires_vip",
                                "is_drm", "drm", "is_encrypted", "encrypted"))
                duration = int(x.get("duration") or 0)
                title = title_score(c.title, x.get("name"))
                if (x.get("id") and not rejected and duration > 0
                        and not x.get("is_vip") and not x.get("is_invalid")
                        and title and artist_key(x.get("artist")) == artist_key(c.artist)
                        and artist_key(c.artist)):
                    # 专辑和 ListenBrainz 时长只用于打破并列，不用于排除完整录音。
                    score = (title, bool(c.album and artist_key(x.get("album")) == artist_key(c.album)),
                             -abs(duration - c.duration) if c.duration else 0)
                    key = (source, x["id"])
                    if key not in matches or score > matches[key][0]:
                        matches[key] = (score, x)
            for _, match in sorted(matches.values(), key=lambda row: row[0], reverse=True):
                yield match

    def download(self, x, quality):
        params = self.song_params(x)
        params["quality"] = quality
        temp = fetch(self.download_dir, self.url + "/api/v1/music/stream?" + urlencode(params))
        final = temp
        try:
            codec, formats, duration, tags = probe(temp)
            expected = int(x["duration"])
            if duration <= 0 or not near(duration, expected):
                raise Unavailable("duration mismatch")
            ext = source_extension(codec, formats)
            missing = []
            # 根据下载版本自身的目录条目进行校验，不使用 ListenBrainz 建议的发行版或时长。
            if tags.get("title") and not title_score(tags["title"], x["name"]):
                raise Unavailable("title mismatch")
            if tags.get("artist") and artist_key(tags["artist"]) != artist_key(x["artist"]):
                raise Unavailable("artist mismatch")
            for key, field in (("title", "name"), ("artist", "artist"), ("album", "album")):
                value = x.get(field)
                if value and not tags.get(key):
                    flag = "-metadata:s:a:0" if ext == ".ogg" else "-metadata"
                    missing.extend((flag, f"{key}={value}"))
            # API 提供的是来源专用专辑 ID，而不是 MusicBrainz 发行版 ID；
            # 保留原始来源命名空间，不要臆造碟号、曲号或日期。
            album_id = str(x.get("album_id") or "")
            album_key = x["source"] + "_album_id"
            if (ext == ".flac" and not tags.get(album_key)
                    and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", album_id)):
                missing.extend(("-metadata", f"{album_key}={album_id}"))
            if missing:
                # 只补充缺失标签；流复制会保留原始音频。
                final = temp.with_suffix(ext)
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-n", "-i", str(temp), "-map",
                                "0", "-map_metadata", "0", "-c", "copy", *missing, str(final)],
                               capture_output=True, timeout=60, check=True)
                temp.unlink()
            return Audio(final, segment(f"{x['artist']} - {x['name']}") + ext)
        except BaseException:
            final.unlink(missing_ok=True)
            temp.unlink(missing_ok=True)
            raise

    def enrich(self, audio, match):
        # 只为已选定且通过校验的完整录音获取附加元数据。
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
                # 此处 QQ 的 Album.ID 是 MID，不是数字类型的 extra.album_id。
                artists = {row["creator"].strip() for row in rows if isinstance(row, dict)
                           and row.get("source") == source and str(row.get("id")) == album_id
                           and isinstance(row.get("name"), str) and norm(row["name"]) == key[2]
                           and isinstance(row.get("creator"), str) and row["creator"].strip()
                           and not re.search(r"[\x00-\x1f]", row["creator"])}
                self.album_artists[key] = next(iter(artists)) if len(artists) == 1 else ""
            except (OSError, ValueError, RuntimeError, AttributeError):
                return ""
        return self.album_artists[key]

    @staticmethod
    def song_params(x):
        params = {k: x.get(k) or "" for k in ("id", "source", "name", "artist", "album", "album_id", "duration")}
        # 仅保留解析该录音所需的上游目录标识；绝不传递原始播放网址、访问令牌或 DRM 数据。
        metadata = x.get("extra") or {}
        ids = {k: str(metadata[k]) for k in STREAM_IDS.get(x["source"], ())
               if metadata.get(k) and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", str(metadata[k]))}
        if ids:
            params["extra"] = json.dumps(ids, separators=(",", ":"))
        return params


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


def artist_key(text):
    """规范显示标点和艺人署名，但不接受不同艺人的结果。"""
    return "".join(ch for ch in unicodedata.normalize("NFKD", text or "").casefold() if ch.isalnum())


def title_base(text):
    text = unicodedata.normalize("NFKC", text or "")
    suffix = _VERSION_SUFFIX.search(text)
    if suffix and _VERSION_WORD.search(suffix.group(1) or suffix.group(2)):
        return artist_key(text[:suffix.start()])
    return artist_key(text)


def fetch(download_dir, url):
    require_http(url)
    try:
        response = build_opener(NoRedirect()).open(url, timeout=90)
    except HTTPError as exc:
        if exc.code in (401, 402, 403, 404):
            raise Unavailable(f"stream HTTP {exc.code}") from None
        raise ValueError(f"audio download HTTP {exc.code}") from None
    with response:
        size = response.headers.get("Content-Length")
        if "preview" in response.headers.get("X-Audio-Quality", "").lower():
            raise Unavailable("preview only")
        if response.status != 200 or (size and int(size) > MAX_AUDIO):
            raise ValueError("audio download failed or exceeds 120 MiB")
        count = 0
        with tempfile.NamedTemporaryFile(dir=download_dir, prefix=".download-", suffix=".part",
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


def require_http(url):
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
        raise ValueError("expected an HTTP(S) URL without credentials")
    return parsed


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None
