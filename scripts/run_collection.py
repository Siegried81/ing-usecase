#!/usr/bin/env python3
"""Collect real campaign pages into a dataset row per the feature dictionary.

Fixed sequential chain per page - compliance check ->
scrape -> visual features -> LLM-assisted features -> assemble -> validate ->
write. One bank failing (blocked by robots.txt, network error, bad LLM
response) is logged and skipped, never stops the rest of the run - same
reasoning as the plan's "chain, not agent" section: predictable steps,
partial failure shouldn't cost the whole batch the night before a deadline.

The new rows are merged into --out on url: a page collected in this run
replaces its earlier row, and a page that failed (or was not in this run's
targets) keeps the row an earlier run wrote. A capture weaker than the earlier
one (see downgrade_reason) counts as failed and leaves that row's snapshot
files alone. A url already in --out keeps
its page_id, so reordering the targets file never moves an id, a snapshot
file or a human score onto another page. --out is read before any page
is scraped, so an unreadable file stops the run before the work, not after.
The file is written after every accepted page, so a run that stops half way
keeps its finished pages and no row points to another run's snapshot. It goes to
a temporary path and is then renamed, so a crash mid-write never leaves a
truncated dataset.

Usage:
    python3 scripts/run_collection.py --config scripts/collection_targets.yaml

The targets file lists (bank, bank_category, product_family, page_role, url,
language) rows - see the example created alongside this script. This script
does NOT decide which banks/pages to collect; that list is a team decision
(PRD FR-01, "justify your scope"), not something to hardcode here.
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import _bootstrap  # noqa: F401
import yaml
from dotenv import load_dotenv

# Load environment variables via python-dotenv.
load_dotenv()

from comparator.collection.compliance import ScrapingNotAllowed

# BNP Paribas Fortis - diagnosed, not worked around.
#   robots.txt           200, and no Disallow covers the target path
#   robots.txt itself    200 (static file, different edge config)
#   every other path     503 from server: AkamaiNetStorage, including / and
#                        /sitemap.xml - so the sitemap route (LC-02) is shut too
#   our honest UA        503
#   a browser UA         503, byte-identical (9875 bytes)
#
# Not user-agent-based bot detection: swapping to a browser UA changes nothing.
# Whatever the edge is refusing, it is not the string we send. That leaves
# rotating IPs or residential proxies as the only things that might work, and
# those are exactly what LC-04 forbids ("no bot-detection evasion"). We hold a
# robots.txt allow for this path; we do not hold permission to get past an edge
# that is declining us.
#
# So: no workaround. Retry-with-backoff (collection/render.py) recovers a
# genuinely transient 503 on any site, and BNP re-attempts on every run. If it
# stays down, the honest deliverable is a named gap in D-09, not a bank
# characterised from a maintenance page.
from comparator.collection.llm_extractor import (
    LLMExtractionError,
    extract_model_assisted_with_provenance,
)
from comparator.collection.quality import assess_capture
from comparator.collection.scraper import scrape
from comparator.collection.visual_features import (
    extract_colours,
    extract_colours_from_image,
)
from comparator.dictionary import load_dictionary
from comparator.schema import validate, write_dataset

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def page_id_for(target: dict, page_index: int) -> str:
    """The dictionary's page_id format: {bank}_{product_family}_{language}_{nn}."""
    return f"{target['bank']}_{target['product_family']}_{target['language']}_{page_index:02d}"


def page_indexes(targets: list[dict], old) -> list[int]:
    """The nn of each target: the one --out already gives its url, else the bank's next free one.

    nn also names the snapshot files and is how the rubric sheet finds a page,
    so it must follow the url. Counting in target order instead let a reorder
    write one page's snapshot over another's and move human scores with it. A
    number is never reused, even when its page has left the targets, and a
    url listed twice gets a second number rather than sharing the first.
    """
    known: dict[str, int] = {}
    top: dict[str, int] = {}
    if old is not None:
        for url, bank, page_id in zip(old["url"], old["bank"], old["page_id"]):
            tail = str(page_id).rsplit("_", 1)[-1]
            if tail.isdigit():
                known[url] = int(tail)
                top[bank] = max(top.get(bank, 0), int(tail))
    indexes, used = [], set()
    for target in targets:
        nn = known.get(target["url"])
        if (nn is None or page_id_for(target, nn) in used
                or not old["page_id"].eq(page_id_for(target, nn)).any()):
            top[target["bank"]] = nn = top.get(target["bank"], 0) + 1
        used.add(page_id_for(target, nn))
        indexes.append(nn)
    return indexes


DEFAULT_OUT = Path("data/processed/campaigns.csv")


def default_raw_dir(out: Path) -> Path:
    """Snapshots of a side dataset get their own folder: page numbers restart there."""
    raw = Path("data/raw")
    return raw if out.resolve() == DEFAULT_OUT.resolve() else raw / out.stem


VERDICT_RANK = {"unusable": 0, "suspect": 1, "ok": 2}


