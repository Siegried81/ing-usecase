"""run_collection merges into --out on url instead of overwriting it."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("run_collection", ROOT / "scripts" / "run_collection.py")
run_collection = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_collection)

from comparator.dictionary import load_dictionary  # noqa: E402
from comparator.schema import write_dataset  # noqa: E402


def _old(tmp_path, rows):
    fd = load_dictionary()
    out = tmp_path / "real.csv"
    write_dataset(pd.DataFrame(rows), out, fd)
    return run_collection.read_existing(out, fd)


def test_new_rows_replace_same_url_and_failed_pages_keep_old_row(tmp_path):
    old = _old(tmp_path, [
        {"page_id": "kbc_old", "bank": "kbc", "url": "https://kbc.be/a"},
        {"page_id": "bnp_old", "bank": "bnp", "url": "https://bnp.be/a"},
    ])
    new = pd.DataFrame([{"page_id": "kbc_old", "bank": "kbc", "url": "https://kbc.be/a"}])
    merged = run_collection.merge_with_existing(new, old)
    assert sorted(merged["page_id"]) == ["bnp_old", "kbc_old"]
    assert len(merged) == 2


def test_no_existing_file_returns_this_run_only(tmp_path):
    new = pd.DataFrame([{"page_id": "x", "url": "https://x.be"}])
    old = run_collection.read_existing(tmp_path / "missing.csv", load_dictionary())
    assert old is None
    assert run_collection.merge_with_existing(new, old) is new


def _target(url, bank="kbc", family="savings_account", language="fr"):
    return {"bank": bank, "product_family": family, "language": language, "url": url}


def test_first_run_numbers_each_bank_in_target_order():
    targets = [_target("https://kbc.be/a"), _target("https://bnp.be/a", bank="bnp"),
               _target("https://kbc.be/b")]
    assert run_collection.page_indexes(targets, None) == [1, 1, 2]


def test_a_reordered_targets_file_keeps_every_known_page_on_its_number(tmp_path):
    # Numbers come from --out, not from the order of the targets: a reorder or a
    # failed page can no longer hand one page's id, snapshot files or human
    # scores to another.
    old = _old(tmp_path, [
        {"page_id": "kbc_savings_account_fr_01", "bank": "kbc", "url": "https://kbc.be/a"},
        {"page_id": "kbc_savings_account_fr_02", "bank": "kbc", "url": "https://kbc.be/b"},
    ])
    targets = [_target("https://kbc.be/new"), _target("https://kbc.be/b"), _target("https://kbc.be/a")]
    assert run_collection.page_indexes(targets, old) == [3, 2, 1]


def test_a_known_url_moved_to_another_family_gets_a_fresh_number(tmp_path):
    old = _old(tmp_path, [
        {"page_id": "kbc_savings_account_fr_01", "bank": "kbc", "url": "https://kbc.be/a"},
    ])
    targets = [_target("https://kbc.be/a", family="current_account_pack")]
    assert run_collection.page_indexes(targets, old) == [2]


def test_a_url_listed_twice_gets_two_ids(tmp_path):
    old = _old(tmp_path, [{"page_id": "kbc_savings_account_fr_01", "bank": "kbc", "url": "https://a"}])
    targets = [_target("https://a"), _target("https://a")]
    assert run_collection.page_indexes(targets, old) == [1, 2]
    assert run_collection.page_indexes(targets, None) == [1, 2]


@pytest.mark.parametrize("content", ["", "page_id,bank\nkbc_01,kbc\n"])
def test_an_unreadable_out_file_stops_the_run_before_scraping(tmp_path, content):
    out = tmp_path / "real.csv"
    out.write_text(content, encoding="utf-8")
    with pytest.raises(SystemExit):
        run_collection.read_existing(out, load_dictionary())
    assert out.read_text(encoding="utf-8") == content


GOOD = {"capture_quality": "ok", "collection_method": "headless_render", "extraction_model": None}
OK_TEXT = "Ouvrez votre compte en ligne. " * 100


def _collect(monkeypatch, tmp_path, *, status, text, earlier=None, shot=b"new", labels=None):
    """collect_one on a fake scrape: no network, no browser, no model."""
    def fake_scrape(url, *, screenshot_path, **_):
        if shot:
            screenshot_path.parent.mkdir(parents=True, exist_ok=True)
            screenshot_path.write_bytes(shot)
        return {"_html": "<p>new</p>", "_page_text": text, "http_status": status,
                "word_count": len(text.split()), "image_count": 3, "has_animation": False,
                "collection_method": "headless_render", "robots_allowed": True,
                "captured_at": "2026-12-25T10:00:00+00:00"}

    def model(*_, **__):
        if labels is None:
            raise run_collection.LLMExtractionError("off")
        return labels, "deepseek/m"

    monkeypatch.setattr(run_collection, "scrape", fake_scrape)
    monkeypatch.setattr(run_collection, "extract_colours", lambda *_, **__: {})
    monkeypatch.setattr(run_collection, "extract_model_assisted_with_provenance", model)
    target = _target("https://kbc.be/a") | {"bank_category": "traditional"}
    return run_collection.collect_one(target, 1, raw_dir=tmp_path, earlier=earlier)


def _earlier_files(tmp_path):
    html = tmp_path / "kbc" / "savings_account_fr_01.html"
    html.parent.mkdir()
    html.write_text("old", encoding="utf-8")
    html.with_suffix(".png").write_bytes(b"old")
    return html


def test_a_row_records_its_prompt_only_when_a_model_labelled_it(monkeypatch, tmp_path):
    labels = SimpleNamespace(model_dump=lambda: {"is_bundled_offer": True})
    row = _collect(monkeypatch, tmp_path, status=200, text=OK_TEXT, labels=labels)
    assert row["prompt_version"] == run_collection.PROMPT_VERSION
    assert _collect(monkeypatch, tmp_path, status=200, text=OK_TEXT)["prompt_version"] is None


def test_an_error_page_does_not_replace_a_usable_capture(monkeypatch, tmp_path):
    html = _earlier_files(tmp_path)
    row = _collect(monkeypatch, tmp_path, status=503, text="Maintenance", earlier=GOOD)
    assert row is None
    assert html.read_text(encoding="utf-8") == "old"
    assert html.with_suffix(".png").read_bytes() == b"old"
    assert len(list(html.parent.iterdir())) == 2, "the refused capture leaves no file"


def test_an_error_page_is_still_recorded_when_nothing_better_exists(monkeypatch, tmp_path):
    row = _collect(monkeypatch, tmp_path, status=503, text="Maintenance")
    assert row["capture_quality"] == "unusable"
    assert Path(row["snapshot_html_path"]).read_text(encoding="utf-8") == "<p>new</p>"


def test_a_good_capture_leaves_the_earlier_files_alone(monkeypatch, tmp_path):
    html = _earlier_files(tmp_path)
    row = _collect(monkeypatch, tmp_path, status=200, text=OK_TEXT, earlier=GOOD)
    assert row["capture_quality"] != "unusable"
    assert Path(row["snapshot_html_path"]).read_text(encoding="utf-8") == "<p>new</p>"
    assert Path(row["screenshot_path"]).read_bytes() == b"new"
    assert html.read_text(encoding="utf-8") == "old"
    assert html.with_suffix(".png").read_bytes() == b"old"


def test_a_capture_without_screenshot_does_not_claim_the_earlier_one(monkeypatch, tmp_path):
    _earlier_files(tmp_path)
    row = _collect(monkeypatch, tmp_path, status=200, text=OK_TEXT, earlier=GOOD, shot=None)
    assert row["screenshot_path"] is None


@pytest.mark.parametrize("new, earlier, kept", [
    ({}, None, False),
    ({}, {}, False),
    ({"capture_quality": "suspect"}, {}, True),
    ({"capture_quality": "suspect"}, {"capture_quality": "unusable"}, False),
    ({"capture_quality": "unusable"}, {"capture_quality": float("nan")}, True),
    ({"extraction_model": None}, {}, True),
    ({"extraction_model": None}, {"extraction_model": float("nan")}, False),
    ({"extraction_model": None}, {"capture_quality": "suspect"}, False),
    ({"collection_method": "static_fetch"}, {}, True),
    ({"collection_method": "static_fetch"}, {"collection_method": "manual_capture"}, True),
    ({"collection_method": "static_fetch"}, {"collection_method": "static_fetch"}, False),
    ({"collection_method": "static_fetch"}, {"capture_quality": "unusable"}, False),
])
def test_only_a_weaker_capture_leaves_the_earlier_row(new, earlier, kept):
    full = {"capture_quality": "ok", "collection_method": "headless_render", "extraction_model": "m"}
    before = None if earlier is None else full | earlier
    assert bool(run_collection.downgrade_reason(full | new, before)) is kept


def test_a_side_dataset_gets_its_own_snapshot_folder():
    assert run_collection.default_raw_dir(run_collection.DEFAULT_OUT) == Path("data/raw")
    assert run_collection.default_raw_dir(Path("data/processed/trial.csv")) == Path("data/raw/trial")


def test_a_url_listed_twice_stops_the_run_before_scraping(monkeypatch, tmp_path):
    config = tmp_path / "targets.yaml"
    config.write_text("pages:\n" + "  - {url: 'https://kbc.be/a', bank: kbc}\n" * 2, encoding="utf-8")
    monkeypatch.setattr(run_collection, "collect_one", lambda *a, **k: pytest.fail("scraped"))
    monkeypatch.setattr(sys, "argv", ["run_collection.py", "--config", str(config),
                                      "--out", str(tmp_path / "out.csv")])
    with pytest.raises(SystemExit):
        run_collection.main()


def test_a_crash_after_the_scrape_leaves_no_temporary_file(monkeypatch, tmp_path):
    def crash(*_, **__):
        raise RuntimeError("boom")

    monkeypatch.setattr(run_collection, "assess_capture", crash)
    with pytest.raises(RuntimeError, match="boom"):
        _collect(monkeypatch, tmp_path, status=200, text=OK_TEXT)
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


def test_a_run_that_stops_half_way_keeps_its_finished_pages(monkeypatch, tmp_path):
    out, config = tmp_path / "out.csv", tmp_path / "targets.yaml"
    write_dataset(pd.DataFrame([{"page_id": "kbc_savings_account_fr_01", "bank": "kbc", "url": "https://kbc.be/a",
                                 "snapshot_html_path": "old.html"}]), out, load_dictionary())
    config.write_text("pages:\n" + "".join(
        f"  - {{url: 'https://kbc.be/{u}', bank: kbc, product_family: savings_account, language: fr}}\n"
        for u in "ab"), encoding="utf-8")

    def collect(target, page_index, **_):
        if target["url"].endswith("b"):
            raise KeyboardInterrupt
        return {"page_id": run_collection.page_id_for(target, page_index), "bank": "kbc",
                "url": target["url"], "snapshot_html_path": "new.html"}

    monkeypatch.setattr(run_collection, "collect_one", collect)
    monkeypatch.setattr(sys, "argv", ["run_collection.py", "--config", str(config), "--out", str(out)])
    with pytest.raises(KeyboardInterrupt):
        run_collection.main()
    assert pd.read_csv(out)["snapshot_html_path"].tolist() == ["new.html"]
