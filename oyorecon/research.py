"""Research unknown entities so classification stops guessing.

WHY
    The AI kept re-guessing the same large recurring counterparty: a
    pass-through in one run, an unidentified credit in the next. It was not
    being careless — it simply did not know who the organisation was, so every
    run re-decided from the narration alone. One search settles it for good.

    A fact looked up once and remembered beats a judgement re-made every run.

WHAT IT SENDS
    Entity names and narration fragments ONLY — never amounts, account numbers,
    balances or staff names. The reconciliation data itself never leaves the
    machine; only the question "what is this organisation?" does.

DETERMINISM
    Findings are cached to disk and reused, so a classification grounded in
    research does not change between runs. The cache is the knowledge base: it
    grows per client and makes the system cheaper and more certain over time.
"""
from __future__ import annotations

from . import policy

import json
import re
from pathlib import Path
from typing import Optional

from .config import settings

CACHE_FILENAME = "_research.json"

# Never send anything that looks like money, an account, or a person's details.
# Currency-agnostic on purpose: a filter that only knows one client's currency
# would happily leak another client's amounts.
_BLOCK = re.compile(
    r"\d{6,}"                          # account / reference numbers
    r"|\d[\d,]*\.\d{2}"                # money amounts
    r"|[^\w\s]\s*\d[\d,]*"             # any currency symbol followed by digits
    r"|\b[A-Z]{3}\s*\d[\d,]*",         # any ISO currency code followed by digits
    re.I)


def _cache_path() -> Path:
    return settings.output_dir / CACHE_FILENAME


def load_cache() -> dict:
    p = _cache_path()
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — a corrupt cache just means re-research
        return {}


def save_finding(term: str, finding: dict) -> None:
    cache = load_cache()
    cache[term.upper()] = finding
    try:
        p = _cache_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(cache, indent=1, ensure_ascii=False),
                     encoding="utf-8")
    except Exception:  # noqa: BLE001 — failing to cache must not fail a run
        pass


def is_safe_to_send(term: str) -> bool:
    """Only entity-shaped text leaves the machine. Anything carrying digits that
    could be money or an account is refused outright."""
    return bool(term) and not _BLOCK.search(term)


def extract_entities(narrations: list[str], min_count: int = 3) -> list[str]:
    """Recurring ALL-CAPS words in narrations that we cannot already explain.

    A name that appears in many lines and means nothing to the rule table is
    exactly what is worth one lookup — it will be driving a whole pile of
    'unidentified' items.
    """
    from collections import Counter
    stop = {"REV", "NIP", "VAT", "COMM", "FT", "IFO", "TRF", "TRANSFER", "BANK",
            "CHARGES", "LEVY", "EMTL", "SMS", "ALERT", "PAYMENT", "CREDIT",
            "DEBIT", "INSTRUCTION", "AMNT", "FEE", "CHEQUE", "CLEARING", "LTD",
            "LIMITED", "AND", "THE", "FOR", "FROM", "STATE", "BOARD"}
    # The account holder's own name is not an unknown counterparty. It appears
    # in a large share of narrations ("... IFO <the organisation>"), so without this
    # ranks top and we burn a lookup asking who our own client is — and get an
    # answer describing them paying themselves. Derived from the configured
    # client, so it adapts per deployment instead of naming anyone here.
    stop |= {w for w in re.findall(r"\b[A-Z]{3,}\b",
                                   (settings.client_context or "").upper())}

    counts: Counter[str] = Counter()
    for n in narrations:
        for word in re.findall(r"\b[A-Z]{3,}\b", (n or "").upper()):
            if word not in stop:
                counts[word] += 1
    known = {k.upper() for k in load_cache()}
    return [w for w, c in counts.most_common(20)
            if c >= min_count and w not in known][:8]


# ---------------------------------------------------------------------------
# Tool-use policy — WHEN to reach for research, and HOW to use what comes back.
# This is guidance the agent reads, not a call site we hard-wire, so it holds
# for any client's documents rather than one organisation's quirks.
# ---------------------------------------------------------------------------

