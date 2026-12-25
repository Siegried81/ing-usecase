"""Deterministic (automatic) feature extraction from a campaign page's HTML.

Covers every field tagged extraction: automatic in
config/feature_dictionary.yaml that can be produced from a STATIC fetch
(requests + BeautifulSoup), and says so plainly where it can't.

WHAT THIS DOES NOT DO, ON PURPOSE (read before trusting a row):
  - No headless rendering. page_height_px, hero_image_area_ratio,
    total_image_area_ratio and cta_contrast_ratio all need the page actually
    LAID OUT in a viewport (the dictionary's own definitions say "rendered
    page" / "viewport"), which a static fetch cannot give you (this is
    exactly PRD risk R-02). Rows from this module are collection_method =
    "static_fetch" and those four fields are left None, not guessed.
  - text_to_image_ratio is filled with an APPROXIMATION (word_count /
    image_count) as a stand-in for the real text-area/image-area ratio the
    dictionary defines - close in spirit, not the same number. Flagged in
    the returned row so it isn't mistaken for the real thing.
  - readability_score implements the three formulas the dictionary names
    (Flesch/Kandel-Moles/Flesch-Douma). VERIFIED against
    published sources - Flesch Reading Ease (en): 206.835 - 1.015*ASL -
    84.6*ASW; Kandel-Moles (fr, 1958): 207 - 1.015*ASL - 73.6*ASW;
    Flesch-Douma (nl, 1960): 206.84 - 0.93*ASL - 77*ASW. All three match the
    coefficients below exactly.

collection/render.py is the rendered counterpart: it drives a real viewport
(playwright) and fills those four fields for the rows that need them.
static_fetch stays the fast path for everything else.
"""
from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from comparator import bands
from comparator.collection.compliance import USER_AGENT, assert_can_fetch, get_checked
from comparator.collection.render import CTA_KEYWORDS, RenderUnavailable, render

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT_S = 15

# --- per-language word lists -------------------------------------------------
# Starter lists, not exhaustive - extend as real pages surface
# terms these miss. Matches the dictionary's own examples (second_person_ratio,
# urgency_marker_count) almost word for word.
# A word is a run of word characters, hyphens and apostrophes that holds at least
# one real word character: a stray " - " or "'" between words is not a word.
_WORD_RE = re.compile(r"[\w'-]*\w[\w'-]*", re.UNICODE)

