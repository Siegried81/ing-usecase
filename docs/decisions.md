# Decision log

One entry per decision that still holds: date, what, why. Oldest first. The
history of each change is in git.

## 2026-09-15: Dataset schema and file format

One CSV, one row per campaign page, provenance columns first; list features
(`palette_hex`, `accent_locations`, `persuasion_levers`) are pipe-separated.
`config/feature_dictionary.yaml` is frozen: additions pass, renames, removals,
type changes, narrowed ranges, tier demotions and tighter nullability fail.
Two guards: `tests/test_schema.py` (byte equality with the frozen copy) and
`scripts/check_schema_freeze.py` (the rule itself, which names the feature).

## 2026-09-15: One pinned model for model-assisted features

About a quarter of the dictionary is model-assisted, and a silent provider
fallback could label two banks with two judges. DeepSeek `deepseek-flash`
(`llm_extractor.DEEPSEEK_DEFAULT_MODEL`, `DEEPSEEK_MODEL` to override),
`temperature=0`, prompts in the repository. The request names thinking mode
(`"thinking": {"type": "enabled"}`) so a change of DeepSeek's default cannot
relabel new rows. Each row records its model in `extraction_model`, and
`schema.validate()` warns on a mixed dataset. A model change means re-running all
banks. Open: the 49 DeepSeek rows were labelled before the explicit parameter;
re-run a sample and compare before mixing old and new rows.

## 2026-09-19: Personas, AI Score, cross-sell, subscription framing

Additive features `target_personas` (8 values), `cross_sold_products` and
`subscription_style_framing`, from the same structured call (no new LLM call).
The AI Score (`ai_score.py`) has six axes, each a documented mean of existing
features, `None` and never a fabricated 0 when data is missing. Nothing in it is
model-scored. `innovation` is withdrawn (both inputs fail).

## 2026-09-20: `rate_value_pct` needs a rate keyword

The number must have a rate keyword within 40 characters ("100% en ligne" is not a
rate). Rate keywords match whole words. Rates move over time, so the feature is
valid for one capture date and is excluded when pages span several.

## 2026-09-20: Regional search interest

`geo_trends.py` reads Google Trends by region (pytrends, `requirements-geo.txt`,
outside CI). It shows where people look for a brand, not what a page says.

## 2026-09-21: Scope is 14 banks and 6 product families

New banks enter through the freeze rule's addition path (`bank` enum,
`BANK_CATEGORY`, `BRAND_COLOURS`, colours taken from each bank's own assets,
because a guessed hex makes `brand_colour_share` confidently wrong). Product
pages come from each bank's navigation and are quality-gated before collection.
`other` was a mislabelled Belfius pension page and became `pension`.
`run_collection.py` overwrites its output from the targets file: trimming
`collection_targets.yaml` silently narrows the dataset. A comparison is only valid
within one `product_family` (DR-04). Changed on 2026-12-11, see below.

## 2026-09-21: Collection stays inside robots.txt

One bank returned HTTP 503 to every headless client. `method: headful` per target
opens a visible browser for that host only, and robots.txt is still checked before
every fetch, on every redirect hop (since 2026-11-22). `wait_until` and
`timeout_ms` per target handle sites that never reach `networkidle`. Manual saves
go through `scripts/import_captures.py`. No evasion beyond a normal browser (LC-04).

## 2026-09-21: Anomaly detection removed from the Trends tab

The z-score detector answered a product-level question on brand-level series:
32% of flagged weeks came from two brands peaking at 2/100. The tab reports share
of search, 52-week trajectory and rank stability instead. The campaign matching
built on it (`search_interest/campaigns/`) was removed on 2026-11-22.

## 2026-09-21: React is the main UI, Streamlit stays as the key-free dashboard

Two dashboards on the same files let figures go stale. Read-only views (Home,
Profiles, Data, Rubric, Collection, Research) are in `web/`, fed by
`scripts/export_web_report.py`. `streamlit_app.py` needs no key and is the Docker
default. New views go to React first.

## 2026-09-21: Recommendations and generated site

Recommendations are written from `report.json` only, and Trends is marked context,
never a cause. The model never writes from search interest (2026-09-22). The site
is built from the chosen recommendations, in parallel, by `scripts/serve_web.py`;
an "explain" layer tags each section with the recommendations it implements.
Regenerating the site needs an LLM key.

