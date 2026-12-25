# Brand notoriety export: ING and its competitors

Generated from `benchmark.db`; do not edit by hand. It compares how often people in Belgium search for the name of each of the 14 banks in the panel: ING, KBC, CBC, BNP Paribas Fortis, Argenta, Crelan, Revolut, N26, bunq, Belfius, Beobank, VDK Bank, Hello bank!, Keytrade Bank.

## Method

- **Source:** Google Trends through `pytrends`, geo `BE`, timeframe `today 5-y`, one point per week.
- **Chaining:** a request takes 5 terms at most, so the 14 banks are spread over 5 sheets (`marque_generique`, `marque_generique_traditionnelles`, `marque_generique_neobanques`, `marque_generique_traditionnelles_2`, `marque_generique_digitales`). `ING` and `KBC` are in all 5 and serve as anchors. Each sheet other than `marque_generique` gets one scale factor, from the mean of the two anchors, applied to its other terms (`analysis/share_of_search.py`).
- **Share of search:** a bank's rescaled volume over the volume of the 14 banks, summed over the whole period. It is not a mean of weekly shares, which would give weeks with almost no searches too much weight.
- **Limit:** chaining assumes the scale between two requests stays the same over the period. That is usual for this method, and approximate.
- **Ambiguous names:** CBC Banque & Assurance, BNP Paribas Fortis, Argenta, N26, VDK Bank use a Knowledge Graph topic instead of a plain string. See `data/term_validation_report.md` and `docs/pipeline_google_trends.md`, section 4.
- **Out of scope:** no advertising data is collected.

## Known market events

They explain some movements in the series and are not advertising campaigns. No calculation uses them.

| Date | Bank | Event |
|---|---|---|
| 2024-01-22 | BNP Paribas Fortis | Integration of bpost banque (about 1 million clients migrated) |
| 2024-03-14 | N26 | Savings account launched in Belgium |
| 2024-06-10 | Crelan | Merger with AXA Bank Belgium, IT migration of about 840,000 clients |
| 2024-12-17 | bunq | bunq Stocks available in Belgium |
| 2025-05-01 | Revolut | Belgian accounts (IBAN BE) for new clients, migration through 2025 |
| 2025-08-21 | Revolut | Daily-interest savings account launched (press coverage date) |
| 2026-07-24 | bunq | Belgian IBANs and Wero launched (press coverage date) |

## Brand sheets

| Sheet | Search terms (bank) |
|---|---|
| `marque_generique` | KBC (KBC), ING (ING), CBC Banque & Assurance (CBC) |
| `marque_generique_traditionnelles` | ING (ING), KBC (KBC), BNP Paribas Fortis (BNP Paribas Fortis), Argenta (Argenta), Crelan (Crelan) |
| `marque_generique_neobanques` | ING (ING), KBC (KBC), Revolut (Revolut), N26 (N26), bunq (bunq) |
| `marque_generique_traditionnelles_2` | ING (ING), KBC (KBC), Belfius (Belfius), Beobank (Beobank), VDK Bank (VDK Bank) |
| `marque_generique_digitales` | ING (ING), KBC (KBC), Hello bank! (Hello bank!), Keytrade Bank (Keytrade Bank) |

## Share of search

Whole period, 14 banks. Weekly detail in `brand_share_of_search.csv`.

| Bank | Share |
|---|---|
| KBC | 21.3% |
| Belfius | 18.4% |
| ING | 18.2% |
| BNP Paribas Fortis | 15.4% |
| Argenta | 9.2% |
| Crelan | 7.1% |
| Beobank | 4.5% |
| CBC | 2.1% |
| Revolut | 1.6% |
| VDK Bank | 1.2% |
| Keytrade Bank | 0.4% |
| Hello bank! | 0.4% |
| N26 | 0.3% |
| bunq | 0.0% |

Scale factors towards `marque_generique`:

| Sheet | Factor |
|---|---|
| marque_generique | 1.0000 |
| marque_generique_digitales | 0.9993 |
| marque_generique_neobanques | 1.0047 |
| marque_generique_traditionnelles | 1.0047 |
| marque_generique_traditionnelles_2 | 0.9993 |

## Data files

- `brand_trends_data.csv`: 5764 weekly points, 2021-09-12 to 2026-09-20, as Google returned them.
- `brand_share_of_search.csv`: 3668 rows, rescaled, with the weekly share.