_SECOND_PERSON = {
    "nl": {"u", "uw", "je", "jij", "jouw"},
    "fr": {"vous", "votre", "vos", "tu", "ton", "ta", "tes"},
    "en": {"you", "your", "yours"},
}
_FIRST_PERSON_PLURAL = {
    "nl": {"wij", "we", "ons", "onze"},
    "fr": {"nous", "notre", "nos"},
    "en": {"we", "our", "ours", "us"},
}
_URGENCY_MARKERS = {
    "nl": ["nog tot", "beperkt", "tijdsbeperkt", "tijdelijk", "alleen vandaag"],
    "fr": ["offre limitee", "offre limitée", "jusqu'au", "temporaire", "seulement"],
    "en": ["only until", "limited offer", "limited time", "today only"],
}
# A dated deadline is the other half of what the dictionary calls "deadline
# language", and a plain term list cannot catch it: the deadline lives in the
# DATE, not in the word. "Déposez 50 € avant le 11/10/2026" carries none of the
# terms above, so pages built that way score 0 while a page saying "offre
# temporaire" without any date scores several.
#
# The preposition alone is far too common to count on its own ("before you
# open", "tot" in Dutch), so it only counts when a date follows within
# _DEADLINE_WINDOW characters - the same keyword-near-match shape _rate() uses
# to avoid reading "100% en ligne" as an interest rate.
_DEADLINE_PREPOSITIONS = {
    "nl": ["tot en met", "tot", "voor", "uiterlijk"],
    "fr": ["avant le", "avant l'", "jusqu'au", "jusqu'à", "jusqu'a", "d'ici le"],
    "en": ["before", "until", "valid until", "ends on", "by"],
}
_DEADLINE_WINDOW = 30
# Numeric (11/10/2026, 11-10-2026) or spelled out in any of the three
# languages, which is how several of these pages write the same deadline.
_MONTHS = (
    "januari|februari|maart|april|mei|juni|juli|augustus|september|oktober|november|december"
    "|janvier|février|fevrier|mars|avril|mai|juin|juillet|août|aout|septembre|octobre|novembre|décembre|decembre"
    "|january|february|march|may|june|july|august|october"
)
_DATE_RE = re.compile(
    rf"\b\d{{1,2}}[/.\-]\d{{1,2}}[/.\-]\d{{2,4}}\b|\b\d{{1,2}}(?:er|st|nd|rd|th)?\s+(?:{_MONTHS})\b",
    re.I,
)
# The keywords _rate() requires near a percentage - see its docstring.
_RATE_KEYWORDS = {
    "nl": ["rente", "rentevoet", "interest", "tarief", "jaarlijkse"],
    "fr": ["taux", "interet", "intérêt", "rendement", "tae", "taeg"],
    "en": ["rate", "interest", "apr", "yield"],
}
# A percentage is a tax only when a tax word governs it: "précompte mobilier de 15 %",
# "imposé à un taux de 33%". Only linking words may stand between the two, so a rate
# quoted after a tax ("taux net après précompte : 1,5%", "tax-free interest of 2%") stays.
_TAX_BEFORE_RE = re.compile(
    r"(?<!avant )(?<!après )(?<!sans )(?<!non )(?<!before )(?<!after )(?<!without )"
    r"(?<!\bna )(?<!voor )(?<!zonder )"
    r"(?:précompte|precompte|\bimpos(?!s)\w*|\bimp[ôo]ts?|\btax(?:e|es|ed)?\b|voorheffing|belast(?:ing)?\b)"
    r"(?:\s+(?:mobilier|professionnel|rate|est|sera|is|s['’]élève|bedraagt|de|du|van|of|à|at|tegen)\b"
    r"|\s+(?:à un taux|at a rate|tegen een tarief)\b|\s*:)*\s*$")
_DISCOUNT_AFTER_RE = re.compile(r"\s*(?:de\s+)?(?:réduction|reduction|remise|korting|discount|off\b)")
_INSURANCE_BEFORE_RE = re.compile(r"assurances?(?:[\s-]vie)?\s+$")
# An amount in euros, with the sign after it ("50 €") or before it ("€50", "€ 50").
_NUMERIC_CLAIM_RE = re.compile(
    r"\d+[.,]?\d*\s?%|\d+[.,]?\d*\s?(?:eur|€)|(?<!\w)(?:eur|€)\s?\d[\d.,]*", re.I)
_LOYALTY_REFERRAL_TERMS = [
    "refer a friend", "invite a friend", "loyalty", "rewards program",
    "parrainage", "fidelite", "fidélité", "programme de fidelite",
    "vriend werven", "beloningsprogramma",
]

# One list for both CTA features, owned by render.py (see CTA_KEYWORDS there).
_CTA_KEYWORDS = CTA_KEYWORDS

# Standard-form readability coefficients (words/sentence, syllables/word).
# VERIFIED against published sources (see module docstring) -
# these are the exact Flesch / Kandel-Moles / Flesch-Douma coefficients, not
# an approximation.
_READABILITY_COEFFS = {
    "en": dict(base=206.835, per_word=1.015, per_syllable=84.6),
    "fr": dict(base=207.0, per_word=1.015, per_syllable=73.6),   # Kandel-Moles (1958)
    "nl": dict(base=206.84, per_word=0.93, per_syllable=77.0),   # Flesch-Douma (1960)
}
_READABILITY_FORMULA_NAME = {
    "nl": "flesch_douma_nl", "fr": "kandel_moles_fr", "en": "flesch_reading_ease_en",
}
# Readability banding lives in bands.readability_band(), not here - see that
# module for why the edges must have a single home.