TOOL_POLICY = """WHEN TO RESEARCH A TERM

Research is for names you cannot place, not for terms you already understand.
Reach for it when ALL of these hold:
  * the term recurs across several lines (a one-off is not worth a lookup), or
    it carries a large share of the unexplained value;
  * no rule in the classification table already covers it;
  * it is not already in the research cache;
  * knowing who they are would actually change how you classify the item.

Do NOT research: generic banking vocabulary (VAT, COMM, LEVY, REV, transfer
fees), a person's name, or anything you can already classify confidently.

HOW TO ASK

Send the entity name together with the context that disambiguates it:
  * who the account holder is (organisation, country, industry);
  * the DIRECTION of the money — is this entity paying the account holder, or
    being paid by them? Direction is decisive: the same organisation can be a
    supplier when money goes out and a funder or collection agent when money
    comes in. Omit it and the answer will describe the wrong relationship.
  * one representative narration, so the phrasing is interpreted in context.

Never send amounts, balances, account numbers, or staff names. The question is
"who is this organisation?", never "what did they pay?".

HOW TO USE THE ANSWER

Research is EVIDENCE, not proof.
  * Where the research conflicts with what the transactions plainly show, the
    TRANSACTIONS WIN. If the sources call an entity a supplier but the money is
    consistently flowing IN from them, they are acting as a payer here — say so
    and classify on the observed direction.
  * A finding raises your confidence; it does not by itself settle a large or
    unusual item. Anything material still goes to a human to confirm.
  * If the sources do not establish the entity, leave it unknown. An
    unexplained item a human reviews is safer than a confident wrong label.
"""


RESEARCH_PROMPT = (
    "You are identifying an organisation or term that appears in the narration "
    "of a bank statement, so an accountant can classify the transactions "
    "correctly.\n\n"
    "The evidence you are given may include the direction of the money. Treat "
    "it as decisive: an entity that money flows FROM is acting as a payer "
    "(funder, customer, collection agent remitting proceeds), while one money "
    "flows TO is acting as a payee (supplier, contractor, tax authority). "
    "Describe the relationship the OBSERVED direction supports, not the one "
    "the sources happen to emphasise.\n\n"
    "If the evidence includes a `question`, answer THAT specific question — it "
    "is the investigator's framing and usually the distinction that matters "
    "(for example, a body that money flows IN from, to a tax authority, is "
    "typically a collection agent remitting what it collected, NOT a funder "
    "giving its own money). Do not retreat to a vaguer label than the question "
    "asks for when the direction supports the sharper one.\n\n"
    "Say plainly: what the entity is, who it is to the account holder "
    "(supplier, funder, collection agent, government body, bank), and what a "
    "transfer to or from them most likely represents.\n\n"
    "Set `confident` TRUE when the sources consistently identify the entity — "
    "you do not need a source that spells out the banking relationship, only "
    "enough to say who they are and what they do for this organisation. "
    "Set it FALSE only when the sources genuinely disagree, are about a "
    "different organisation with a similar name, or say nothing useful; a "
    "confident wrong identification is worse than admitting you don't know.\n\n"
    "Report the country and industry context you used to reach the answer.\n\n"
    # The word "json" must appear here: OpenAI rejects json_object mode without
    # it, and that 400 previously surfaced as a bogus "entity not established".
    'Return JSON: {"entity_type": str, "country": str, "industry": str, '
    '"summary": str, "implication": str, "confident": bool}'
)


TAVILY_KEY_ENV = "TAVILY_API_KEY"
TAVILY_URL = "https://api.tavily.com/search"


def research_available() -> bool:
    import os
    return bool(os.getenv(TAVILY_KEY_ENV))


def search_web(query: str, country: str = "", max_results: int = 6) -> list[dict]:
    """Raw web search. Returns [{title, url, content}], or [] if unavailable.

    Never raises: a reconciliation must not fail because a lookup did.
    """
    import os

    import httpx
    key = os.getenv(TAVILY_KEY_ENV)
    if not key or not is_safe_to_send(query):
        return []
    payload = {"query": query, "search_depth": "advanced",
               "max_results": max_results}
    if country:
        payload["country"] = country
    try:
        r = httpx.post(TAVILY_URL, json=payload, timeout=30,
                       headers={"Authorization": f"Bearer {key}"})
        r.raise_for_status()
        return [{"title": x.get("title", ""), "url": x.get("url", ""),
                 "content": (x.get("content") or "")[:1200]}
                for x in (r.json().get("results") or [])]
    except Exception as e:  # noqa: BLE001 — research is best-effort by design
        # An empty search result and a failed search look identical downstream;
        # that is exactly how a 400 once got reported as a research finding.
        from .problems import record
        record(f"web search for {query[:60]!r}", e,
               detail="no sources retrieved — treat the entity as UNVERIFIED, "
                      "not as 'nothing found'")
        return []


