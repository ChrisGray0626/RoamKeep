"""外部服务共用的 JSON 请求与错误处理。"""
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from .. import __version__


def json_get(base, params=(), timeout=20):
    url = base + ("?" + urlencode(params, doseq=True) if params else "")
    return _request_json(url, timeout)


def json_post_form(url, params, timeout=20):
    return _request_json(url, timeout, data=urlencode(params, doseq=True).encode("ascii"))


def _request_json(url, timeout, *, data=None):
    request = Request(url, data=data, headers={"User-Agent": f"RoamKeep/{__version__}"})
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read(32 << 20)
            try:
                return json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                host = urlsplit(url).hostname
                raise RuntimeError(f"{host} returned non-JSON; verify network/API access") from None
    except HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}") from None
    except URLError as exc:
        raise RuntimeError(f"upstream request failed: {exc.reason}") from None
