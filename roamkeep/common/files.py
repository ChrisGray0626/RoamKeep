"""文件发布、跨卷移动和歌词随行。调用方负责保存任务状态。"""
import errno
import hashlib
import os
import shutil


def move_with_lyrics(src, dst, expected_audio_sha, lyrics_sha=""):
    """移动音频及其歌词。已知的歌词重名须在移动音频前报告。"""
    if lyrics_sha:
        lrc_src, lrc_dst = src.with_suffix(".lrc"), dst.with_suffix(".lrc")
        existing = lrc_src if lrc_src.is_file() else lrc_dst
        if not existing.is_file() or sha(existing) != lyrics_sha:
            raise RuntimeError("managed lyrics file is missing or changed")
        if lrc_src.exists():
            ensure_destination(lrc_src, lrc_dst, lyrics_sha)
    transfer_file(src, dst, expected_audio_sha)
    if lyrics_sha:
        transfer_file(lrc_src, lrc_dst, lyrics_sha)


def remove_with_lyrics(path, expected_audio_sha, lyrics_sha=""):
    paths = [(path, expected_audio_sha)]
    if lyrics_sha:
        paths.append((path.with_suffix(".lrc"), lyrics_sha))
    # 删除任一文件前都先验证两者；文件缺失可能意味着清理过程曾中断。
    for f, expected in paths:
        if f.is_symlink() or (f.exists() and (not f.is_file() or sha(f) != expected)):
            raise RuntimeError(f"managed file changed; not deleting {f.name}")
    for f, _ in paths:
        f.unlink(missing_ok=True)
    if path.parent.is_dir():
        sync_dir(path.parent)


def transfer_file(src, dst, expected):
    """先发布并校验目标，再移除源文件。目标重名时保留已有文件。"""
    marker = transfer_marker(dst)
    if not src.exists():
        # 上次已移除源文件时，按摘要确认目标，再清掉跨卷副本的临时名字。
        if not dst.is_file() or sha(dst) != expected:
            raise RuntimeError("transferred recording missing or changed")
        if marker.exists() and marker.samefile(dst):
            marker.unlink()
            sync_dir(dst.parent)
        return
    if sha(src) != expected:
        raise RuntimeError("source recording changed")
    ensure_destination(src, dst, expected)
    if not dst.exists():
        # 同卷通过硬链接发布文件名。目标已存在时，os.link 会报错。
        try:
            os.link(src, dst)
        except OSError as exc:
            if exc.errno != errno.EXDEV and getattr(exc, "winerror", None) != 17:
                raise
            copy_across_volumes(src, dst, marker, expected)
        sync_dir(dst.parent)
    src.unlink()
    sync_dir(src.parent)
    if marker.exists() and marker.samefile(dst):
        marker.unlink()
        sync_dir(dst.parent)


def copy_across_volumes(src, dst, marker, expected):
    # 源文件删除前保留暂存文件的 inode；若发布后任务中断，下次运行可用 samefile 识别副本。
    with src.open("rb") as original, marker.open("wb") as copy:
        shutil.copyfileobj(original, copy, length=1 << 20)
        copy.flush()
        os.fsync(copy.fileno())
    shutil.copystat(src, marker)
    if sha(marker) != expected:
        raise RuntimeError("cross-filesystem copy did not match")
    try:
        os.link(marker, dst)
    except FileExistsError:
        marker.unlink()
        raise


def ensure_destination(src, dst, expected):
    # 发布后中断时，同卷目标与源文件相同，跨卷目标与暂存副本相同。
    if dst.is_symlink():
        raise FileExistsError(f"destination exists: {dst}")
    if not dst.exists() or src.samefile(dst):
        return
    marker = transfer_marker(dst)
    if not marker.is_file() or not marker.samefile(dst) or sha(dst) != expected:
        raise FileExistsError(f"destination exists: {dst}")


def transfer_marker(dst):
    """在目标卷保留可识别的临时副本，目标文件名始终保持为正常媒体文件名。"""
    return dst.with_name("." + hashlib.sha256(dst.name.encode()).hexdigest()[:24] + ".transfer")


def sha(path):
    """计算音频和歌词的内容摘要，供入库、移动和清理前核对。"""
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def sync_dir(path):
    """在 POSIX 上同步新增或移除的文件名，文件内容由写入方另行同步。"""
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