def downgrade_reason(row: dict, earlier: dict | None) -> str | None:
    """Why this capture must not replace the earlier row, or None when it may.

    An error page, a refused model key and a missing browser each still give a
    row, only a poorer one, and the merge would trade a complete row for it.
    An earlier row with no verdict predates the quality check and counts as ok.
    """
    if earlier is None:
        return None
    new_rank = VERDICT_RANK[row["capture_quality"]]
    old_rank = VERDICT_RANK.get(earlier.get("capture_quality"), VERDICT_RANK["ok"])
    if new_rank != old_rank:
        return f"this capture is {row['capture_quality']}" if new_rank < old_rank else None
    if row["extraction_model"] is None and isinstance(earlier.get("extraction_model"), str):
        return "no model labelled this capture"
    if (row["collection_method"] == "static_fetch"
            and str(earlier.get("collection_method")).endswith(("_render", "manual_capture"))):
        return "this capture was not rendered in a browser"
    return None


def collect_one(
    target: dict, page_index: int, *, method: str = "auto", raw_dir: Path = Path("data/raw"),
    earlier: dict | None = None,
) -> dict | None:
    """One page's row, or None when it failed and any earlier row must stand.

    `earlier` is the page's row in --out, if any. The new files wait under a
    `.new` name until the capture is judged, because a kept row points to the
    snapshot files on disk.
    """
    bank, product_family, language = target["bank"], target["product_family"], target["language"]
    page_id = page_id_for(target, page_index)

    # The snapshot IS the reproducibility guarantee (DR-03, DR-06) -
    # feature extraction has to be re-runnable without re-fetching anyone's site.
    # snapshot_html_path is core, required and not nullable, so a row without it
    # fails validation anyway.
    bank_dir = raw_dir / bank
    html_path = bank_dir / f"{product_family}_{language}_{page_index:02d}.html"
    shot_path = bank_dir / f"{product_family}_{language}_{page_index:02d}.png"
    new_html = html_path.with_suffix(".new.html")
    new_shot = shot_path.with_suffix(".new.png")
    new_shot.unlink(missing_ok=True)

    try:
        try:
            scraped = scrape(target["url"], language=language, method=method,
                             wait_until=target.get("wait_until", "networkidle"),
                             timeout_ms=target.get("timeout_ms"),
                             screenshot_path=new_shot)
        except ScrapingNotAllowed as exc:
            logger.warning("skipping %s: %s", page_id, exc)
            return None
        except Exception as exc:  # noqa: BLE001 - network/parsing failures shouldn't kill the run
            logger.error("scrape failed for %s: %s", page_id, exc)
            return None

        bank_dir.mkdir(parents=True, exist_ok=True)
        new_html.write_text(scraped["_html"], encoding="utf-8")

        # Measure colour on the RENDERED PAGE when we have one. The
        # dictionary defines these features on source: screenshot, and measuring the
        # hero photo instead gave brand_colour_share = 0.0 for KBC and Revolut and
        # null for Belfius - their brand colour is in buttons and headers, not in the
        # lifestyle photo. The hero image stays the fallback for a static fetch.
        colours = None
        shot = scraped.get("_screenshot")
        if shot:
            try:
                from io import BytesIO

                from PIL import Image

                # Measure background_luminance on the first screen (the capture
                # viewport), not the whole page strip - see
                # visual_features.extract_colours_from_image().
                from comparator.collection.render import VIEWPORT_HEIGHT

                colours = extract_colours_from_image(
                    Image.open(BytesIO(shot)), bank=bank, first_screen_px=VIEWPORT_HEIGHT
                )
            except Exception as exc:  # noqa: BLE001 - best-effort, never fatal
                logger.warning("screenshot colour extraction failed for %s: %s", page_id, exc)
        if not colours or colours.get("brand_colour_share") is None:
            colours = extract_colours(scraped.get("_hero_image_url"), bank=bank)

        try:
            model_fields, extraction_model = extract_model_assisted_with_provenance(
                scraped["_page_text"],
                image_count=scraped["image_count"],
                has_animation=scraped["has_animation"],
                product_family=product_family,
            )
        except LLMExtractionError as exc:
            logger.error("model-assisted extraction failed for %s: %s (row kept, those fields null)", page_id, exc)
            model_fields, extraction_model = None, None

        row = {
            "page_id": page_id,
            "bank": bank,
            "bank_category": target["bank_category"],
            "product_family": product_family,
            "page_role": target.get("page_role", "campaign_landing"),
            "url": target["url"],
            "language": language,
            "collection_method": scraped["collection_method"],
            "robots_allowed": scraped["robots_allowed"],
            "captured_at": scraped["captured_at"],
            "snapshot_html_path": str(html_path),
            "screenshot_path": str(shot_path) if new_shot.exists() else None,
            "data_source": "real",
            "extraction_model": extraction_model,
            **{k: v for k, v in scraped.items() if not k.startswith("_")},
            **colours,
        }
        if model_fields:
            row.update(model_fields.model_dump())

        # Judge the capture before it becomes a row. Two of the first
        # six real pages were an empty shell and a maintenance notice; both passed
        # every other check because their numbers were in range.
        quality = assess_capture(row, scraped.get("_page_text", ""))
        row["capture_quality"] = quality.verdict
        row["capture_quality_note"] = quality.note()
        if quality.verdict != "ok":
            logger.warning("%s capture is %s: %s", page_id, quality.verdict, quality.note())
        reason = downgrade_reason(row, earlier)
        if reason:
            logger.warning("%s: %s, the earlier row and its snapshot are kept", page_id, reason)
            return None
        new_html.replace(html_path)
        if new_shot.exists():
            new_shot.replace(shot_path)
        return row
    finally:
        # Already renamed when the capture was accepted. Otherwise nothing may stay:
        # the dashboard shows the first .png of the folder.
        new_html.unlink(missing_ok=True)
        new_shot.unlink(missing_ok=True)


