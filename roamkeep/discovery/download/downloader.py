"""调用下载器并校验音频的辅助函数。"""
import logging
import re
import subprocess

from ..types import Audio, Candidate, Downloader, Unavailable


def acquire_verified(downloader: Downloader | None, candidate: Candidate) -> Audio | None:
    if downloader is None:
        return None
    try:
        return downloader.acquire(candidate)
    except Unavailable:
        return None
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        logging.warning("could not download %s: %s", candidate.title, exc)
        return None


def decode_audio(path):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path),
                    "-map", "0:a:0", "-f", "null", "-"], capture_output=True, timeout=180, check=True)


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


def norm(text):
    return " ".join((text or "").split()).casefold()


def near(a, b):
    return abs(a - b) <= 3


def segment(text):
    part = re.sub(r'[/\\:\x00-\x1f]', "_", text).strip()
    return part if part not in ("", ".", "..") else "_"
