"""根据元数据生成可移植的归档路径，不臆造曲目编号。"""
import re
import string
from pathlib import PurePosixPath

from ..constants import LIBRARY_STATE_PREFIX
_FIELDS = {"album_artist", "artist", "album", "track", "disc", "track_prefix", "title"}
_NUMBER = re.compile(r"^\s*(\d{1,4})(?:\s*/\s*(\d{1,4}))?\s*$")
_WINDOWS_DEVICE = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", re.I)


class ArchiveLayout:
    def __init__(self, template):
        self.template = template
        if (not template or chr(92) in template or ":" in template or
                any(part in ("", ".", "..") for part in template.split("/"))):
            raise ValueError("ARCHIVE_FILE_PATH_TEMPLATE must be a relative path using '/'")
        for _, field, fmt, conv in string.Formatter().parse(template):
            if field is not None and (field not in _FIELDS or fmt or conv):
                raise ValueError(f"unsupported ARCHIVE_FILE_PATH_TEMPLATE placeholder: {field}")

    def path(self, tags, extension, *, title, artist, album=""):
        """用可信标签和模板生成相对于正式库的音乐文件路径。"""
        tags = normalized_tags(tags)
        artist = _first(tags, "artist") or artist
        performer = album_artist(tags) or artist or "Unknown Artist"
        album_title = _first(tags, "album") or album or "Unknown Album"
        title = _first(tags, "title") or title or "Unknown Track"
        track, _ = _number(_first(tags, "track", "tracknumber", "track_number"))
        disc, disc_total = _number(_first(tags, "disc", "discnumber", "disc_number"))
        total, _ = _number(_first(tags, "disctotal", "totaldiscs", "disc_total"))
        disc_total = total or disc_total
        track_text = f"{track:02d}" if track else ""
        disc_text = f"{disc:02d}" if disc else ""
        prefix = track_text
        if track and disc and (disc > 1 or disc_total > 1):
            prefix = f"{disc_text}-{track_text}"
        values = dict(album_artist=_component(performer) or "Unknown Artist",
                      artist=_component(artist) or "Unknown Artist",
                      album=_component(album_title) or "Unknown Album",
                      title=_component(title) or "Unknown Track",
                      track=track_text, disc=disc_text,
                      track_prefix=(prefix + " - " if prefix else ""))
        # 标签里的斜杠已清理。只有模板里的斜杠能创建目录层级。
        parts = [_component(part) for part in self.template.format_map(values).split("/")]
        if not all(parts):
            raise ValueError("ARCHIVE_FILE_PATH_TEMPLATE creates a blank path component with available metadata")
        if not re.fullmatch(r"\.[a-zA-Z0-9]{1,8}", extension):
            raise ValueError("unknown audio extension")
        return PurePosixPath(LIBRARY_STATE_PREFIX, *parts[:-1], parts[-1] + extension.lower()).as_posix()


def album_artist(tags):
    tags = normalized_tags(tags)
    return _first(tags, "album_artist", "albumartist")


def has_track(tags):
    tags = normalized_tags(tags)
    return bool(_number(_first(tags, "track", "tracknumber", "track_number"))[0])


def normalized_tags(tags):
    return {str(k).lower().replace(" ", "_").replace("-", "_"): v for k, v in tags.items()}


def _component(value):
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value)).strip(" .")
    clean = clean.encode("utf-8")[:180].decode("utf-8", errors="ignore").rstrip(" .")
    if _WINDOWS_DEVICE.match(clean):
        clean = "_" + clean
    return clean


def _number(value):
    m = _NUMBER.fullmatch(str(value or ""))
    return (int(m[1]), int(m[2] or 0)) if m else (0, 0)


def _first(tags, *names):
    return next((str(tags[n]).strip() for n in names if tags.get(n) and str(tags[n]).strip()), "")