def _fetch_html(url: str) -> str:
    # Robots gate on the URL and on every redirect hop; fails closed (compliance.py).
    response = get_checked(url, gate=assert_can_fetch, headers={"User-Agent": USER_AGENT},
                           timeout=REQUEST_TIMEOUT_S)
    response.raise_for_status()
    if "charset" not in response.headers.get("Content-Type", "").lower():
        # requests falls back to ISO-8859-1 for text/* without a charset, which
        # turns accented French and Dutch into mojibake and misses accented keywords.
        response.encoding = response.apparent_encoding
    return response.text


def _syllable_count(word: str) -> int:
    """Crude vowel-group counter. Good enough for a readability APPROXIMATION
    across nl/fr/en, not a substitute for a real per-language syllabifier."""
    word = word.lower()
    groups = re.findall(r"[aeiouyàâäéèêëîïôöùûüœ]+", word)
    return max(1, len(groups))


def _readability(text: str, language: str) -> tuple[float | None, str, str | None]:
    words = _WORD_RE.findall(text)
    sentences = [s for s in re.split(r"[.!?]+", text) if s.strip()]
    if not words or not sentences:
        # Nothing to score. A made-up mid-scale number would read as a measurement.
        return None, _READABILITY_FORMULA_NAME[language], None
    syllables = sum(_syllable_count(w) for w in words)
    c = _READABILITY_COEFFS[language]
    score = c["base"] - c["per_word"] * (len(words) / len(sentences)) - c["per_syllable"] * (syllables / len(words))
    score = max(0.0, min(100.0, score))
    band = bands.readability_band(score)
    return round(score, 1), _READABILITY_FORMULA_NAME[language], band


def _whole_word(term: str, *, plural: bool = False) -> re.Pattern:
    """Pattern for a term that must not sit inside a longer word.

    "by" must not match inside "baby" nor "rate" inside "corporate". The end
    boundary is skipped for a term that ends in punctuation ("avant l'"), and
    `plural` lets a keyword take a trailing "s" ("interests", "intérêts").
    """
    tail = r"s?(?!\w)" if plural else (r"(?!\w)" if term[-1].isalnum() else "")
    return re.compile(r"(?<!\w)" + re.escape(term) + tail)


def _count_terms(text: str, terms) -> int:
    tokens = _WORD_RE.findall(text.lower())
    term_set = {t.lower() for t in terms}
    return sum(1 for t in tokens if t in term_set)


def _count_urgency_markers(text: str, language: str) -> int:
    """Scarcity or deadline language, per the dictionary's definition.

    Two kinds, counted once each: a term from _URGENCY_MARKERS, and a
    deadline preposition with a date inside _DEADLINE_WINDOW characters.

    A dated deadline whose preposition sits inside a term already counted is
    NOT counted again - "valable jusqu'au 13/10/2026" is one marker, not two,
    because "jusqu'au" is both a listed term and a deadline preposition.
    Without that check the pages the term list already handled would inflate
    while the ones it missed only caught up, which is a different measure
    rather than a more complete one.

    A term must start a word: "onbeperkt" means unlimited, the opposite of
    "beperkt". Its end stays open, so "beperkte" and "temporairement" count.
    "Assurance temporaire" is term life insurance, a product name in menus.
    """
    # Sites also write "jusqu’au" with a typographic apostrophe.
    lowered = text.lower().replace("’", "'")
    counted_spans: list[tuple[int, int]] = []
    for term in _URGENCY_MARKERS[language]:
        for found in re.finditer(r"(?<!\w)" + re.escape(term), lowered):
            if _INSURANCE_BEFORE_RE.search(lowered[max(0, found.start() - 20): found.start()]):
                continue
            counted_spans.append(found.span())

    total = len(counted_spans)
    # Longest first, so "tot en met 31 december" is not counted again as "tot".
    for preposition in sorted(_DEADLINE_PREPOSITIONS[language], key=len, reverse=True):
        for found in _whole_word(preposition).finditer(lowered):
            already = any(lo <= found.start() < hi for lo, hi in counted_spans)
            if not already and _DATE_RE.search(lowered[found.end(): found.end() + _DEADLINE_WINDOW]):
                total += 1
                counted_spans.append(found.span())
    return total


