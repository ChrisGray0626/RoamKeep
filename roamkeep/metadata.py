"""Best-effort album metadata, artwork and lyrics for an already matched recording."""
import logging
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from .api import json_get


# Search providers return catalogue artwork URLs; never turn those into local requests.
ARTWORK_DOMAINS = {
    "netease": ("music.126.net",),
    "qq": ("gtimg.cn", "qpic.cn"),
    "kugou": ("kugou.com", "kgimg.com"),
    "kuwo": ("kuwo.cn",),
    "migu": ("migu.cn", "cmvideo.cn"),
}


def public_cover_url(source, url):
    if not isinstance(url, str) or not url:
        return ""
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in ("https", "http") or parsed.username is not None
                or parsed.port not in (None, 80 if parsed.scheme == "http" else 443)):
            return ""
        host = parsed.hostname or ""
        if any(host == domain or host.endswith("." + domain) for domain in ARTWORK_DOMAINS.get(source, ())):
            return url
    except ValueError:
        pass
    return ""


def lyrics_for(base, params):
    try:
        response = json_get(base + "/api/v1/music/lyric", params, 6)
        text = (response.get("data") or {}).get("lyric")
        if response.get("code") == 200 and isinstance(text, str) and len(text) <= 262144:
            text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
            # Sidecars are LRC, not placeholders or timestamps manufactured from plain text.
            if "\x00" not in text and any(re.match(r"^\[\d{1,3}:\d{2}(?:[.:]\d{1,3})?\]\s*\S", line)
                                          for line in text.splitlines()):
                return text + "\n"
    except (OSError, ValueError, RuntimeError, AttributeError):
        pass
    return ""


def add_cover(path, extension, cover_url, open_image):
    """Return an enriched sibling file, or the original on any artwork failure."""
    if extension not in (".flac", ".mp3") or not cover_url:
        return path
    image_path = None
    output = path.with_suffix(".art" + extension)
    try:
        info = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                               "stream=index", "-of", "csv=p=0", str(path)], capture_output=True,
                              timeout=15, check=True)
        if info.stdout.strip():  # Preserve any artwork already shipped in the audio.
            return path
        with open_image(cover_url, timeout=6) as response:
            image = response.read((5 << 20) + 1)
        if not image or len(image) > 5 << 20:
            return path
        if image.startswith(b"\xff\xd8\xff"):
            suffix = ".jpg"
        elif image.startswith(b"\x89PNG\r\n\x1a\n"):
            suffix = ".png"
        else:
            return path
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".cover-", suffix=suffix, delete=False) as out:
            image_path = Path(out.name)
            out.write(image)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(image_path),
                        "-frames:v", "1", "-f", "null", "-"], capture_output=True, check=True, timeout=15)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-n", "-i", str(path), "-i", str(image_path),
                        "-map", "0", "-map", "1:v:0", "-map_metadata", "0", "-c", "copy",
                        "-metadata:s:v:0", "title=Album cover", "-metadata:s:v:0", "comment=Cover (front)",
                        "-disposition:v:0", "attached_pic", str(output)], capture_output=True, check=True, timeout=30)
        path.unlink()
        return output
    except (OSError, ValueError, subprocess.SubprocessError):
        logging.info("go-music-api: optional artwork unavailable")
        output.unlink(missing_ok=True)
        return path
    finally:
        if image_path is not None:
            image_path.unlink(missing_ok=True)


def add_album_artist(path, extension, artist):
    if extension not in (".flac", ".mp3") or not artist:
        return path
    output = path.with_suffix(".album" + extension)
    try:
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-n", "-i", str(path),
                        "-map", "0", "-map_metadata", "0", "-c", "copy",
                        "-metadata", f"album_artist={artist}", str(output)],
                       capture_output=True, check=True, timeout=60)
        path.unlink()
        return output
    except (OSError, ValueError, subprocess.SubprocessError):
        output.unlink(missing_ok=True)
        return path
