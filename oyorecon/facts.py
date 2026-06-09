"""Facts builder — the grounded, code-computed truth the AI is allowed to see.

The AI never sees raw files or does any maths. It only sees this structured
summary, and it may only cite numbers that appear here. Everything is computed
generically (no hardcoded category names like "COC" or "Ad-hoc salary") so it
keeps working when OYO's documents change shape month to month.

`grounded_values()` returns the set of every legitimate figure — the verifier
uses it to reject any number the AI invents.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Optional

from .dates import period_key
from .money import quantize
from .pipeline import IngestBundle, statement_periods, cashbook_periods


def _adhoc_period(filename: str) -> Optional[str]:
    """Local copy of filename->period (kept here so facts has no planning dep)."""
    import re
    months = {m: f"{i:02d}" for i, m in enumerate(
        ["january", "february", "march", "april", "may", "june", "july",
         "august", "september", "october", "november", "december"], 1)}
    # common abbreviations OYO uses in filenames (e.g. "ADHOC SEPT 2025 ...")
    months.update({"sept": "09", "jan": "01", "feb": "02", "aug": "08",
                   "oct": "10", "nov": "11", "dec": "12"})
    name = Path(filename).name.lower()
    y = re.search(r"(20\d{2})", name)
    # longest label first so "september" wins over "sept", "march" over "mar", etc.
    mo = next((num for w, num in sorted(months.items(), key=lambda kv: -len(kv[0]))
               if w in name), None)
    return f"{y.group(1)}-{mo}" if (y and mo) else None


@dataclass
class Facts:
    inputs: list = field(default_factory=list)
    category_totals: dict = field(default_factory=dict)       # period -> {cat: str}
    sign_flips: list = field(default_factory=list)
    adhoc_tables: list = field(default_factory=list)
    conflicts: list = field(default_factory=list)             # same period+shape differ
    coverage: dict = field(default_factory=dict)
    integrity: dict = field(default_factory=dict)
    figures: list = field(default_factory=list)               # [{label, value}]

    def to_dict(self) -> dict:
        from dataclasses import asdict
        return asdict(self)

    def grounded_values(self) -> set:
        """Every legitimate Decimal the AI is allowed to cite."""
        out = set()
        for f in self.figures:
            try:
                out.add(quantize(Decimal(str(f["value"]))))
            except Exception:  # noqa: BLE001
                pass
        return out


def build_facts(bundle: IngestBundle) -> Facts:
    facts = Facts()
    fig: list = []

    def add_fig(label: str, value):
        if value is not None:
            v = quantize(Decimal(str(value)))
            fig.append({"label": label, "value": str(v)})

    # ---- inputs ----
    if bundle.statement_file:
        sp = statement_periods(bundle)
        opening = bundle.statement_header.get("opening")
        closing = bundle.statement_header.get("closing")
        facts.inputs.append({
            "file": Path(bundle.statement_file).name, "kind": "bank_statement",
            "lines": len(bundle.statement_lines),
            "months": f"{sp[0]}..{sp[-1]}" if sp else None,
            "opening": str(opening), "closing": str(closing)})
        add_fig("statement opening", opening)
        add_fig("statement closing", closing)

    if bundle.cashbook:
        cp = cashbook_periods(bundle)
        facts.inputs.append({
            "file": Path(bundle.cashbook_file).name, "kind": "cashbook_matrix",
            "entries": len(bundle.cashbook.entries),
            "categories": bundle.cashbook.categories,
            "months": f"{cp[0]}..{cp[-1]}" if cp else None,
            "opening": str(bundle.cashbook.opening)})
        add_fig("cashbook opening", bundle.cashbook.opening)

    # ---- per-category, per-period totals (generic) ----
    cat_by_period: dict = defaultdict(lambda: defaultdict(Decimal))
    if bundle.cashbook:
        for e in bundle.cashbook.entries:
            p = period_key(e.date)
            if p:
                cat_by_period[p][e.category] += e.amount
    for p in sorted(cat_by_period):
        facts.category_totals[p] = {}
        for cat, val in cat_by_period[p].items():
            v = quantize(val)
            facts.category_totals[p][cat] = str(v)
            add_fig(f"{p} {cat}", v)

    # ---- sign flips: a category that is +ve some months and -ve others ----
    cat_signs: dict = defaultdict(lambda: {"pos": [], "neg": []})
    for p, cats in cat_by_period.items():
        for cat, val in cats.items():
            if val > 0:
                cat_signs[cat]["pos"].append(p)
            elif val < 0:
                cat_signs[cat]["neg"].append(p)
    for cat, s in cat_signs.items():
        if s["pos"] and s["neg"]:
            facts.sign_flips.append({
                "category": cat,
                "months_money_in": sorted(s["pos"]),
                "months_money_out": sorted(s["neg"])})

    # ---- adhoc tables + conflicts (generic: same period+shape, differing totals) ----
    by_ps: dict = defaultdict(list)
    for t in bundle.adhoc_tables:
        per = _adhoc_period(t.file)
        facts.adhoc_tables.append({
            "file": Path(t.file).name, "sheet": t.sheet, "shape": t.shape,
            "period": per, "staff": len(t.entries), "total": str(t.total),
            "integrity_ok": t.integrity_ok})
        add_fig(f"{per} {t.shape} {t.sheet} total", t.total)
        by_ps[(per, t.shape)].append(t)
    for (per, shape), tables in by_ps.items():
        totals = {t.total for t in tables}
        if len(totals) > 1:
            facts.conflicts.append({
                "period": per, "shape": shape,
                "differing_totals": [str(x) for x in sorted(totals)],
                "note": "same period & type, different totals across sheets"})

    # ---- coverage ----
    sp = set(statement_periods(bundle))
    cp = set(cashbook_periods(bundle))
    ap = {_adhoc_period(t.file) for t in bundle.adhoc_tables if _adhoc_period(t.file)}
    facts.coverage = {
        "statement_months": sorted(sp), "cashbook_months": sorted(cp),
        "adhoc_months": sorted(ap),
        "months_missing_adhoc": sorted((sp | cp) - ap),
        "months_missing_cashbook": sorted(sp - cp)}

    # ---- integrity ----
    if bundle.cashbook:
        from .parsers.cashbook import verify_running_balance
        tie = verify_running_balance(bundle.cashbook)
        facts.integrity["cashbook_tieout"] = {
            "checkpoints": tie.checked,
            "tied": tie.checked - len(tie.mismatches),
            "breaks": len(tie.mismatches)}
        facts.integrity["cashbook_checksum_fails"] = len(bundle.cashbook.checksum_fails)

    facts.figures = fig
    return facts