# Navigation and footer chrome is excluded from cta_count.
_CTA_CHROME_TAGS = {"nav", "footer"}
_CTA_CHROME_ROLES = {"navigation", "contentinfo"}
# Tag and role alone miss any site that builds its menu out of plain divs.
# Measured on the captured set: hellobank has no <nav>, no role="navigation"
# and no <footer> at all - its menu is <div class="navbar-container"> around
# <ul class="desktop-menu"> - and keytrade is the same. That is 2 of 14 banks
# whose entire menu and footer were eligible to be counted as calls to action.
# Matching on the class/id name as well is crude, but it is what the markup
# offers, and the alternative is comparing a page body against a page body
# plus a mega-menu.
# Chrome is recognised from the class/id NAME, because two of the fourteen
# captured banks build their menu out of plain divs: hellobank uses
# <div class="navbar-container"> around <ul class="desktop-menu"> with no
# <nav>, no role and no <footer> at all, and keytrade is the same.
#
# The navigation words are matched on any hyphen- or underscore-separated
# PART, so navbar-container and desktop-menu are caught. "header" is
# deliberately NOT one of them: as a part it hits product-header,
# card-header and section-header, which are page content - it excluded ING's
# hero CTA ("Se lancer", linking straight to ouvrir-pack-more) the moment it
# was tried. Whole-word chrome names only, for the same reason.
_CTA_CHROME_PARTS = frozenset({
    "nav", "navbar", "navigation", "menu", "mainmenu", "megamenu",
    "breadcrumb", "breadcrumbs", "topbar",
})
_CTA_CHROME_WHOLE = frozenset({"footer", "site-footer", "page-footer", "global-footer"})


def _is_chrome_token(token: str) -> bool:
    t = token.strip().lower()
    if not t:
        return False
    if t in _CTA_CHROME_WHOLE:
        return True
    return any(part in _CTA_CHROME_PARTS for part in re.split(r"[-_]", t))


def _in_chrome(el) -> bool:
    """True when the element sits in navigation or footer chrome.

    Counting every keyword-matching <a>/<button> in the document makes a page's
    score largely a count of how often its menu and footer repeat "En savoir
    plus"-style links (Crelan scored 42, of which 20 were distinct labels repeated
    up to 4 times in link lists, against ING's 4). That measures link repetition,
    not calls to action, so chrome is excluded and only a CTA a visitor can click
    in the page body counts.
    """
    for parent in (el, *el.parents):
        name = getattr(parent, "name", None)
        if name in _CTA_CHROME_TAGS:
            return True
        get = getattr(parent, "get", None)
        if get is None:
            continue
        if get("role") in _CTA_CHROME_ROLES:
            return True
        tokens = list(get("class") or []) + [get("id") or ""]
        if any(_is_chrome_token(tok) for tok in tokens):
            return True
    return False


def _is_hidden(el) -> bool:
    return el.get("aria-hidden") == "true" or el.has_attr("hidden")


