"""外部服务共用的 JSON 请求与错误处理。"""
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from .. import __version__


def json_get(base, params=(), timeout=20):
    url = base + ("?" + urlencode(params, doseq=True) if params else "")
    try:
        with urlopen(Request(url, headers={"User-Agent": f"RoamKeep/{__version__}"}), timeout=timeout) as response:
            raw = response.read(32 << 20)
            try:
                return json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                host = urlsplit(base).hostname
                raise RuntimeError(f"{host} returned non-JSON; verify network/API access") from None
    except HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}") from None
    except URLError as exc:
        raise RuntimeError(f"upstream request failed: {exc.reason}") from None
