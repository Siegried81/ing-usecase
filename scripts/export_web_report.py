#!/usr/bin/env python3
"""Export one JSON the business web UI renders.

    python3 scripts/export_web_report.py --dataset data/processed/campaigns_scored.csv \
        --product-family auto

The UI reads a single snapshot file and needs no server, which is
deliberate: a browser talking to a laptop is the wrong thing to depend on five
minutes before a stakeholder presentation, and a snapshot is the honest shape
for a finding anyway - it is true for one dataset at one capture date.

Reads the LIBRARY, not the output files. Re-parsing our own CSVs and markdown
would be a second, lossier definition of every number on the screen.

Everything the deck must not drop travels with the data: the scope, the capture
window, the sample sizes, the excluded banks and the limitations. The UI cannot
render a number without being handed what qualifies it.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import _bootstrap  # noqa: F401
import pandas as pd

from comparator import (
    ai_score,
    cross_sell,
    load_dictionary,
    reputation,
    rubric,  # the Rubric tab reads real sheets
)
from comparator.analysis import (
    CAPTURE_INVALID_FEATURES,
    category_comparison,
    check_deck_claims,
    cluster_banks,
    family_options,
    ing_vs_peers,
    nearest_neighbours,
    positioning_axis,
    scope_to_family,
    similarity_matrix,
)
from comparator.banks import display_name
from comparator.benchmarks import build_benchmark_lessons
from comparator.dq import score as dq_score
from comparator.limitations import assess
from comparator.profiles import build_all
from comparator.schema import read_dataset
from comparator.trends import build_trends_dashboard

DEFAULT_DATASET = Path("data/processed/campaigns_scored.csv")
DEFAULT_OUT = Path("web/public/report.json")
# The operator surface (dictionary, dataset explorer, collection status, rubric)
# travels separately from the business snapshot: report.json is one finding at
# one capture date, while these four are the working material behind it.
RUBRIC_DIR = Path("data/rubric")
OPERATIONS_NAME = "operations.json"
REPUTATION_PATH = Path("outputs/reputation.json")

# Plain-language names for the features a business reader will actually see.
# The dictionary's own definitions are precise and unreadable in a deck; these
# are the same features said out loud.
LABELS = {
    "word_count": "Words on the page",
    "sentence_count": "Sentences",
    "avg_sentence_length": "Words per sentence",
    "readability_score": "Readability",
    "numeric_claim_count": "Figures and percentages quoted",
    "second_person_ratio": "Speaks to “you” rather than “we”",
    "first_person_plural_count": "Talks about “we”",
    "question_count": "Questions asked",
    "urgency_marker_count": "Urgency and deadline language",
    "image_count": "Images",
    "total_image_area_ratio": "Share of the page that is imagery",
    "hero_image_area_ratio": "Size of the opening image",
    "has_animation": "Uses animation",
    "animated_asset_count": "Animated elements",
    "page_height_px": "Page length",
    "cta_count": "Calls to action",
    "cta_above_fold": "Call to action visible without scrolling",
    "cta_contrast_ratio": "Call-to-action contrast",
    "text_to_image_ratio": "Words per image",
    "section_count": "Content sections",
    "above_fold_element_count": "Elements visible without scrolling",
    "brand_colour_share": "Brand colour on the page",
    "background_luminance": "Page brightness",
    "disclaimer_word_share": "Share of words that are legal small print",
    "disclaimer_present": "Carries legal small print",
    "formality_score": "Formality of tone",
    "clarity_score": "Clarity",
    "value_prop_clarity": "Clarity of the offer",
    "aida_coverage_score": "Campaign structure completeness (AIDA)",
    "aida_attention": "Opens with something that stops the reader",
    "aida_interest": "Gives a reason to keep reading",
    "aida_desire": "Makes the offer feel worth having",
    "aida_action": "Has an unmistakable next step",
    "rate_prominence": "How prominently the rate is shown",
    "text_image_layout": "Text and image arrangement",
    "layout_archetype": "Page layout pattern",
    "accent_locations": "Where the brand colour appears",
    "mobile_first_design_signal": "Designed mobile-first",
    "green_product_specific_benefit": "Names a concrete green benefit",
    "secondary_bank_positioning": "Positions as a second bank",
    "branch_network_cited_as_benefit": "Cites its branch network",
    "accent_colour_count": "Distinct accent colours",
    "hero_image_present": "Opens with a large image",
    "persuasion_lever_count": "Persuasion techniques used",
    "rate_shown": "Shows a rate",
    "rate_value_pct": "Headline rate",
    "images_have_alt_text": "Images carry alt text",
    "is_bundled_offer": "Sells a bundle",
    "youth_student_targeting": "Targets students or young people",
    "expat_cross_border_targeting": "Targets expats",
    "institutional_trust_signal_present": "Invokes institutional trust",
    "mentions_loyalty_or_referral": "Mentions loyalty or referral",
    "fast_digital_onboarding_claim": "Promises fast digital sign-up",
    "senior_preretirement_targeting": "Targets pre-retirement",
    "first_time_investor_targeting": "Targets first-time investors",
    "has_comparison_table": "Includes a comparison table",
    "hidden_conditions_behind_free_claim": "“Free” with conditions attached",
    # AI Score axis labels (comparator/ai_score.py).
    "digital": "Digital",
    "trust": "Trust",
    # Named for what it measures, not for the dimension it belongs to: this axis
    # is is_bundled_offer, a yes/no. Calling it "Cross-sell" put a 0-or-10 flag
    # next to crossSellScore, a 0-1 breadth ratio, under one word on one screen -
    # ING reads 10/10 here and 26% there, and both are right.
    "cross_sell": "Bundled offer",
    "personalisation": "Personalisation",
    "innovation": "Innovation",
    "simplicity": "Simplicity",
}

# Display labels for the target_personas taxonomy (feature_dictionary.yaml).
PERSONA_LABELS = {
    "student": "Student",
    "family": "Family",
    "entrepreneur_self_employed": "Entrepreneur / self-employed",
    "expat": "Expat",
    "investor": "Investor",
    "retiree": "Retiree",
    "digital_nomad": "Digital nomad",
    "mass_market": "Mass market",
}

FAMILY_NAMES = {
    "current_account_pack": "Current-account packs",
    "savings_account": "Savings accounts",
    "term_account": "Term accounts",
    "mortgage": "Mortgages",
    "investment": "Investment",
    "pension": "Pension",
    "other": "Other",
    # cross_sold_products names three things that are not product families -
    # they are what a banking page cross-sells alongside one. They travel
    # through the same label map because the cross-sell matrix draws its axes
    # from that column; without an entry here they render raw, and the panel
    # showed "credit_card" next to "Current-account packs".
    "insurance": "Insurance",
    "credit_card": "Credit cards",
    "partner_perk": "Partner perks",
}


# A derived feature inherits the trust of what it is derived FROM.
# aida_coverage_score is computed, so the dictionary calls it "derived" - but it
# is computed from four rubric judgements, and it produced the most eye-catching
# number on the page (ING 0.00 against a peer mean of 2.42) with no caveat
# attached. See derive.py for the sources.
DERIVED_FROM_JUDGEMENT = {"aida_coverage_score", "persuasion_lever_count"}


def extraction_of(feature: str, fd) -> str:
    """How a reader should trust this number."""
    if feature in DERIVED_FROM_JUDGEMENT:
        return "rubric"
    return fd[feature].extraction if feature in fd else "automatic"


def label(feature: str) -> str:
    return LABELS.get(feature, feature.replace("_", " ").capitalize())


def bank_name(bank: str) -> str:
    # One definition of the names, shared with run_analysis.py (banks.py).
    return display_name(bank)


def _clean(value):
    """JSON cannot carry NaN or pandas NA, and a silent NaN renders as a confident 'null'."""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass  # a container: pd.isna returns an array
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat()
    if hasattr(value, "item"):
        return value.item()
    return value


def _rows(df: pd.DataFrame, columns: list[str]) -> list[dict]:
    return [{c: _clean(r[c]) for c in columns if c in df.columns} for _, r in df.iterrows()]


def _load_scoped(dataset: Path, family: str | None):
    """Load the dataset and apply the scope both exports share.

    Returns (fd, df, validation, all_rows, usable, compared, scope): all_rows drops
    LLM-generated rows, usable also drops unusable captures, compared is usable
    restricted to the product family ("auto" picks the first comparable one).
    One definition, so report.json and operations.json cannot disagree on scope.
    """
    fd = load_dictionary()
    df, validation = read_dataset(dataset, fd, tier="core", strict=False)
    all_rows = df[df["data_source"] != "llm_generated"] if "data_source" in df else df
    usable = (all_rows[all_rows["capture_quality"] != "unusable"]
              if "capture_quality" in all_rows.columns else all_rows)
    options = family_options(usable)
    if family == "auto":
        comparable = options[options["comparable"]] if not options.empty else options
        family = comparable.iloc[0]["product_family"] if not comparable.empty else None
    compared, scope = scope_to_family(usable, family)
    return fd, df, validation, all_rows, usable, compared, scope


def read_optional_json(path: Path) -> dict | None:
    """The file's content, or None when it is absent or damaged: neither may stop the export."""
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"  {path} is unreadable and left out: {exc}")
        return None


