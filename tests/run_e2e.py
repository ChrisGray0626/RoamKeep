"""Optional end-to-end checks with an already installed Navidrome binary."""
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
CASES = [
    ("--go-music", "--relaxed-match", "--separate-libraries", "--with-lyrics", "--worker"),
    ("--provider-failover",),
    ("--go-music", "--expire"),
    ("--collision",),
    ("--resume",),
]


def main():
    binary = os.environ.get("NAVIDROME_TEST_BIN")
    if not binary or not Path(binary).is_file():
        raise SystemExit("Set NAVIDROME_TEST_BIN to an existing Navidrome binary. Nothing is downloaded.")
    if not all(shutil.which(p) for p in ("ffmpeg", "ffprobe")):
        raise SystemExit("FFmpeg and FFprobe must be available on PATH.")
    temp_root = ROOT / ".working"
    temp_root.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="rk-", dir=temp_root) as work:
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("ND_")}
        env.update(NAVIDROME_TEST_BIN=str(Path(binary).resolve()), PYTHONPATH=str(ROOT),
                   TMP=work, TEMP=work, TMPDIR=work, PYTHONIOENCODING="utf-8",
                   PYTHONDONTWRITEBYTECODE="1")
        for case in CASES:
            print("E2E:", " ".join(case), flush=True)
            subprocess.run([sys.executable, str(ROOT / "tests/e2e.py"), "--python", *case],
                           env=env, cwd=ROOT, check=True)


if __name__ == "__main__":
    main()