def read_existing(out: Path, fd):
    """The rows already in --out, or None when there is no such file.

    Called before scraping: an empty, truncated or url-less file read only at
    the end cost the whole batch. Here it stops the run first, untouched.
    """
    from comparator.schema import read_dataset

    if not out.is_file():
        return None
    try:
        old, _ = read_dataset(out, fd, strict=False)
    except Exception as exc:  # noqa: BLE001 - any unreadable file must stop the run
        logger.error("cannot read %s (%s): move it aside or fix it, nothing was scraped", out, exc)
        sys.exit(1)
    missing = {"page_id", "bank", "url"} - set(old.columns)
    if missing:
        logger.error("%s has no %s column: move it aside or fix it, nothing was scraped",
                     out, ", ".join(sorted(missing)))
        sys.exit(1)
    return old


def merge_with_existing(df, old):
    """Earlier rows whose url was not collected again, then this run's rows.

    Keyed on url. page_indexes() already gave a recollected url its old
    page_id, so a replaced row and its replacement share an id and no kept row
    can share one with this run.
    """
    import pandas as pd

    if old is None:
        return df
    return pd.concat([old[~old["url"].isin(df["url"])], df], ignore_index=True)


def save(rows: list[dict], old, out: Path, fd):
    """Write this run's rows merged into --out, and return the merged dataset."""
    import pandas as pd

    df = merge_with_existing(pd.DataFrame(rows), old)
    write_dataset(df, out.with_name(out.name + ".tmp"), fd).replace(out)
    return df


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--method", default="auto", choices=["auto", "headless", "headful", "static"],
        help="auto: render if possible, else static (and say so). headless: require a "
             "browser. static: never launch one - leaves the five geometry features "
             "empty, which fails strict validation.",
    )
    parser.add_argument("--raw-dir", type=Path,
                        help="snapshot folder. Default: data/raw, or data/raw/<name of --out> for "
                             "any other dataset, so a trial run cannot replace the main snapshots")
    parser.add_argument("--config", required=True, help="YAML file listing pages to collect")
    parser.add_argument("--out", default=str(DEFAULT_OUT),
                        help="dataset to merge into; the default is the one the analysis reads")
    args = parser.parse_args()

    targets = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))["pages"]
    # Rows are merged on url, so a second copy of one could drop the good row of the first.
    urls = [target["url"] for target in targets]
    twice = sorted({url for url in urls if urls.count(url) > 1})
    if twice:
        logger.error("listed twice in %s, nothing was scraped: %s", args.config, ", ".join(twice))
        sys.exit(1)
    fd = load_dictionary()

    out = Path(args.out)
    raw_dir = args.raw_dir or default_raw_dir(out)
    old = read_existing(out, fd)

    earlier = {} if old is None else {row["url"]: row for row in old.to_dict("records")}
    rows = []
    for target, page_index in zip(targets, page_indexes(targets, old)):
        # a target may override the run-wide method: some hosts refuse headless
        # clients but serve a real browser (see the headful comment in scraper.py)
        row = collect_one(target, page_index,
                          method=target.get("method", args.method), raw_dir=raw_dir,
                          earlier=earlier.get(target["url"]))
        if row:
            rows.append(row)
            df = save(rows, old, out, fd)

    if not rows:
        logger.error("nothing collected - nothing written")
        sys.exit(1)

    kept = df["page_id"].iloc[: len(df) - len(rows)]
    if len(kept):
        logger.warning("%d row(s) kept from earlier runs, with their own captured_at: %s",
                       len(kept), ", ".join(kept))
    # Validate WITHOUT raising here - a static_fetch run is expected to be
    # missing the headless-render-only fields (page_height_px,
    # total_image_area_ratio, ...), so a strict core-tier validation fails by
    # design. Report it plainly instead of crashing, so the run shows exactly
    # what is still missing rather than a stack trace.
    report = validate(df, fd, tier="core")
    print(report.render())
    logger.info("wrote %d row(s) (%d from this run) -> %s", len(df), len(rows), out)
    if not report.ok:
        logger.warning(
            "dataset does NOT pass strict core validation yet - expected until headless "
            "rendering fills page_height_px/total_image_area_ratio/cta_contrast_ratio/"
            "above_fold_element_count (see collection/scraper.py docstring)."
        )


if __name__ == "__main__":
    main()
