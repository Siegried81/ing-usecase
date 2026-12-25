"""Regression tests for comparator/trends.py found while re-reading it line by line.

Only trends.py is covered here: the analysis, schema, dictionary and collection
modules are restricted, so what was found in them is reported, not tested.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from comparator import banks, trends  # noqa: E402


def _rows(bank: str, product: str, weeks: int = 60) -> list[dict]:
    return [
        {
            "product_id": product, "product_label": product, "term": f"{bank} x",
            "bank": bank, "language": "fr",
            "date": (pd.Timestamp("2023-01-01") + pd.Timedelta(weeks=w)).date(),
            "value": 10,
        }
        for w in range(weeks)
    ]


def test_combined_export_is_not_counted_twice(tmp_path):
    """all_trends_data.csv also matches *_trends_data.csv, so a folder holding the
    combined file next to the per-bank ones used to load every row twice."""
    ing, kbc = _rows("ING", "compte_epargne"), _rows("KBC", "compte_a_vue")
    pd.DataFrame(ing + kbc).to_csv(tmp_path / "all_trends_data.csv", index=False)
    pd.DataFrame(ing).to_csv(tmp_path / "ing_trends_data.csv", index=False)
    pd.DataFrame(kbc).to_csv(tmp_path / "kbc_trends_data.csv", index=False)

    assert len(trends.load_series(tmp_path)) == 120


def test_load_series_falls_back_to_per_bank_files(tmp_path):
    pd.DataFrame(_rows("ING", "compte_epargne")).to_csv(tmp_path / "ing_trends_data.csv", index=False)
    pd.DataFrame(_rows("KBC", "compte_a_vue")).to_csv(tmp_path / "kbc_trends_data.csv", index=False)

    assert len(trends.load_series(tmp_path)) == 120


def test_bank_display_matches_the_canonical_bank_names():
    """trends.BANK_DISPLAY is derived from comparator.banks, never retyped."""
    assert trends.BANK_DISPLAY == {
        "ING": "ING", "KBC": "KBC", "CBC": "CBC", "BNPPF": "BNP Paribas Fortis",
        "ARGENTA": "Argenta", "CRELAN": "Crelan", "REVOLUT": "Revolut",
        "N26": "N26", "BUNQ": "bunq", "BELFIUS": "Belfius", "BEOBANK": "Beobank",
        "VDK": "VDK Bank", "HELLOBANK": "Hello bank!", "KEYTRADE": "Keytrade Bank",
    }
    for code, key in trends.BANK_MAP.items():
        assert trends.BANK_DISPLAY[code] == banks.display_name(key)


# --- the mirrors of the upstream benchmark config ------------------------------
def _upstream_config():
    path = ROOT / "search_interest" / "config.py"
    if not path.is_file():
        pytest.skip("search_interest/config.py is not checked out")
    spec = importlib.util.spec_from_file_location("_upstream_search_config", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_mirrored_constants_match_the_upstream_config():
    config = _upstream_config()
    assert trends.TERM_DISPLAY == config.TERM_DISPLAY_LABELS
    assert trends.SHARE_REFERENCE_SHEET == config.SHARE_OF_SEARCH_REFERENCE_FICHE
    assert trends.SHARE_ANCHOR_BANKS == tuple(config.SHARE_OF_SEARCH_ANCHOR_BANKS)
    # Labels are translated here, so only the facts that place an event are compared.
    place = lambda events: [(e["bank"], e["date"]) for e in events]  # noqa: E731
    assert place(trends.KNOWN_EVENTS) == place(config.KNOWN_EVENTS)


def test_brand_sheets_are_the_sheets_of_the_exported_share_table():
    path = trends.DEFAULT_EXPORT_DIR / "brand_share_of_search.csv"
    if not path.is_file():
        pytest.skip("share-of-search export is not checked out")
    exported = set(pd.read_csv(path, usecols=["source_fiche"])["source_fiche"])
    assert exported == set(trends.BRAND_SHEETS)
    assert trends.SHARE_REFERENCE_SHEET in trends.BRAND_SHEETS


# =============================================================================
# Fixes in the analysis, schema and collection modules.
# =============================================================================
import http.server  # noqa: E402
import threading  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest.mock import patch  # noqa: E402

from comparator import analysis, schema  # noqa: E402
from comparator.collection import (  # noqa: E402
    compliance,
    quality,
    render,
    scraper,
    visual_features,
)
from comparator.collection.compliance import (  # noqa: E402
    ScrapingNotAllowed,
    get_checked,
)
from comparator.dictionary import load_dictionary  # noqa: E402


def _response(status: int, location: str | None = None, text: str = "ok"):
    headers = {"Location": location} if location else {}
    return SimpleNamespace(status_code=status, headers=headers, text=text, content=b"")


def _gate_for(blocked_host: str):
    def gate(url: str) -> None:
        if blocked_host in url:
            raise ScrapingNotAllowed(f"{url}: disallowed")
    return gate


# --- redirects are gated hop by hop ---------------------------------------------
def test_get_checked_refuses_a_redirect_to_a_disallowed_page():
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        assert kwargs["allow_redirects"] is False
        return _response(302, "https://other.example/page") if "start" in url else _response(200)

    with patch("comparator.collection.compliance.requests.get", side_effect=fake_get):
        with pytest.raises(ScrapingNotAllowed):
            get_checked("https://ok.example/start", gate=_gate_for("other.example"))
    assert calls == ["https://ok.example/start"]


def test_get_checked_follows_allowed_redirects_and_resolves_relative_ones():
    seen = []

    def fake_get(url, **kwargs):
        seen.append(url)
        return _response(301, "/final") if url.endswith("/start") else _response(200, text="done")

    with patch("comparator.collection.compliance.requests.get", side_effect=fake_get):
        result = get_checked("https://ok.example/start", gate=lambda url: None)
    assert result.text == "done"
    assert seen == ["https://ok.example/start", "https://ok.example/final"]


def test_get_checked_gives_up_on_a_redirect_loop():
    with patch("comparator.collection.compliance.requests.get",
               side_effect=lambda url, **kw: _response(302, "https://ok.example/again")):
        with pytest.raises(compliance.requests.TooManyRedirects):
            get_checked("https://ok.example/start", gate=lambda url: None)


def test_static_fetch_does_not_land_on_a_disallowed_redirect_target():
    def fake_check(url):
        return compliance.ComplianceCheck(url, allowed="blocked" not in url, reason="test")

    def fake_get(url, **kwargs):
        return _response(302, "https://blocked.example/page") if "ok.example" in url else _response(200, text="SECRET")

    with patch("comparator.collection.compliance.check_robots", side_effect=fake_check), \
         patch("comparator.collection.compliance.requests.get", side_effect=fake_get):
        with pytest.raises(ScrapingNotAllowed):
            scraper._fetch_html("https://ok.example/start")


def test_hero_image_redirect_to_a_disallowed_path_gives_no_colours():
    gated = []

    def gate(url):
        gated.append(url)
        _gate_for("blocked.example")(url)

    def fake_get(url, **kwargs):
        return _response(302, "https://blocked.example/hero.jpg") if "ok.example" in url else _response(200)

    with patch("comparator.collection.visual_features.assert_can_fetch", side_effect=gate),          patch("comparator.collection.compliance.requests.get", side_effect=fake_get) as get:
        result = visual_features.extract_colours("https://ok.example/hero.jpg", bank="ing")
    assert result["dominant_colour_hex"] is None
    assert gated == ["https://ok.example/hero.jpg", "https://blocked.example/hero.jpg"]
    assert get.call_count == 1


def test_static_fetch_decodes_a_page_that_declares_no_charset():
    response = SimpleNamespace(status_code=200, headers={"Content-Type": "text/html"},
                               encoding="ISO-8859-1", apparent_encoding="utf-8",
                               text="x", raise_for_status=lambda: None)
    with patch("comparator.collection.scraper.get_checked", return_value=response):
        scraper._fetch_html("https://ok.example/")
    assert response.encoding == "utf-8"


# --- the render path: a redirect to another host is gated -------------------------
def test_main_frame_navigation_is_gated_whatever_its_origin():
    with patch("comparator.collection.render.check_robots",
               return_value=compliance.ComplianceCheck("u", allowed=False, reason="no")):
        assert render._blocks_same_origin_asset("https://www.n26.com/", "n26.com", main_navigation=True) is True
        assert render._blocks_same_origin_asset("https://cdn.example/a.js", "n26.com") is False


def _serve(handler) -> http.server.HTTPServer:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _chrome():
    sync_api = pytest.importorskip("playwright.sync_api")
    manager = sync_api.sync_playwright().start()
    # The Docker image and a plain Playwright install have Chromium, not Chrome.
    for channel in ("chrome", None):
        try:
            return manager, manager.chromium.launch(channel=channel), channel
        except sync_api.Error:
            continue
    manager.stop()
    pytest.skip("no Chrome or Chromium to drive")


def _redirecting_servers(target_robots: bytes):
    """Loopback servers, no internet: A allows everything and redirects to B,
    whose robots.txt is `target_robots`."""

    def handler(routes):
        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                status, headers, body = routes(self.path)
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        return Handler

    page = b"<html><body><p>FINAL PAGE</p></body></html>"
    server_b = _serve(handler(lambda path: (200, {}, target_robots if path == "/robots.txt" else page)))

    def a_routes(path):
        if path == "/robots.txt":
            return 200, {}, b"User-agent: *\nAllow: /\n"
        return 302, {"Location": f"http://127.0.0.1:{server_b.server_port}/page"}, b""

    return _serve(handler(a_routes)), server_b


def test_render_refuses_a_redirect_whose_target_disallows_robots(monkeypatch):
    manager, browser, channel = _chrome()
    browser.close()
    manager.stop()
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(compliance, "_refuse_private_host", lambda url: None)  # the servers are local
    compliance.clear_cache()
    server_a, server_b = _redirecting_servers(b"User-agent: *\nDisallow: /\n")
    try:
        with pytest.raises(ScrapingNotAllowed):
            render.render(f"http://127.0.0.1:{server_a.server_port}/start", channel=channel,
                          timeout_ms=10_000)
    finally:
        server_a.shutdown()
        server_b.shutdown()
        compliance.clear_cache()


def test_render_still_follows_a_redirect_whose_target_allows_robots(monkeypatch):
    manager, browser, channel = _chrome()
    browser.close()
    manager.stop()
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(compliance, "_refuse_private_host", lambda url: None)  # the servers are local
    compliance.clear_cache()
    server_a, server_b = _redirecting_servers(b"User-agent: *\nAllow: /\n")
    try:
        result = render.render(f"http://127.0.0.1:{server_a.server_port}/start", channel=channel,
                               timeout_ms=10_000)
    finally:
        server_a.shutdown()
        server_b.shutdown()
        compliance.clear_cache()
    assert "FINAL PAGE" in result.html
    assert result.http_status == 200


def test_the_browser_keeps_a_page_away_from_local_addresses(monkeypatch):
    """Cross-origin assets skip our gate on purpose; Chrome's local network checks
    stop them. This fails if a browser or launch option ever turns those off."""
    manager, browser, channel = _chrome()
    browser.close()
    manager.stop()
    asked = {"page": [], "inside": []}

    def recorder(name, body):
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                asked[name].append(self.path)
                self.send_response(302 if self.path == "/moved" else 200)
                self.send_header("Location", f"{private}/after-redirect")
                self.send_header("Content-Type", "text/plain" if self.path == "/robots.txt" else "text/html")
                self.end_headers()
                self.wfile.write(b"User-agent: *\nAllow: /\n" if self.path == "/robots.txt" else body)
        return Handler

    inside = _serve(recorder("inside", b"INSIDE"))
    private = f"http://127.0.0.1:{inside.server_port}"
    page = _serve(recorder("page",
        f'<img src="{private}/i.png"><iframe src="{private}/f"></iframe><img src="/moved">'.encode()))

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(compliance, "_refuse_private_host", lambda url: None)  # the servers are local
    compliance.clear_cache()
    try:
        result = render.render(f"http://127.0.0.1:{page.server_port}/start", channel=channel, timeout_ms=10_000)
    finally:
        page.shutdown()
        inside.shutdown()
        compliance.clear_cache()
    assert result.http_status == 200
    assert "/moved" in asked["page"]
    assert asked["inside"] == []


def test_measurement_counts_visible_hero_area_and_each_picture_once():
    manager, browser, channel = _chrome()
    try:
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        gif = "data:image/gif;base64,R0lGODlhAQABAAAAACw="
        page.set_content(
            '<body style="margin:0"><div style="height:600px"></div>'
            f'<img style="display:block;width:1440px;height:600px" src="{gif}">'
            '<div style="height:3000px"></div>'
            f'<picture><img style="display:block;width:720px;height:500px" src="{gif}"></picture></body>'
        )
        measured = page.evaluate(render._MEASURE_JS, render.MIN_IMAGE_EDGE_PX)
    finally:
        browser.close()
        manager.stop()
    assert measured["hero_image_area"] == 1440 * 300
    assert measured["total_image_area"] == 1440 * 600 + 720 * 500


# --- word counting ----------------------------------------------------------------
def test_stray_hyphens_and_apostrophes_are_not_words():
    out = scraper.extract("<p>Open - your - account - today ' now -- ok</p>", language="en")
    assert out["word_count"] == 6


def test_hyphenated_and_elided_words_still_count_once():
    out = scraper.extract("<p>L'offre est e-banking, peer-to-peer et d'ici peu.</p>", language="fr")
    assert out["word_count"] == 7


def test_readability_of_an_empty_page_is_missing_not_invented():
    assert scraper._readability("", "fr") == (None, "kandel_moles_fr", None)
    out = scraper.extract("<html><body></body></html>", language="fr")
    assert out["readability_score"] is None and out["readability_band"] is None


def test_a_page_with_no_section_tags_has_zero_sections():
    assert scraper.extract("<p>no sections here</p>", language="en")["section_count"] == 0
    assert scraper.extract("<section>a</section><article>b</article>", language="en")["section_count"] == 2


def test_nested_disclaimer_blocks_are_counted_once():
    html = ("<p>" + "word " * 100 + "</p><div class='legal'><p class='legal-note'>"
            + "fine print here " * 5 + "</p></div>")
    out = scraper.extract(html, language="en")
    assert out["disclaimer_word_share"] == round(15 / out["word_count"], 3)


# --- keyword matching on whole words ----------------------------------------------
def test_a_deadline_preposition_inside_a_longer_word_is_not_a_deadline():
    assert scraper._count_urgency_markers("Cute baby 12/10/2026 shop", "en") == 0
    assert scraper._count_urgency_markers("Apply until 12/10/2026", "en") == 1
    assert scraper._count_urgency_markers("Déposez avant le 11/10/2026", "fr") == 1
    assert scraper._count_urgency_markers("Voorwaarden 12/10/2026", "nl") == 0


def test_a_rate_keyword_inside_a_longer_word_is_not_a_rate():
    assert scraper._rate("Open your account 100% online with a corporate bank", "en") == (False, None)
    assert scraper._rate("Savings rate of 2.5% a year", "en") == (True, 2.5)
    assert scraper._rate("Taux d'intérêts de 3,5% par an", "fr") == (True, 3.5)


@pytest.mark.parametrize(("text", "expected"), [
    ("Compte 100% en ligne avec un taux de 2,10% brut", (True, 2.1)),
    ("Profitez de 20% de réduction, taux de 2% brut", (True, 2.0)),
    ("Rendement avant impôt de 2,5%", (True, 2.5)),
    # Wording read on VDK, ING and KBC pages.
    ("un précompte mobilier de 15 %. Taux annualisés à partir de juillet : Intérêt de base : 1,67 %", (True, 1.67)),
    ("précompte mobilier de 30%. Taux de 2%", (True, 2.0)),
    ("Précompte mobilier : 15 %. Taux : 0,5 %", (True, 0.5)),
    ("Exonéré de précompte mobilier, taux de 2%", (True, 2.0)),
    ("taux sans impôt de 2%", (True, 2.0)),
    ("Taux net après précompte : 1,5%", (True, 1.5)),
    ("Taux non imposable de 2%", (True, 2.0)),
    ("taux d'imposition de 33%", (False, None)),
    ("Exonéré de précompte mobilier : taux de 2%", (True, 2.0)),
    ("les intérêts sont exonérés du précompte mobilier de 15%", (False, None)),
    ("Intérêts exonérés jusqu'à 1000 euros, au-delà précompte mobilier de 15%", (False, None)),
    ("Profitez de 20% de réduction. Taux sur demande", (False, None)),
    ("le capital sera imposé à un taux de 33%", (False, None)),
    ("votre taux d'intérêt et pouvez emprunter 100% de la valeur", (False, None)),
])
def test_a_rate_is_the_percentage_its_keyword_describes(text, expected):
    assert scraper._rate(text, "fr") == expected


def test_a_tax_free_rate_is_a_rate():
    assert scraper._rate("Tax-free interest of 2 % per year", "en") == (True, 2.0)
    assert scraper._rate("Vrijgesteld van roerende voorheffing: rente 1,5 %", "nl") == (True, 1.5)
    assert scraper._rate("interest rate after tax of 2%", "en") == (True, 2.0)
    assert scraper._rate("tax on savings: our rate is 2%", "en") == (True, 2.0)
    assert scraper._rate("rente na belasting 2%", "nl") == (True, 2.0)
    assert scraper._rate("interest is taxed at a rate of 30%", "en") == (False, None)
    assert scraper._rate("rente, roerende voorheffing van 30%", "nl") == (False, None)


@pytest.mark.parametrize(("text", "language", "expected"), [
    ("Onbeperkt gratis geld afhalen", "nl", 0),
    ("Beperkte tijd geldig", "nl", 1),
    ("Tijdsbeperkt aanbod", "nl", 1),
    ("Déposez avant le 1er octobre 2026", "fr", 1),
    ("Assurance temporaire décès", "fr", 0),
    ("Une assurance-vie temporaire", "fr", 0),
    ("Assurances\xa0temporaires", "fr", 0),
    ("Offre temporaire", "fr", 1),
    ("Geldig tot en met 31 december 2026", "nl", 1),
    ("Offer valid until 31 December 2026", "en", 1),
    ("Valable jusqu’au 31 décembre 2026", "fr", 1),
    ("Before 1 May, or by 3 June", "en", 2),
])
def test_urgency_terms_start_a_word_and_are_not_product_names(text, language, expected):
    assert scraper._count_urgency_markers(text, language) == expected


@pytest.mark.parametrize("text", ["€50 offerts", "€ 50 offerts", "50 € offerts", "50 EUR offerts", "1,5 % brut"])
def test_an_amount_counts_once_wherever_the_sign_is(text):
    assert scraper.extract(f"<html><body><p>{text}</p></body></html>", language="fr")["numeric_claim_count"] == 1


# --- capture quality ---------------------------------------------------------------
def test_error_wording_inside_a_full_page_does_not_condemn_it():
    row = {"word_count": 600, "image_count": 5, "cta_count": 3, "page_height_px": 4000,
           "http_status": 200, "meta_title": "Hypotheek"}
    long_text = "Vraag een onderhoud aan met uw adviseur. " + "woord " * 600
    assert quality.assess_capture(row, long_text).verdict == "ok"
    assert quality.assess_capture(row, "Onderhoud bezig, tijdelijk niet beschikbaar").verdict == "unusable"


# --- analysis ----------------------------------------------------------------------
def test_direction_is_above_when_peers_have_no_spread_and_focus_is_higher():
    rows = [{"bank": b, "bank_category": c, "page_id": b, "product_family": "x",
             "urgency_marker_count": 5.0 if b == "ing" else 0.0}
            for b, c in [("ing", "traditional")] + [(f"p{i}", "challenger") for i in range(4)]]
    gaps = analysis.ing_vs_peers(pd.DataFrame(rows), load_dictionary())
    row = gaps[gaps["feature"] == "urgency_marker_count"].iloc[0]
    assert row["direction"] == "above peers" and not row["reportable"]


# --- schema ------------------------------------------------------------------------
def test_a_missing_cell_parses_to_an_empty_list():
    assert schema.parse_list(pd.NA) == []
    assert schema.format_list(schema.parse_list(pd.NA)) == ""


def test_unreadable_values_are_reported_when_they_become_missing():
    fd = load_dictionary()
    frame = pd.DataFrame({"rate_value_pct": ["3,5", "2.0", None], "has_animation": ["True", "maybe", "False"]})
    coerced = schema.coerce_types(frame, fd)
    assert coerced.attrs["coerced_to_missing"] == {"rate_value_pct": 1, "has_animation": 1}
    warnings = schema.validate(coerced, fd).warnings
    assert any(w.startswith("rate_value_pct: 1 value(s)") for w in warnings)
    assert any(w.startswith("has_animation: 1 value(s)") for w in warnings)


def test_the_generated_site_does_not_overflow_a_phone():
    """The search box keeps its natural width unless told it may shrink."""
    from comparator import site_generator as sg

    content = sg.PageContent(
        slug="index", page_title="t", meta_description="m", disclaimer="d",
        hero=sg.Hero(eyebrow="e", headline="Save with ING", subheading="s", primary_cta="Open an account"))
    html = sg.render_page(content, "en").replace("</head>", f"<style>{sg.ASSETS_CSS}</style></head>")
    manager, browser, _channel = _chrome()
    try:
        page = browser.new_page(viewport={"width": 320, "height": 800})
        page.route("**/*", lambda route: route.abort())
        page.set_content(html)
        root = "document.documentElement"
        assert page.evaluate(f"{root}.scrollWidth - {root}.clientWidth") <= 0
    finally:
        browser.close()
        manager.stop()
