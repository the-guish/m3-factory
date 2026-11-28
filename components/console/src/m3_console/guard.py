"""Who may reach the console: a request for one of its own host names, from its own pages.

The console publishes tasks with an admin token, and nobody signs in yet. Two guards keep other
sites from using that token through a person's browser:

- **The host.** A request must name an allowed host in its ``Host`` header. A page whose
  domain is rebound to the console's address (DNS rebinding) names its own host, and is
  refused. ``/health`` is exempt: a probe names the address it calls.
- **The origin of a write.** A write must be JSON, and come from the console's own pages. A
  cross-site ``fetch`` of JSON needs a CORS preflight, which the console never grants, and a
  form cannot send JSON; a write that names another origin, or that the browser marks as
  cross-site, is refused all the same.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from starlette.requests import Request

EXEMPT_PATHS = frozenset({"/health"})
"""The paths any host may reach: a probe calls an address, not a name."""


def host_name(host_header: str) -> str:
    """The name in a ``Host`` header, without its port, in lower case: ``[::1]:8081`` is ``::1``."""
    host = host_header.strip().lower()
    if host.startswith("["):
        return host[1 : host.find("]")] if "]" in host else host
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def host_refusal(request: Request, allowed: frozenset[str]) -> str | None:
    """Why the request's host is refused, or ``None``."""
    if request.url.path in EXEMPT_PATHS or "*" in allowed:
        return None
    if host_name(request.headers.get("host", "")) in allowed:
        return None
    return "This host name is not one of the console's. Set M3_FACTORY_CONSOLE_ALLOWED_HOSTS."


def write_refusal(request: Request) -> tuple[int, str] | None:
    """Why a write is refused, with its status, or ``None``."""
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        return 415, "The console takes JSON alone: send Content-Type: application/json."
    if request.headers.get("sec-fetch-site", "same-origin") not in {"same-origin", "none"}:
        return 403, "The console takes writes from its own pages alone."
    origin = request.headers.get("origin")
    if (
        origin is not None
        and urlsplit(origin).netloc.lower() != request.headers.get("host", "").strip().lower()
    ):
        return 403, "The console takes writes from its own pages alone."
    return None
