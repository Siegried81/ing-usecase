#!/usr/bin/env python3
"""Google Trends regional breakdown (Brussels/Flanders/Wallonia) per bank.

See the comparator/geo_trends.py docstring for the full picture. Requires
pytrends: pip install -r requirements-geo.txt

    python3 scripts/geo_trends.py
"""

from __future__ import annotations

import json
from pathlib import Path

import _bootstrap  # noqa: F401

from comparator.geo_trends import build_geo_dashboard

DEFAULT_OUT = Path("outputs/geo_trends.json")


def merge_with_earlier(results: dict, out: Path) -> dict:
    """This run's regions, with the earlier file's for a bank Google refused this time.

    Each bank is scaled on its own peak, so two banks from different runs mix safely.
    A refused call returns None, and writing it would lose the last good reading.
    """
    try:
        earlier = json.loads(out.read_text(encoding="utf-8")) if out.is_file() else {}
    except ValueError as exc:
        aside = out.replace(out.with_name(out.name + ".damaged"))
        print(f"  {out} is unreadable ({exc}), moved to {aside}")
        earlier = {}
    kept = [bank for bank, regions in results.items() if regions is None and earlier.get(bank)]
    if kept:
        print(f"  no answer this time, earlier values kept: {', '.join(kept)}")
    return {bank: regions or earlier.get(bank) for bank, regions in results.items()}


def main() -> int:
    results = merge_with_earlier(build_geo_dashboard(), DEFAULT_OUT)
    DEFAULT_OUT.parent.mkdir(parents=True, exist_ok=True)
    DEFAULT_OUT.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")

    for bank, regions in results.items():
        rendered = ", ".join(f"{r}={v}" for r, v in regions.items()) if regions else "no data (rate-limited, no pytrends, or no signal)"
        print(f"  {bank:<20} {rendered}")
    print(f"\nwrote {DEFAULT_OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