def capture_path(rows: pd.DataFrame) -> str | None:
    """The screenshot shown for a bank: the first of the pages its profile is built on.

    It travels with the report, so the picture cannot come from another dataset than
    the figures beside it. A dataset written on Windows holds backslashes.
    """
    paths = rows["screenshot_path"].dropna() if "screenshot_path" in rows.columns else []
    return min((str(p).replace("\\", "/") for p in paths), default=None)


def build_report(dataset: Path, *, family: str | None, focus: str, top_n: int,
                 trends_dir: Path | None) -> tuple[dict, dict | None]:
    fd, df, validation, all_rows, _usable, compared, scope = _load_scoped(dataset, family)
    # Scored on the whole loaded dataset, the same frame validation ran on, so the
    # DQ panel and the validation line describe one thing.
    dq = dq_score(df, fd)

    positioning = positioning_axis(compared, fd, focus=focus)
    categories = compared.drop_duplicates("bank").set_index("bank")["bank_category"]
    deviations = ing_vs_peers(compared, fd, focus=focus) if positioning.has_focus else pd.DataFrame()
    separation = category_comparison(compared, fd)
    distances = similarity_matrix(compared, fd)
    clusters = cluster_banks(compared, fd, n_clusters=2)
    profiles = build_all(compared, fd)
    ai_scores = ai_score.score_all(compared)
    cross_sell_scores = cross_sell.score_all(compared, fd)
    cross_sell_matrix_df = cross_sell.cross_sell_matrix(compared, fd)
    # Optional. Without a news key, the last snapshot run_analysis.py wrote is kept:
    # an export on a machine with no key must not empty the Reputation tab.
    reputation_banks = sorted(compared["bank"].unique())
    reputation_dashboard = reputation.build_dashboard([(b, bank_name(b)) for b in reputation_banks])
    saved = None if reputation_dashboard["available"] else read_optional_json(REPUTATION_PATH)
    if saved:
        reputation_dashboard = saved
        for part in ("banks", "failures"):
            reputation_dashboard[part] = {
                b: v for b, v in reputation_dashboard[part].items() if b in reputation_banks}
        print(f"  no news key: reputation kept from {REPUTATION_PATH}")
    # geo_trends.py is a separate, standalone module (own pytrends
    # calls, not a bridge to anyone else's exports) - read its output file if
    # someone has run `python3 scripts/geo_trends.py`, degrade to unavailable
    # if not (that script is optional and rate-limited, never run automatically
    # by this export).
    geo_path = Path("outputs/geo_trends.json")
    geo_raw = read_optional_json(geo_path)
    geo_trends_payload = {
        "available": any((geo_raw or {}).values()),
        "banks": {
            bank: {"name": bank_name(bank), "regions": regions}
            for bank, regions in (geo_raw or {}).items()
        },
    }
    assessment = assess(all_rows, fd, focus=focus, scope=scope)

    stamps = pd.to_datetime(compared["captured_at"], errors="coerce", utc=True).dropna()

    reportable = deviations[deviations["reportable"]] if "reportable" in deviations.columns else deviations
    excluded_gaps = deviations[~deviations["reportable"]] if "reportable" in deviations.columns else pd.DataFrame()

    report = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "dataset": dataset.as_posix(),
        "scope": {
            "product_family": scope.family,
            "product_family_label": FAMILY_NAMES.get(scope.family, scope.family or "All families"),
            "pages": int(len(compared)),
            "banks": [bank_name(b) for b in scope.banks],
            "traditional": [bank_name(b) for b in scope.traditional],
            "challenger": [bank_name(b) for b in scope.challenger],
            "excluded": [
                {"bank": bank_name(b),
                 "reason": "has a usable capture, but no page in this product family"}
                for b in scope.dropped_banks
            ],
            "uncollectable": [
                {"bank": bank_name(r["bank"]), "reason": str(r.get("capture_quality_note", ""))}
                for _, r in all_rows[all_rows.get("capture_quality", "ok") == "unusable"].iterrows()
            ] if "capture_quality" in all_rows.columns else [],
            "languages": sorted(compared["language"].dropna().unique().tolist()),
            "captured_from": stamps.min().isoformat() if not stamps.empty else None,
            "captured_to": stamps.max().isoformat() if not stamps.empty else None,
            "total_collected": int(len(all_rows)),
            "n_features": int(positioning.n_features),
        },
        "headline": {
            "focus": bank_name(focus),
            "score": round(positioning.focus_score, 3) if positioning.has_focus else None,
            "verdict": positioning.verdict if positioning.has_focus else None,
            "has_focus": bool(positioning.has_focus),
        },
        "positioning": [
            {"bank": bank_name(b), "key": b,
             "category": categories.get(b, "traditional"),
             "score": round(float(s), 3),
             "isFocus": b == focus}
            for b, s in positioning.scores.items()
        ],
        "peerGaps": [
            {"feature": r["feature"], "label": label(r["feature"]),
             "dimension": r["dimension"],
             "extraction": extraction_of(r["feature"], fd),
             "focusValue": _clean(r.get(f"{focus}_value")),
             "peerMean": _clean(r.get("peer_mean")),
             "gapSd": round(float(r["gap_sd"]), 2),
             "direction": "above" if r["gap_sd"] > 0 else "below"}
            for _, r in reportable.head(top_n).iterrows()
        ],
        "excludedGaps": [
            {"label": label(r["feature"]), "note": r.get("note", "")}
            for _, r in excluded_gaps.iterrows()
        ],
        "separation": [
            {"feature": r["feature"], "label": label(r["feature"]),
             "extraction": extraction_of(r["feature"], fd),
             "traditional": _clean(r["traditional_mean"]),
             "challenger": _clean(r["challenger_mean"]),
             "effect": round(float(r["effect_size_d"]), 2),
             "higherAt": "challenger" if r["effect_size_d"] > 0 else "traditional"}
            for _, r in separation.head(top_n).iterrows()
        ],
        "banks": [],
        # Legend for the AI Score radar - one entry per axis in comparator/ai_score.py.
        "aiScoreAxes": [{"key": a, "label": label(a)} for a in ai_score.AXES],
        # The cross-sell "graph", flattened to a co-occurrence matrix - see cross_sell.py.
        "crossSellMatrix": {
            "products": [FAMILY_NAMES.get(p, p) for p in cross_sell_matrix_df.index],
            "matrix": cross_sell_matrix_df.to_numpy().tolist(),
            "mostAssociated": [
                {"from": FAMILY_NAMES.get(a, a), "to": FAMILY_NAMES.get(b, b), "count": n}
                for a, b, n in cross_sell.most_associated(cross_sell_matrix_df, n=5)
            ],
            # "confirmed never" (row family has enough pages to trust
            # the zero) vs "insufficient_data" (too few pages, a 0 is a data gap,
            # not a finding) - see cross_sell.py::never_paired().
            "neverPaired": {
                kind: [{"from": FAMILY_NAMES.get(a, a), "to": FAMILY_NAMES.get(b, b)} for a, b in pairs]
                for kind, pairs in cross_sell.never_paired(
                    cross_sell_matrix_df, compared.groupby("product_family").size()
                ).items()
            },
        },
        "similarity": {
            "banks": [bank_name(b) for b in distances.index],
            "matrix": [[round(float(v), 2) for v in row] for row in distances.to_numpy()],
        },
        "clusters": [
            {"cluster": int(c), "banks": [bank_name(b) for b in clusters[clusters == c].index]}
            for c in sorted(clusters.unique())
        ],
        "nearestToFocus": (
            [{"bank": bank_name(b), "distance": round(float(d), 2)}
             for b, d in nearest_neighbours(compared, fd, focus=focus).items()]
            if positioning.has_focus else []
        ),
        "deckClaims": _rows(check_deck_claims(compared, fd),
                            ["id", "bank", "claim", "verdict", "evidence"]),
        "limitations": {
            "blocking": assessment["blocking"],
            "material": assessment["material"],
            "standing": assessment["standing"],
        },
        "validation": {
            "ok": validation.ok,
            "warnings": validation.warnings[:6],
        },
        "dataQuality": {
            "ok": dq.ok,
            "rows": dq.rows,
            "columnsChecked": dq.columns_checked,
            "dimensions": dq.as_rows(),
        },
        "generated": [],
        "trends": None,
        "searchInterestLessons": None,
        "reputation": reputation_dashboard,
        "geoTrends": geo_trends_payload,
    }

    for bank, profile in profiles.items():
        report["banks"].append({
            "key": bank,
            "name": bank_name(bank),
            "category": profile["identity"]["category"],
            "pages": profile["identity"]["pages_analysed"],
            "capture": capture_path(compared[compared["bank"] == bank]),
            "signature": [
                {"label": label(name), "sd": round(float(z), 1),
                 "direction": "above" if z > 0 else "below"}
                for name, z in profile["signature"]
            ],
            "tone": {label(k): _clean(v) for k, v in profile["tone"].items()},
            "imagery": {label(k): _clean(v) for k, v in profile["imagery"].items()},
            "layout": {label(k): _clean(v) for k, v in profile["layout"].items()},
            "valueProposition": {label(k): _clean(v) for k, v in profile["value_proposition"].items()},
            "palette": {
                "dominant": profile["palette"].get("dominant_colour"),
                "brandShare": _clean(profile["palette"].get("brand_colour_share")),
                "backgroundLuminance": _clean(profile["palette"].get("background_luminance")),
            },
            "marketing": {label(k): _clean(v) for k, v in profile["marketing_principles"].items()},
            # Personas + AI Score, additive - see comparator/profiles.py and ai_score.py.
            "personas": [
                {"persona": p["persona"], "label": PERSONA_LABELS.get(p["persona"], p["persona"]), "share": round(p["share"], 3)}
                for p in profile["personas"]
            ],
            "aiScore": ai_scores.get(bank, {}),
            "crossSellScore": cross_sell_scores.get(bank),
        })

    generated_dir = Path("outputs/generated")
    for variant in ("on_brand", "challenger_style"):
        campaign_path = generated_dir / f"{variant}.json"
        scorecard_path = generated_dir / f"{variant}_scorecard.csv"
        campaign = read_optional_json(campaign_path)
        if campaign is None:
            continue
        scorecard = []
        if scorecard_path.is_file():
            sc = pd.read_csv(scorecard_path)
            # The scorecard is read from disk, not recomputed, so it can still
            # score a withdrawn feature (cta_count) as a "hit" while this report's
            # limitations say it is never compared. Filter here: a hand edit of
            # the artefact would be undone by the next run.
            scorecard = [
                {"label": label(r["feature"]), "target": r["target"],
                 "actual": _clean(r["actual"]), "result": r["result"]}
                for _, r in sc.iterrows()
                if r["feature"] not in CAPTURE_INVALID_FEATURES
            ]
        hits = [s for s in scorecard if s["result"] == "hit"]
        measured = [s for s in scorecard if s["result"] in ("hit", "miss")]
        report["generated"].append({
            "variant": variant,
            "title": "On brand" if variant == "on_brand" else "Challenger style",
            "headline": campaign.get("headline"),
            "subheading": campaign.get("subheading"),
            "body": campaign.get("body_paragraphs", []),
            "cta": campaign.get("cta_label"),
            "additionalCtas": campaign.get("additional_cta_labels", []),
            "layout": campaign.get("layout_archetype"),
            "background": campaign.get("background_style"),
            "accent": campaign.get("accent_colour_hex"),
            "imageBriefs": campaign.get("image_briefs", []),
            "disclaimer": campaign.get("disclaimer_placeholder"),
            "levers": campaign.get("persuasion_levers_used", []),
            "model": campaign.get("_model"),
            "promptHash": campaign.get("_prompt_sha256_16"),
            "scorecard": scorecard,
            "hitRate": round(len(hits) / len(measured), 2) if measured else None,
        })

    context = build_trends_dashboard(compared, trends_dir)

    # Search interest picks the brands, the measured features say
    # what they do. Joined on the bank name only - see comparator/benchmarks.py.
    lessons = build_benchmark_lessons(
        compared, fd, (context or {}).get("trajectory"), focus=focus
    )
    if lessons:
        for bank in lessons["banks"]:
            for item in bank["lessons"]:
                item["label"] = label(item["feature"])
        for item in lessons["common"] + lessons["divergent"]:
            item["label"] = label(item["feature"])
        report["searchInterestLessons"] = lessons

    if context:
        series_points = sum(
            len(t["points"]) for b in context["banks"] for p in b["products"] for t in p["terms"]
        )
        report["trends"] = {
            "available": True,
            "source": context["source"],
            "window": context["window"],
            "covered": context["coverage"]["covered"],
            "uncovered": context["coverage"]["uncovered"],
            "n_series": series_points,
            "data_url": "trends.json",
        }

    return report, context


