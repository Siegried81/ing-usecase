"""Fills the model_assisted fields with ONE structured call per page.

Env-var names follow .env.example rather than inventing a second set. Only its
LLM section is relevant here - the market-data/news/academic keys belong to
another repo.

Provider ORDER is DEEPSEEK_API_KEY -> GROQ_API_KEY[_2/_3] -> OPENROUTER_API_KEY
-> CEREBRAS_API_KEY -> SAMBANOVA_API_KEY -> OLLAMA_HOST, DeepSeek first per
Decision 6 below (pinned labelling model, docs/decisions.md). Kept in step with
_PROVIDERS, so the docstring cannot silently disagree with the code.

WHY ONE CALL, NOT AN AGENT: same reasoning as the rest of this project (see
README "why a chain, not an agent"). Every page gets the same fixed prompt and
schema, applied identically - consistency across banks is the point, not
autonomous tool use. This is a feature-extraction call, nothing decides
anything here.

Providers are called via their OpenAI-compatible chat-completions endpoint
directly (requests), so this needs no per-provider SDK.

The default model names for OpenRouter/Cerebras/SambaNova were
originally guessed and flagged as unverified - replaced with the values from
the reference portfolio_forecasting .env.example (qwen/qwen3-4b:free / gpt-oss-120b
/ gpt-oss-120b), which are known to work. Base URLs are still worth a quick
check against each provider's current docs if a call starts failing.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time

import requests
from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

from comparator.collection.render import RETRY_BACKOFF_S, RETRY_STATUSES

logger = logging.getLogger(__name__)

# Load environment variables via python-dotenv.
load_dotenv()

SYSTEM_PROMPT = """You are extracting structured features from a bank campaign page for a
comparison across several banks. Apply the SAME criteria to every bank - consistency across
banks matters more than being generous to any single one.

Return ONLY a JSON object with exactly these keys:
- "primary_product": string, the specific product named on the page, in the page's own words
- "dominant_image_type": one of "photo", "illustration", "render_3d", "icon_only", "none"
- "people_present": boolean, whether any image on the page shows people
- "imagery_register": one of "lifestyle", "product", "abstract", "mixed", "none"
- "institutional_trust_signal_present": boolean, does the page invoke tenure, customer count,
  or ownership backing (e.g. state ownership) as a trust/safety argument
- "youth_student_targeting": boolean, is a junior/student account or youth-oriented offer promoted
- "secondary_bank_positioning": boolean, does the bank frame itself as an ADDITION to an existing
  bank ("keep your bank, add us") rather than a full replacement
- "expat_cross_border_targeting": boolean, does the page target expats/international clients
- "branch_network_cited_as_benefit": boolean, does the page explicitly cite branch/ATM network
  size as an advantage
- "first_time_investor_targeting": boolean, does the page frame investing as a first step for a
  novice (beginner glossary, low/no minimum amount) rather than assuming existing experience
- "senior_preretirement_targeting": boolean, does the page target a pre-retirement/senior life
  stage (pension planning, wealth transfer or succession, end-of-career estate management)
- "benefit_framing": one of "rational", "emotional", "mixed" - is the offer argued with figures,
  with feelings, or both
