"""Deterministic financial engine. The LLM never does arithmetic: it calls these functions."""
from __future__ import annotations
from dataclasses import dataclass, asdict, replace

@dataclass(frozen=True)
class Assumptions:
    base_revenue: float = 48200.0   # USD thousands
    base_ebitda: float = 9600.0
    growth: float = 0.18
    tax: float = 0.25
    da_pct: float = 0.044
    capex_pct: float = 0.045
    nwc_pct_of_growth: float = 0.10
    wacc: float = 0.105
    terminal_growth: float = 0.03
    net_debt: float = 2600.0
    years: int = 5

SELLER_CASE = Assumptions()

def dcf(a: Assumptions) -> dict:
    margin = a.base_ebitda / a.base_revenue
    rev_prev, pv_sum, rows = a.base_revenue, 0.0, []
    fcf = 0.0
    for t in range(1, a.years + 1):
        rev = rev_prev * (1 + a.growth)
        ebitda = rev * margin
        da = rev * a.da_pct
        tax = max(0.0, (ebitda - da) * a.tax)
        capex = rev * a.capex_pct
        nwc = (rev - rev_prev) * a.nwc_pct_of_growth
        fcf = ebitda - tax - capex - nwc
        pv = fcf / (1 + a.wacc) ** t
        pv_sum += pv
        rows.append(dict(year=t, revenue=round(rev), ebitda=round(ebitda), fcf=round(fcf), pv=round(pv)))
        rev_prev = rev
    tv = fcf * (1 + a.terminal_growth) / (a.wacc - a.terminal_growth)
    pv_tv = tv / (1 + a.wacc) ** a.years
    ev = pv_sum + pv_tv
    return dict(enterprise_value=round(ev), equity_value=round(ev - a.net_debt), pv_fcf=round(pv_sum),
                pv_terminal=round(pv_tv), ebitda_margin=round(margin, 4), implied_ev_ebitda=round(ev / a.base_ebitda, 2),
                projection=rows, assumptions=asdict(a))

def apply_adjustments(adjs: list[dict], base: Assumptions = SELLER_CASE) -> Assumptions:
    """Each adjustment: {type: base_revenue|base_ebitda|net_debt|growth, mode: 'set'|'delta', value}"""
    a = base
    for adj in adjs:
        t, v = adj["type"], float(adj["value"])
        if t == "base_revenue":
            # Presentation restatement: the DCF is EBITDA-driven, so a revenue restatement does not change
            # value. It still changes revenue multiples/KPIs, which the findings table reports.
            continue
        cur = getattr(a, t)
        new = v if adj.get("mode", "set") == "set" else cur + v
        a = replace(a, **{t: new})
    return a

def revised_valuation(adjs: list[dict]) -> dict:
    seller, revised = dcf(SELLER_CASE), dcf(apply_adjustments(adjs))
    return dict(seller=seller, revised=revised,
                delta_ev=revised["enterprise_value"] - seller["enterprise_value"],
                delta_equity=revised["equity_value"] - seller["equity_value"])

def npv(rate: float, cashflows: list[float]) -> float:
    return sum(cf / (1 + rate) ** i for i, cf in enumerate(cashflows))

def irr(cashflows: list[float], lo=-0.99, hi=10.0) -> float:
    f = lambda r: npv(r, cashflows)
    for _ in range(200):
        mid = (lo + hi) / 2
        if f(lo) * f(mid) <= 0: hi = mid
        else: lo = mid
    return round((lo + hi) / 2, 6)

def cagr(start: float, end: float, years: float) -> float:
    return (end / start) ** (1 / years) - 1

def sensitivity(a: Assumptions, waccs=(0.095, 0.105, 0.115), growths=(0.06, 0.09, 0.12, 0.18)) -> list[dict]:
    return [dict(wacc=w, growth=g, ev=dcf(replace(a, wacc=w, growth=g))["enterprise_value"]) for w in waccs for g in growths]

# Safe calculator exposed to the agent
def calculate(op: str, values: list[float]) -> float:
    v = [float(x) for x in values]
    ops = {
        "sum": lambda: sum(v), "diff": lambda: v[0] - v[1], "ratio": lambda: v[0] / v[1],
        "pct_diff": lambda: (v[0] - v[1]) / v[1], "share": lambda: v[0] / v[1],
        "cagr": lambda: cagr(v[0], v[1], v[2]), "mean": lambda: sum(v) / len(v),
    }
    if op not in ops: raise ValueError(f"unknown op {op}; use one of {sorted(ops)}")
    return round(ops[op](), 6)
