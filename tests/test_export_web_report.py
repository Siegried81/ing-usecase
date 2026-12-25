"""Tests for the report.json export.

No test covered scripts/export_web_report.py before this - this only adds
targeted coverage for the two new additions (personas, AI Score), following
tests/test_import_captures.py's pattern for loading a scripts/*.py module
directly since it isn't part of the installed package.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

spec = importlib.util.spec_from_file_location("export_web_report", ROOT / "scripts" / "export_web_report.py")
export_web_report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(export_web_report)

from comparator import ai_score  # noqa: E402
from comparator.dictionary import load_dictionary  # noqa: E402
from comparator.fixtures import build_fixture  # noqa: E402
from comparator.rubric import rubric_features  # noqa: E402
from comparator.schema import write_dataset  # noqa: E402


@pytest.fixture(scope="module")
def report(tmp_path_factory):
    # NEWSAPI_KEY is popped here, inside the fixture that needs it gone, not
    # via an autouse `monkeypatch.delenv`: pytest sets up broader-scoped
    # fixtures first regardless of autouse, so a function-scoped deletion lands
    # after this module-scoped setup and the test makes a REAL NewsAPI call
    # whenever the key is set in .env (a full suite run goes from ~12s to 117s).
    import os
    os.environ.pop("NEWSAPI_KEY", None)
    # Second key slot (newsapi.ai) - both must go, or this test
    # makes real network calls and asserts the wrong availability state.
    os.environ.pop("NEWSAPI_AI_KEY", None)
    fd = load_dictionary()
    df = build_fixture(fd)
    export_web_report.REPUTATION_PATH = tmp_path_factory.mktemp("no_news") / "reputation.json"
    path = write_dataset(df, tmp_path_factory.mktemp("data") / "campaigns.csv", fd)
    report, _trends = export_web_report.build_report(
        path, family="term_account", focus="ing", top_n=10, trends_dir=None,
    )
    return report


def test_ai_score_axes_are_listed_at_the_top_level(report):
    keys = {axis["key"] for axis in report["aiScoreAxes"]}
    assert keys == set(ai_score.AXES)


def test_generated_scorecards_never_score_a_withdrawn_feature(report):
    """outputs/generated/ is read from disk, not recomputed, so it can predate a
    withdrawal: the 22/09 scorecards still score cta_count and call it a hit,
    while this same report's limitations say the feature is never compared."""
    withdrawn = {export_web_report.label(n) for n in export_web_report.CAPTURE_INVALID_FEATURES}
    for variant in report["generated"]:
        published = {row["label"] for row in variant["scorecard"]}
        leaked = sorted(published & withdrawn)
        assert not leaked, f"{variant['variant']} scores a withdrawn feature: {leaked}"


def test_every_bank_carries_personas_and_an_ai_score(report):
    assert report["banks"], "fixture should produce at least one bank"
    for bank in report["banks"]:
        assert "personas" in bank
        assert "aiScore" in bank
        assert "crossSellScore" in bank
        assert set(bank["aiScore"]) == set(ai_score.AXES)
        for persona in bank["personas"]:
            assert 0 <= persona["share"] <= 1


def test_reputation_is_an_honest_not_configured_state_without_a_key(report):
    assert report["reputation"] == {"available": False, "banks": {}, "failures": {}}


def test_an_export_without_a_news_key_keeps_the_last_reputation_snapshot(report, tmp_path, monkeypatch):
    monkeypatch.delenv("NEWSAPI_KEY", raising=False)
    monkeypatch.delenv("NEWSAPI_AI_KEY", raising=False)
    saved = tmp_path / "reputation.json"
    saved.write_text(json.dumps({"available": True, "banks": {"ing": {"headline_count": 3}, "other": None},
                                 "failures": {"other": ["HTTP 500"]}}), encoding="utf-8")
    monkeypatch.setattr(export_web_report, "REPUTATION_PATH", saved)
    fd = load_dictionary()
    path = write_dataset(build_fixture(fd), tmp_path / "campaigns.csv", fd)
    again, _ = export_web_report.build_report(path, family="term_account", focus="ing", top_n=10, trends_dir=None)
    assert again["reputation"] == {"available": True, "banks": {"ing": {"headline_count": 3}}, "failures": {}}


# geo_trends.py's output file is optional and rate-limited to
# generate, so this checks the SHAPE is well-formed rather than a specific
# availability value - whether outputs/geo_trends.json happens to exist on
# the machine running the test is not something this test should depend on.
def test_geo_trends_payload_is_well_formed_whether_or_not_it_was_generated(report):
    geo = report["geoTrends"]
    assert isinstance(geo["available"], bool)
    for bank in geo["banks"].values():
        assert "name" in bank
        assert isinstance(bank["regions"], dict)


def test_cross_sell_matrix_is_square_over_the_product_taxonomy(report):
    matrix = report["crossSellMatrix"]
    n = len(matrix["products"])
    assert n > 0
    assert all(len(row) == n for row in matrix["matrix"])


