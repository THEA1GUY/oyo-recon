"""Semantic layer — local embeddings + SQLite vector cache.

Two consumers:
  1. ENGINE TIER  — `pair_candidates(...)`: gated semantic pairing of
     unexplained in/out items, feeding offsetting_candidates. Deterministic,
     runs every time, zero AI turns.
  2. AI TOOL      — `similar_search(...)`: nearest-neighbour narration search
     for the investigator when substring search_bank finds nothing.

Design:
  * all-MiniLM-L6-v2 (local, free, offline). Loaded once, reused.
  * Vectors cached in the existing SQLite DB (`narration_vec` table) keyed by
    a hash of the serialized text, so a run only embeds NEW lines.
  * The GATE: a pair is accepted only if (a) amounts within tolerance AND
    (b) cosine >= threshold. Both must pass — that is what keeps ICMA->vendor
    false pairs out while admitting LEO-IMPERIAL in->out.
"""
from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from .config import DB_PATH
from .money import quantize

_ZERO = Decimal("0")

_MODEL = None          # lazy singleton
_EMBED_DIM = 384


def _model():
    global _MODEL
    if _MODEL is None:
        from sentence_transformers import SentenceTransformer
        _MODEL = SentenceTransformer("all-MiniLM-L6-v2")
    return _MODEL


def _serialize(text: str, amount: Optional[Decimal] = None) -> str:
    """Embed text + amount together: 'NIPAMNT transfer amount 13979695'."""
    t = " ".join((text or "").split())
    if amount is not None:
        t = f"{t} amount {abs(int(amount))}"
    return t


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH)
    c.execute("""CREATE TABLE IF NOT EXISTS narration_vec (
        key TEXT PRIMARY KEY, text TEXT, vec BLOB)""")
    return c


def _embed_many(texts: list[str]) -> list[list[float]]:
    vecs = _model().encode(texts, normalize_embeddings=True)
    return [v.tolist() for v in vecs]


def _store(key, text, vec):
    import struct
    c = _conn()
    try:
        c.execute("INSERT OR REPLACE INTO narration_vec (key, text, vec) "
                  "VALUES (?,?,?)", (key, text,
                                      struct.pack(f"{len(vec)}d", *vec)))
        c.commit()
    finally:
        c.close()


def _load(key):
    import struct
    c = _conn()
    try:
        row = c.execute("SELECT vec FROM narration_vec WHERE key=?",
                        (key,)).fetchone()
        if not row:
            return None
        n = len(row[0]) // 8
        return list(struct.unpack(f"{n}d", row[0]))
    finally:
        c.close()


def embed_text(text: str, amount: Optional[Decimal] = None) -> list[float]:
    """Embed one string, caching by hash in SQLite."""
    s = _serialize(text, amount)
    key = _hash(s)
    v = _load(key)
    if v is None:
        v = _embed_many([s])[0]
        _store(key, s, v)
    return v


def embed_batch(items: list[tuple[str, Optional[Decimal]]]) -> list[list[float]]:
    """Embed many (text, amount) pairs, fetching cached and embedding only new."""
    missing: list[int] = []
    keys: list[str] = []
    out: list[Optional[list[float]]] = [None] * len(items)
    for i, (text, amt) in enumerate(items):
        s = _serialize(text, amt)
        key = _hash(s)
        keys.append(key)
        v = _load(key)
        if v is None:
            missing.append(i)
        else:
            out[i] = v
    if missing:
        new_vecs = _embed_many([_serialize(items[i][0], items[i][1])
                                for i in missing])
        for idx, v in zip(missing, new_vecs):
            out[idx] = v
            _store(keys[idx], _serialize(items[idx][0], items[idx][1]), v)
    return [v for v in out if v is not None]  # type: ignore[return-value]


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


@dataclass
class SemanticPair:
    """One gated candidate: two items that are semantically + arithmetically
    plausible halves of one movement. NOT a conclusion."""
    score: float
    amount: Decimal
    difference: Decimal
    days_apart: Optional[int]
    a_label: str
    a_amount: Decimal
    b_label: str
    b_amount: Decimal