def _count_ctas(soup: BeautifulSoup) -> tuple[int, bool]:
    """Distinct calls to action, ignoring chrome (see _in_chrome).

    Counts distinct (label, href) pairs, which is what the dictionary says the
    feature is: "Number of distinct call-to-action buttons or links". Four links
    to four product pages all labelled "En savoir plus" are four, and a link
    repeated in a menu counts once. The above-fold value is a heuristic
    (document-order index < 5), not a viewport check - see the module docstring
    - evaluated after chrome is dropped.
    """
    candidates = soup.find_all(["a", "button"])
    seen: set[tuple[str, str]] = set()
    above_fold_guess = False
    for i, el in enumerate(candidates):
        if _is_hidden(el) or _in_chrome(el):
            continue
        label = " ".join(el.get_text(separator=" ", strip=True).lower().split())
        if not label or len(label.split()) > 7:
            continue
        href = (el.get("href") or "").strip()
        # Action CTAs only, which is what the dictionary defines. A clickable
        # product card ("Pack ING Go") invites a click but sends the reader to
        # another page: it is navigation with a picture, not a conversion action.
        # Counting cards took ING from 1.0 to 9.0 and hid the actual finding:
        # ING's pack pages carry plenty to click and almost nothing that opens
        # an account.
        if not any(k in label for k in _CTA_KEYWORDS):
            continue
        if "cookie" in label:  # "choisir ... les cookies" is consent chrome, not a CTA
            continue
        key = (label, href)
        if key in seen:
            continue
        seen.add(key)
        if i < 5:  # heuristic only - a real above-the-fold check needs rendering
            above_fold_guess = True
    return len(seen), above_fold_guess


def _has_animation(soup: BeautifulSoup, html: str) -> bool:
    # A bare <source> must NOT count as animation: it is almost always
    # <picture><source srcset> serving webp/avif, a static responsive image.
    # Measured across 16 real captures, 217 of 219 <source> tags sat inside
    # <picture>, so matching on it reports "this page animates" for "this page
    # serves modern image formats" - enough on its own to put ING at
    # has_animation=0.4 and N26 at 1.0, and deck claim H3 ("ING is the only
    # traditional bank using animation") is tested against exactly this column.
    # A <video><source> is still caught, via its <video> parent.
    #
    # CSS keyframes stay in on purpose: the dictionary
    # defines animated_asset_count as "GIF, video, Lottie, CSS keyframe
    # animation", so dropping them would put this code at odds with its own
    # contract. Known consequence: a page whose only motion is a spinner or a
    # cookie-banner fade still counts as animated.
    if soup.find("video"):
        return True
    if soup.find("img", src=lambda s: s and s.lower().endswith(".gif")):
        return True
    return "@keyframes" in html or "animation:" in html


def _hero_image_url(soup: BeautifulSoup, page_url: str | None = None):
    """Resolved against page_url with urljoin, verified live on belfius.be,
    whose hero has no og:image and falls back to the first <img src> - a
    RELATIVE path ("/common/FR/.../BD-Pension.jpg"). Unresolved, that goes
    straight to requests.get() in visual_features.extract_colours(), which
    raises MissingSchema - silently swallowed there (never crashes a row on
    purpose), so the row gets null colours with no error to notice.
    page_url is optional so
    direct extract()/tests without a source URL keep working - only real
    scrape() calls, which always have one, get the fix."""
    og_image = soup.find("meta", property="og:image")
    url = og_image["content"] if og_image and og_image.get("content") else None
    if url is None:
        first_img = soup.find("img", src=True)
        url = first_img["src"] if first_img else None
    if url and page_url:
        url = urljoin(page_url, url)
    return url


