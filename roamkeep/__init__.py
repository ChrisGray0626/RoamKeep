"""为 Navidrome 发现并归档音乐。"""
import tomllib
from pathlib import Path

_project_file = Path(__file__).resolve().parents[1] / "pyproject.toml"
__version__ = tomllib.loads(_project_file.read_text(encoding="utf-8"))["project"]["version"]