## 2026-09-21: External signals: news

Reputation reads newsapi.org (`NEWSAPI_KEY`) and newsapi.ai (`NEWSAPI_AI_KEY`) in
English, French and Dutch. A failed fetch is `null`, never `headline_count: 0`,
and a partial outage is not cached. Since 2026-11-22 only titles that were
fetched count, and a headline counts once, under the first theme in `THEMES`.

## 2026-09-22: One judged rubric sheet

The rubric is scored by one person, so the agreement and kappa tooling was removed
(`_consensus()` became `_single_value()`). Every judged column comes from that
sheet and a scored zero is explicit. No inter-rater claim is made anywhere.

## 2026-09-23: `background_luminance` is measured on the first screen

It averaged the whole page strip, so on a long page it reported how much white
body text there is. It now reads the first viewport (`first_screen_px`), for live
captures and manual imports alike. The earlier "ING is darker than its peers"
reading was wrong: ING is brighter (0.55 against 0.34). Colour features come from
one light-scheme rendering; a visitor in dark mode sees something else.

## 2026-09-23: `urgency_marker_count` counts dated deadlines

A deadline written as a date ("avant le 11/10/2026") carries no keyword and scored
0, while "offre temporaire" scored several. Dates count now, and deadline and rate
keywords match whole words. All 14 banks were re-measured from the stored
snapshots; only ING's pages moved (0.33 to 4.00).

## 2026-09-23: `cta_count` is withdrawn as a finding about ING

ING scored 1.0 against a peer mean of 6.18. The stored capture holds the page's
cards, so the gap came from the measure, and no counting rule held across 14 banks.
`analysis.CAPTURE_INVALID_FEATURES` excludes it inside the analysis (editing
`report.json` by hand is undone by the next run). It is still collected, never
compared.

## 2026-09-24: Measures that describe our method are withdrawn

`has_animation` and `animated_asset_count` read "this stylesheet declares an
animation", not "this page moves". `has_comparison_table` reads "uses an HTML
table": N26 and Revolut build the same comparison in CSS. Both are withdrawn from
comparisons. `cross_sold_products` collapses insurance, cards and perks into
`other`, so ING (8 to 14 add-ons) scores below bunq (3); widening the frozen
taxonomy is a team decision, and `limitations.py` says so.

## 2026-09-25: A measure that cannot rank is not a refutation

`word_count_band` reads `long` for all 14 banks. `check_deck_claims()` returns
"not testable" when the ranking column has one distinct value. "Not applicable" is
masked out of the AI Score trust axis instead of counted as a no. A slide row that
rests on one data point is dropped.

## 2026-10-05: The `none` persuasion lever is removed

A `none` sentinel, never valid in the dictionary, stood in for "no lever". An empty
list says it. Persuasion figures were re-measured without it.

## 2026-11-05: Name and gate the data-quality dimensions

`comparator/dq.py` scores completeness, validity, uniqueness, consistency and
timeliness; `scripts/check_data_quality.py` gates CI on the first three, the others
warn. Accuracy is not scored: it needs a trusted reference. Thresholds live in
`dq.py`. Output: `outputs/dq_scorecard.csv`, `outputs/dq_report.md`, the Data
quality tab. The `schema.validate()` rules are reused, so "valid" has one definition.

## 2026-11-08: A model-extracted empty list is a zero

A blank CSV cell meant both "none" and "not judged". For model-extracted lists
blank is `[]` (the call returns every field or raises); for rubric lists blank
stays "not judged". Cross-sell scores exist again for Argenta, Beobank, CBC and VDK.

## 2026-11-16: Tied effect sizes are ranked by feature name

`category_comparison` sorted ties unstably, so the published top 10 depended on
sort internals. Ties now break alphabetically. The cut still falls inside a tie.

## 2026-11-20: Simplicity axis on a tie, search_interest views from the config

`ai_score.score_simplicity` averages tied readability modes instead of taking the
alphabetical first (Beobank over all families: 1.25). The search_interest app lists
every bank of `BANK_DISPLAY_LABELS` (7 of 8 views were empty) and its export counts
banks and sheets from the config. Manual imports and `rederive_*` scripts read the
snapshot like a fresh capture.

