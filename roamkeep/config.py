"""Load plain project .env values, keeping explicit process settings first."""
import os
import re

ENV_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def read_env(path):
    if not path.is_file():
        return {}
    values = {}
    for number, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not sep or not ENV_KEY.fullmatch(key):
            raise ValueError(f"Invalid .env entry on line {number}")
        if value.startswith(("\x27", "\x22")):
            quote = value[0]
            end = value.rfind(quote)
            if end == 0 or (value[end + 1:].strip() and not value[end + 1:].strip().startswith("#")):
                raise ValueError(f"Invalid quote in .env on line {number}")
            value = value[1:end]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
        values[key] = value
    return values


def load_env(path):
    for key, value in read_env(path).items():
        os.environ.setdefault(key, value)
