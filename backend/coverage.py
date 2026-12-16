"""'What did the agent actually check?' Without an answer key, a MISSED problem looks the same as a clean result.
So the agent must report coverage for every category, and this module cross-checks those claims against its own
tool log: a category it says it covered, but whose documents it never opened, is flagged."""
import json
from . import store

CATEGORIES = [
    dict(id="revenue", label="Revenue vs audited statements", docs=["01_cim", "02_audited_financials"]),
    dict(id="addbacks", label="Profit add-backs", docs=["01_cim", "02_audited_financials", "04_management_report_q4"]),
    dict(id="customers", label="Customer concentration", docs=["01_cim", "03_customer_revenue"]),
    dict(id="contracts", label="Customer contracts", docs=["05_contract_summary"]),
    dict(id="debt", label="Debt and leases", docs=["01_cim", "06_notes_to_financials"]),
    dict(id="projections", label="Growth forecast vs history", docs=["01_cim", "02_audited_financials", "07_valuation_assumptions"]),
    dict(id="small_gaps", label="Small differences (cash, depreciation)", docs=["01_cim", "02_audited_financials", "04_management_report_q4"]),
]
IDS = [c["id"] for c in CATEGORIES]
STATUSES = ["issue_found", "checked_clear", "not_checked"]

def compute(deal_id):
    run = store.latest_run(deal_id)
    if not run: return dict(categories=[], unopened=[], warnings=0)
    trace = store.trace(run["id"]); findings = [f for f in store.findings(deal_id) if f.get("source") != "analyst"]
    opened = {t["payload"]["args"].get("doc_id") for t in trace if t["kind"] == "tool" and t["name"] == "read_document"
              and not (isinstance(t["payload"]["result"], dict) and "error" in t["payload"]["result"])}
    reported = {}
    for t in trace:
        if t["kind"] == "tool" and t["name"] == "report_coverage":
            for it in t["payload"]["args"].get("items", []): reported[it.get("category")] = it
    cited_docs = {e["doc_id"] for f in findings for e in f["evidence"]}
    out, warnings = [], 0
    for c in CATEGORIES:
        r = reported.get(c["id"]); missing = [d for d in c["docs"] if d not in opened]
        status = r["status"] if r and r.get("status") in STATUSES else None
        warn = None
        if status is None: warn = "The agent did not report on this."
        elif status == "not_checked": warn = "The agent says it did not check this."
        elif missing: warn = "Says it checked, but never opened: " + ", ".join(missing)
        elif status == "issue_found" and not (cited_docs & set(c["docs"])): warn = "Reports an issue, but no finding was saved."
        warnings += bool(warn)
        out.append(dict(id=c["id"], label=c["label"], status=status, note=(r or {}).get("note", ""), warning=warn))
    return dict(categories=out, unopened=sorted({d for c in CATEGORIES for d in c["docs"]} - opened), warnings=warnings)