## 2026-11-22: Scraper and render fixes from the line-by-line review

Re-measured offline from the 51 stored snapshots into `data/processed/`: a word
needs a letter or digit (40 pages lose up to 0.73% of words; readability and
sentence length follow); nested disclaimer blocks count once; `section_count` is 0
and not missing on a page without `<section>` (ING mean 1.0 to 0.57); capture-quality
error phrases count only under 120 words; an empty page has no readability score.
`render.py` counts only the visible part of a hero image and skips `<picture>`; the
stored image-area ratios keep the old rule until the next collection. Every redirect
hop is checked against robots.txt.

## 2026-11-22: Generation and search_interest follow-ups

`site_generator.generate_page` uses one fixed prompt with a bounded retry (the
pattern of `llm_extractor.py`), then the deterministic page. `term_resolver.py`
lost its product phase (any call raised `KeyError`) and no longer fails when five
or more topics match. `store_long_format` drops the unfinished last Trends week.
`PRODUCT_NOTES`, `PRODUCT_LABEL_BASE` and `BANK_SEGMENTS` are removed (nothing read
them), and with `search_interest/campaigns/` the campaign tables of `schema.sql`.

## 2026-11-22: Captures and demo site not versioned, ruff widened, compose without bind mounts

`data/raw/` (210 captures, third-party material), `outputs/generated_site/` and
`outputs/generated/*.html` are git-ignored; derived JSON and CSV stay tracked.
Re-deriving features from raw pages needs a re-capture, and the UI says so when
the demo site is absent. History is not rewritten: a `git filter-repo` pass is a
separate decision. Ruff runs on the whole repository with `ruff.toml` (one config
for local and CI). The main compose file has no bind mounts; `docker/docker-compose.dev.yml`
adds them, and the health dashboard starts only with `--profile monitoring`.
Ports are 8506, 8006 and 8606.

## 2026-11-25: Hero images decoded only as web raster formats

`visual_features.extract_colours` opens a fetched image with
`formats=WEB_IMAGE_FORMATS` (JPEG, PNG, WEBP, GIF, AVIF). Pillow reads EPS by
calling Ghostscript when one is installed, and Upload2Shell (CVE-2026-125396)
makes a crafted file a code-execution path. No machine or image here has
Ghostscript today; the allowlist keeps it that way if one ever does. A hero image
in any other format now gets null colours, as an undecodable one already did.
Screenshot measurements are not affected: they open our own PNG captures.
Revisit if a bank serves its hero image in a format outside the list.

## 2026-11-25: Kizo scan findings: token on the model routes, generic errors, privacy notice

A Kizo scan (GDPR, AI Act, ePrivacy) on 2026-11-25 listed 14 findings to review.

- The two POST routes of `serve_web.py` that call the model need an
  `X-API-Token` header once `API_TOKEN` is set. Unset, they stay open, so local
  development is unchanged. Compose publishes the API on every interface (8006),
  so anyone on the network could spend LLM credit before.
- A failed model call is logged in full and the browser gets a generic message.
  The raw provider error used to reach the UI, and it can carry URLs, key
  prefixes or paths.
- `PRIVACY.md` lists what is collected and every outside service that receives
  data. `tests/test_privacy.py` fails if an LLM provider is added to the code
  without a line there. Provider locations and transfer terms are not checked
  against contracts; the notice says so.
- Streamlit's visitor usage statistics are off (`.streamlit/config.toml`). They
  were on by default on the public Render dashboard. Kizo did not flag this.
- `vite` 6.4.3 to 6.4.6: no npm advisory left.
- Pillow stays at 12.3.0 although 13.0.0 clears its advisories: every streamlit
  release up to 1.59.2 requires `pillow<13`, and the image and CI install both
  requirement files together. Accepted risk until streamlit lifts the cap. The
  format allowlist from the entry above limits decoding to JPEG, PNG, WEBP, GIF
  and AVIF, which removes the EPS, TIFF, PDF and FPX advisories, not the JPEG,
  PNG and GIF ones. Lifted on 2026-12-11, see below.
