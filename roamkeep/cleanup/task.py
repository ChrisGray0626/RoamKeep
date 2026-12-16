"""清理未收藏且未使用的过期发现曲目。"""

from pathlib import PurePosixPath
import time

from ..constants import DISCOVERY_STATE_PREFIX
from ..common.files import remove_with_lyrics


def cleanup_expired(library, store, retention_days, *, now=None, dry_run=False):
    """返回符合条件（预演模式）或已删除录音的 MBID；调用方须持有任务锁。"""
    deadline = (time.time() if now is None else now) - retention_days * 24 * 60 * 60
    candidates = [
        t for t in store.tracks_by_status("cached", "conflict", "expiring")
        if t["status"] == "expiring" or (
            retention_days > 0 and 0 < t["cached_at"] <= deadline
        )
    ]
    if not candidates:
        return []
    # 所有保护列表先读取成功再删除，避免接口不可用时漏掉仍在用的曲目。
    protected = _protected(library.nav, store.playlist_id())
    prefix = PurePosixPath(DISCOVERY_STATE_PREFIX)
    removed = []
    try:
        for t in candidates:
            key = PurePosixPath(t["cache"])
            if key == prefix or not key.is_relative_to(prefix):
                raise ValueError("expiry may only remove discovery files")
            path = library.local_path(t["cache"])
            if not path.resolve().is_relative_to(library.cache.resolve()):
                raise ValueError("expiry path escapes discovery directory")
            # 待处理记录对应的音频已不存在，说明删除检查已经通过；即使进程曾崩溃，
            # 也要继续处理附属歌词和媒体库扫描。
            pending = t["status"] == "expiring"
            gone = pending and not path.exists()
            if not gone:
                if not t["nav_id"] or t["nav_id"] in protected:
                    continue
                song = library.song_at(t["nav_id"], t["cache"])
                if not song or song.get("starred"):
                    continue
            if dry_run:
                removed.append(t["mbid"])
                continue
            store.set_status(t["mbid"], "expiring")
            remove_with_lyrics(path, t["sha"], t["lyrics_sha"])
            removed.append(t["mbid"])
    finally:
        if removed and not dry_run:
            library.nav.scan()
            for mbid in removed:
                store.set_status(mbid, "expired")
    return removed


def _protected(nav, pid):
    """从 Navidrome 获取当前不能删除的发现曲目。"""
    ids = _ids(nav.api("getStarred2"), "starred2", "song")
    ids |= _ids(nav.api("getNowPlaying"), "nowPlaying", "entry")
    if pid:
        ids |= _ids(nav.api("getPlaylist", id=pid), "playlist", "entry")
    return ids


def _ids(response, container, children):
    data = response[container]
    if not isinstance(data, dict):
        raise ValueError(f"invalid Navidrome {container}")
    entries = data.get(children, [])
    if not isinstance(entries, list):
        raise ValueError(f"invalid Navidrome {container}.{children}")
    ids = set()
    for entry in entries:
        ident = entry["id"]
        if not isinstance(ident, str) or not ident:
            raise ValueError(f"missing ID in Navidrome {container}.{children}")
        ids.add(ident)
    return ids
