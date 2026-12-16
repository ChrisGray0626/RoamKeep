"""发现和归档共用的音频信息读取。"""
import json
import subprocess
from pathlib import Path


def probe(path):
    try:
        result = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                 "stream=codec_type,codec_name:stream_tags:format=duration,format_name:format_tags",
                                 "-of", "json", str(path)], capture_output=True, timeout=30, check=True)
    except subprocess.SubprocessError as exc:
        raise ValueError(f"could not read audio metadata: {Path(path).name}") from exc
    info = json.loads(result.stdout)
    audio = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), {})
    fmt = info.get("format", {})
    # Vorbis/Opus 标签通常保存在音频流中，而不是容器中。
    tags = {k.lower().replace(" ", "_"): v for group in (fmt.get("tags", {}), audio.get("tags", {}))
            for k, v in group.items()}
    return audio.get("codec_name", ""), fmt.get("format_name", "").split(","), int(float(fmt.get("duration", 0)) + .5), tags
