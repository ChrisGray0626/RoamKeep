"""连接配置、媒体库、状态库与各项任务。"""
import os
import tempfile
from functools import partial
from pathlib import Path

from .archive.layout import ArchiveLayout
from .archive.task import Archiver
from .cleanup.task import cleanup_expired
from .common.navidrome import Navidrome, NavidromeLibrary
from .common.state import TrackStore
from .constants import (DEFAULT_ARCHIVE_PATH_TEMPLATE, DEFAULT_DATA_DIR, DEFAULT_DISCOVERY_DIR,
                        DEFAULT_DISCOVERY_LIMIT, DEFAULT_DISCOVERY_RETENTION_DAYS,
                        DEFAULT_LIBRARY_DIR, DEFAULT_LISTENBRAINZ_URL, DEFAULT_NAVIDROME_DISCOVERY_DIR,
                        DEFAULT_NAVIDROME_LIBRARY_DIR, DEFAULT_PLAYLIST_NAME)
from .discovery.download.go_music import GoMusic
from .discovery.recommendation.listenbrainz import candidates
from .discovery.task import Discovery


class RoamKeep:
    def __init__(self, env=None, *, nav=None):
        e = os.environ if env is None else env
        if nav is None:
            api_key = e.get("NAVIDROME_API_KEY", "").strip()
            if not api_key:
                raise ValueError("NAVIDROME_API_KEY must be configured")
            nav = Navidrome(e["NAVIDROME_URL"], api_key)
        cwd = Path.cwd()
        cache = Path(e.get("DISCOVERY_DIR", cwd / DEFAULT_DISCOVERY_DIR))
        archive = Path(e.get("LIBRARY_DIR", cwd / DEFAULT_LIBRARY_DIR))
        data = Path(e.get("DATA_DIR", cwd / DEFAULT_DATA_DIR))
        # 默认开发映射对应 compose.dev.yaml。自定义本地目录仍可直接用于原生 Navidrome。
        reported_cache = e.get("NAVIDROME_DISCOVERY_DIR") or e.get("DISCOVERY_DIR", DEFAULT_NAVIDROME_DISCOVERY_DIR)
        reported_archive = e.get("NAVIDROME_LIBRARY_DIR") or e.get("LIBRARY_DIR", DEFAULT_NAVIDROME_LIBRARY_DIR)
        if not all(path.is_absolute() for path in (cache, archive, data)):
            raise ValueError("DISCOVERY_DIR, LIBRARY_DIR and DATA_DIR must be absolute")
        cache, archive, data = (path.resolve() for path in (cache, archive, data))
        for left, right in ((cache, archive), (data, cache), (data, archive)):
            if left.is_relative_to(right) or right.is_relative_to(left):
                raise ValueError(f"directories must not overlap: {left}, {right}")
        for folder in (cache, archive):
            # 文件发布依赖硬链接。在正式开始之前确认挂载的目录可用。
            with tempfile.TemporaryDirectory(dir=folder, prefix=".roamkeep-") as work:
                source = Path(work, "source")
                source.touch()
                os.link(source, Path(work, "link"))

        self.library = NavidromeLibrary(nav, cache, archive, reported_cache, reported_archive)
        limit = int(e.get("DISCOVERY_LIMIT") or str(DEFAULT_DISCOVERY_LIMIT))
        if limit < 0:
            raise ValueError("DISCOVERY_LIMIT must be 0 or a positive integer")
        self.retention_days = int(e.get("DISCOVERY_RETENTION_DAYS") or str(DEFAULT_DISCOVERY_RETENTION_DAYS))
        if self.retention_days < 0:
            raise ValueError("DISCOVERY_RETENTION_DAYS must be 0 or a positive integer")
        layout = ArchiveLayout(e.get("ARCHIVE_FILE_PATH_TEMPLATE") or DEFAULT_ARCHIVE_PATH_TEMPLATE)

        if "GO_MUSIC_API_URL" not in e:
            raise ValueError("GO_MUSIC_API_URL must be explicitly configured; use an empty value to disable it")
        downloader = None
        go_music_url = e["GO_MUSIC_API_URL"].strip()
        if go_music_url:
            download_dir = data / "downloads"
            download_dir.mkdir(parents=True, exist_ok=True)
            downloader = GoMusic(go_music_url, e.get("GO_MUSIC_SOURCES", ""), download_dir)

        listenbrainz_user = e.get("LISTENBRAINZ_USER")
        recommendations = (
            partial(candidates, e.get("LISTENBRAINZ_URL", DEFAULT_LISTENBRAINZ_URL), listenbrainz_user)
            if listenbrainz_user else None
        )
        self.store = TrackStore(data / "state")
        self.discovery = Discovery(
            self.library, self.store, downloader, recommendations,
            e.get("PLAYLIST_NAME") or DEFAULT_PLAYLIST_NAME, limit,
        )
        self.archiver = Archiver(self.library, self.store, layout)

    def cleanup(self, *, dry_run=False):
        with self.store.job_lock():
            return cleanup_expired(self.library, self.store, self.retention_days, dry_run=dry_run)
