"""GET requests to a short list of addresses on this Mac, and nothing else.

Alertmanager accepts POST requests that silence alerts, so this module has no
way to send anything but GET. It follows no redirect (a redirect could point
anywhere), ignores proxy settings (a proxy would see the request), and reads
at most a fixed number of bytes.
"""

import urllib.error
import urllib.request
from urllib.parse import urlsplit

from oncall.kube import Refused, Unavailable

PAGE = ("http", "localhost", 8080)  # the status page, through Traefik
PROMETHEUS = ("http", "127.0.0.1", 9090)  # the runbook's port-forward
ALERTMANAGER = ("http", "127.0.0.1", 9093)
REGISTRY = ("http", "localhost", 5001)  # k3d's local image registry
ALLOWED = {PAGE, PROMETHEUS, ALERTMANAGER, REGISTRY}
MAX_BYTES = 256_000


def base(origin: tuple[str, str, int]) -> str:
    return f"{origin[0]}://{origin[1]}:{origin[2]}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # urllib then reports the 3xx as it is


class Web:
    def __init__(self, allowed=None, timeout: float = 5):
        self.allowed = ALLOWED if allowed is None else allowed
        self.timeout = timeout
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect()
        )

    def check(self, url: str) -> None:
        parts = urlsplit(url)
        try:
            port = parts.port
        except ValueError as e:
            raise Refused(f"not a valid address: {url[:80]!r}") from e
        origin = (parts.scheme, parts.hostname, port)
        # Compared as parsed parts, never as text: "localhost:8080.evil.com"
        # and "localhost:8080@evil.com" start with the same characters.
        if origin not in self.allowed or parts.username or parts.password:
            raise Refused(f"the collector does not visit {url[:80]!r}")

    def get(self, url: str, max_bytes: int = MAX_BYTES) -> tuple[int, str]:
        """Return the status code and at most max_bytes of the body."""
        self.check(url)
        request = urllib.request.Request(url, method="GET")  # noqa: S310 (checked)
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                return response.status, _text(response.read(max_bytes))
        except urllib.error.HTTPError as e:
            return e.code, _text(e.read(max_bytes))
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            reason = getattr(e, "reason", e)
            raise Unavailable(f"{url}: {reason}") from e


def _text(body: bytes) -> str:
    return body.decode("utf-8", errors="replace")
