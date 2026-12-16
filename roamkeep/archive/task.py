"""将已收藏的发现曲目移入正式库，并验证移库后的曲目身份。"""
import logging
import sqlite3

from ..common.audio import probe
from ..common.files import move_with_lyrics
from .layout import album_artist, has_track
from .musicbrainz import ReleaseMetadata


class MoveIdentityError(RuntimeError):
    """扫描后曲目身份或播放记录与移库前不一致。"""


class Archiver:
    def __init__(self, library, store, layout):
        self.library = library
        self.store = store
        self.layout = layout
        self.release_meta = ReleaseMetadata()

    def archive(self, *, retry_held=False):
        """归档新收藏，并继续上次尚未完成的移库或回滚。"""
        with self.store.job_lock():
            awaiting_favorite = ["cached", "expiring"]
            if retry_held:
                awaiting_favorite.append("held")
            rows = self.store.tracks_by_status(*awaiting_favorite, "moving", "rollback")
            # getStarred2 会返回用户的收藏列表。继续已开始的移动和回滚无需查询它。
            stars = (self.library.nav.starred()
                     if any(row["status"] in awaiting_favorite for row in rows) else set())
            errors = []
            for row in rows:
                track = dict(row)
                try:
                    if track["status"] in awaiting_favorite:
                        if track["nav_id"] not in stars:
                            continue
                        if track["status"] == "expiring" and not self.library.local_path(track["cache"]).exists():
                            continue
                        song = self.library.song_at(track["nav_id"], track["cache"])
                        if not song:
                            raise MoveIdentityError("Navidrome cache path or song ID changed; "
                                                    "check Report Real Path")
                        if not song.get("starred"):
                            continue
                        # 移动前先持久化状态；若下次运行发生在文件移动后、扫描完成前，便可继续处理。
                        target = self.archive_target(self.library.local_path(track["cache"]), track["title"],
                                                     track["artist"], song.get("album", ""))
                        track.update(status="moving", plays=song.get("playCount", 0), target=target)
                        self.store.record_move(track["mbid"], track["plays"], target)
                    self.promote(track)
                except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
                    errors.append(f"{track['title']}: {exc}")
            if errors:
                raise RuntimeError("; ".join(errors))

    def promote(self, track):
        """按已保存的目标路径完成移动，并核对 Navidrome 曲目身份。"""
        src, dst = (self.library.local_path(track[k]) for k in ("cache", "target"))
        if track["status"] == "rollback":
            self.rollback(track, src, dst)
            return
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            move_with_lyrics(src, dst, track["sha"], track["lyrics_sha"])
        except FileExistsError as exc:
            if not src.exists():
                raise
            self.store.set_status(track["mbid"], "conflict")
            logging.warning("archive skipped for %s: %s", track["title"], exc)
            return
        self.library.nav.scan()
        # 若扫描恰好在移动前开始，完成时可能看不到目标文件；回滚前再触发一次完整扫描。
        song = self.library.song_at(track["nav_id"], track["target"])
        if not song:
            self.library.nav.scan()
            song = self.library.song_at(track["nav_id"], track["target"])
        try:
            self.verify_move(track, song)
        except MoveIdentityError:
            self.store.set_status(track["mbid"], "rollback")
            self.rollback(track, src, dst)
            raise
        self.store.set_status(track["mbid"], "archived")
        logging.info("archived %s → %s", track["title"], track["target"])

    def archive_target(self, audio_path, title, artist, album=""):
        _, _, _, tags = probe(audio_path)
        release_title = tags.get("album") or album
        # 推荐 ID 只是日志键，不能证明已选中的录音与推荐相同。
        mbid = (tags.get("musicbrainz_trackid") or tags.get("musicbrainz_recording_id")
                or tags.get("musicbrainz_recordingid"))
        if (mbid and release_title
                and (not album_artist(tags) or not has_track(tags))):
            verified = self.release_meta.lookup(mbid, release_title) or {}
            # 优先采用文件原生标签；曲号和碟号必须来自同一已校验发行版本。
            if not album_artist(tags) and verified.get("album_artist"):
                tags["album_artist"] = verified["album_artist"]
            embedded_disc = next((str(tags[k]).split("/")[0].strip().lstrip("0")
                                  for k in ("disc", "discnumber", "disc_number") if tags.get(k)), "")
            verified_disc = str(verified.get("disc") or "").lstrip("0")
            if not has_track(tags) and verified.get("track") and (
                    not embedded_disc or not verified_disc or embedded_disc == verified_disc):
                tags["track"] = verified["track"]
                if not embedded_disc and verified_disc:
                    tags["disc"] = verified["disc"]
                if verified.get("disctotal") and not any(tags.get(k) for k in ("disctotal", "totaldiscs", "disc_total")):
                    tags["disctotal"] = verified["disctotal"]
        return self.layout.path(tags, audio_path.suffix,
                                        title=title, artist=artist, album=album)

    def verify_move(self, track, song):
        """核对移库前的 Navidrome 曲目 ID 和播放次数是否仍然有效。"""
        if not song:
            raise MoveIdentityError("Navidrome did not report the original song ID at the destination")
        if song.get("playCount", 0) < track["plays"]:
            raise MoveIdentityError("scan did not preserve play count")
        if track["status"] == "moving" and not song.get("starred"):
            logging.warning("favorite marker was not preserved after moving %s; original ID retained",
                            track["title"])

    def rollback(self, track, src, dst):
        """先把媒体移回发现库，再通过 Navidrome 确认恢复结果。"""
        move_with_lyrics(dst, src, track["sha"], track["lyrics_sha"])
        self.library.nav.scan()
        self.verify_move(track, self.library.song_at(track["nav_id"], track["cache"]))
        self.store.set_status(track["mbid"], "held")
