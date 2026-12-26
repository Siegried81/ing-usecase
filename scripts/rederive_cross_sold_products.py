#!/usr/bin/env python3
"""Re-derive ONLY cross_sold_products, from the stored HTML snapshots.

cross_sold_products could name a product_family and nothing else, and the
taxonomy was the six banking families plus `other`. Insurance, credit cards and
partner perks are none of those, so every one of them collapsed into a single
`other` token counted once - which inverts the cross-sell score on exactly the
pages that cross-sell hardest. ING's pack pages name 8, 13 and 14 distinct
add-ons and scored 1/6, while pages naming 3 or 4 scored 2/6.

The dictionary now carries `insurance`, `credit_card` and `partner_perk`
(a pure addition, which the freeze rule allows), and the extraction prompt lists
them. This re-derives the column for rows collected before that.

ONE COLUMN, DELIBERATELY. The model call returns all 27 model_assisted fields,
and every other one is discarded. Six of them are quoted on presentation slides;
re-rolling those to fix an unrelated feature would trade a known problem for an
unknown one. `reextract_model_fields.py` is the script that rewrites them all,
and it is not this one.

WHY THIS NEEDS NO COMPLIANCE CHECK: same reasoning as rederive_scraper_fields.py
and fix_background_luminance.py - it re-reads a snapshot_html_path already on
disk, makes no fetch, so assert_can_fetch() does not apply.

    python3 scripts/rederive_cross_sold_products.py --dataset data/processed/campaigns.csv \
                                                    --dataset data/processed/campaigns_scored.csv
"""

from __future__ import annotations

import argparse
from pathlib import Path

import _bootstrap  # noqa: F401
import pandas as pd

from comparator.collection.llm_extractor import (
    PROMPT_VERSION,
    extract_model_assisted_with_provenance,
)
from comparator.collection.scraper import extract
from comparator.schema import format_list

COLUMN = "cross_sold_products"


def rederive(df: pd.DataFrame, path: Path) -> pd.DataFrame:
    """Re-derive COLUMN wherever the HTML snapshot is on disk.

    Rows whose snapshot is missing, unreadable, or whose model call fails are
    passed through unchanged - never blanks a value it could not re-measure. So
    are rows another model answered for this time: the row's extraction_model
    covers all its labels, so mixing judges inside a row would go unrecorded.
    A changed prompt is what this script is for, so it does not skip the row: it
    blanks prompt_version, which no longer describes every label.
    """
    for i, row in df.iterrows():
        html_path = row.get("snapshot_html_path")
        if not isinstance(html_path, str) or not Path(html_path).is_file():
            print(f"  skip {row.get('page_id')}: no snapshot on disk ({html_path})")
            continue

        try:
            html = Path(html_path).read_text(encoding="utf-8", errors="ignore")
            # Same inputs the capture gave the model: extract() drops
            # script/style and flattens shadow roots before taking the text.
            features = extract(html, language=str(row.get("language", "fr")),
                               page_url=str(row.get("url", "")))
            fields, model = extract_model_assisted_with_provenance(
                page_text=features["_page_text"],
                image_count=features["image_count"],
                has_animation=features["has_animation"],
                product_family=str(row.get("product_family", "")),
            )
        except Exception as exc:  # noqa: BLE001 - one bad page must not stop the run
            print(f"  skip {row.get('page_id')}: {type(exc).__name__} {exc}")
            continue

        if model != row.get("extraction_model"):
            print(f"  skip {row.get('page_id')}: labelled by {row.get('extraction_model')}, {model} answered")
            continue

        new = format_list(sorted(set(fields.cross_sold_products)))
        before = row.get(COLUMN)
        before_s = "" if pd.isna(before) else str(before)
        if new != before_s:
            print(f"  {row.get('page_id')}: {before_s or '(vide)'} -> {new or '(vide)'}")
            df.at[i, COLUMN] = new
            if "prompt_version" in df.columns and row["prompt_version"] != PROMPT_VERSION:
                df.at[i, "prompt_version"] = None

    print(f"wrote {len(df)} row(s) -> {path}\n")
    return df


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", action="append", required=True, type=Path)
    args = parser.parse_args()

    for path in args.dataset:
        if not path.is_file():
            print(f"skipping {path}: not found")
            continue
        print(f"{path}")
        df = pd.read_csv(path)
        if COLUMN not in df.columns:
            print(f"  skipping: no {COLUMN} column\n")
            continue
        rederive(df, path).to_csv(path, index=False)


if __name__ == "__main__":
    main()