def pair_candidates(year, limit: int = 20, rel_tol: str = "0.15",
                    floor: str = "500000", min_sim: float = 0.60,
                    max_days: int = 120) -> list[dict]:
    """Gated semantic pairing of unexplained items.

    Replaces the pure-arithmetic guess with: same-direction flow (credit ->
    debit), amounts within `rel_tol`, cosine >= `min_sim`, dates within window.
    Both the amount gate AND the similarity gate must pass.

    Returns plain dicts (not SemanticPair) for easy JSON.
    """
    from .variance import _days_between  # local import avoids a cycle
    rel = Decimal(rel_tol)
    un = [i for m in year.months for i in m.unexplained if i.contribution != _ZERO]
    pos = [i for i in un if i.contribution > 0]
    neg = [i for i in un if i.contribution < 0]

    if not pos or not neg:
        return []

    # Embed both sides once (cached across runs).
    p_vecs = embed_batch([(i.label, abs(i.contribution)) for i in pos])
    n_vecs = embed_batch([(i.label, abs(i.contribution)) for i in neg])

    taken: set[int] = set()
    out: list[dict] = []
    for a_i, a in enumerate(pos):
        best, best_key = None, None
        for b_i, b in enumerate(neg):
            if b_i in taken:
                continue
            gap = a.contribution + b.contribution
            tol = max(abs(a.contribution) * rel, Decimal(floor))
            if abs(gap) > tol:
                continue
            # A real in->out movement is near-equal; a fee refund (₦50 vs
            # ₦29K) is not "two halves", it is a fee. Require the smaller side
            # to be a meaningful fraction of the larger so fee dust does not
            # masquerade as a pass-through pair.
            smaller = min(abs(a.contribution), abs(b.contribution))
            larger = max(abs(a.contribution), abs(b.contribution))
            if larger > 0 and smaller / larger < Decimal("0.5"):
                continue
            days = _days_between(getattr(a, "date", None), getattr(b, "date", None))
            if days is not None and days > max_days:
                continue
            sim = cosine(p_vecs[a_i], n_vecs[b_i])
            if sim < min_sim:
                continue
            key = (sim, abs(gap), days if days is not None else max_days)
            if best_key is None or key > best_key:
                best, best_key = b_i, key
        if best is None:
            continue
        taken.add(best)
        b = neg[best]
        out.append({
            "score": round(best_key[0], 3),
            "amount": str(quantize(abs(a.contribution))),
            "difference": str(quantize(a.contribution + b.contribution)),
            "days_apart": best_key[2] if best_key[2] != max_days else None,
            "a": {"period": a.period, "side": a.side, "label": a.label,
                  "amount": str(a.contribution)},
            "b": {"period": b.period, "side": b.side, "label": b.label,
                  "amount": str(b.contribution)},
        })
        if len(out) >= limit:
            break
    out.sort(key=lambda c: -c["score"])
    return out


def similar_search(text: str, bank_lines, top_k: int = 10,
                   amount: Optional[Decimal] = None,
                   rel_tol: str = "0.15") -> list[dict]:
    """Nearest neighbours in the bank narrations for the AI investigator.

    `text` is the query (a counterparty, a partial narration, a concept).
    Returns the top_k closest narrations with cosine score and, when an amount
    is given, only lines within tolerance.
    """
    qv = embed_text(text, amount)
    rel = Decimal(rel_tol)
    scored = []
    for ln in bank_lines:
        if amount is not None and ln.amount is not None:
            tol = max(abs(Decimal(str(ln.amount))) * rel, Decimal("1000"))
            if abs(abs(Decimal(str(ln.amount))) - abs(amount)) > tol:
                continue
        lv = embed_text(ln.narration or "", ln.amount)
        scored.append((cosine(qv, lv), ln))
    scored.sort(key=lambda x: -x[0])
    return [{
        "score": round(s, 3),
        "narration": ln.narration or "",
        "amount": str(ln.amount),
        "date": str(ln.date or ""),
        "row_index": getattr(ln, "row_index", None),
    } for s, ln in scored[:top_k]]