def _disclaimer_share(soup: BeautifulSoup, total_words: int) -> tuple[bool, float]:
    # heuristic 1: elements whose class/id mentions disclaimer/legal/small-print
    candidates = soup.find_all(attrs={"class": re.compile(r"disclaimer|legal|small-?print|fine-?print", re.I)})
    candidates += soup.find_all(attrs={"id": re.compile(r"disclaimer|legal|small-?print|fine-?print", re.I)})

    # heuristic 2, verified live on n26.com, which has neither
    # (0 matches on heuristic 1) but uses real footnotes: <sup>1</sup>
    # markers in the body referencing paragraphs elsewhere that start with
    # "1 ...". Restricted to <sup> whose own text is 1-2 digits only (a
    # footnote marker, not e.g. a "TM" superscript) so this can't fire on an
    # unrelated page, and to <p>/<div>/<li> with NO block-level descendant
    # (a true leaf) so a large wrapper that merely starts with a number can't
    # match and get double-counted through a nested tag.
    footnote_numbers = {
        s.get_text(strip=True) for s in soup.find_all("sup")
        if s.get_text(strip=True).isdigit() and len(s.get_text(strip=True)) <= 2
    }
    if footnote_numbers:
        for tag in soup.find_all(["p", "div", "li"]):
            if tag.find(["p", "div", "li"]):
                continue
            text = tag.get_text(strip=True)
            match = re.match(r"^(\d{1,2})[\s.]", text)
            if match and match.group(1) in footnote_numbers and 5 < len(text) < 400:
                candidates.append(tag)

    if not candidates or total_words == 0:
        return False, 0.0
    # Count each stretch of text once: an element matched by class AND id, or one
    # nested inside another match, would otherwise add its words twice.
    ids = {id(c) for c in candidates}
    outermost = {id(c): c for c in candidates if not any(id(p) in ids for p in c.parents)}
    disclaimer_words = sum(len(c.get_text(strip=True).split()) for c in outermost.values())
    return True, round(min(1.0, disclaimer_words / total_words), 3)


def _rate(text: str, language: str):
    """Find a percentage that genuinely describes an interest/savings rate.

    Requires a rate keyword within 40 characters of the match. Taking the
    first "N%" on the page instead catches marketing copy ("100% en ligne",
    "100% digital") before any real rate: BNP Paribas Fortis, KBC (x3) and ING
    all extracted rate_value_pct=100.00 that way, which is "100% online", not
    a rate - see docs/decisions.md.

    A tax, a discount, and 100% or more (a share: "emprunter 100% de la valeur")
    are set aside first. Each keyword then belongs to the percentage nearest to it,
    and the first rate on the page is returned.
    """
    keywords = [_whole_word(k, plural=True) for k in _RATE_KEYWORDS.get(language, _RATE_KEYWORDS["en"])]
    lowered = text.lower()
    percentages = [
        m for m in re.finditer(r"(\d+[.,]\d+|\d+)\s?%", lowered)
        if float(m.group(1).replace(",", ".")) < 100
        and not _TAX_BEFORE_RE.search(lowered[max(0, m.start() - 60): m.start()])
        and not _DISCOUNT_AFTER_RE.match(lowered, m.end())
    ]
    rates = []
    for found in (m for keyword in keywords for m in keyword.finditer(lowered)):
        def gap(percentage, word=found):
            return max(percentage.start() - word.end(), word.start() - percentage.end())

        nearest = min(percentages, key=gap, default=None)
        if nearest is not None and gap(nearest) <= 40:
            rates.append((nearest.start(), float(nearest.group(1).replace(",", "."))))
    return (True, min(rates)[1]) if rates else (False, None)


def flatten_declarative_shadow_roots(html: str) -> tuple[str, int]:
    """Unwrap <template shadowrootmode=...> into its parent. Returns (html, count).

    The live path flattens shadow DOM with JavaScript in the page
    (collection/render.py). A browser "save page as complete" writes the same
    content out as DECLARATIVE shadow DOM instead - <template shadowrootmode>
    blocks - and BeautifulSoup does not walk into them, so the manually
    saved ING pages parsed as 14 words while carrying 4,858 inside templates.

    Exactly the bug we already fixed once, arriving through a different door.
    Unwrapping makes the saved HTML equivalent to what render.py produces, so a
    manual capture and a live capture are measured the same way - which is the
    whole point of doing it here rather than in the import script.
    """
    soup = BeautifulSoup(html, "html.parser")
    templates = [t for t in soup.find_all("template")
                 if t.has_attr("shadowrootmode") or t.has_attr("shadowroot")]
    for template in templates:
        template.unwrap()  # children become children of the shadow host
    return (str(soup), len(templates)) if templates else (html, 0)