- Not changed: the five "no timeout" findings are false positives (each call
  passes a timeout, through a parameter or `get_checked`), and the plaintext
  endpoint in `services/health_dashboard.py` is the internal compose network.

## 2026-11-25: Privacy notice completed for GDPR Art. 12 and 13

A second Kizo scan found `PRIVACY.md` but not what Art. 13 asks of it. The notice
now names the controller as the project's authors (contact through repository
issues, no personal name), gives legitimate interest (Art. 6(1)(f)) as the basis
for the captures and the access logs, states that nothing relies on consent,
lists the data-subject rights and the right to complain to the Belgian APD/GBA.
The Streamlit sidebar and the React footer link to it from every page. The
picomatch 4.0.7 finding is a withdrawn advisory (GHSA-fc5q-39xc-vjpf), marked
false positive in Kizo; the Groq transfer check stays open as "needs
investigation" until a provider contract is reviewed.

## 2026-11-25: Privacy notice names each right and the contact channel

The third Kizo scan still missed three Art. 13 items because the notice said
them in plain words only. It now gives the legal name of each right next to the
plain one (access, rectification, erasure, restriction, data portability,
object), titles the section "Purposes of processing and legal basis", and calls
the issue link the repository's contact form. No personal email is added.

## 2026-12-11: Pillow 13.0.0 and streamlit 1.68.0

streamlit 1.68.0 accepts `pillow<14`, which lifts the cap behind the accepted
risk of 2026-11-25. Pillow moves from 12.3.0 to 13.0.0 and streamlit from 1.54.0
to 1.68.0, so both requirement files still resolve together. OSV lists 43
GitHub advisories against 12.3.0 and none against 13.0.0; the ones in decoders
this project uses include GHSA-8g5g-8vmr-9782 (JPEG), GHSA-g4qv-2jxx-769h (PNG),
GHSA-65qm-jvmh-6pqg and GHSA-74r2-7ff9-mjj2 (GIF).

`Image.resize` gives slightly different pixels in 13.0.0. On 30 synthetic
images, `brand_colour_share`, `background_luminance` and `accent_colour_count`
came out identical; `palette_hex` moved on 5 and `dominant_colour_hex` on 1, by
a few units per channel (`#7d7c80` to `#7f8080`). Neither feeds a published
number (one is free text, the other an unused list), and rows already collected
keep their values: only a new capture sees the drift.

## 2026-12-11: run_collection merges into its output on url

`run_collection.py` used to overwrite `--out`, so a bank that failed in one run
(a 503, a robots.txt refusal) vanished from `real_captures.csv` until the next
good run. It now keeps every earlier row whose `url` was not collected again
and replaces the rest, keyed on `url`, the field that names a page whatever
order the targets file lists it in. The file is written to
`<out>.tmp` and renamed, so a crash mid-write leaves the old file intact.

The `{nn}` of `page_id` now follows the url instead of the order of the
targets file. A url already in `--out` keeps its number, and a new url gets the
next number its bank has never used. The format the dictionary declares is
unchanged. Counting in target order meant a reorder handed one page's number to
another: the newcomer wrote its snapshot over the old page's files, which a
kept row still pointed to, and the rubric sheet, joined on `page_id`, moved
human scores to the wrong page. The 16 current rows keep their ids. `--out` is
read before anything is scraped: an empty, truncated or url-less file stops the
run at once, untouched, instead of failing after the whole batch.

What a row count means changes: the file holds the latest good capture of every
page ever collected into it, not only the pages of the last run, and rows from
different runs can carry different `captured_at` dates. Trimming
`collection_targets.yaml` no longer drops a page; delete its row, or the file,
to remove it.

Mixed dates were already handled by the analysis: `capture_window_excluded_features`
drops every within_capture_window feature for every bank once the pages span
more than one date. Nothing on screen said so. The limitations page (both UIs)
now names the older pages and the dropped features whenever that happens.

The capture date that check counts is now the UTC date. A row with a non-UTC
offset used to crash it (pandas returns an object column for mixed offsets),
and a page captured at 01:00 at +02:00 counted as the next day. The collector
writes UTC, so the 16 real rows, all from 2026-09-21, are unaffected.

## 2026-12-24: The pinned model is retried before a fallback labels the page