def _frame_rows(frame: pd.DataFrame) -> tuple[list[str], list[dict]]:
    columns = [str(c) for c in frame.columns]
    rows = [{c: _clean(r[c]) for c in frame.columns} for _, r in frame.iterrows()]
    return columns, rows


def _dictionary_payload(fd) -> list[dict]:
    out = []
    for f in fd.features:
        out.append({
            "name": f.name,
            "label": label(f.name),
            "dimension": f.dimension,
            "type": f.type,
            "extraction": f.extraction,
            "comparability": f.comparability,
            "tier": f.tier,
            "required": bool(f.required),
            "nullable": bool(f.nullable),
            "definition": " ".join(f.definition.split()),
            "values": f.values,
            "range": f.range,
            "unit": f.unit,
        })
    return out


def _rubric_payload(fd) -> dict:
    """The judged sheet and the scales it was scored against.

    Read from data/rubric/*_scores.csv with the same reader the CLI uses
    (comparator.rubric._read_sheet via read_sheets), so a sheet that flips
    between comma and semicolon parses here exactly as it does in
    `rubric_sheet.py merge`. A missing sheet is an honest empty list, never an
    error - the pipeline runs before anyone has scored anything.

    One judged sheet, no reliability measure: said plainly in "reliability"
    rather than implied by an empty table.
    """
    raters = []
    if RUBRIC_DIR.is_dir():
        for path in sorted(RUBRIC_DIR.glob("*_scores.csv")):
            frame = rubric.read_sheets([path])[0]
            columns, rows = _frame_rows(frame)
            name = path.stem.removesuffix("_scores")
            raters.append({
                "name": name,
                "label": name.capitalize(),
                "pages": int(len(frame)),
                "columns": columns,
                "rows": rows,
            })
    guide = []
    for f in rubric.rubric_features(fd):
        guide.append({
            "name": f.name,
            "label": label(f.name),
            "definition": " ".join(f.definition.split()),
            "values": f.values,
            "range": f.range,
            "rubric": (
                {str(k): " ".join(str(v).split()) for k, v in f.rubric.items()}
                if f.rubric else None
            ),
            "notes": " ".join(f.notes.split()) if f.notes else None,
        })

    return {
        "raters": raters,
        "features": guide,
        "reliability": (
            "Scored by one person. No second rater and no reliability measure - the "
            "chosen scope of this proof of concept, with single-judge bias recorded "
            "as future work."
        ),
    }


