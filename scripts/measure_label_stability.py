#!/usr/bin/env python3
"""How often does the labelling model change its answer on the same page?

Each page is labelled once in the dataset, so a difference between two banks can
be the model's own variation. This sends the same stored page several times and
counts, per field, the pages that did not get the same answer every time. It
writes no dataset: the result is quoted in limitations.py and docs/decisions.md.

Pages answered by more than one model are left out, because there the variation
would be between models. Reads snapshot_html_path, makes no fetch, so
assert_can_fetch() does not apply. Costs `--runs` model calls per page.

    python3 scripts/measure_label_stability.py --dataset data/processed/campaigns_scored.csv \
        --product-family current_account_pack
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import _bootstrap  # noqa: F401
import pandas as pd

from comparator.collection.llm_extractor import (
    LLMExtractionError,
    extract_model_assisted_with_provenance,
)
from comparator.collection.scraper import extract


def unstable_fields(answers: list[dict]) -> set[str]:
    """Fields that did not get the same answer in every run. A list is compared as a set."""
    def key(value):
        return frozenset(value) if isinstance(value, list) else value

    return {name for name in answers[0] if len({key(a[name]) for a in answers}) > 1}


def label(row: dict) -> tuple[dict, str] | None:
    """One labelling call on a stored page, with the inputs the capture gave the model."""
    html = Path(row["snapshot_html_path"]).read_text(encoding="utf-8", errors="replace")
    page = extract(html, language=row["language"], page_url=row["url"])
    try:
        fields, model = extract_model_assisted_with_provenance(
            page["_page_text"], image_count=page["image_count"],
            has_animation=page["has_animation"], product_family=row["product_family"],
        )
    except LLMExtractionError as exc:
        print(f"  {row['page_id']}: {exc}")
        return None
    return fields.model_dump(), model


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--product-family", default=None)
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()

    df = pd.read_csv(args.dataset)
    if args.product_family:
        df = df[df["product_family"] == args.product_family]
    rows = [r for r in df.to_dict("records") if Path(str(r["snapshot_html_path"])).is_file()]
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(label, [r for r in rows for _ in range(args.runs)]))

    counts: dict[str, int] = {}
    measured, models = 0, set()
    for i, row in enumerate(rows):
        runs = results[i * args.runs: (i + 1) * args.runs]
        if None in runs or len({model for _, model in runs}) > 1:
            print(f"  left out {row['page_id']}: a call failed or another model answered")
            continue
        measured += 1
        models.add(runs[0][1])
        for name in unstable_fields([fields for fields, _ in runs]):
            counts[name] = counts.get(name, 0) + 1

    print(f"{measured} page(s), {args.runs} runs each, {', '.join(sorted(models)) or 'no model'}")
    for name, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"  {name:<40} {n}/{measured} page(s) changed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
