"""Shared logic for the brand-notoriety export (see export_brand_notoriety.py).

Produces a Markdown report (methodology, share of search, known events)
plus a CSV of the raw Trends time series and a CSV of the derived
brand_share_of_search table. Meant as the data handoff for a downstream
pipeline.
"""

import csv
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import (
    BANK_DISPLAY_LABELS, DB_PATH, GEO, KNOWN_EVENTS, PRODUCTS,
    SHARE_OF_SEARCH_REFERENCE_FICHE, TERM_DISPLAY_LABELS, TIMEFRAME,
)

EXPORT_DIR = os.path.dirname(os.path.abspath(__file__))
IN_SCOPE_FICHES = tuple(p["product_id"] for p in PRODUCTS)


def display_term(term):
    return TERM_DISPLAY_LABELS.get(term, term)


def display_bank(bank):
    return BANK_DISPLAY_LABELS.get(bank, bank)


def fetch_all(conn, query, params=()):
    cur = conn.execute(query, params)
    columns = [d[0] for d in cur.description]
    return columns, cur.fetchall()


def md_table(columns, rows):
    lines = ["| " + " | ".join(columns) + " |", "|" + "|".join(["---"] * len(columns)) + "|"]
    for row in rows:
        cells = ["" if v is None else str(v).replace("|", "-").replace("\n", " ") for v in row]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def export_trends_csv(conn, csv_path):
    placeholders = ",".join("?" * len(IN_SCOPE_FICHES))
    columns, rows = fetch_all(
        conn,
        "SELECT product_id, product_label, term, bank, language, date, value "
        f"FROM trends_data WHERE product_id IN ({placeholders}) "
        "ORDER BY product_id, bank, term, date",
        IN_SCOPE_FICHES,
    )
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(columns)
        writer.writerows(rows)
    return len(rows)


def export_share_csv(conn, csv_path):
    columns, rows = fetch_all(
        conn,
        "SELECT bank, date, source_fiche, raw_value, scale_factor, rescaled_value, share_pct "
        "FROM brand_share_of_search ORDER BY bank, date",
    )
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(columns)
        writer.writerows(rows)
    return len(rows)


def known_events_rows():
    events = sorted(KNOWN_EVENTS, key=lambda e: e["date"])
    return [(e["date"], display_bank(e["bank"]), e["label_en"]) for e in events]


def aggregate_share(conn):
    _, rows = fetch_all(conn, "SELECT bank, SUM(rescaled_value) FROM brand_share_of_search GROUP BY bank")
    totals = dict(rows)
    grand_total = sum(totals.values())
    if grand_total == 0:
        return []
    ordered = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)
    return [(display_bank(bank), f"{(total / grand_total) * 100:.1f}%") for bank, total in ordered]


def scale_factors(conn):
    _, rows = fetch_all(
        conn, "SELECT DISTINCT source_fiche, scale_factor FROM brand_share_of_search ORDER BY source_fiche"
    )
    return [(fiche, f"{factor:.4f}") for fiche, factor in rows]