def research_entity(term: str, context: str = "", country: str = "",
                    evidence: Optional[dict] = None) -> dict:
    """Look one entity up, structure the answer, and remember it.

    Cache first: a term researched once costs nothing again and — the part that
    matters — cannot come back different on a later run. That is what stops the
    classification flip-flopping.

    The LLM here only STRUCTURES what the sources say; it is not the source.
    If the sources do not establish the entity, we return "unknown" rather than
    let it guess, because a confident wrong identification is worse than none.
    """
    from pydantic import BaseModel, Field

    class _Finding(BaseModel):
        entity_type: str = Field("", description="what kind of organisation or term")
        country: str = ""
        industry: str = ""
        summary: str = Field("", description="what it is, in one or two sentences")
        implication: str = Field(
            "", description="what a transaction with them represents for reconciliation")
        confident: bool = Field(
            False, description="false if the sources did not establish it")

    key = term.upper()
    cache = load_cache()
    if key in cache:
        return {**cache[key], "cached": True}

    if not is_safe_to_send(term):
        return {"term": term, "ok": False, "cached": False,
                "reason": "refused: could contain money or an account number"}
    if not research_available():
        return {"term": term, "ok": False, "cached": False,
                "reason": f"no {TAVILY_KEY_ENV} configured"}

    hits = search_web(f"{term} {context}".strip(), country=country)
    if not hits:
        return {"term": term, "ok": False, "cached": False,
                "reason": "no search results"}

    from . import ai
    try:
        # `evidence` is whatever the caller judged relevant — typically the flow
        # direction and a sample narration. It is passed through rather than
        # enumerated here, so the policy can evolve without changing this code.
        payload = {"term": term, "account_context": context, "sources": hits}
        if evidence:
            payload["observed_evidence"] = {
                k: v for k, v in evidence.items() if is_safe_to_send(str(v))}
        parsed = ai.call_structured(
            policy.preamble(TOOL_POLICY) + RESEARCH_PROMPT,
            json.dumps(payload, indent=1),
            _Finding, model=settings.ai.accountant_model)
    except Exception as e:  # noqa: BLE001
        # Report the real failure. Reporting a broken call as "entity unknown"
        # hides configuration bugs behind a plausible-looking research result.
        return {"term": term, "ok": False, "cached": False,
                "reason": f"lookup failed: {type(e).__name__}: {e}"}
    if parsed is None:
        return {"term": term, "ok": False, "cached": False,
                "reason": "no AI configured to interpret the sources"}
    if not parsed.confident:
        return {"term": term, "ok": False, "cached": False,
                "reason": "sources did not establish it — left unknown"}

    finding = {"term": key, "ok": True, "entity_type": parsed.entity_type,
               "country": parsed.country, "industry": parsed.industry,
               "summary": parsed.summary, "implication": parsed.implication,
               "sources": [h["url"] for h in hits[:4]]}
    save_finding(term, finding)
    return {**finding, "cached": False}


def research_unknowns(items: list[dict], context: str = "",
                      country: str = "", limit: int = 5) -> dict:
    """Work out which recurring names drive the unexplained value, and look
    those up — with the evidence the policy calls for.

    `items` are reconciling items ({description, amount, ...}). The direction of
    the money and a representative narration are derived HERE, from the data,
    rather than being supplied by hand: the tool should not depend on someone
    remembering to pass the right context.
    """
    narrations = [i.get("description", "") for i in items]
    out = {}
    for term in extract_entities(narrations)[:limit]:
        related = [i for i in items if term in (i.get("description") or "").upper()]
        if not related:
            continue
        inflow = sum(1 for i in related if float(i.get("amount", 0)) > 0)
        direction = ("money flows IN from this entity to the account holder"
                     if inflow > len(related) / 2 else
                     "money flows OUT from the account holder to this entity")
        f = research_entity(
            term, context=context, country=country,
            evidence={
                "direction": direction,
                "occurrences": str(len(related)),
                "sample_narration": (related[0].get("description") or "")[:120],
            })
        if f.get("ok"):
            out[term] = f
    return out


def record_research(term: str, summary: str, entity_type: str = "",
                    country: str = "", industry: str = "",
                    implication: str = "", sources: Optional[list] = None) -> dict:
    """Store a finding under the headings that make it usable later.

    `implication` is the part that matters to the engine: what a transaction
    with this entity actually represents, in reconciliation terms.
    """
    finding = {
        "term": term.upper(), "ok": True,
        "entity_type": entity_type, "country": country, "industry": industry,
        "summary": summary, "implication": implication,
        "sources": sources or [],
    }
    save_finding(term, finding)
    return {**finding, "cached": False}
