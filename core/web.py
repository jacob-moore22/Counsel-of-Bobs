"""One small JSON-over-HTTP helper, with failures turned into words the engine understands."""
import http.client
import json
import re
import socket
import urllib.error
import urllib.request

from .errors import Busy, CardError, ModelOff, Quota


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could carry a key to another address, so none are followed."""

    def redirect_request(self, *a, **k):
        return None


_direct = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))  # local and tailnet addresses skip any proxy
_normal = urllib.request.build_opener(_NoRedirect)
_LOCAL = re.compile(r"^https?://(localhost|127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.|[^/:]+\.ts\.net)")


def call(url, body=None, key="", timeout=30, headers=None):
    """GET (or POST, with a body) and return the JSON answer."""
    h = {"Content-Type": "application/json", "User-Agent": "agents", **(headers or {})}
    if key:
        h["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None, h)
    try:
        with (_direct if _LOCAL.match(url) else _normal).open(req, timeout=timeout) as r:
            data = r.read(64 * 2**20)
    except urllib.error.HTTPError as e:
        text = e.read(4000).decode("utf-8", "replace")
        try:
            d = json.loads(text)
            err = d.get("error", d) if isinstance(d, dict) else d
            text = str(err.get("message", err)) if isinstance(err, dict) else str(err)
        except ValueError:
            pass
        text = " ".join(text.split())[:300]
        if e.code in (402, 429):
            raise Quota(f"out of usage or credits: {text}")
        if e.code in (423, 503):
            raise Busy(text or "busy")
        if e.code in (401, 403):
            raise CardError(f"the key was refused: {text}")
        if e.code in (502, 504):
            raise ModelOff(f"no answer behind {url.split('/')[2]}: {text}")
        raise CardError(f"HTTP {e.code}: {text}")
    except (socket.timeout, TimeoutError):
        raise ModelOff(f"{url.split('/')[2]} took longer than {int(timeout)}s")
    except (urllib.error.URLError, ConnectionError, http.client.HTTPException, OSError) as e:
        raise ModelOff(f"{url.split('/')[2]} isn't answering ({getattr(e, 'reason', e)})")
    try:
        return json.loads(data)
    except ValueError:
        raise CardError("the answer wasn't JSON")