def extract(html: str, *, language: str, page_url: str | None = None) -> dict:
    """Parse fetched HTML into every automatic feature this module covers.

    page_url is optional (only scrape() always has one) so a hero image
    given as a relative path can be resolved to an absolute URL - see
    _hero_image_url()."""
    html, _ = flatten_declarative_shadow_roots(html)
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    text = soup.get_text(separator=" ", strip=True)
    word_count = len(_WORD_RE.findall(text))
    sentence_count = max(1, len([s for s in re.split(r"[.!?]+", text) if s.strip()]))
    readability_score, readability_formula, readability_band = _readability(text, language)

    image_count = len(soup.find_all("img"))
    hero_url = _hero_image_url(soup, page_url)
    animated = _has_animation(soup, html)
    cta_count, cta_above_fold_guess = _count_ctas(soup)
    disclaimer_present, disclaimer_word_share = _disclaimer_share(soup, word_count)
    rate_shown, rate_value_pct = _rate(text, language)

    content_images = [img for img in soup.find_all("img") if img.get("src")]
    images_have_alt_text = bool(content_images) and all((img.get("alt") or "").strip() for img in content_images)

    title_tag = soup.find("title")

    # Named so the raw field and its _band field always agree
    avg_sentence_length = round(word_count / sentence_count, 2)
    # The dictionary defines this as "share of personal pronouns that address
    # the reader", so the denominator is the total personal pronouns counted
    # (second + first-person-plural, the two families this module tracks), NOT
    # total words. Dividing by word_count puts every real page near 0 and bands
    # it "rarely_direct" whatever its tone (a page saturated with vous/votre
    # scores 0.024). The pronoun denominator matches the 0.2/0.5 band
    # thresholds in bands.py and the 0.4-0.75 range fixtures.py assumes.
    second_person_count = _count_terms(text, _SECOND_PERSON[language])
    first_person_plural_count = _count_terms(text, _FIRST_PERSON_PLURAL[language])
    total_personal_pronouns = second_person_count + first_person_plural_count
    second_person_ratio = round(second_person_count / max(total_personal_pronouns, 1), 3)
    text_to_image_ratio = round(word_count / max(image_count, 1), 2)  # APPROXIMATION, see module docstring

    return {
        # tone & messaging
        "word_count": word_count,
        "word_count_band": bands.word_count_band(word_count),
        "sentence_count": sentence_count,
        "sentence_count_band": bands.sentence_count_band(sentence_count),
        "avg_sentence_length": avg_sentence_length,
        "avg_sentence_length_band": bands.avg_sentence_length_band(avg_sentence_length),
        "readability_score": readability_score,
        "readability_formula": readability_formula,
        "readability_band": readability_band,
        "second_person_ratio": second_person_ratio,
        "second_person_ratio_band": bands.second_person_ratio_band(second_person_ratio),
        "first_person_plural_count": first_person_plural_count,
        "first_person_plural_band": bands.first_person_plural_band(first_person_plural_count),
        "question_count": text.count("?"),
        "urgency_marker_count": _count_urgency_markers(text, language),
        "numeric_claim_count": len(_NUMERIC_CLAIM_RE.findall(text)),
        # topics & value proposition
        "rate_shown": rate_shown,
        "rate_value_pct": rate_value_pct,
        "disclaimer_present": disclaimer_present,
        "disclaimer_word_share": disclaimer_word_share,
        "disclaimer_word_share_band": bands.disclaimer_word_share_band(disclaimer_word_share),
        # visuals
        "image_count": image_count,
        "hero_image_present": hero_url is not None,
        "animated_asset_count": 1 if animated else 0,  # coarse - counts "any", not each asset
        "has_animation": animated,
        # layout & structure
        "section_count": len(soup.find_all(["section", "article"])),
        "cta_count": cta_count,
        "cta_above_fold": cta_above_fold_guess,  # heuristic, see docstring - not a real viewport check
        "text_to_image_ratio": text_to_image_ratio,  # APPROXIMATION, see module docstring
        "text_to_image_ratio_band": bands.text_to_image_ratio_band(text_to_image_ratio),
        "has_comparison_table": soup.find("table") is not None,
        # banking-domain (Addendum, automatic-tagged ones only)
        "mentions_loyalty_or_referral": any(term in text.lower() for term in _LOYALTY_REFERRAL_TERMS),
        "images_have_alt_text": images_have_alt_text,
        "meta_title": title_tag.get_text(strip=True) if title_tag else None,
        # fields this module deliberately leaves None - need headless_render
        "page_height_px": None,
        "hero_image_area_ratio": None,
        "total_image_area_ratio": None,
        "cta_contrast_ratio": None,
        "above_fold_element_count": None,
        # bookkeeping for the caller - not dataset columns, consumed by
        # collection.visual_features and collection.llm_extractor
        "_hero_image_url": hero_url,
        "_page_text": text,
    }