def test_ing_personas_match_the_fixture_archetype(report):
    ing = next(b for b in report["banks"] if b["key"] == "ing")
    assert {p["persona"] for p in ing["personas"]} == {"family", "expat", "mass_market"}


# The operator surface (dictionary, dataset, collection, rubric)
# moved out of Streamlit and into operations.json. These check its shape, not
# the repo's own rubric sheets - a machine with no data/rubric must still build
# an honest empty payload.
@pytest.fixture(scope="module")
def operations(tmp_path_factory):
    import os
    os.environ.pop("NEWSAPI_KEY", None)
    os.environ.pop("NEWSAPI_AI_KEY", None)
    fd = load_dictionary()
    df = build_fixture(fd)
    path = write_dataset(df, tmp_path_factory.mktemp("ops") / "campaigns.csv", fd)
    return export_web_report.build_operations(path, family="term_account")


def test_operations_dictionary_mirrors_the_feature_dictionary(operations):
    fd = load_dictionary()
    assert len(operations["dictionary"]) == len(fd)
    names = {f["name"] for f in operations["dictionary"]}
    assert names == set(fd.names)
    first = operations["dictionary"][0]
    for key in ("name", "dimension", "type", "extraction", "tier", "required", "definition"):
        assert key in first


def test_operations_dataset_table_is_the_analysed_rows(operations):
    table = operations["dataset_table"]
    assert table["page_count"] == len(table["rows"])
    assert table["page_count"] > 0
    assert table["bank_count"] > 0
    assert "bank" in table["columns"] and "page_id" in table["columns"]


def test_operations_collection_status_covers_every_bank(operations):
    metrics = operations["collection"]["metrics"]
    assert metrics["banks"] == len(operations["collection"]["banks"])
    assert metrics["pages"] == operations["dataset_table"]["page_count"]
    for bank in operations["collection"]["banks"]:
        assert isinstance(bank["in_scope"], bool)
    if operations["collection"]["pages"]:
        assert "bank" in operations["collection"]["pages"][0]
        assert "language" in operations["collection"]["pages"][0]


def test_operations_rubric_payload_carries_the_sheet_and_the_scales(operations):
    rubric = operations["rubric"]
    for key in ("raters", "features"):
        assert isinstance(rubric[key], list)
    # 13 rubric-scored features in the frozen dictionary.
    assert len(rubric["features"]) == len(rubric_features())
    assert all("definition" in f for f in rubric["features"])


def test_operations_rubric_payload_states_that_nothing_measures_reliability(operations):
    """One judged sheet. An empty agreement table would read as
    "measured, came back blank"; the payload has to say it was never measured."""
    rubric = operations["rubric"]
    assert "agreement" not in rubric and "kappa" not in rubric
    assert "no reliability measure" in rubric["reliability"].lower()
    assert "single-judge bias" in rubric["reliability"].lower()


def test_a_refused_region_call_keeps_the_earlier_reading(tmp_path):
    """Google Trends rate-limits after a few calls; a None must not erase a good value."""
    spec = importlib.util.spec_from_file_location(
        "geo_script", Path(__file__).resolve().parents[1] / "scripts" / "geo_trends.py")
    geo_script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(geo_script)

    out = tmp_path / "geo.json"
    out.write_text('{"ing": {"Wallonie": 98}, "kbc": {"Wallonie": 11}}', encoding="utf-8")
    fresh = {"ing": None, "kbc": {"Wallonie": 20}, "n26": None}
    assert geo_script.merge_with_earlier(fresh, out) == {
        "ing": {"Wallonie": 98}, "kbc": {"Wallonie": 20}, "n26": None}
    assert geo_script.merge_with_earlier(fresh, tmp_path / "none.json") == fresh
    out.write_text('{"ing": {"Wal', encoding="utf-8")
    assert geo_script.merge_with_earlier(fresh, out) == fresh
    assert not out.exists()
    assert (tmp_path / "geo.json.damaged").read_text(encoding="utf-8") == '{"ing": {"Wal'


def test_a_damaged_optional_file_is_left_out_of_the_export(tmp_path):
    damaged = tmp_path / "reputation.json"
    damaged.write_text('{"available": true, "ba', encoding="utf-8")
    assert export_web_report.read_optional_json(damaged) is None
    assert export_web_report.read_optional_json(tmp_path / "absent.json") is None


def test_an_unreadable_optional_file_is_left_out_of_the_export(tmp_path, monkeypatch):
    locked = tmp_path / "reputation.json"
    locked.write_text("{}", encoding="utf-8")

    def refuse(*_, **__):
        raise PermissionError("locked")

    monkeypatch.setattr(Path, "read_text", refuse)
    assert export_web_report.read_optional_json(locked) is None


def test_the_report_names_a_screenshot_of_the_pages_behind_each_profile(report):
    for bank in report["banks"]:
        assert bank["capture"].startswith(f"data/raw/{bank['key']}/term_account_")
    rows = pd.DataFrame({"screenshot_path": [None, "data\\raw\\ing\\b.png"]})
    assert export_web_report.capture_path(rows) == "data/raw/ing/b.png"
    assert export_web_report.capture_path(rows.head(1)) is None
