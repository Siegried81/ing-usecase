"""Each labelled row says which prompt it was labelled with."""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from comparator.collection import llm_extractor  # noqa: E402
from comparator.dictionary import load_dictionary  # noqa: E402
from comparator.limitations import assess  # noqa: E402
from comparator.schema import validate  # noqa: E402


def test_the_version_covers_the_page_template_and_the_cut():
    """Recomputed from what is really sent, so the hash cannot leave a part out."""
    import hashlib

    sent = llm_extractor.SYSTEM_PROMPT + (
        f"Page text (truncated): {'x' * llm_extractor.PAGE_TEXT_LIMIT}\n\n"
        "Image count on page: 0\nContains animation/video: False\nProduct family: "
    )
    assert hashlib.sha256(sent.encode("utf-8")).hexdigest()[:12] == llm_extractor.PROMPT_VERSION


@pytest.mark.parametrize(("versions", "sources", "warned"), [
    (["v1", "v1"], ["real", "real"], False),
    ([None, None], ["real", "real"], False),
    (["v1", "v2"], ["real", "real"], True),
    (["v1", None], ["real", "real"], True),
    (["v1", None], ["real", "llm_generated"], False),
])
def test_mixed_prompts_are_reported_by_the_check_and_the_limitations(versions, sources, warned):
    df = pd.DataFrame({"bank": "ing", "product_family": "loan", "captured_at": "2026-09-21", "extraction_model": "m",
                       "prompt_version": versions, "data_source": sources})
    fd = load_dictionary()
    assert any("MORE THAN ONE prompt" in w for w in validate(df, fd).warnings) is warned
    assert any("more than one prompt" in m for m in assess(df, fd)["material"]) is warned


def test_a_bank_labelled_before_the_column_existed_is_not_asked_for_a_reason():
    df = pd.DataFrame({"bank": ["ing", "kbc"], "extraction_model": "m", "prompt_version": ["v1", None]})
    warnings = validate(df, load_dictionary()).warnings
    assert not any("entirely missing" in w and "prompt_version" in w for w in warnings)
