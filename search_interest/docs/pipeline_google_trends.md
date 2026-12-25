# Google Trends pipeline: how often people search for each bank

A separate pipeline with its own config, SQLite database and Streamlit app. It imports
nothing from `src/comparator`. The comparator only reads `search_interest/export/`,
through `src/comparator/trends.py`.

## 1. Goal

Measure the **share of search** of 14 banks in Belgium: each bank's part of all the
searches for the names in the panel.

- Traditional: ING, KBC, CBC, BNP Paribas Fortis, Argenta, Crelan, Belfius, Beobank, VDK,
  Hello bank!.
- Challengers: Revolut, N26, bunq, Keytrade.

CBC is KBC Group's French-speaking brand. People search for the two names separately, so
they are counted separately.

Only brand names are measured. Product terms were dropped because those of the smaller
banks fall to 0 next to ING's volume.

## 2. Flow

```
config.py (5 brand sheets) → collectors/trends_collector.py (pytrends)
  → benchmark.db: trends_data (+ data/csv/*.csv)  → app.py (Streamlit)
  → analysis/share_of_search.py → table brand_share_of_search
  → export/export_brand_notoriety.py → the comparator's Trends tab
```

`benchmark.db` and the CSV dumps in `data/csv/` and `data/validation/` are not versioned.
`GEO = "BE"`, `TIMEFRAME = "today 5-y"`: one point per week, 262 per term.

## 3. Collection

One sheet is one Google Trends request. Its values run from 0 to 100 and only compare
within that request. pytrends takes **5 terms per request at most**, hence 5 sheets, all
with `ING` and `KBC` as anchors.

Requests run one at a time, 60 seconds apart. A failed one is retried up to 5 times,
starting at 30 seconds and doubling. A sheet already in the database is skipped: to change
its terms, delete its `trends_data` rows first.

## 4. Ambiguous names

Short names bring in other searches: `CBC` also means CBC News and a blood test.
`collectors/term_resolver.py` compares the Knowledge Graph topics Google suggests with the
plain string, in one request. A topic is kept when its title holds the brand name, its
type is a bank or a company, and it has a value in at least 90% of the weeks
(`BRAND_MIN_COVERAGE`). Otherwise the plain string stays, flagged `ambiguous_string`.

Five banks use a topic: CBC (`/g/1z3t2x3c8`), BNP Paribas Fortis (`/m/07sc3dj`), Argenta
(`/m/03lmky`), N26 (`/g/11c1p5t9vb`) and VDK (`/g/121yyfq9`). The other nine use their
name. `config.TERM_DISPLAY_LABELS` gives each topic a readable label.

`data/term_validation_report.md` records the test for the six banks added first (BNP
Paribas Fortis, Argenta, Crelan, Revolut, N26, bunq). The five added later are not in it.

## 5. Putting the sheets on one scale

`analysis/share_of_search.py`:

1. `marque_generique` is the reference and is not rescaled.
2. Every other sheet gets one factor, from the weeks it shares with the reference:
   `(mean ING_ref + mean KBC_ref) / (mean ING_sheet + mean KBC_sheet)`. Its terms other
   than ING and KBC are multiplied by it.
3. Weekly share = rescaled value / total of the panel that week. Overall share = sum of the
   values / sum of the totals, not a mean of weekly shares.

This assumes the scale between two requests stays the same over the five years.

## 6. App and export

`streamlit run app.py` is read-only and in French: one view per competitor against ING, and
one with every sheet. The share of search is not in it; the comparator's Trends tab shows it.

`export/export_brand_notoriety.py` writes `brand_trends_data.csv`,
`brand_share_of_search.csv` and `brand_notoriety_export.md`. Do not edit them by hand.

The comparator's Trends tab can show a share 0.1 point away from the export: it keeps only
the weeks where all 14 banks have a value.

## 7. Run it again

```bash
cd search_interest
pip install -r requirements.txt
python collectors/trends_collector.py     # skips what is already in the database
python analysis/share_of_search.py
python export/export_brand_notoriety.py
streamlit run app.py                      # http://localhost:8501
```

To add a brand, edit `config.PRODUCTS`, keep ING and KBC in the sheet, then run the four
steps above.

## 8. Traps

- Check what a name really matches on Google Trends before adding it.
- Never compare raw values from two sheets without the scale factor.
- `trends_data` is updated in place; `brand_share_of_search` is emptied and rebuilt on
  every run.
- To test a term again, delete its `term_validation` rows.

## 9. Out of scope

No advertising data, no product-level searches, no anomaly detection.
