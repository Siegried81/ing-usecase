"""Academic paper search - an on-demand lookup, not a pipeline step.

The brief itself calls Semantic Scholar "Optionnel"
and names no concrete per-bank metric to compute from it (unlike personas,
cross-sell, or news themes, which all have a defined output shape). Building
a report.json section or an automatic per-bank/per-insight citation around
"articles that exist" with no metric would still be inventing scope nobody
asked for - so this function stays a plain search.

It is used by streamlit_app.py's Research page (a search box, run on demand by
whoever is writing the business narrative), not by
report.json or the FastAPI/React UI, and still no per-bank metric. The
distinction that matters is manual/on-demand vs. automatic-and-cited-as-
evidence: a human deciding a search result is relevant to what they are
writing is fine, an unreviewed feature-name-to-paper match presented as
"supporting evidence" in the report would not be.

No API key is required for Semantic Scholar's public Graph API at low volume;
SEMANTIC_SCHOLAR_API_KEY only raises the rate limit, so this degrades to
"works anyway, just slower" rather than "unavailable" when unset.
"""

from __future__ import annotations

import os
from urllib.parse import urlparse

import requests

SEMANTIC_SCHOLAR_URL = "https://api.semanticscholar.org/graph/v1/paper/search"


def search_papers(query: str, *, limit: int = 5, api_key: str | None = None, timeout: int = 20) -> list[dict]:
    """Up to `limit` papers matching `query` - title, abstract, url, year.

    Empty list on any failure - never raises. This is a research convenience,
    not something the pipeline depends on.
    """
    api_key = api_key or os.getenv("SEMANTIC_SCHOLAR_API_KEY")
    headers = {"x-api-key": api_key} if api_key else {}
    try:
        response = requests.get(
            SEMANTIC_SCHOLAR_URL,
            params={"query": query, "limit": limit, "fields": "title,abstract,url,year"},
            headers=headers,
            timeout=timeout,
        )
        response.raise_for_status()
        papers = response.json().get("data", [])
    except requests.RequestException:
        return []
    # The UI renders url as a link, so anything but http(s) (javascript:) is dropped.
    return [
        {
            "title": p.get("title"),
            "abstract": p.get("abstract"),
            "url": p.get("url") if urlparse(p.get("url") or "").scheme in ("http", "https") else None,
            "year": p.get("year"),
        }
        for p in papers
    ]