One 429 from DeepSeek was enough to hand a page to Groq, so a short rate limit
could put two judges in one dataset. DeepSeek now gets two retries (2 s, then
8 s) on 429, 500, 502, 503 and 504, the statuses and delays `render.py` already
uses, and on a dropped connection. A refused key (401) or an empty balance (402) still moves on at once, and
the fallbacks are not retried. Neither is a provider that sends nothing before the
timeout, which already cost its full wait; an answer that stalls halfway counts as a
dropped connection, except on calls allowed more than 60 s (recommendations, site). Each failure is logged with its reason, never with the key. Each answer
logs its token usage at INFO level, which `run_collection.py`,
`import_captures.py` and `serve_web.py` display. No stored row changes. A new
collection should hold fewer rows labelled by a fallback.

`serve_web.py` sends a Content-Security-Policy and `nosniff`. The generated site
shares its origin with the UI, whose `sessionStorage` holds the API token. The
one inline script of the generated site is allowed by its hash: if that script
changes, regenerate the site or its explanation toggle stops working.

Considered and not adopted: Redis, Celery, Prometheus, a secrets manager
and PII masking. Collection is a batch of public pages run by hand, and masking
would change the text the features are measured on.

## 2026-12-24: Image labels are withdrawn, and three counting rules change

`people_present`, `dominant_image_type` and `imagery_register` come from a model
that reads the page text and an image count, never an image. `people_present` was
true on 45 of 51 pages. All three join `CAPTURE_INVALID_FEATURES`: collected, never
compared. The comparison goes from 33 to 32 features.

Three measures are counted differently:

- `rate_shown`, `rate_value_pct`: a keyword belongs to the percentage nearest to it.
  A tax, a discount or a value of 100% and more is not a rate.
- `urgency_marker_count`: a term must start a word ("onbeperkt" no longer counts as
  "beperkt"), "1er octobre" is a date, and "Assurance temporaire" is a product.
- `numeric_claim_count`: "€50" and "€ 50" count like "50 €".

`campaigns.csv` and `campaigns_scored.csv` were measured again from the original
captures, restored from git history (`docs/pipeline.md`). The previous rules give
back every stored value on those files, so each change below comes from the new
rules: 15 cells on 11 pages. Four false rates go (15, 33 and 100 become blank, VDK
savings 15 becomes 1.67). Urgency drops by 1 on four pages, none of them ING's.
Quoted figures rise on ING's English page (5 to 25) and on three VDK pages.
`real_captures.csv` is not touched: it comes from an earlier collection.

Both changes together move ING's position from 0.407 to 0.400, with the same
verdict, and its urgency gap from +3.69 to +4.14 SD, because the peers' mean drops
from 0.64 to 0.56. ING's nearest banks were Belfius, VDK and BNP Paribas Fortis, and
are now Belfius, VDK and bunq.

`schema.validate()` warns when the regex and the model disagree on whether a page
shows a rate. It changes no value.

DeepSeek was asked three times about each of the 18 current-account pages.
Among the features in the distance, `hidden_conditions_behind_free_claim` changed on
5 pages and the others on 0 to 4. Outside it, `primary_product` changed on 10,
`cross_sold_products` on 9 and `target_personas` on 7. A label stays one draw;
`limitations.md` gives the counts (`scripts/measure_label_stability.py`).

The site manifest names the models that wrote the pages, not the one that wrote the
recommendations. `rederive_cross_sold_products.py` skips a row answered by another
model. `charts.md` and D-06 now give Cohen's d in pages (14 against 4), which is what
it was always computed on.

Removed: `fix_rate_fields.py`, `fix_cta_count.py` and `rederive_urgency_markers.py`
(covered by `rederive_scraper_fields.py`), `market_context.py`, the health
dashboard's unused WebSocket.

## 2026-12-24: The product-family limitation follows the comparison

`limitations.md` said that any cross-bank claim was confounded by product, even when the
run compared current-account pages only. The recommendation model repeated it. When a run
is restricted to one family, the note now names that family and the ones left out. A
pooled run keeps the old warning. No measure changes.

The recommendations were run again on the corrected report: 10 (3 high, 4 medium, 3 low)
instead of 12. Three come from news themes. Decks, scripts and the generated site
screenshots follow that run. Three wordings were edited by hand afterwards: the first
verb of R2's action; R7's title, which asked for a smaller opening block while its text
asked for a larger image; and the summary, which called ING the highest on figures quoted
when Argenta is (33 against 25.33).