def build_markdown(conn, trends_csv_filename, share_csv_filename, trends_row_count, share_row_count):
    _, trends_range = fetch_all(
        conn,
        "SELECT MIN(date), MAX(date) FROM trends_data WHERE product_id IN ({})".format(
            ",".join("?" * len(IN_SCOPE_FICHES))
        ),
        IN_SCOPE_FICHES,
    )
    min_date, max_date = trends_range[0]

    panel_banks = [
        display_bank(b) for b in BANK_DISPLAY_LABELS
        if any(t["bank"] == b for p in PRODUCTS for t in p["terms"])
    ]
    bank_names = ", ".join(panel_banks)
    bank_count = len(panel_banks)
    sheet_count = len(PRODUCTS)
    sheet_ids = ", ".join(f"`{p['product_id']}`" for p in PRODUCTS)
    topic_names = ", ".join(TERM_DISPLAY_LABELS.values())

    lines = []
    lines.append("# Brand notoriety export: ING and its competitors")
    lines.append("")
    lines.append(
        "Generated from `benchmark.db`; do not edit by hand. It compares how often people in "
        f"Belgium search for the name of each of the {bank_count} banks in the panel: {bank_names}."
    )
    lines.append("")

    lines.append("## Method")
    lines.append("")
    lines.append(f"- **Source:** Google Trends through `pytrends`, geo `{GEO}`, timeframe `{TIMEFRAME}`, one point per week.")
    lines.append(
        f"- **Chaining:** a request takes 5 terms at most, so the {bank_count} banks are spread over "
        f"{sheet_count} sheets ({sheet_ids}). `ING` and `KBC` are in all {sheet_count} and serve as "
        f"anchors. Each sheet other than `{SHARE_OF_SEARCH_REFERENCE_FICHE}` gets one scale factor, "
        "from the mean of the two anchors, applied to its other terms (`analysis/share_of_search.py`)."
    )
    lines.append(
        f"- **Share of search:** a bank's rescaled volume over the volume of the {bank_count} banks, "
        "summed over the whole period. It is not a mean of weekly shares, which would give weeks "
        "with almost no searches too much weight."
    )
    lines.append(
        "- **Limit:** chaining assumes the scale between two requests stays the same over the "
        "period. That is usual for this method, and approximate."
    )
    lines.append(
        f"- **Ambiguous names:** {topic_names} use a Knowledge Graph topic instead of a plain "
        "string. See `data/term_validation_report.md` and `docs/pipeline_google_trends.md`, section 4."
    )
    lines.append("- **Out of scope:** no advertising data is collected.")
    lines.append("")

    lines.append("## Known market events")
    lines.append("")
    lines.append(
        "They explain some movements in the series and are not advertising campaigns. No "
        "calculation uses them."
    )
    lines.append("")
    lines.append(md_table(["Date", "Bank", "Event"], known_events_rows()))
    lines.append("")

    lines.append("## Brand sheets")
    lines.append("")
    lines.append("| Sheet | Search terms (bank) |")
    lines.append("|---|---|")
    for p in PRODUCTS:
        terms = [f"{display_term(t['term'])} ({display_bank(t['bank'])})" for t in p["terms"]]
        lines.append(f"| `{p['product_id']}` | {', '.join(terms)} |")
    lines.append("")

    lines.append("## Share of search")
    lines.append("")
    lines.append(f"Whole period, {bank_count} banks. Weekly detail in `{share_csv_filename}`.")
    lines.append("")
    lines.append(md_table(["Bank", "Share"], aggregate_share(conn)))
    lines.append("")
    lines.append(f"Scale factors towards `{SHARE_OF_SEARCH_REFERENCE_FICHE}`:")
    lines.append("")
    lines.append(md_table(["Sheet", "Factor"], scale_factors(conn)))
    lines.append("")

    lines.append("## Data files")
    lines.append("")
    lines.append(f"- `{trends_csv_filename}`: {trends_row_count} weekly points, {min_date} to {max_date}, as Google returned them.")
    lines.append(f"- `{share_csv_filename}`: {share_row_count} rows, rescaled, with the weekly share.")
    lines.append("")

    return "\n".join(lines)


def run_export(trends_csv_filename, share_csv_filename, md_filename):
    trends_csv_path = os.path.join(EXPORT_DIR, trends_csv_filename)
    share_csv_path = os.path.join(EXPORT_DIR, share_csv_filename)
    md_path = os.path.join(EXPORT_DIR, md_filename)

    conn = sqlite3.connect(DB_PATH)
    trends_row_count = export_trends_csv(conn, trends_csv_path)
    share_row_count = export_share_csv(conn, share_csv_path)
    markdown = build_markdown(conn, trends_csv_filename, share_csv_filename, trends_row_count, share_row_count)
    conn.close()

    with open(md_path, "w", encoding="utf-8") as f:
        f.write(markdown)

    print(f"Wrote {md_path}")
    print(f"Wrote {trends_csv_path} ({trends_row_count} rows)")
    print(f"Wrote {share_csv_path} ({share_row_count} rows)")
