"""发现任务、推荐来源和下载器之间共用的数据和接口。"""
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class Candidate:
    """推荐来源交给发现任务的候选曲目。"""

    mbid: str
    title: str
    artist: str
    album: str
    duration: int


type Recommendations = Callable[[], Iterable[Candidate]]


@dataclass
class Audio:
    """下载器创建的临时音频及歌词，暂存完成后由发现任务清理。"""

    path: Path
    name: str
    lyrics: str = ""

    def cleanup(self):
        self.path.unlink(missing_ok=True)


class Downloader(Protocol):
    def acquire(self, candidate: Candidate) -> Audio:
        """返回已校验的临时录音。找不到完整音轨时抛出 Unavailable。"""
        ...


class Unavailable(Exception):
    """没有找到唯一匹配且可下载的完整录音。"""
