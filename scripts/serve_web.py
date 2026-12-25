#!/usr/bin/env python3
"""Backend for the business web UI.

    python3 scripts/serve_web.py            # http://localhost:8000

The UI itself stays a static snapshot of the analysis. This server adds exactly
two things a snapshot cannot hold: the model calls that write recommendations,
and the model calls that turn a chosen subset of those recommendations into a
ten-page ING-styled website. It serves the generated site at /site/.

Design notes, because a demo server that lies is worse than no server:
  * Recommendations and the site are different jobs: recommendations are a
    single ~30s call, the site is ten parallel calls. The site runs in a
    background thread and the UI polls /api/site/status, so a browser refresh
    halfway through does not throw the work away.
  * Both artefacts are written to outputs/ as they complete, and reloaded at
    start-up, so restarting this process does not lose a generated site.
  * Nothing here re-derives a number. Recommendations read report.json; the
    site reads the recommendations. One direction only.
  * The two POST routes are the only ones that spend LLM credit. When the
    API_TOKEN environment variable is set they require a matching X-API-Token
    header; unset (local development), they stay open as before.
  * A failed model call is logged in full here and reported to the browser as
    a generic message: provider errors can carry URLs, key prefixes or paths.
  * Every page except /docs and /redoc carries a Content-Security-Policy. The
    generated site shares its origin with the UI, whose sessionStorage holds the API token, and the UI
    links to URLs that come from news and paper APIs.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import threading
from pathlib import Path

import _bootstrap  # noqa: F401
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from comparator import research  # The Research tab's live search
from comparator.collection.llm_extractor import LLMExtractionError
from comparator.recommendations import RecommendationSet, build_recommendations, select
from comparator.site_generator import _EXPLAIN_SCRIPT, PAGES, generate_site

REPO_ROOT = Path(__file__).resolve().parents[1]
REPORT_PATH = REPO_ROOT / "web" / "public" / "report.json"
OPERATIONS_PATH = REPORT_PATH.with_name("operations.json")
SITE_DIR = REPO_ROOT / "outputs" / "generated_site"
RECS_PATH = REPO_ROOT / "outputs" / "web_recommendations.json"
OUTPUTS_DIR = REPO_ROOT / "outputs"
CAPTURES_DIR = REPO_ROOT / "data" / "raw"

# The downloadable deliverables Streamlit offered on its Home page, in the same
# extensions - the generated site's HTML is browsable, not a download.
DOWNLOAD_SUFFIXES = (".png", ".csv", ".json", ".md")

app = FastAPI(title="ING campaign comparator — recommendations and site generation")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# The hash allows the one inline script the generated site carries (its
# explanation toggle), so no other inline script or javascript: link can run.
_EXPLAIN_HASH = base64.b64encode(hashlib.sha256(_EXPLAIN_SCRIPT.encode()).digest()).decode()
CSP = (f"default-src 'self'; script-src 'self' 'sha256-{_EXPLAIN_HASH}'; img-src 'self' data:; "
       "object-src 'none'; base-uri 'none'; frame-ancestors 'none'")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """Add the security headers.

    FastAPI's own /docs and /redoc pages load Swagger from a CDN with an inline
    script, so they go without the policy rather than widening it for the UI.
    """
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    if request.url.path not in ("/docs", "/redoc"):
        response.headers["Content-Security-Policy"] = CSP
    return response


log = logging.getLogger("serve_web")

MODEL_FAILURE = "The model call failed. The server log has the details."

_state_lock = threading.Lock()
_site_state: dict = {"status": "idle", "progress": 0, "total": len(PAGES), "page": None,
                     "error": None, "manifest": None}


def _read_report() -> dict:
    if not REPORT_PATH.is_file():
        raise HTTPException(
            status_code=503,
            detail="No report.json yet. Run: python3 scripts/export_web_report.py",
        )
    return json.loads(REPORT_PATH.read_text(encoding="utf-8"))


def _load_recommendations() -> dict | None:
    if RECS_PATH.is_file():
        return json.loads(RECS_PATH.read_text(encoding="utf-8"))
    return None


def _save_recommendations(payload: dict) -> None:
    RECS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RECS_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def _load_site_manifest() -> dict | None:
    manifest = SITE_DIR / "manifest.json"
    # A manifest without its pages describes a site that does not exist.
    if manifest.is_file() and (SITE_DIR / "index.html").is_file():
        return json.loads(manifest.read_text(encoding="utf-8"))
    return None


def require_token(x_api_token: str | None = Header(default=None)) -> None:
    """Gate for the routes that spend LLM credit.

    Read from the environment on every call rather than at import, so a test or
    a restarted container picks up the current value. The comparison is
    constant-time so the token cannot be guessed byte by byte from timings.
    """
    expected = os.getenv("API_TOKEN")
    if not expected:
        return None
    if not x_api_token or not hmac.compare_digest(x_api_token.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Missing or wrong X-API-Token.")
    return None


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "report": REPORT_PATH.is_file(), "site": (SITE_DIR / "index.html").is_file()}


@app.get("/api/recommendations")
def get_recommendations() -> dict:
    """The saved set, normalised through RecommendationSet.

    Going through from_dict rather than returning the file
    verbatim is what drops entries a saved set carries but this version can no
    longer represent - a search-interest recommendation written before the
    model stopped writing them would otherwise render as an analysis one.
    """
    saved = _load_recommendations()
    if saved is None:
        return {"available": False, "recommendations": [], "summary": None}
    return {"available": True, **RecommendationSet.from_dict(saved).to_dict()}


class RecommendationRequest(BaseModel):
    include_reputation: bool = False


@app.post("/api/recommendations/generate", dependencies=[Depends(require_token)])
def post_recommendations(request: RecommendationRequest | None = None) -> dict:
    """One model call over the analysis snapshot. Synchronous; the UI shows a wait state.

    `include_reputation` adds news headline themes. No separate
    file to load - report.json already carries the reputation dashboard - so a
    missing signal surfaces through the LLMExtractionError -> 502 path rather
    than a pre-flight check.
    """
    include_reputation = bool(request and request.include_reputation)
    try:
        result = build_recommendations(
            _read_report(), include_reputation=include_reputation,
        )
    except LLMExtractionError as exc:
        log.exception("recommendation call failed")
        raise HTTPException(status_code=502, detail=MODEL_FAILURE) from exc
    payload = result.to_dict()
    _save_recommendations(payload)
    return {"available": True, **payload}


class SiteRequest(BaseModel):
    recommendation_ids: list[str] = Field(default_factory=list)
    language: str = "fr"
    # Explained mode: each section that implements a recommendation is rendered
    # with a glowing box and a note saying which one and why.
    explain: bool = False


@app.post("/api/site/generate", dependencies=[Depends(require_token)])
def post_site_generate(request: SiteRequest) -> dict:
    saved = _load_recommendations()
    if saved is None:
        raise HTTPException(status_code=409, detail="Generate recommendations first.")

    full = RecommendationSet.from_dict(saved)
    if request.recommendation_ids:
        chosen = select(full, request.recommendation_ids)
        if not chosen.recommendations:
            raise HTTPException(status_code=400, detail="None of the selected ids exist.")
    else:
        chosen = full

    # Read BEFORE claiming the "generating" slot: a missing report.json raised
    # its 503 after the state was set, and nothing ever reset it - every later
    # request got "already being generated" until the server was restarted.
    report = _read_report()

    with _state_lock:
        if _site_state["status"] == "generating":
            raise HTTPException(status_code=409, detail="A site is already being generated.")
        _site_state.update(status="generating", progress=0, total=len(PAGES), page=None,
                           error=None, manifest=None)

    def on_progress(done: int, total: int, slug: str) -> None:
        with _state_lock:
            _site_state.update(progress=done, total=total, page=slug)

    def run() -> None:
        try:
            manifest = generate_site(
                report, chosen, language=request.language, explain=request.explain,
                out_dir=SITE_DIR, on_progress=on_progress,
            )
            with _state_lock:
                _site_state.update(status="ready", manifest=manifest, page=None)
        except Exception:  # noqa: BLE001 - any failure must end the "generating" state
            log.exception("site generation failed")
            with _state_lock:
                _site_state.update(status="error", error=MODEL_FAILURE)

    threading.Thread(target=run, name="site-generator", daemon=True).start()
    return {"status": "generating", "total": len(PAGES),
            "recommendations": [r.id for r in chosen.recommendations]}


@app.get("/api/site/status")
def get_site_status() -> dict:
    with _state_lock:
        state = dict(_site_state)
    manifest = state.get("manifest") or _load_site_manifest()
    ready = (SITE_DIR / "index.html").is_file()
    status = state["status"]
    if status == "idle" and manifest and ready:
        status = "ready"
    return {
        "status": status,
        "progress": state.get("progress", 0),
        "total": state.get("total", 0),
        "page": state.get("page"),
        "error": state.get("error"),
        "ready": ready,
        "manifest": manifest,
        "site_url": "site/index.html" if ready else None,
    }


SITE_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/site", StaticFiles(directory=str(SITE_DIR), html=True), name="site")


# ---------------------------------------------------------------------------
# Read-only views carried over from the Streamlit dashboard.
# These serve files the static bundle cannot: a live search, the generated
# deliverables, and the raw page captures. Nothing here writes.
# ---------------------------------------------------------------------------


@app.get("/api/research/search")
def get_research(q: str, limit: int = 5) -> dict:
    """Semantic Scholar paper search, for sourcing claims in the narrative.

    `search_papers` never raises and returns [] on a rate limit, so an empty
    list is reported as "nothing back" in the UI rather than an error - the
    same honest state the Streamlit page showed.
    """
    query = q.strip()
    if not query:
        raise HTTPException(status_code=400, detail="Empty query.")
    limit = max(1, min(int(limit), 20))
    return {"papers": research.search_papers(query, limit=limit), "available": True}


def _download_files() -> list[Path]:
    if not OUTPUTS_DIR.is_dir():
        return []
    return sorted(
        p for p in OUTPUTS_DIR.iterdir()
        if p.is_file() and p.suffix in DOWNLOAD_SUFFIXES
    )


@app.get("/api/downloads")
def get_downloads() -> dict:
    return {
        "available": True,
        "files": [
            {"name": p.name, "kind": p.suffix.lstrip("."), "bytes": p.stat().st_size}
            for p in _download_files()
        ],
    }


@app.get("/api/downloads/{name}")
def get_download(name: str) -> FileResponse:
    # basename only: a crafted name must not escape outputs/. Path('..').name is '..', so it is rejected explicitly.
    if name in ("", ".", "..") or name != Path(name).name:
        raise HTTPException(status_code=400, detail="Invalid file name.")
    path = OUTPUTS_DIR / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"{name} not found in outputs/.")
    return FileResponse(path, filename=name)


def _dataset_captures(bank: str) -> list[Path]:
    """The bank's usable screenshots in the exported dataset, or data/raw/<bank>/ without a readable export.

    A side dataset keeps its captures in its own folder (run_collection.py), so the
    bank name alone would show a page of the main dataset.
    """
    try:
        rows = json.loads(OPERATIONS_PATH.read_text(encoding="utf-8"))["dataset_table"]["rows"]
    except (OSError, ValueError):
        return list((CAPTURES_DIR / bank).glob("*.png"))
    # A dataset written on Windows holds backslashes.
    paths = [(REPO_ROOT / row["screenshot_path"].replace("\\", "/")).resolve()
             for row in rows if row.get("bank") == bank and row.get("screenshot_path")
             and row.get("capture_quality") != "unusable"]
    return [p for p in paths if p.is_relative_to(CAPTURES_DIR.resolve())]


@app.get("/api/capture/{bank}")
def get_capture(bank: str) -> FileResponse:
    """First screenshot for a bank, as the profiles page showed in Streamlit."""
    # '..' passes the basename check but would resolve to the parent folder.
    if bank in ("", ".", "..") or bank != Path(bank).name:
        raise HTTPException(status_code=400, detail="Invalid bank.")
    for png in sorted(_dataset_captures(bank)):
        if png.is_file():
            return FileResponse(png, filename=png.name)
    raise HTTPException(status_code=404, detail=f"No capture for {bank}.")


# ---------------------------------------------------------------------------
# The built React UI, served last.
#
# Registered AFTER every /api route and after /site on purpose: Starlette
# matches routes in registration order, so a mount at "/" declared earlier
# would swallow the API. Declared here it only catches what nothing else
# claimed.
#
# Optional by design. In development the UI is served by Vite on :5173 and
# talks to this process through the proxy in web/vite.config.ts, so web/dist
# does not exist and must not be required - a missing bundle leaves the API
# working exactly as before. It is built in CI and in the Docker image, which
# is where serving it from here actually matters: one process, one port, no
# static server in front.
# ---------------------------------------------------------------------------
UI_DIR = REPO_ROOT / "web" / "dist"
if UI_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(UI_DIR), html=True), name="ui")


def main() -> int:
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    # Without a handler the full tracebacks of failed model calls, which the
    # browser no longer sees, would have nowhere to go.
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    print(f"recommendations + site backend on http://{args.host}:{args.port}")
    print(f"  report : {REPORT_PATH}")
    print(f"  site   : {SITE_DIR}")
    print(f"  ui     : {UI_DIR if UI_DIR.is_dir() else 'not built (npm run build in web/)'}")
    print(f"  token  : {'required on the LLM routes' if os.getenv('API_TOKEN') else 'off (API_TOKEN unset)'}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
