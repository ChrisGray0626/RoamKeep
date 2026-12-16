"""刷新每周推荐，获取新录音并发布发现歌单。"""
import logging
import os
import shutil
import tempfile
from pathlib import Path

from ..common.audio import probe
from ..constants import DISCOVERY_STATE_PREFIX
from ..common.files import sha, sync_dir, transfer_file
from .types import Downloader, Recommendations
from .download.downloader import acquire_verified, near, norm, segment


class Discovery:
    def __init__(self, library, store, downloader: Downloader | None,
                 recommendations: Recommendations | None, playlist, limit):
        self.library = library
        self.store = store
        self.downloader = downloader
        self.recommendations = recommendations
        self.playlist = playlist
        self.limit = limit

    def refresh(self):
        """按推荐顺序选曲、下载并发布可播放项，沿用现有歌单 ID。"""
        if self.recommendations is None:
            raise ValueError("set LISTENBRAINZ_USER")
        # 刷新锁防止重复下载。只有发布和扫描才需要与归档、清理互斥。
        with self.store.job_lock("refresh.lock"):
            tracks = list(self.recommendations())
            if not tracks:
                raise RuntimeError("recommendation playlist has no identified recordings")
            recording_ids = [c.mbid for c in tracks]
            records = self.store.tracks_by_mbid(recording_ids)
            indexed, count = {}, 0
            known = reused = duplicates = capped = unavailable = failed = 0
            for c in tracks:
                # 过期记录还能重新下载。其余已处理记录留到发布阶段核对。
                if c.mbid in records and records[c.mbid]["status"] != "expired":
                    known += 1
                    continue
                local = self.library.local_id(c)
                if local:
                    indexed[c.mbid] = local
                    reused += 1
                    continue
                if self.limit and count >= self.limit:
                    capped += 1
                    continue
                # 相似名称可用于筛除可能的重复项；只有录音 MBID 能确认本地文件与推荐完全一致。
                if any(norm(s.get("title")) == norm(c.title) and norm(s.get("artist")) == norm(c.artist)
                       and (not c.duration or not s.get("duration") or near(s["duration"], c.duration))
                       for s in self.library.nav.search(c.title)):
                    duplicates += 1
                    continue
                audio = acquire_verified(self.downloader, c)
                if audio:
                    try:
                        self.stage(c, audio)
                        count += 1
                    except (OSError, ValueError) as exc:
                        failed += 1
                        logging.warning("could not stage %s: %s", c.title, exc)
                    finally:
                        audio.cleanup()
                else:
                    unavailable += 1
            with self.store.job_lock():
                # 下载已结束。从发布缓存到更新歌单期间，归档和清理都不能移动这些文件。
                failed += self.finish_staging()
                logging.info("refresh: candidates=%d known=%d reused=%d duplicates=%d capped=%d "
                             "no_audio=%d staging_failed=%d new=%d", len(tracks), known, reused,
                             duplicates, capped, unavailable, failed, count)
                for t in self.store.tracks_by_mbid(recording_ids).values():
                    if t["status"] not in ("cached", "archived", "held", "conflict"):
                        continue
                    key = t["target"] if t["status"] == "archived" else t["cache"]
                    if self.library.local_path(key).is_file() and self.library.song_at(t["nav_id"], key):
                        indexed[t["mbid"]] = t["nav_id"]
                    else:
                        logging.error("missing file or stale Navidrome ID: %s", key)
                ids = list(dict.fromkeys(indexed[c.mbid] for c in tracks if indexed.get(c.mbid)))
                if ids:
                    pid = self.store.playlist_id()
                    pid = self.library.nav.publish_playlist(pid, self.playlist, ids)
                    self.store.save_playlist_id(pid)
                    logging.info("published %d recommendations (%d new)", len(ids), count)
                else:
                    logging.info("no indexed recommendations; no playlist changed")
                if failed:
                    raise RuntimeError(f"{failed} recording(s) failed staging; see preceding errors")

    def stage(self, c, audio):
        """先保存音频、歌词和待发布记录，再由刷新任务统一触发扫描。"""
        name = audio.name
        if name != Path(name).name or name != segment(name):
            raise ValueError("audio filename is not a safe path component")
        cache = Path(DISCOVERY_STATE_PREFIX, c.mbid, name)
        tags = probe(audio.path)[3]
        title, artist = tags.get("title") or c.title, tags.get("artist") or c.artist
        folder = self.library.local_path(cache.parent.as_posix())
        folder.mkdir(parents=True, exist_ok=True)
        staged_paths = []

        def stage_file(copy):
            with tempfile.NamedTemporaryFile(dir=folder, prefix=".roamkeep-", suffix=".part",
                                             delete=False) as staged:
                path = Path(staged.name)
                staged_paths.append(path)
                copy(staged)
                staged.flush()
                os.fsync(staged.fileno())
            path.chmod(0o644)
            return path

        try:
            with audio.path.open("rb") as original:
                temp = stage_file(lambda staged: shutil.copyfileobj(original, staged, length=1 << 20))
            lyrics = audio.lyrics.strip()
            lyric = stage_file(lambda staged: staged.write((lyrics + "\n").encode("utf-8"))) if lyrics else None
            sync_dir(folder)
            self.store.record_staging(
                c.mbid, title, artist, cache.as_posix(), sha(temp),
                (cache.parent / temp.name).as_posix(), sha(lyric) if lyric else "",
                (cache.parent / lyric.name).as_posix() if lyric else "",
            )
        except BaseException:
            for temp in staged_paths:
                temp.unlink(missing_ok=True)
            raise

    def finish_staging(self):
        """发布待扫描文件。单曲失败会保留记录供下次刷新处理。"""
        staged = self.store.tracks_by_status("staging")
        ready = []
        for t in staged:
            dest = self.library.local_path(t["cache"])
            try:
                transfer_file(self.library.local_path(t["temp"]), dest, t["sha"])
                if t["lyrics_sha"]:
                    transfer_file(self.library.local_path(t["lyrics_temp"]), dest.with_suffix(".lrc"), t["lyrics_sha"])
            except (OSError, RuntimeError) as exc:
                logging.error("could not publish %s: %s", t["cache"], exc)
                continue
            ready.append(t)
        if ready:
            self.library.nav.scan()
        completed = 0
        for t in ready:
            track_id = self.library.staged_id(t)
            if not track_id:
                logging.error("Navidrome did not index %s; check Report Real Path and directory mapping", t["cache"])
                continue
            self.store.mark_cached(t["mbid"], track_id)
            completed += 1
        return len(staged) - completed