def scrape(
    url: str,
    *,
    language: str,
    method: str = "auto",
    screenshot_path: str | Path | None = None,
    wait_until: str = "networkidle",
    timeout_ms: int | None = None,
) -> dict:
    """Compliant fetch + full automatic extraction for one page.

    Five features (page_height_px, hero_image_area_ratio,
    total_image_area_ratio, cta_contrast_ratio, above_fold_element_count) are
    geometry: they need a real browser, which is why the headless path exists
    alongside the static one. page_height_px is core, required and NOT
    nullable, so without it strict validation fails outright on every static
    row and the run aborts rather than degrades.

    method:
      "auto"     - render if this machine can, else fall back to static and say so.
      "headless" - require the browser; raise RenderUnavailable if absent.
      "headful"  - require a real, visible Chrome; for hosts that refuse headless.
      "static"   - never launch a browser (fast, and what the tests use).

    The rendered DOM is also what gets parsed, so a JavaScript-built page is read
    as a reader sees it rather than as an empty shell (PRD risk R-02).

    Merge with the render path kept page_url=url on BOTH
    branches below - render.py doesn't resolve relative asset URLs itself,
    so a headless-rendered page can still hand back a relative hero <img src>
    just like a static one did on belfius.be (see _hero_image_url()).
    """
    if method not in {"auto", "headless", "headful", "static"}:
        raise ValueError(f"unknown method {method!r}")

    rendered = None
    if method in {"auto", "headless", "headful"}:
        try:
            # Real, visible Chrome for hosts that refuse headless
            # clients; same single request, same robots gate.
            extra: dict = {"wait_until": wait_until}
            if timeout_ms:
                extra["timeout_ms"] = timeout_ms
            if method == "headful":
                rendered = render(url, screenshot_path=screenshot_path,
                                  headless=False, channel="chrome", **extra)
            else:
                rendered = render(url, screenshot_path=screenshot_path, **extra)
        except RenderUnavailable:
            if method in {"headless", "headful"}:
                raise
            logger.warning(
                "headless rendering unavailable, falling back to static fetch for %s - "
                "page_height_px and the image-area ratios will be empty and strict "
                "validation will fail on this row", url,
            )

    if rendered is not None:
        html = rendered.html
        features = extract(html, language=language, page_url=url)
        features.update(rendered.features)  # geometry overrides the None placeholders
        features["collection_method"] = "headful_render" if method == "headful" else "headless_render"
        features["http_status"] = rendered.http_status
        features["shadow_hosts_flattened"] = rendered.shadow_hosts
        features["_screenshot"] = rendered.screenshot
    else:
        html = _fetch_html(url)
        features = extract(html, language=language, page_url=url)
        features["collection_method"] = "static_fetch"
        features["shadow_hosts_flattened"] = 0  # a static fetch cannot see shadow DOM at all

    features["_html"] = html
    features["robots_allowed"] = True  # reaching this line means assert_can_fetch already passed
    features["captured_at"] = datetime.now(UTC).isoformat()
    return features
