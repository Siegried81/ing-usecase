"""Headless render path - the five features a static fetch can never produce.

These five are the last real gap in collection. `page_height_px` is core,
required AND not nullable, so without a render `run_collection.py` does not
merely degrade on real rows - strict validation FAILS and the run aborts.

The quieter problem is `total_image_area_ratio`. It is nullable, so it passes
validation as a blank and says nothing - but it is currently the STRONGEST
separator between traditional banks and challengers in the analysis. Collecting
real pages without it would silently remove the best evidence the comparison
has, and nobody would see an error.

WHAT IS MEASURED HERE, and how honestly:

  page_height_px            full scroll height at a FIXED viewport. Exact.
  hero_image_area_ratio     largest image intersecting the first viewport,
                            as a share of the viewport. Exact geometry.
  total_image_area_ratio    summed image boxes over the full page area.
                            Overlapping images are counted twice - capped at 1.0.
  above_fold_element_count  interactive/content elements intersecting the
                            first viewport. Heuristic in what counts as an
                            "element", exact in what counts as visible.
  cta_contrast_ratio        WCAG 2.x contrast between the primary CTA's text
                            and its own background colour. Exact formula, but
                            a CTA sitting on an image gets its declared
                            background, which may not be what a reader sees.

THE VIEWPORT IS PART OF THE MEASUREMENT. Every capture must use the same one or
page_height_px and both area ratios are not comparable across banks - the
feature dictionary says so in page_height_px's own notes. It is a module
constant, not an argument, so it cannot drift per call site.

SHADOW DOM. ING's site is built from web components, and its page
content lives inside shadow roots. `page.content()` serialises the LIGHT DOM
only, so the first real collection saw 16 words (the <title>, twice) on a page
that actually carries 1,745 words and 51 images. It looked like a failed render;
it was a blind extractor. After measuring and screenshotting, this module
flattens every shadow root into the light DOM so the existing BeautifulSoup
extraction sees the whole page. Nothing else downstream had to change.

HTTP STATUS. A 503 still renders a page - BNP's whole site was serving a
maintenance notice with status 503 and we recorded it as a normal capture. The
status is now returned and carried on the row.

Compliance: the robots.txt gate runs BEFORE navigation, exactly as in the static
path. A headless browser is still a fetch (LC-01, LC-04). Also
gates every SAME-ORIGIN sub-resource the page then loads (see
_blocks_same_origin_asset) - third-party assets are left alone on purpose,
see that function's docstring.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlparse

from comparator.collection.compliance import (
    MAX_REDIRECTS,
    REDIRECT_STATUSES,
    USER_AGENT,
    ScrapingNotAllowed,
    assert_can_fetch,
    check_robots,
)

logger = logging.getLogger(__name__)

# Fixed for every capture - see module docstring.
VIEWPORT_WIDTH = 1440
VIEWPORT_HEIGHT = 900
NAV_TIMEOUT_MS = 30_000
# Let lazy-loaded imagery and web fonts settle before measuring.
SETTLE_MS = 1_500
# Ignore tracking pixels and icon sprites when measuring imagery.
MIN_IMAGE_EDGE_PX = 32


# A 503 is sometimes genuinely transient. Retrying costs one extra request and
# recovers a real outage without re-running the pipeline by hand. It does not get
# past a host that refuses headless clients (see the note in run_collection.py).
RETRY_STATUSES = (429, 500, 502, 503, 504)
RETRY_BACKOFF_S = (2, 8)


class RenderUnavailable(RuntimeError):
    """Playwright or its browser binary is not installed.

    Deliberately distinct from a page error: 'this machine cannot render' is a
    setup problem for the operator, not a property of the page being collected.
    """


@dataclass
class RenderResult:
    html: str
    screenshot: bytes
    features: dict
    http_status: int | None = None
    shadow_hosts: int = 0


# Inline every shadow root into its host, so the serialised HTML contains the
# content a reader actually sees. Runs AFTER the screenshot and the geometry
# measurement, because it rewrites the DOM.
_FLATTEN_JS = """
() => {
  let hosts = 0;
  const flatten = (root) => {
    // Deepest first, so a nested host is already flattened when its parent is read.
    for (const el of [...root.querySelectorAll('*')]) {
      if (el.shadowRoot) {
        flatten(el.shadowRoot);
        const html = el.shadowRoot.innerHTML;
        if (html && html.trim()) {
          const holder = document.createElement('div');
          holder.setAttribute('data-shadow-host', el.tagName.toLowerCase());
          holder.innerHTML = html;
          el.appendChild(holder);
          hosts++;
        }
      }
    }
  };
  flatten(document);
  return hosts;
}
"""

# The one list of call-to-action terms, shared by the two features that read it:
# scraper._count_ctas() (cta_count, static HTML) and the primary-CTA pick in
# _MEASURE_JS below (cta_contrast_ratio, rendered page). It lives here because
# scraper imports render, not the other way round. The two lists had drifted:
# this module's held the infinitives only, so on a FR page whose button reads
# "Ouvrez un compte" cta_count found the CTA and cta_contrast_ratio returned
# None - two features named for the same thing measuring different ones.
CTA_KEYWORDS = (
    "discover", "open", "apply", "get started", "sign up", "learn more",
    "decouvrir", "découvrir", "ouvrir", "demander", "en savoir plus",
    # The FR imperative forms, verified live on kbc.be. Banking CTAs are
    # near-universally the imperative in French, not the infinitive, and
    # "ouvrir" is not a substring of "ouvrez" - with infinitives only, real
    # buttons ("Ouvrez un compte à vue") score cta_count=0. Per this module's
    # own rule: extend as real pages surface terms these miss.
    "ouvrez", "découvrez", "decouvrez", "demandez", "profitez", "simulez", "calculez",
    "ontdek", "openen", "aanvragen", "meer weten",
    # Verified live on ING/Beobank/KBC/N26: "commencer/commencez"
    # ("start"), "démarrer/démarrez" ("start"), "comparer/comparez"
    # ("compare") and "choisir/choisissez" ("choose") are common French
    # banking CTAs this list missed entirely - démarrer scored cta_count=0
    # on a page whose only button read "Démarrer". "choisir" is also the
    # single most common false positive, from cookie-consent banners
    # ("choisir soi-même les cookies") - see the cookie-banner exclusion
    # in scraper._count_ctas(), mirrored in _MEASURE_JS below.
    "commenc", "démarr", "demarr", "comparez", "comparer les", "choisir", "choisissez",
    # Verified live on Argenta: "devenir client" ("become a customer") is
    # arguably the single most important conversion CTA on a current-account
    # page, and was entirely unmatched - the page's only counted "CTA" turned
    # out to be a link to its cookie policy (see the cookie-banner exclusion
    # above). "téléchargez" ("download") covers app-download CTAs, a distinct
    # and common conversion action this list had no term for at all.
    "devenir client", "téléchargez", "telechargez",
)

# JavaScript runs in the page: geometry has to be read where the layout lives.
_MEASURE_JS = """
(minEdge) => {
  const vw = window.innerWidth, vh = window.innerHeight;
  const pageH = Math.max(
    document.body ? document.body.scrollHeight : 0,
    document.documentElement.scrollHeight
  );
  const pageArea = vw * pageH;

  const visible = (el) => {
    const s = getComputedStyle(el);
    return s.display !== 'none' && s.visibility !== 'hidden' && parseFloat(s.opacity || '1') > 0.01;
  };

  // Walk shadow roots too - on a web-component site every image
  // lives inside one, and querySelectorAll on the document finds none of them.
  const deep = (selector) => {
    const found = [];
    const walk = (root) => {
      for (const el of root.querySelectorAll(selector)) found.push(el);
      for (const el of root.querySelectorAll('*')) if (el.shadowRoot) walk(el.shadowRoot);
    };
    walk(document);
    return found;
  };

  // <picture> is left out on purpose: its <img> is the rendered image, and the
  // wrapper's own box would count the same picture a second time.
  let totalImageArea = 0, heroArea = 0;
  for (const img of deep('img, video')) {
    if (!visible(img)) continue;
    const r = img.getBoundingClientRect();
    if (r.width < minEdge || r.height < minEdge) continue;
    totalImageArea += r.width * r.height;
    // Only the part of the box inside the first viewport counts as hero area.
    const shownW = Math.max(0, Math.min(r.right, vw) - Math.max(r.left, 0));
    const shownH = Math.max(0, Math.min(r.bottom, vh) - Math.max(r.top, 0));
    heroArea = Math.max(heroArea, shownW * shownH);
  }

  let aboveFold = 0;
  for (const el of deep('a, button, input, select, h1, h2, h3, p, img, video, form')) {
    if (!visible(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.bottom > 0 && r.top < vh && r.width > 0 && r.height > 0) aboveFold++;
  }

  // Primary CTA: first link/button whose label reads like a call to action.
  // CTA_KEYWORDS is injected below, so this pick and the static cta_count read
  // the same list. The two exclusions mirror scraper._count_ctas(): consent
  // chrome is not a CTA ("choisir ... les cookies" matches "choisir"), and a
  // nav/footer link is navigation, not a conversion action.
  const CTA = __CTA_KEYWORDS__;
  let ctaColours = null;
  for (const el of deep('a, button')) {
    if (!visible(el)) continue;
    if (el.closest && el.closest('nav, footer, header')) continue;
    const label = (el.textContent || '').trim().toLowerCase();
    if (!label || label.includes('cookie')) continue;
    if (!CTA.some(k => label.includes(k))) continue;
    const s = getComputedStyle(el);
    let bg = s.backgroundColor, node = el;
    // Walk up while the background is transparent - that is what a reader sees.
    while (node && (bg === 'rgba(0, 0, 0, 0)' || bg === 'transparent')) {
      node = node.parentElement;
      if (!node) break;
      bg = getComputedStyle(node).backgroundColor;
    }
    // Transparent all the way up means the browser canvas shows through,
    // which is white here. Kept as 'rgba(0, 0, 0, 0)' it parsed as BLACK.
    if (!bg || bg === 'transparent' || bg === 'rgba(0, 0, 0, 0)') bg = 'rgb(255, 255, 255)';
    ctaColours = { fg: s.color, bg: bg };
    break;
  }

  return {
    page_height_px: Math.round(pageH),
    viewport: [vw, vh],
    page_area: pageArea,
    total_image_area: totalImageArea,
    hero_image_area: heroArea,
    above_fold_element_count: aboveFold,
    cta_colours: ctaColours,
  };
}
"""
# Substituted once at import: the JS gets the same terms as the static counter.
_MEASURE_JS = _MEASURE_JS.replace("__CTA_KEYWORDS__", json.dumps(list(CTA_KEYWORDS)))


def _parse_css_colour(value: str | None) -> tuple[float, float, float] | None:
    """Accept the rgb()/rgba() forms getComputedStyle actually returns."""
    if not value:
        return None
    text = value.strip().lower()
    if not text.startswith("rgb"):
        return None
    inner = text[text.find("(") + 1: text.find(")")]
    parts = [p.strip() for p in inner.replace("/", ",").split(",") if p.strip()]
    if len(parts) < 3:
        return None
    try:
        return tuple(float(p) for p in parts[:3])  # type: ignore[return-value]
    except ValueError:
        return None


def _relative_luminance(rgb: tuple[float, float, float]) -> float:
    """WCAG 2.x relative luminance."""
    channels = []
    for raw in rgb:
        c = raw / 255.0
        channels.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    r, g, b = channels
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(foreground: str | None, background: str | None) -> float | None:
    """WCAG contrast ratio between two CSS colours, 1.0 to 21.0."""
    fg, bg = _parse_css_colour(foreground), _parse_css_colour(background)
    if fg is None or bg is None:
        return None
    l1, l2 = sorted((_relative_luminance(fg), _relative_luminance(bg)), reverse=True)
    return round((l1 + 0.05) / (l2 + 0.05), 2)


def _features_from_measurement(raw: dict) -> dict:
    page_area = raw.get("page_area") or 0
    vw, vh = raw.get("viewport", [VIEWPORT_WIDTH, VIEWPORT_HEIGHT])
    viewport_area = (vw or VIEWPORT_WIDTH) * (vh or VIEWPORT_HEIGHT)
    cta = raw.get("cta_colours") or {}

    def ratio(numerator: float, denominator: float) -> float | None:
        if not denominator:
            return None
        # Overlapping boxes are double-counted; a ratio above 1 is meaningless.
        return round(min(1.0, numerator / denominator), 3)

    return {
        "page_height_px": raw.get("page_height_px"),
        "total_image_area_ratio": ratio(raw.get("total_image_area", 0), page_area),
        "hero_image_area_ratio": ratio(raw.get("hero_image_area", 0), viewport_area),
        "above_fold_element_count": raw.get("above_fold_element_count"),
        "cta_contrast_ratio": contrast_ratio(cta.get("fg"), cta.get("bg")),
    }


# assert_can_fetch(url) gates only the top-level navigation. Every
# sub-resource page.goto() pulls in (images, scripts, fonts, XHR) would
# otherwise load with no per-URL robots check at all, so a site whose
# robots.txt allows the page path but disallows e.g. /api/ would still have
# it fetched during render.
#
# Scoped to SAME-ORIGIN requests only, deliberately: third-party CDN/font/
# analytics domains are not what LC-01/LC-04 is about (their robots.txt says
# nothing about us, and most sites don't expect a browser to consult it per
# asset), and blocking them would corrupt the very geometry this module
# measures (page_height_px, image ratios) rather than enforce compliance.
# check_robots() is cache-per-domain (compliance.py), so after the initial
# assert_can_fetch(url) call this adds no extra network round-trip for the
# page's own domain.
#
# The exception is the main frame's own navigation, which includes every redirect
# hop: whatever document the browser ends up on is a page fetch, not an asset, so
# it is checked whatever its origin. A redirect to another host (n26.com to
# www.n26.com) would otherwise land on a page nobody asked robots.txt about.
def _blocks_same_origin_asset(request_url: str, page_origin: str, *, main_navigation: bool = False) -> bool:
    if not main_navigation and urlparse(request_url).netloc != page_origin:
        return False
    return not check_robots(request_url).allowed


def render(url: str, *, screenshot_path: str | Path | None = None,
           headless: bool = True, channel: str | None = None,
           wait_until: str = "networkidle", timeout_ms: int = NAV_TIMEOUT_MS) -> RenderResult:
    """Render one page in a fixed viewport and measure what needs a browser.

    Raises ScrapingNotAllowed if robots.txt disallows it - the gate runs before
    navigation, not after.

    `headless=False` launches a real, visible browser and is used
    only for hosts that refuse headless clients outright (measured on BNP
    Paribas Fortis: every headless variant returned HTTP 503 while the same URL
    in a headful browser returned the page). This is not evasion - robots.txt is
    still checked first, one request is still made, and nothing rotates the IP
    or the identity.

    `wait_until`/`timeout_ms` exist because a page that never goes idle (Keytrade
    Bank keeps loading consent and analytics) times out under the default
    networkidle, and the page is fully readable long before that. Both default to
    today's behaviour; a target overrides them explicitly in the targets file.
    """
    assert_can_fetch(url)
    # Tracked dynamically, never fixed once from the pre-navigation URL: a
    # host-changing redirect would otherwise make _blocks_same_origin_asset a
    # silent no-op - n26.com (a real target in collection_targets.yaml)
    # redirects to www.n26.com, which would make every one of the ACTUAL
    # page's sub-resources compare as "cross-origin" and skip the robots
    # check entirely. Tracked below via
    # page.on("framenavigated"), which fires once the main frame's URL is
    # actually committed - i.e. after redirects resolve and before the
    # resulting document's own sub-resources start loading.
    page_origin = urlparse(url).netloc
    refused: list[str] = []
    redirect_to: list[str] = []

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - environment, not logic
        raise RenderUnavailable(
            "playwright is not installed. `pip install playwright` then "
            "`python3 -m playwright install chromium`."
        ) from exc

    try:
        with sync_playwright() as p:
            launch: dict = {"headless": headless}
            if channel:
                launch["channel"] = channel
            browser = p.chromium.launch(**launch)
            try:
                page = browser.new_page(
                    viewport={"width": VIEWPORT_WIDTH, "height": VIEWPORT_HEIGHT},
                    user_agent=USER_AGENT,
                )
                # Gate same-origin sub-resources too - see
                # _blocks_same_origin_asset() above. Registered once; it stays
                # in effect across the retry re-navigation below.
                def _track_origin(frame) -> None:
                    # Keep page_origin in sync with whatever host the browser
                    # actually committed to, so a host-changing redirect
                    # cannot blind the gate.
                    nonlocal page_origin
                    if frame == page.main_frame:
                        page_origin = urlparse(frame.url).netloc

                page.on("framenavigated", _track_origin)

                def _gate(route) -> None:
                    request = route.request
                    if not (request.is_navigation_request() and request.frame == page.main_frame):
                        if _blocks_same_origin_asset(request.url, page_origin):
                            route.abort()
                        else:
                            route.continue_()
                        return
                    # The main document. The browser follows redirects on its own
                    # and never shows the route a hop, so the request is made here
                    # without following them: a redirect is refused or handed back
                    # to _navigate(), which gates the target before requesting it.
                    if _blocks_same_origin_asset(request.url, page_origin, main_navigation=True):
                        refused.append(request.url)
                        route.abort()
                        return
                    response = route.fetch(max_redirects=0, timeout=timeout_ms)
                    location = response.headers.get("location")
                    if response.status in REDIRECT_STATUSES and location:
                        redirect_to.append(urljoin(request.url, location))
                        route.abort()
                    else:
                        route.fulfill(response=response)

                def _goto(target):
                    """page.goto(), repeated once if Chrome's error page cuts it short.

                    Aborting a redirect hop makes Chrome commit chrome-error://chromewebdata/.
                    On Linux that commit can land after the next goto() has started and
                    interrupt it, so the same target is requested again once it has.
                    """
                    for attempt in range(3):
                        try:
                            return page.goto(target, timeout=timeout_ms, wait_until=wait_until)
                        except Exception as exc:
                            if attempt == 2 or "chrome-error://" not in str(exc) or redirect_to or refused:
                                raise
                            page.wait_for_timeout(100)

                def _navigate():
                    """page.goto() that follows redirects one gated hop at a time."""
                    target = url
                    for _ in range(MAX_REDIRECTS + 1):
                        redirect_to.clear()
                        try:
                            return _goto(target)
                        except Exception:
                            if refused or not redirect_to:
                                raise
                            target = redirect_to[0]
                    raise RuntimeError(f"more than {MAX_REDIRECTS} redirects from {url}")

                page.route("**/*", _gate)
                response = _navigate()
                status = response.status if response else None

                # Polite retry on a server-side status, backing off between tries.
                for delay in RETRY_BACKOFF_S:
                    if status not in RETRY_STATUSES:
                        break
                    logger.info("HTTP %s from %s - retrying in %ss", status, url, delay)
                    page.wait_for_timeout(delay * 1000)
                    response = _navigate()
                    status = response.status if response else None

                page.wait_for_timeout(SETTLE_MS)

                # Order matters: measure and screenshot the page as rendered,
                # THEN rewrite the DOM to expose shadow content for extraction.
                measurement = page.evaluate(_MEASURE_JS, MIN_IMAGE_EDGE_PX)
                shot = page.screenshot(full_page=True)
                hosts = page.evaluate(_FLATTEN_JS)
                html = page.content()
            finally:
                browser.close()
    except Exception as exc:
        if refused:
            raise ScrapingNotAllowed(f"{refused[0]}: refused by the fetch gate (robots.txt or private address)") from exc
        message = str(exc)
        if "Executable doesn't exist" in message or "playwright install" in message:
            raise RenderUnavailable(
                "playwright is installed but its browser is not. Run "
                "`python3 -m playwright install chromium`."
            ) from exc
        raise

    if screenshot_path:
        path = Path(screenshot_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(shot)

    if hosts:
        logger.info("flattened %d shadow host(s) into the HTML for %s", hosts, url)

    return RenderResult(
        html=html,
        screenshot=shot,
        features=_features_from_measurement(measurement),
        http_status=status,
        shadow_hosts=hosts,
    )
