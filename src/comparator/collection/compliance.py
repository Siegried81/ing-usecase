"""Legal/compliance gate for collection.

PRD: LC-01, LC-02, LC-04. The schema's own validator (schema.validate) already
hard-fails any row with robots_allowed=False, so this module's job is to make
sure that check happens BEFORE a fetch, not to catch it after the fact.

Fails closed: if robots.txt can't be read at all, the URL is treated as NOT
allowed rather than assumed fine.
"""
from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests
from urllib3.util import parse_url

USER_AGENT = "BeCode-ING-CampaignComparator/0.2 (student POC, contact: team)"
ROBOTS_TIMEOUT_S = 15
MAX_REDIRECTS = 5
REDIRECT_STATUSES = (301, 302, 303, 307, 308)

# One robots.txt per domain per process. We check before every page AND before
# every hero-image fetch, so without this a six-page run re-downloads the same
# file a dozen times - rude to the sites we are asking permission from (LC-05).
_CACHE: dict[str, ComplianceCheck | RobotFileParser | None] = {}


@dataclass
class ComplianceCheck:
    url: str
    allowed: bool
    reason: str


class ScrapingNotAllowed(Exception):
    """Raised when robots.txt or a non-public address forbids a URL. Never bypassed."""


def _refuse_private_host(url: str) -> None:
    """Raise ScrapingNotAllowed unless every address of the URL's host is public.

    Image URLs and redirects come from the page being read, so a page could point
    us at this machine, the local network or a cloud metadata service.

    shortcut: requests resolves the name again when it connects, so a DNS answer
    that changes in between gets through; pin the address if URLs ever come from users.
    A network where only a proxy resolves names gets every host refused.
    """
    # Read the host as requests does: urlparse sees example.com in
    # http://127.0.0.1\@example.com, while requests connects to 127.0.0.1.
    try:
        host = parse_url(requests.Request("GET", url).prepare().url).host
        if not host:
            raise ValueError("no host")
        host = host.strip("[]")
        addresses = socket.getaddrinfo(host, None)
    except (OSError, ValueError) as exc:  # no such name, or not a URL requests can read
        raise ScrapingNotAllowed(f"{url}: could not resolve its host: {exc}") from exc
    for *_, address in addresses:
        ip = ipaddress.ip_address(address[0].split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global or ip.is_multicast:
            raise ScrapingNotAllowed(f"{url}: {host} is not a public address ({ip})")


def _robots_url(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}/robots.txt"


def _fetch_robots(robots_url: str) -> RobotFileParser:
    """Read robots.txt with the SAME HTTP stack that will fetch the page.

    RobotFileParser.read() uses urllib, which on a stock macOS Python has no CA
    bundle: every HTTPS robots.txt raises CERTIFICATE_VERIFY_FAILED, the gate
    fails closed as designed, and every target is skipped - while the pages
    themselves stay perfectly fetchable, because scraper.py uses requests,
    which ships certifi.

    That makes the gate refuse permission it could in fact obtain, which is
    worse than a false negative: a team hitting it concludes the sites block
    us, when nothing of the sort is true. Using one stack for both means "we
    can read the rules" and "we can fetch the page" can no longer disagree.

    Status handling follows RobotFileParser.read()'s own semantics, so behaviour
    is unchanged from the standard library where it worked:
      401 / 403          -> treat the whole site as disallowed
      other 4xx (404...) -> no robots.txt published, nothing is disallowed
      2xx                -> parse it
      5xx / network fail -> raise, and the caller fails closed
    """
    parser = RobotFileParser()
    parser.set_url(robots_url)

    # robots.txt has no robots.txt of its own to ask, only its address is checked.
    response = get_checked(
        robots_url, gate=_refuse_private_host, headers={"User-Agent": USER_AGENT}, timeout=ROBOTS_TIMEOUT_S
    )
    if response.status_code in (401, 403):
        parser.disallow_all = True
    elif 400 <= response.status_code < 500:
        parser.allow_all = True
    else:
        response.raise_for_status()
        parser.parse(response.text.splitlines())
    return parser


def check_robots(url: str, *, use_cache: bool = True) -> ComplianceCheck:
    robots_url = _robots_url(url)

    cached = _CACHE.get(robots_url) if use_cache else None
    if cached is None:
        try:
            cached = _fetch_robots(robots_url)
        except Exception as exc:  # noqa: BLE001 - any failure to read -> fail closed
            return ComplianceCheck(url, allowed=False, reason=f"could not read {robots_url}: {exc}")
        if use_cache:
            _CACHE[robots_url] = cached

    allowed = cached.can_fetch(USER_AGENT, url)
    reason = "allowed by robots.txt" if allowed else f"disallowed by {robots_url}"
    return ComplianceCheck(url, allowed=allowed, reason=reason)


def clear_cache() -> None:
    """Drop the per-process robots.txt cache. For tests and long-running jobs."""
    _CACHE.clear()


def assert_can_fetch(url: str) -> None:
    # Not left to check_robots: once robots.txt is cached it no longer looks at the address.
    _refuse_private_host(url)
    result = check_robots(url)
    if not result.allowed:
        raise ScrapingNotAllowed(f"{url}: {result.reason}")


def get_checked(url: str, *, gate: Callable[[str], None] | None = None, **kwargs) -> requests.Response:
    """GET a URL, running the robots gate on it and on every redirect hop.

    requests.get() follows redirects by itself, so a gate run on the first URL
    alone never sees the page it ends on: a site whose robots.txt allows the
    entry URL could bounce us to a host or path that disallows it. Redirects are
    followed here by hand, the gate runs before each hop, and a disallowed hop
    raises ScrapingNotAllowed before anything is requested from it. `gate` lets a
    caller pass its own module-level assert_can_fetch (tests patch that name); any other
    gate must refuse private hosts itself.
    """
    gate = gate or assert_can_fetch
    for _ in range(MAX_REDIRECTS + 1):
        gate(url)
        response = requests.get(url, allow_redirects=False, **kwargs)
        status = response.status_code
        location = response.headers.get("Location") if status in REDIRECT_STATUSES else None
        if not location:
            return response
        url = urljoin(url, location)
    raise requests.TooManyRedirects(f"more than {MAX_REDIRECTS} redirects")
