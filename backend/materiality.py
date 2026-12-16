"""Financial materiality: how much a finding matters in dollars, computed in code (never by the LLM).

For a finding that changes a valuation input, materiality = the drop in equity value if the analyst's correction is
applied on its own, as a share of the seller-case equity value. Findings with no dollar figure (a contract clause, a
revenue restatement that does not move an EBITDA-driven valuation) are ranked by the agent's severity and say so."""
from . import financial as fin

TIERS = (("Critical", 0.10), ("High", 0.05), ("Medium", 0.01), ("Low", 0.0))   # share of seller-case equity value
ORDER = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}
SEV_TIER = {"High": "High", "Medium": "Medium", "Low": "Low"}

def base_equity() -> float:
    return fin.dcf(fin.Assumptions())["equity_value"]

def of(f: dict, base: float | None = None) -> dict:
    base = base or base_equity()
    adj, impact = f.get("adjustment"), f.get("impact_equity")
    if adj and impact is not None and adj.get("type") != "base_revenue" and impact != 0:
        pct = abs(impact) / base
        tier = next(t for t, floor in TIERS if pct >= floor)
        return dict(tier=tier, quantified=True, dollars_k=abs(impact), pct=pct, direction="down" if impact < 0 else "up",
                    basis=f"On its own this changes equity value by about {_m(abs(impact))} ({pct:.0%} of the seller case).")
    tier = SEV_TIER.get(f.get("severity"), "Medium")
    why = ("a revenue restatement that does not move the EBITDA-based valuation" if adj and adj.get("type") == "base_revenue"
           else "no dollar figure for this one")
    return dict(tier=tier, quantified=False, dollars_k=None, pct=None, direction=None,
                basis=f"Not quantified ({why}), so it is ranked by the agent's severity rating.")

def sort_key(f: dict):
    m = f["materiality"]
    return (ORDER[m["tier"]], 0 if m["quantified"] else 1, -(m["dollars_k"] or 0), -f.get("confidence", 0), f["id"])

def _m(k: float) -> str: return f"${k/1000:.1f}M" if k >= 1000 else f"${k:,.0f}K"
