"""Who may reach the console: a request for one of its own host names, from its own pages.

The console publishes and reads tasks with an admin token, and nobody signs in yet. Three guards
keep other sites from using that token through a person's browser:

- **The host.** A request must name an allowed host in its ``Host`` header. A page whose
  domain is rebound to the console's address (DNS rebinding) names its own host, and is
  refused. ``/health`` is exempt: a probe names the address it calls.
- **The origin of a write.** A write must be JSON, and come from the console's own pages. A
  cross-site ``fetch`` of JSON needs a CORS preflight, which the console never grants, and a
  form cannot send JSON; a write that names another origin, or that the browser marks as
  cross-site or same-site, is refused all the same.
- **The origin of a read.** A read of a task must come from the console's own pages. The
  browser keeps another site from reading the answer, since the console grants no CORS; a read
  that names another origin, or that the browser marks as cross-site or same-site, is refused
  before the console calls the task queue.

An origin is the console's own when it names the request's ``Host``, or an allowed host name. A
proxy that rewrites ``Host``, as nginx does by default, sends its upstream's name, while the
browser names the console's public one: both are on the list.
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


def allowed_names(hosts: tuple[str, ...] | list[str]) -> frozenset[str]:
    """The host names of an allowlist, without ports.

    ``console.example:8443`` is ``console.example``.

    A port never decides: the name is what DNS rebinding changes.
    """
    return frozenset(name for name in (host_name(h) for h in hosts) if name)


def host_refusal(request: Request, allowed: frozenset[str]) -> str | None:
    """Why the request's host is refused, or ``None``."""
    if request.url.path in EXEMPT_PATHS or "*" in allowed:
        return None
    if host_name(request.headers.get("host", "")) in allowed:
        return None
    return "This host name is not one of the console's. Set M3_FACTORY_CONSOLE_ALLOWED_HOSTS."


def write_refusal(request: Request, allowed: frozenset[str]) -> tuple[int, str] | None:
    """Why a write is refused, with its status, or ``None``."""
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        return 415, "The console takes JSON alone: send Content-Type: application/json."
    if _from_another_site(request, allowed):
        return 403, "The console takes writes from its own pages alone."
    return None


def read_refusal(request: Request, allowed: frozenset[str]) -> tuple[int, str] | None:
    """Why a read of a task is refused, with its status, or ``None``."""
    if _from_another_site(request, allowed):
        return 403, "The console answers reads from its own pages alone."
    return None


def _from_another_site(request: Request, allowed: frozenset[str]) -> bool:
    """Whether the browser marks the request as another site's, or it names another origin."""
    if request.headers.get("sec-fetch-site", "same-origin") not in {"same-origin", "none"}:
        return True
    origin = request.headers.get("origin")
    return origin is not None and not _own_origin(origin, request.headers.get("host", ""), allowed)


def _own_origin(origin: str, host_header: str, allowed: frozenset[str]) -> bool:
    netloc = urlsplit(origin).netloc.lower()
    if not netloc:  # "null", from a sandboxed frame or a file
        return False
    return netloc == host_header.strip().lower() or "*" in allowed or host_name(netloc) in allowed