def build_operations(dataset: Path, *, family: str | None) -> dict:
    """The operator payload: everything Streamlit showed that report.json does not.

    Read from the same library calls as the business report (`read_dataset`,
    `scope_to_family`), so the bank status here and the scope banner there cannot
    disagree. No number is recomputed in the browser.
    """
    fd, _df, validation, all_rows, _usable, _compared, scope = _load_scoped(dataset, family)

    in_scope = set(scope.banks)
    dropped = set(scope.dropped_banks)

    banks = []
    for bank in sorted(all_rows["bank"].unique()):
        rows = all_rows[all_rows["bank"] == bank]
        categories = rows["bank_category"].dropna()
        banks.append({
            "bank": bank,
            "name": bank_name(bank),
            "category": str(categories.iloc[0]) if not categories.empty else None,
            "pages": int(len(rows)),
            "usable_pages": int((rows.get("capture_quality", "ok") != "unusable").sum())
            if "capture_quality" in rows.columns else int(len(rows)),
            "in_scope": bank in in_scope,
            "excluded_no_page": bank in dropped,
        })

    quality = all_rows.get("capture_quality")
    methods = all_rows.get("collection_method")

    collection = {
        "metrics": {
            "banks": int(all_rows["bank"].nunique()),
            "pages": int(len(all_rows)),
            "robots_allowed": int(all_rows["robots_allowed"].sum())
            if "robots_allowed" in all_rows.columns else None,
            "quality_ok": int((quality == "ok").sum()) if quality is not None else None,
            "manual_captures": int((methods == "manual_capture").sum()) if methods is not None else None,
            "languages": sorted(all_rows["language"].dropna().unique().tolist())
            if "language" in all_rows.columns else [],
        },
        "banks": banks,
        "pages": _frame_rows(
            all_rows[[c for c in (
                "page_id", "bank", "product_family", "language", "collection_method",
                "capture_quality", "data_source",
            ) if c in all_rows.columns]]
        )[1],
        "commands": [
            "python3 scripts/run_collection.py --config scripts/collection_targets.yaml --method headless",
            "python3 scripts/import_captures.py --dir <folder> --merge-with data/processed/campaigns.csv",
        ],
        "robots_note": "Compliance: assert_can_fetch() checks robots.txt before each fetch (fail closed).",
    }

    columns, rows = _frame_rows(all_rows)
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "dataset": dataset.as_posix(),
        "product_family": scope.family,
        "validation": {"ok": bool(validation.ok), "warnings": list(validation.warnings[:6])},
        "dictionary": _dictionary_payload(fd),
        "dataset_table": {
            "columns": columns,
            "rows": rows,
            "page_count": int(len(all_rows)),
            "bank_count": int(all_rows["bank"].nunique()),
        },
        "collection": collection,
        "rubric": _rubric_payload(fd),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--product-family", default="auto")
    parser.add_argument("--focus", default="ing")
    parser.add_argument("--top-n", type=int, default=10)
    parser.add_argument("--trends-dir", type=Path, default=None)
    args = parser.parse_args()

    report, trends = build_report(args.dataset, family=args.product_family, focus=args.focus,
                                  top_n=args.top_n, trends_dir=args.trends_dir)
    operations = build_operations(args.dataset, family=args.product_family)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    operations_path = args.out.parent / OPERATIONS_NAME
    operations_path.write_text(json.dumps(operations, indent=2, ensure_ascii=False), encoding="utf-8")

    trends_path = args.out.parent / "trends.json"
    if trends:
        trends_path.write_text(json.dumps(trends, ensure_ascii=False), encoding="utf-8")

    scope = report["scope"]
    print(f"wrote {args.out}")
    print(f"  scope   : {scope['product_family_label']}: {scope['pages']} pages, "
          f"{len(scope['banks'])} banks, {scope['n_features']} features")
    print(f"  excluded: {[e['bank'] for e in scope['excluded']] or 'none'}")
    print(f"  headline: {report['headline']['focus']} {report['headline']['score']} "
          f"({report['headline']['verdict']})")
    print(f"  generated variants: {len(report['generated'])}")
    t = report.get("trends")
    if t:
        print(f"  trends  : {t['n_series']} weekly points -> {trends_path.name}")
    else:
        print("  trends  : the export not present - Trends tab will show an empty state")
    print(f"  operators: {operations_path}: {len(operations['dictionary'])} features, "
          f"{len(operations['dataset_table']['rows'])} dataset rows, "
          f"{len(operations['rubric']['raters'])} rubric sheets")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