- "fab_level": one of "feature", "advantage", "benefit" - dominant level of the
  feature-advantage-benefit ladder ("3.2% gross annual" is a feature; "your money works while
  you sleep" is a benefit)
- "audience_segment": one of "retail", "professional", "mixed" - does the page address an
  individual, a professional/self-employed activity, or both
- "is_bundled_offer": boolean, does the page push a bundle (account + card + insurance +
  investment) in the same funnel, rather than one isolated product
- "cross_sell_delivery_model": one of "internal_advisor_led", "partner_addon_digital",
  "not_applicable" - when something is cross-sold, is it an in-house product with a dedicated
  advisor, a digital add-on distributed through a third-party partner with no advisor, or is
  nothing cross-sold on this page
- "rate_framing": one of "base_rate", "promo_bonus", "capped_tiered", "not_shown" - is the
  headline rate the regulated base rate, a promotional bonus, a capped/tiered rate presented as
  the full rate, or is no rate shown
- "primary_cta_type": one of "self_service_online", "book_advisor_or_branch", "other" - is the
  primary call to action self-service online, booking an advisor/branch visit, or something else
- "switching_framing": one of "retention_reassurance", "acquisition_encouragement",
  "not_applicable" - does the message reassure against switching away, actively encourage
  switching in, or is this not applicable
- "regulatory_disclosure_prominence": one of "prominent", "present_not_prominent", "absent",
  "not_applicable" - how visible is the disclosure that actually applies to THIS PAGE'S product
  family (given below): APR/TAEG for a mortgage, the deposit guarantee scheme for a
  term_account/savings_account, a capital-at-risk warning for an investment product. Use
  "not_applicable" when no such disclosure is expected for this product (e.g. a plain current
  account pack with no credit component) - do NOT score "absent" in that case, and do NOT expect
  a TAEG on a savings/term account (TAEG is a credit-only disclosure, savings accounts don't have
  one)
- "hidden_conditions_behind_free_claim": boolean, is "free" the headline claim while conditions
  (minimum balance, usage requirement) sit in small print
- "esg_claim_specificity": one of "no_claim", "vague_adjective_only",
  "backed_by_reference_or_figure" - does a sustainability claim carry a verifiable reference or
  figure, is it an adjective only, or is it absent
- "green_product_specific_benefit": boolean, is a concrete financial benefit (e.g. a rate
  discount) explicitly tied to a green/energy-performance criterion, vs a generic sustainability
  claim
- "fast_digital_onboarding_claim": boolean, does the page claim a fast, frictionless digital
  account-opening process (e.g. "open an account in 5 minutes", no branch visit needed, instant
  approval)
- "target_personas": array of zero or more of "student", "family", "entrepreneur_self_employed",
  "expat", "investor", "retiree", "digital_nomad", "mass_market" - which customer personas this
  page's copy/imagery explicitly addresses. Empty array if none clearly targeted.
- "cross_sold_products": array of zero or more of "term_account", "current_account_pack",
  "savings_account", "mortgage", "investment", "pension", "insurance", "credit_card",
  "partner_perk", "other" - OTHER products (besides this page's own) that are cross-sold or
  cross-referenced on this page. Use "insurance" for any insurance product (travel, cyber,
  purchase, delivery, home, car, life...), "credit_card" for a Visa/Mastercard offer, and
  "partner_perk" for a non-banking benefit bundled in (a streaming or delivery subscription,
  a cashback or partner-discount programme). Use "other" only for something none of these
  cover. List each distinct product once. Never include this page's own
  product family. Empty array if nothing else is cross-sold.
- "subscription_style_framing": boolean, are the account tiers framed as a subscription/plan
  (like a phone or streaming service, e.g. "abonnement", "plan") rather than a traditional
  banking "pack"

No preamble, no markdown fences, JSON only."""


class ModelAssistedFields(BaseModel):
    primary_product: str
    dominant_image_type: str
    people_present: bool
    imagery_register: str
    institutional_trust_signal_present: bool
    youth_student_targeting: bool
    secondary_bank_positioning: bool
    expat_cross_border_targeting: bool
    branch_network_cited_as_benefit: bool
    first_time_investor_targeting: bool
    senior_preretirement_targeting: bool
    benefit_framing: str
    fab_level: str
    audience_segment: str
    is_bundled_offer: bool
    cross_sell_delivery_model: str
    rate_framing: str
    primary_cta_type: str
    switching_framing: str
    regulatory_disclosure_prominence: str
    hidden_conditions_behind_free_claim: bool
    esg_claim_specificity: str
    green_product_specific_benefit: bool
    fast_digital_onboarding_claim: bool
    target_personas: list[str] = []  # New field, see feature_dictionary.yaml
    cross_sold_products: list[str] = []  # New field, see feature_dictionary.yaml
    subscription_style_framing: bool = False  # New field, see feature_dictionary.yaml


# The pinned model's default name, in one place (generation.pinned_model() reuses it).
DEEPSEEK_DEFAULT_MODEL = "deepseek-flash"


class LLMExtractionError(Exception):
    """Raised when every provider fails or the response can't be validated."""


# (provider name, env var prefix, chat-completions URL, model env var, default model)
# DeepSeek first: it is the pinned model (Decision 6), so every bank is labelled
# by the same judge. The rest is a fallback chain; a fallback is recorded in
# extraction_model, never silent, and schema.validate() warns on mixed models.
_PROVIDERS = [
    # DEEPSEEK_MODEL in .env overrides the default.
    ("deepseek", "DEEPSEEK_API_KEY", None, "DEEPSEEK_MODEL", DEEPSEEK_DEFAULT_MODEL),
    ("groq", "GROQ_API_KEY", "https://api.groq.com/openai/v1/chat/completions", "GROQ_MODEL", "openai/gpt-oss-120b"),
    # Default model ids checked against each provider's model listing.
    ("openrouter", "OPENROUTER_API_KEY", "https://openrouter.ai/api/v1/chat/completions", "OPENROUTER_MODEL", "qwen/qwen3-4b:free"),
    ("cerebras", "CEREBRAS_API_KEY", "https://api.cerebras.ai/v1/chat/completions", "CEREBRAS_MODEL", "gpt-oss-120b"),
    ("sambanova", "SAMBANOVA_API_KEY", "https://api.sambanova.ai/v1/chat/completions", "SAMBANOVA_MODEL", "gpt-oss-120b"),
]

DEEPSEEK_DEFAULT_BASE_URL = "https://api.deepseek.com"


def _provider_url(name: str, url: str | None) -> str:
    """DeepSeek's base URL is configurable, so it is resolved at call time."""
    if name == "deepseek":
        base = os.getenv("DEEPSEEK_BASE_URL", DEEPSEEK_DEFAULT_BASE_URL).rstrip("/")
        return f"{base}/chat/completions"
    return url


def _groq_keys() -> list[str]:
    keys = [os.getenv("GROQ_API_KEY"), os.getenv("GROQ_API_KEY_2"), os.getenv("GROQ_API_KEY_3")]
    return [k for k in keys if k]


def _call_openai_compatible(url: str, api_key: str, model: str, user_prompt: str, *, system_prompt: str = SYSTEM_PROMPT, timeout: int = 30) -> str:
    """One chat-completions call to an OpenAI-compatible provider; returns the answer text.

    DeepSeek gets ``"thinking": {"type": "enabled"}`` spelled out. Thinking is
    DeepSeek's documented default, which these calls relied on without saying
    so; naming it keeps the labelling mode fixed for the pinned model (D6) if
    DeepSeek changes that default. In thinking mode DeepSeek ignores
    ``temperature``, so the 0 below has no effect there. Other providers don't
    know the field and never get it.
    """
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0,
    }
    if "api.deepseek.com" in url:
        payload["thinking"] = {"type": "enabled"}
    response = requests.post(
        url,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=payload,
        timeout=timeout,
    )
    response.raise_for_status()
    return _content_of(response)


def _content_of(response: requests.Response) -> str:
    """The message text of an OpenAI-compatible answer.

    A provider can return HTTP 200 with an error object or an empty choices
    list (quota pages, gateway errors). That used to raise KeyError/IndexError
    straight out of the fallback loop, skipping every remaining provider; it is
    now a RequestException like any other failed call, so the chain moves on.
    The token usage is logged because it is what a call costs.
    """
    try:
        body = response.json()
        content = body["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise requests.RequestException(f"malformed response body: {exc!r}") from exc
    if not isinstance(content, str):
        raise requests.RequestException("response content is not text")
    logger.info("model %s answered, usage: %s", body.get("model"), body.get("usage"))
    return content


def _call_ollama(user_prompt: str, *, system_prompt: str = SYSTEM_PROMPT, timeout: int = 60) -> str:
    host = os.getenv("OLLAMA_HOST", "http://localhost:11434")
    model = os.getenv("OLLAMA_MODEL", "llama3.1")
    response = requests.post(
        f"{host}/v1/chat/completions",
        json={
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0,
        },
        timeout=timeout,
    )
    response.raise_for_status()
    return _content_of(response)


def _call_llm(user_prompt: str, *, system_prompt: str = SYSTEM_PROMPT, timeout: int = 30) -> tuple[str, str]:
    """Try each provider in order; return (response_text, "provider/model").

    Now returns WHICH model answered, so the caller can record it
    (Decision 6). Previously the fallback was invisible - a run that started on
    one provider and finished on another produced a dataset that looked
    uniformly labelled but was not.

    The pinned model is retried on a transient failure (rate limit, server
    error, dropped connection) before the chain moves on, because moving on
    changes the judge. An answer that stalls halfway counts as a dropped connection
    on a short timeout (labelling); on a long one, three waits would freeze the page.
    A provider that sends nothing before the timeout is not retried: it already cost
    its full wait. The fallbacks are not retried: the next key or provider is the
    retry. Each failure is logged, so a run that fell back also says why.
    """
    errors: list[str] = []

    for name, env_key, url, model_env, default_model in _PROVIDERS:
        keys = _groq_keys() if name == "groq" else [os.getenv(env_key)]
        keys = [k for k in keys if k]
        if not keys:
            continue
        model = os.getenv(model_env, default_model)
        resolved_url = _provider_url(name, url)
        delays = RETRY_BACKOFF_S if name == "deepseek" else ()
        for key in keys:
            for delay in (*delays, None):
                try:
                    text = _call_openai_compatible(resolved_url, key, model, user_prompt, system_prompt=system_prompt, timeout=timeout)
                    return text, f"{name}/{model}"
                except (requests.RequestException, UnicodeEncodeError) as exc:
                    # A key with a line break or a non-Latin-1 character cannot be sent.
                    # requests quotes the whole header, key included, in the first case.
                    malformed = isinstance(exc, (requests.exceptions.InvalidHeader, UnicodeEncodeError))
                    reason = f"{name}: {'malformed API key' if malformed else exc}"
                    errors.append(reason)
                    status = getattr(getattr(exc, "response", None), "status_code", None)
                    # requests reports a stalled answer as a ConnectionError, not a Timeout.
                    long_stall = timeout > 60 and "timed out" in str(exc)
                    dropped = (isinstance(exc, (requests.ConnectionError, requests.exceptions.ChunkedEncodingError))
                               and not isinstance(exc, requests.Timeout) and not long_stall)
                    if delay is None or not (dropped or status in RETRY_STATUSES):
                        logger.warning("%s - trying the next provider", reason)
                        break
                    logger.warning("%s - retrying in %ss", reason, delay)
                    time.sleep(delay)

    try:
        return _call_ollama(user_prompt, system_prompt=system_prompt, timeout=timeout), f"ollama/{os.getenv('OLLAMA_MODEL', 'llama3.1')}"
    except requests.RequestException as exc:
        errors.append(f"ollama: {exc}")
        logger.warning("ollama: %s - no provider left", exc)

    raise LLMExtractionError(f"every provider failed: {'; '.join(errors)}")


# Characters of page text sent to the model. Real pages
# carry 950-5,000 words (~6-30k characters), so the model sees the top of the
# page only - small print, disclaimers and footer cross-sell usually sit below
# this cut. Kept as-is so existing rows stay comparable; raising it is a team
# decision that means re-extracting every page.
PAGE_TEXT_LIMIT = 3000


def _user_prompt(page_text: str, *, image_count: int, has_animation: bool, product_family: str) -> str:
    """The per-page half of the prompt. Its own function so PROMPT_VERSION covers it."""
    return (
        f"Page text (truncated): {page_text[:PAGE_TEXT_LIMIT]}\n\n"
        f"Image count on page: {image_count}\n"
        f"Contains animation/video: {has_animation}\n"
        f"Product family: {product_family}"
    )


# Written to every labelled row as prompt_version. A hash rather than a number to
# bump by hand: rewording the instructions, the per-page template or the cut
# changes it, so two rows with the same value were asked the same question. The
# sample text is longer than the cut, so the cut is part of the hash.
PROMPT_VERSION = hashlib.sha256(
    (SYSTEM_PROMPT + _user_prompt(
        "x" * 100_000, image_count=0, has_animation=False, product_family="",
    )).encode("utf-8")
).hexdigest()[:12]


def _check_against_dictionary(fields: ModelAssistedFields) -> None:
    """Refuse a categorical or list value the feature dictionary does not allow.

    The pydantic model only checks types (str, bool, list), so an off-list
    label ("very_prominent", "students") used to pass here and fail much later
    in schema.validate(), after the row was written. Checked now, it becomes a
    retry like any other malformed answer. The dictionary stays the contract.
    """
    from comparator.dictionary import load_dictionary  # local: keeps import light

    fd = load_dictionary()
    for name, value in fields.model_dump().items():
        if name not in fd or not fd[name].values:
            continue
        allowed = set(fd[name].values)
        members = value if isinstance(value, list) else [value]
        if (fd[name].is_categorical or fd[name].is_list) and not set(members) <= allowed:
            raise ValueError(f"{name}: {sorted(set(members) - allowed)} not in the dictionary's values")


def extract_model_assisted(
    page_text: str, *, image_count: int, has_animation: bool, product_family: str, retries: int = 1
) -> ModelAssistedFields:
    """Run the extraction with validation + one retry on a bad response.

    Product_family is now required - regulatory_disclosure_prominence
    cannot be judged without knowing which disclosure is even expected (TAEG only
    applies to a mortgage, not a savings account); see its dictionary entry.
    """
    fields, _model = extract_model_assisted_with_provenance(
        page_text, image_count=image_count, has_animation=has_animation,
        product_family=product_family, retries=retries,
    )
    return fields


def extract_model_assisted_with_provenance(
    page_text: str, *, image_count: int, has_animation: bool, product_family: str, retries: int = 1
) -> tuple[ModelAssistedFields, str]:
    """Same as extract_model_assisted, but also returns "provider/model".

    run_collection.py needs the provider/model string to write
    extraction_model into the row. extract_model_assisted() stays as a thin
    wrapper for callers that only want the fields.
    """
    user_prompt = _user_prompt(
        page_text, image_count=image_count, has_animation=has_animation, product_family=product_family,
    )
    last_error: Exception | None = None
    for _ in range(retries + 1):
        raw, model_id = _call_llm(user_prompt)
        cleaned = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        try:
            fields = ModelAssistedFields.model_validate(json.loads(cleaned))
            _check_against_dictionary(fields)
            return fields, model_id
        except (json.JSONDecodeError, ValidationError, ValueError) as exc:
            last_error = exc
            continue
    raise LLMExtractionError(f"could not get a valid structured response after {retries + 1} attempt(s): {last_error}")