## 2026-12-24: fastapi 0.163.2 and matplotlib 3.10.9

Both are the first releases with a fix for the flaws found in the pinned versions: a
denial of service in fastapi 0.141.1 (CVE-2026-155328) and code injection in matplotlib
3.10.7. No measure changes. The publish workflow now gives `packages: write` to its one
job only, and every GitHub Action is pinned by commit.

## 2026-12-24: Collection refuses private addresses

Collection now refuses a host whose address is private or local (`_refuse_private_host`
in `compliance.py`), before every request made with `requests` (pages, images,
`robots.txt`, every redirect) and before the page a render opens. A page could otherwise
point one of them at this machine or the local network. The images, frames and scripts a
render loads are kept away from local addresses by Chromium's own local network checks,
and a test fails if they are turned off. The bank pages have public addresses, so no stored row and no
measure changes.

## 2026-12-25: An error page no longer replaces a good capture

`run_collection.py` replaced a page's row with whatever the new run brought back, so a
503 page took the place of a good capture and its files in `data/raw/`. A weaker capture
now counts as a failed page, and the earlier row and its files stay. Weaker means a lower
quality verdict or, at the same verdict, no model labels or no browser rendering where the
earlier row has them. A first capture is recorded whatever its verdict.
`screenshot_path` is empty when this run took no screenshot, instead of naming the file of
an earlier run. No stored row changes.

`--out` now defaults to `data/processed/campaigns.csv`, the file the analysis starts from.
It was `real_captures.csv`, which nothing reads. With any other `--out`, the snapshots go
to `data/raw/<name>/`: a trial run used to replace the files of the main dataset.

## 2026-12-25: `cta_above_fold` is withdrawn

It looks for a call to action among the first five links or buttons of the HTML. On a bank
page those are menu links: the same test page scores True with four menu links and False
with five, and all 51 captured pages score False. It joins `CAPTURE_INVALID_FEATURES` and
leaves the bank profiles. A real answer needs the position of the button in the rendered
page, so a new collection.

ING's position (0.400), the distances and the 32 compared features do not change: a column
with one value was already left out. The accounting reads 9 withdrawn and 7 without
variation, instead of 8 and 8. The two generated campaigns show 80% of their targets hit
instead of 83%, because the web report leaves withdrawn features out of that score.

`run_analysis.py` now writes `insight_candidates.csv` (ING's largest gaps with the pages
behind them, FR-10) and `recurring_patterns.csv` (features that move together, BO-04). Both
functions existed and only the tests called them. Pairs where one feature is counted inside
the other (an AIDA stage and the AIDA score, the hero image and the total image area) are
left out: they move together by arithmetic.

## 2026-12-25: Regions Google refused, and what the AI Score rests on

`scripts/geo_trends.py` wrote an empty value for a bank Google Trends refused to answer
for. That erased the last good reading, and the Analysis tab crashed on it. The earlier
value is now kept and named in the console; each bank is scaled on its own peak, so
readings from two runs can sit side by side. The current file is complete and unchanged.

The Analysis tab and the Streamlit dashboard said the AI Score involves "no model opinion"
or is "independently measured". The formulas are fixed,
but seven of its nine inputs are labelled by a model and one by a person. The text now
says so. No score changes.

## 2026-12-25: The generated site fits a phone

At 375 px wide, every generated page scrolled 15 px sideways: the search box kept its
natural width. It can now shrink, and so can the illustration when its file is missing.
Checked on ten pages at six widths, 320 to 1000 px. Sites generated earlier keep the old stylesheet until they are generated again.

The browser tests also run on Playwright's Chromium when Chrome is missing, as in the
Docker image, where four of them were skipped.

## 2026-12-25: The walkthrough video is recorded again

`Banking_Campaigns_Comparator_v2.mp4` dated from September and gave ING 0.41 on 33
features. It now shows the current run: 0.40 on 32 features, and the current three top
recommendations. The voice is synthetic. The bank profiles round their numbers on screen,
the Reputation tab shows bank names instead of keys, and the scope banner shows both
capture dates. No measure changes.

