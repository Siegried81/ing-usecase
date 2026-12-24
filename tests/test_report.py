"""Tests for the generated chart companion.

The point of generating this file rather than writing it is that the prose
cannot drift away from the figures. These tests check that it doesn't.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from comparator.analysis import (  # noqa: E402
    category_comparison,
    check_deck_claims,
    cluster_banks,
    ing_vs_peers,
    positioning_axis,
    similarity_matrix,
)
from comparator.dictionary import load_dictionary  # noqa: E402
from comparator.fixtures import build_fixture  # noqa: E402
from comparator.report import build_chart_report  # noqa: E402


@pytest.fixture(scope="module")
def fd():
    return load_dictionary()


@pytest.fixture(scope="module")
def df(fd):
    return build_fixture(fd)


@pytest.fixture(scope="module")
def report(df, fd):
    categories = df.drop_duplicates("bank").set_index("bank")["bank_category"]
    return build_chart_report(
        positioning=positioning_axis(df, fd),
        categories=categories,
        deviations=ing_vs_peers(df, fd),
        comparison=category_comparison(df, fd),
        distances=similarity_matrix(df, fd),
        clusters=cluster_banks(df, fd),
        claims=check_deck_claims(df, fd),
        dataset_path="data/fixtures/synthetic_sample.csv",
        n_pages=len(df),
        n_banks=int(df["bank"].nunique()),
        synthetic=True,
    )


def test_every_chart_is_embedded(report):
    for image in ("01_positioning.png", "02_ing_vs_peers.png",
                  "03_category_separation.png", "04_similarity.png"):
        assert f"]({image})" in report, f"{image} is not referenced"


def test_image_paths_are_relative_to_the_outputs_folder(report):
    """The md sits next to the PNGs, so an absolute or nested path would break it."""
    assert "](outputs/" not in report
    assert "](/" not in report


def test_each_chart_says_what_it_measures_and_what_it_cannot(report):
    assert report.count("**What it measures.**") == 4
    assert report.count("**What it cannot tell you.**") == 4


def test_synthetic_data_is_flagged_loudly(report):
    assert "not findings" in report.lower()


def test_no_synthetic_warning_when_data_is_real(df, fd):
    categories = df.drop_duplicates("bank").set_index("bank")["bank_category"]
    text = build_chart_report(
        positioning=positioning_axis(df, fd), categories=categories,
        deviations=ing_vs_peers(df, fd), comparison=category_comparison(df, fd),
        distances=similarity_matrix(df, fd), clusters=cluster_banks(df, fd),
        synthetic=False,
    )
    assert "These numbers are not findings" not in text


def test_peer_and_group_counts_are_derived_not_hardcoded(df, fd):
    """A hardcoded count is exactly the drift this file exists to prevent."""
    subset = df[df["bank"].isin(["ing", "kbc", "revolut", "n26"])]
    categories = subset.drop_duplicates("bank").set_index("bank")["bank_category"]
    text = build_chart_report(
        positioning=positioning_axis(subset, fd), categories=categories,
        deviations=ing_vs_peers(subset, fd), comparison=category_comparison(subset, fd),
        distances=similarity_matrix(subset, fd), clusters=cluster_banks(subset, fd),
        n_pages=len(subset), n_banks=4, synthetic=True,
    )
    assert "With 3 peers" in text
    # Cohen's d averages pages, so the groups are counted in pages.
    pages = subset["bank_category"].value_counts()
    assert f"With {pages['traditional']} page(s) on one side and {pages['challenger']} on the other" in text


def test_the_focus_bank_position_matches_the_computed_one(df, fd, report):
    expected = positioning_axis(df, fd).focus_score
    assert f"**{expected:.2f}**" in report


def test_claims_appendix_warns_about_circularity_on_fixture_data(report):
    assert "Circular on fixture data" in report


def test_no_significance_language_anywhere(report):
    """The project never claims significance - the companion must not either."""
    for banned in ("p-value of", "statistically significant", "p <"):
        assert banned not in report.lower()


def test_positioning_chart_says_so_when_the_focus_bank_is_absent(df, fd, tmp_path, monkeypatch):
    """The PNG is what ends up in a deck. A chart titled 'Where does ING sit?'
    with no ING on it reads as a finding."""
    from comparator import charts

    titles = []
    real_title = charts._title

    def recording_title(ax, title, *args, **kwargs):
        titles.append(title)
        return real_title(ax, title, *args, **kwargs)

    monkeypatch.setattr(charts, "_title", recording_title)

    without = df[df["bank"] != "ing"]
    categories = without.drop_duplicates("bank").set_index("bank")["bank_category"]
    pos = positioning_axis(without, fd, focus="ing")
    path = charts.positioning_chart(pos, categories, tmp_path / "p.png")
    assert path.exists()
    assert pos.has_focus is False
    assert titles == ["The market, without ING"]


def test_limitations_report_the_rows_that_were_excluded(fd):
    """Passing the already-filtered frame made D-09 stop mentioning
    the excluded banks - the limitation vanished because we had acted on it."""
    from comparator.fixtures import build_fixture
    from comparator.limitations import assess, render

    data = build_fixture(fd)
    data["capture_quality"] = "ok"
    data.loc[data["bank"] == "bnp_paribas_fortis", "capture_quality"] = "unusable"
    data.loc[data["bank"] == "bnp_paribas_fortis", "capture_quality_note"] = "HTTP 503"

    text = render(assess(data, fd))
    assert "bnp_paribas_fortis" in text
    assert "503" in text


# Pins the note's wording to what comparable_features() really does: it
# EXCLUDES within_language features across languages, it does not substitute
# their banded versions. "Only the banded versions travel" is the false claim
# this guards against drifting back to.
def test_mixed_language_note_matches_what_the_pipeline_actually_does(fd):
    from comparator.fixtures import build_fixture
    from comparator.limitations import assess, render

    data = build_fixture(fd)
    half = data.index[: len(data) // 2]
    data.loc[half, "language"] = "fr"
    data.loc[data.index.difference(half), "language"] = "nl"

    text = render(assess(data, fd))
    assert "banded versions travel" not in text
    assert "excluded from every" in text
    assert "word_count" in text


# A comparison already restricted to one family holds the product constant. Calling
# it "confounded by product" contradicts the report, and the recommendation model
# repeated the sentence in the summary it wrote.
def test_the_product_family_note_follows_the_comparison(fd):
    from comparator.analysis import scope_to_family
    from comparator.fixtures import build_fixture
    from comparator.limitations import assess, render

    data = build_fixture(fd)
    data["product_family"] = "current_account_pack"
    data.loc[data.index[::2], "product_family"] = "mortgage"
    pooled = render(assess(data, fd))
    assert "confounded by product" in pooled

    _, scope = scope_to_family(data, "current_account_pack")
    scoped = render(assess(data, fd, scope=scope))
    assert "confounded by product" not in scoped
    assert "**one product family**, `current_account_pack`" in scoped
    assert "mortgage" in scoped


# run_collection keeps the last good row of a page that failed, so one partial
# rerun mixes capture dates and silently drops within_capture_window features
# for every bank. The note must say which pages are older and what is dropped.
def test_mixed_capture_dates_name_the_older_pages_and_the_dropped_features(fd):
    from comparator.analysis import capture_window_excluded_features
    from comparator.fixtures import build_fixture
    from comparator.limitations import assess, render

    data = build_fixture(fd)
    data["captured_at"] = "2026-12-11T10:00:00+00:00"
    old = data.index[0]
    data.loc[old, "captured_at"] = "2026-09-21T10:00:00+00:00"

    text = render(assess(data, fd))
    excluded = capture_window_excluded_features(fd, data)
    assert excluded
    assert "2 capture dates" in text
    assert str(data.loc[old, "page_id"]) in text
    assert all(name in text for name in excluded)


def test_an_unreadable_capture_date_does_not_break_the_mixed_dates_note(fd):
    from comparator.fixtures import build_fixture
    from comparator.limitations import assess, render

    data = build_fixture(fd)
    data["captured_at"] = "2026-12-11T10:00:00+00:00"
    data.loc[data.index[0], "captured_at"] = "2026-09-21T10:00:00+00:00"
    data.loc[data.index[1], "captured_at"] = "not a date"

    text = render(assess(data, fd))
    assert "2 capture dates" in text
    assert "(2026-12-11)" in text


# "the two groups do not overlap" was printed whatever the gap.
def test_overlapping_groups_are_never_described_as_separated():
    import pandas as pd

    from comparator.analysis import Positioning
    from comparator.report import _positioning_section

    scores = pd.Series({"kbc": 0.1, "ing": 0.7, "revolut": 0.4, "n26": 1.0})
    categories = pd.Series({"kbc": "traditional", "ing": "traditional",
                            "revolut": "challenger", "n26": "challenger"})
    text = "\n".join(_positioning_section(Positioning(scores, "ing", 10), categories))
    assert "do not overlap" not in text
    assert "groups overlap" in text
