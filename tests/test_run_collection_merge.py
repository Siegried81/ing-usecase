"""run_collection merges into --out on url instead of overwriting it."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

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