## 2026-12-25: `hero_image_present` and `accent_colour_count` are withdrawn

Both give one value on all 51 pages because of their rule. `hero_image_present` says yes
as soon as a page has any image: Crelan's largest one covers 0.4% of the first screen.
`hero_image_area_ratio` measures the real size and stays. `accent_colour_count` reduces
the screenshot to five colours and takes one off, so it is always 4. They join
`CAPTURE_INVALID_FEATURES` and leave the bank profiles.

ING's position (0.400), the distances and the 32 compared features do not change. The
accounting reads 11 withdrawn and 5 without variation, instead of 9 and 7. The two generated
campaigns show 75% of their targets hit instead of 80%, for the same reason as above.

Two counting rules are corrected in `urgency_marker_count`. "Tot en met 31 december" and
"valid until 31 December" counted twice, and "jusqu’au" with a typographic apostrophe was
missed. Measured again on the 51 stored pages: no value changes.

`category_comparison` gave an effect size of 0 when the two groups differ and neither has
any spread, which reads as "no difference". It now gives 8, the largest gap the project
accepts as plausible, with the sign of the difference. No current feature is in that case.

`export_web_report.py` keeps `outputs/reputation.json` when no news key is set. It used to
empty the Reputation tab.

## 2026-12-25: The per-product search code is removed

The search export only holds brand sheets, so the code joining Google searches to a bank's
product matched nothing and `outputs/search_interest_context.md` always said so. The code,
its output and its tests are removed, with the 129 per-call CSV dumps in
`search_interest/data/` that nothing reads. They stay in git history, and the collectors
now write their dumps to ignored folders. The Trends tab and every figure are unchanged.

## 2026-12-25: The search_interest documents are in English

The pipeline note, the brand export and the term report were in French, and the note still
described 9 banks on 3 sheets. All three are in English and the note describes the current
14 banks on 5 sheets. Their generators write English too; the tables are unchanged.
`limitations.md` names the pages of an earlier capture date only when there are five or
fewer, and gives their number otherwise. No figure changes.

## 2026-12-25: The news reading carries its date

`outputs/reputation.json` now holds `fetched_on`, and the React and Streamlit dashboards
show it. An export without a news key reuses the last reading, which looked current. The
stored one is from 2026-11-16. No count changes.

`run_collection.py` stops before scraping when the targets file lists a url twice: rows
are merged on url, so a failed first copy could lose its good row.

## 2026-12-25: News headlines are cut at 90 days for both providers

Only the newsapi.ai request had a start date. newsapi.org returns what the plan allows, so a
paid key could count older headlines while both dashboards announce 90 days. They are now
left out. The dated headlines of the stored reading (2026-11-16) are all within the window.

`category_comparison` puts a perfect split before any finite effect size. The value 8 alone
did not guarantee it: a small spread inside each group can give more than 8. The current
ranking does not change.

`run_collection.py` writes the dataset after every accepted page instead of once at the end,
and every accepted capture, live or imported, keeps its own files, named with the time it was taken. A
new capture used to replace the files an earlier row pointed to. The cost is disk space:
`data/raw/` keeps the old captures until someone removes them.

`report.json` names the screenshot of each bank profile, taken from the pages the profile is
built on. The API used to pick the first image in the bank's folder.

## 2026-12-26: Each labelled row records its prompt

New automatic column `prompt_version`: a hash of the system prompt, the per-page template
and the text cut (`llm_extractor.PROMPT_VERSION`). `extraction_model` alone could not show
that two rows were asked different questions. `schema.validate()` warns when labelled rows
have different versions, a missing one included, and the limitations page says it too. The
column is `extended`, not `core`: old rows are blank on purpose, and a core column would ask
every bank for a reason (DR-07). The 51 stored rows are not filled in,
since their prompt was not recorded. The dictionary goes from 104 to 105 features and
provenance from 18 to 19; the 32 compared features and every score stay the same.

## 2026-12-26: No claim that a person checked the model's labels

The data-quality report, the limitations and the dictionary said the model-assisted features
were validated against human labels on a sample. No such check exists in the repository, so
the sentence is gone. Accuracy was and stays `not_measured`. The 13 rubric features are still
scored by a person. No figure changes.
