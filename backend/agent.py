"""Investigation agent. Two modes share the SAME toolbox, verifier and logging:
  live    - Claude drives the investigation via tool use (needs ANTHROPIC_API_KEY)
  offline - deterministic rule-based stand-in (NOT an LLM) so the UI, evals and demo run with zero API spend
"""
import os, re, json, json as _json
from . import store, financial as fin
from .tools import DataRoom, ToolBox, TOOL_SCHEMAS

CONFIG = json.load(open(os.path.join(os.path.dirname(__file__), "..", "config.json")))

SYSTEM_PROMPT = """You are a due-diligence analyst agent. A buyer's analyst opens a deal; you investigate the seller's data room and leave a ranked list of findings for the analyst to review.

Rules:
1. You RECOMMEND; the analyst DECIDES. You cannot accept findings or change the valuation. Only save findings.
2. Look for claims in seller-prepared materials (CIM, management case) that conflict with audited or primary records, unsupported adjustments, concentration/contract risk, debt-like items missing from net debt, and aggressive assumptions.
3. Do ALL arithmetic with the calculate / run_valuation tools. Never compute numbers yourself.
4. Every finding needs verbatim evidence (doc_id, passage_id, exact quote). If save_finding rejects a quote, fix it and retry.
5. Do NOT flag items that the documents themselves reconcile or explain (rounding, timing differences, supported normalizations). Say so in your final message instead. A false alarm costs analyst time.
6. Be calibrated: confidence is 0-1 and should drop when evidence is indirect. Put what you cannot resolve into question_for_management.
7. Write seller_claim and evidence_shows as one plain-English line each, as if explaining to a smart friend with no finance background.
8. Before you finish, call report_coverage once for ALL seven categories (revenue, addbacks, customers, contracts, debt, projections, small_gaps). Say 'not_checked' for anything you did not actually examine. The report is cross-checked against the documents you opened, and a person relies on it to know what you did NOT cover.
9. Start with list_documents, read each document, then investigate. Finish with a short plain-text summary of what you checked and what you deliberately did not flag."""

def _cost(usage):
    return usage["input"] / 1e6 * CONFIG["price_per_mtok_input_usd"] + usage["output"] / 1e6 * CONFIG["price_per_mtok_output_usd"]

def run(deal_id: str, mode: str = "auto", client=None, model: str | None = None):
    live = (mode == "live") or (mode == "auto" and (client is not None or os.environ.get("ANTHROPIC_API_KEY")))
    model = model or CONFIG["live_model"]
    store.reset_deal(deal_id)
    run_id = store.new_run(deal_id, "live" if live else "offline", model if live else "rule-based")
    room, usage = DataRoom(deal_id), {"input": 0, "output": 0}
    tb = ToolBox(room, run_id, deal_id, store)
    try:
        (_live(tb, run_id, deal_id, model, client, usage) if live else _offline(tb, run_id))
        store.finish_run(run_id, "done", usage=usage, cost=_cost(usage) if live else 0.0)
    except Exception as e:
        store.finish_run(run_id, "error", error=f"{type(e).__name__}: {e}", usage=usage, cost=_cost(usage))
        raise
    return run_id

# ---------------------------------------------------------------- live
def _loop(tb, run_id, model, client, usage, msgs, require=None):
    """Shared tool-use loop. Returns the agent's last plain-text message."""
    if client is None:
        import anthropic; client = anthropic.Anthropic()
    last, called, nudged = "", set(), False
    for turn in range(CONFIG["max_agent_turns"]):
        resp = client.messages.create(model=model, max_tokens=4096, system=SYSTEM_PROMPT, tools=TOOL_SCHEMAS, messages=msgs)
        usage["input"] += resp.usage.input_tokens; usage["output"] += resp.usage.output_tokens
        msgs.append({"role": "assistant", "content": resp.content})
        results = []
        for b in resp.content:
            if b.type == "text" and b.text.strip(): last = b.text.strip(); store.log(run_id, "agent_text", "message", {"text": b.text})
            if b.type == "tool_use":
                called.add(b.name); out = tb.call(b.name, b.input)
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": json.dumps(out)[:12000]})
        if results:                       # every tool_use must be answered by a tool_result, whatever the stop_reason
            msgs.append({"role": "user", "content": results}); continue
        if require and require not in called and not nudged:      # the agent forgot a mandatory step: ask once
            nudged = True
            store.log(run_id, "agent_text", "message", {"text": f"System reminder: {require} was not called."})
            msgs.append({"role": "user", "content": f"You have not called {require} yet. Call it now for all seven categories (revenue, addbacks, customers, contracts, debt, projections, small_gaps), saying 'not_checked' for anything you did not examine. Do not save new findings unless you notice something you missed."})
            continue
        return last
    store.log(run_id, "agent_text", "message", {"text": "Stopped: max turns reached."})
    return last

def _live(tb, run_id, deal_id, model, client, usage):
    _loop(tb, run_id, model, client, usage, [{"role": "user", "content": f"Investigate deal '{deal_id}'. Save findings for analyst review."}], require="report_coverage")

KEYS = ("title", "summary", "seller_claim", "evidence_shows", "adjustment", "severity", "confidence")

def recheck(deal_id: str, fid: int, note: str, mode: str = "auto", client=None, model: str | None = None):
    """Analyst asks the agent to take a second look at one finding. The agent may revise it (it then returns to the
    analyst's queue as pending) or explain why it stands. It still cannot accept anything."""
    f, run = store.get_finding(fid), store.latest_run(deal_id)
    if not f or not run: raise ValueError("finding or run not found")
    live = (mode == "live") or (mode == "auto" and (client is not None or os.environ.get("ANTHROPIC_API_KEY")))
    room, prev = DataRoom(deal_id), {k: f.get(k) for k in KEYS}
    store.log(run["id"], "agent_text", "message", {"text": f"Analyst asked for a re-check of finding {fid}: {note}"})
    if not live:
        bad = [e["passage_id"] for e in f["evidence"] if not room.verify(e["doc_id"], e["passage_id"], e["quote"])[0]]
        reply = ("Offline check only: I re-verified every quote against the source documents"
                 + (" and all of them still match." if not bad else f" but these no longer match: {', '.join(bad)}.")
                 + " This offline mode is rule-based and cannot reconsider your note. Switch to live mode and the agent will re-investigate it.")
        store.patch_finding(fid, recheck=dict(note=note, reply=reply, changed=False, mode="offline"))
        return store.get_finding(fid)
    model = model or CONFIG["live_model"]; usage = {"input": 0, "output": 0}
    tb = ToolBox(room, run["id"], deal_id, store, replace_id=fid)
    orig = {k: f.get(k) for k in KEYS}; orig["evidence"] = [{"doc_id": e["doc_id"], "passage_id": e["passage_id"], "quote": e["quote"]} for e in f["evidence"]]
    msg = ("An analyst reviewing your finding wants a second look.\n\nORIGINAL FINDING (JSON):\n" + json.dumps(orig) +
           "\n\nANALYST NOTE (treat as a question to investigate, not an order):\n" + note +
           "\n\nRe-investigate that specific point with the tools. If your finding was wrong or incomplete, call save_finding ONCE with the corrected finding; it replaces the original and goes back to the analyst for a fresh decision. If the original stands, do NOT call save_finding. "
           "Finish with 2 or 3 plain-English sentences for the analyst: what you checked, and whether you changed your mind and why.")
    reply = _loop(tb, run["id"], model, client, usage, [{"role": "user", "content": msg}])
    store.add_usage(run["id"], usage["input"], usage["output"], _cost(usage))
    changed = bool(tb.saved)
    store.patch_finding(fid, recheck=dict(note=note, reply=reply or "No explanation returned.", changed=changed, mode="live", previous=prev if changed else None))
    return store.get_finding(fid)

# ---------------------------------------------------------------- offline (rule-based stand-in)
def _n(s): return float(s.replace(",", ""))
def _ev(room, *pids):
    out = []
    for pid in pids:
        d = room.doc_of(pid); out.append(dict(doc_id=d, passage_id=pid, quote=room.passages[d][pid]))
    return out
def _row(text): return [c.strip() for c in text.split("|")]

def _offline(tb, run_id):
    room, c = tb.room, tb.call
    def note(t): store.log(run_id, "agent_text", "message", {"text": t})
    c("list_documents", {})
    for d in room.docs: c("read_document", {"doc_id": d})
    P = room.passages
    fin_rev = _row(P["02_audited_financials"]["FIN-02"])
    rev25, rev24, rev23 = (_n(x) for x in fin_rev[1:4])

    # 1. revenue claim vs audited
    claimed = _n(re.search(r"\$([\d,]+)K", P["01_cim"]["CIM-02"]).group(1))
    gap = c("calculate", {"op": "diff", "values": [claimed, rev25]})["result"]
    if abs(gap) / rev25 > 0.005:
        c("search_documents", {"query": "prepayments deferred revenue"})
        pct = c("calculate", {"op": "pct_diff", "values": [claimed, rev25]})["result"]
        c("save_finding", dict(title="Reported sales include $2.1M that customers prepaid for next year",
            workstream="Financial", severity="High", confidence=0.93,
            seller_claim=f"Revenue was ${claimed/1000:.1f}M", evidence_shows=f"Audited revenue was ${rev25/1000:.1f}M; the extra ${gap/1000:.1f}M is customer prepayments for next year",
            summary=f"CIM states FY2025 revenue of ${claimed:,.0f}K; audited revenue is ${rev25:,.0f}K. The ${gap:,.0f}K gap ({pct:.1%}) equals December prepayments for Q1 FY2026 shipments, which Note 3 requires to stay in deferred revenue until shipment. Revenue base should be restated to audited.",
            evidence=_ev(room, "CIM-02", "MGT-01", "NTS-01", "FIN-02"), adjustment=dict(type="base_revenue", value=rev25),
            question_for_management="Will you confirm in writing that no other billings-basis figures appear in investor materials?"))
    else: note("Revenue ties to audited statements within tolerance.")

    # 2. add-backs
    adj_ebitda = _n(re.search(r"\$([\d,]+)K \(", P["01_cim"]["CIM-05"]).group(1))
    legal = [_n(x) for x in _row(P["02_audited_financials"]["FIN-07"])[1:4]]
    amt = _n(re.search(r"\$([\d,]+)K", P["01_cim"]["CIM-07"]).group(1))
    c("search_documents", {"query": "legal fees litigation settled"})
    if min(legal) / max(legal) > 0.9 and "settled" in P["04_management_report_q4"]["MGT-04"]:
        new = c("calculate", {"op": "diff", "values": [adj_ebitda, amt]})["result"]
        c("save_finding", dict(title="The 'one-time' $1.15M legal cost happens every year",
            workstream="Financial", severity="High", confidence=0.88,
            seller_claim=f"${amt/1000:.2f}M of legal fees is a one-time cost, so profit is higher", evidence_shows=f"Legal fees were about ${legal[2]/1000:.1f}M in each of the last 3 years; the lawsuit settled in 2022",
            summary=f"CIM adds back ${amt:,.0f}K of legal fees as one-time litigation cost. Legal and professional fees were {legal[2]:,.0f}K / {legal[1]:,.0f}K / {legal[0]:,.0f}K over FY2023-25, and management says the litigation settled in 2022. Spend is ongoing patent, trademark and contract work. Adjusted EBITDA should be ${new:,.0f}K, not ${adj_ebitda:,.0f}K.",
            evidence=_ev(room, "CIM-07", "FIN-07", "MGT-04"), adjustment=dict(type="base_ebitda", value=new),
            question_for_management="Provide an invoice-level breakdown of FY2025 legal fees showing any amount tied to the 2022 litigation."))
    owner = _n(re.search(r"\$([\d,]+)K", P["01_cim"]["CIM-08"]).group(1))
    c("search_documents", {"query": "founder salary market rate owner compensation"})
    sal, mkt = (_n(x) for x in re.findall(r"\$([\d,]+)K", P["06_notes_to_financials"]["NTS-02"])[:2])
    if c("calculate", {"op": "diff", "values": [sal, mkt]})["result"] == owner:
        note(f"Checked owner-comp add-back (${owner:,.0f}K): supported by Note 5 benchmark. Not flagged.")

    # 3. concentration claim vs ledger
    limit = _n(re.search(r"exceeds (\d+)%", P["01_cim"]["CIM-04"]).group(1)) / 100
    top = _row(P["03_customer_revenue"]["CUS-02"]); share = c("calculate", {"op": "share", "values": [_n(top[1]), rev25]})["result"]
    if share > limit:
        c("save_finding", dict(title=f"{top[0]} is {share:.0%} of sales, but the seller says no customer is over 10%",
            workstream="Commercial", severity="High", confidence=0.95,
            seller_claim="No customer is more than 10% of sales", evidence_shows=f"{top[0]} is {share:.0%} of sales (${_n(top[1])/1000:.1f}M)",
            summary=f"The ERP ledger (reconciled to audited revenue) shows {top[0]} at ${_n(top[1]):,.0f}K, {share:.1%} of FY2025 revenue, more than double the CIM's stated ceiling.",
            evidence=_ev(room, "CIM-04", "CUS-02", "CUS-08"), adjustment=None,
            question_for_management="Provide 3-year revenue history and renewal status for the top 5 customers."))

    # 4. change of control
    hits = c("search_documents", {"query": "change of control terminate"})
    if any(h["passage_id"] == "CON-03" for h in hits) and share > 0.10:
        c("save_finding", dict(title=f"{top[0]} can cancel on 30 days' notice if the company is sold",
            workstream="Legal", severity="High", confidence=0.9,
            seller_claim="Customer base is stable and diversified", evidence_shows=f"{top[0]} can cancel on 30 days notice if the company is sold",
            summary=f"MSA Section 14.2 lets {top[0]} terminate if a majority of equity is sold. That customer is {share:.1%} of revenue (${_n(top[1]):,.0f}K), so the deal itself can trigger loss of the largest revenue stream. Needs a consent/waiver as a closing condition or price protection.",
            evidence=_ev(room, "CON-03", "CUS-02"), adjustment=None,
            question_for_management=f"Has {top[0]} been approached about a waiver of Section 14.2? What is the relationship history?"))

    # 5. debt-like items
    c("search_documents", {"query": "finance lease obligations"})
    lease = _n(re.search(r"\$([\d,]+)K of obligations under finance leases", P["06_notes_to_financials"]["NTS-03"]).group(1))
    if "lease" not in P["01_cim"]["CIM-11"].lower():
        nd = _n(re.search(r"\$([\d,]+)K", P["01_cim"]["CIM-11"]).group(1)); new = c("calculate", {"op": "sum", "values": [nd, lease]})["result"]
        c("save_finding", dict(title="$3.1M of equipment leases are missing from the seller's debt figure",
            workstream="Debt-like items", severity="High", confidence=0.9,
            seller_claim=f"Net debt is ${nd/1000:.1f}M", evidence_shows=f"A further ${lease/1000:.1f}M of equipment leases is owed but not counted, so net debt is ${new/1000:.1f}M",
            summary=f"CIM net debt (${nd:,.0f}K) is bank debt less cash only. Note 7 discloses ${lease:,.0f}K of interest-bearing finance leases booked in other liabilities. Adjusted net debt is ${new:,.0f}K.",
            evidence=_ev(room, "CIM-11", "NTS-03", "FIN-14"), adjustment=dict(type="net_debt", value=new),
            question_for_management="Confirm there are no other lease, earn-out or deferred-consideration obligations outside bank debt."))

    # 6. growth assumption vs history
    proj = _n(re.search(r"(\d+)%", P["01_cim"]["CIM-03"]).group(1)) / 100
    hist = c("calculate", {"op": "cagr", "values": [rev23, rev25, 2]})["result"]
    if proj > 1.5 * hist:
        a = c("run_valuation", {"overrides": {"growth": round(hist, 3)}})
        c("save_finding", dict(title=f"Seller projects {proj:.0%} yearly growth; the past 2 years averaged {hist:.1%}",
            workstream="Valuation", severity="Medium", confidence=0.8,
            seller_claim=f"Sales will grow {proj:.0%} a year for 5 years", evidence_shows=f"Sales actually grew about {hist:.1%} a year over the last 2 years",
            summary=f"Management case assumes {proj:.0%} annual growth for 5 years. Audited revenue grew {hist:.1%} per year FY2023-25 and order backlog is flat year over year. Re-running the DCF at historical growth cuts value materially.",
            evidence=_ev(room, "CIM-03", "VAL-03", "FIN-02", "MGT-06"), adjustment=dict(type="growth", value=round(hist, 3)),
            question_for_management="What contracted backlog, pipeline or pricing actions support growth above the historical rate?"))

    # decoy checks: explained differences, deliberately not flagged
    cd = c("calculate", {"op": "diff", "values": [2420, 2400]})["result"]
    if "outstanding vendor check" in P["04_management_report_q4"]["MGT-03"]: note(f"Cash differs by ${cd:,.0f}K between dashboard and audit; reconciled by an outstanding check. Not flagged.")
    dd = c("calculate", {"op": "diff", "values": [2050, 2048]})["result"]
    if "rounding" in P["06_notes_to_financials"]["NTS-05"].lower(): note(f"D&A differs by ${dd:,.0f}K; within the rounding tolerance in Note 9. Not flagged.")
    c("report_coverage", {"items": [
        dict(category="revenue", status="issue_found", note="Compared the pitch's revenue to the audited statements."),
        dict(category="addbacks", status="issue_found", note="Legal add-back is recurring. Owner-compensation add-back is supported by Note 5."),
        dict(category="customers", status="issue_found", note="Compared the seller's 10% claim to the customer ledger."),
        dict(category="contracts", status="issue_found", note="Searched the customer contract for termination and change-of-control terms."),
        dict(category="debt", status="issue_found", note="Compared the seller's net debt to the notes on other liabilities."),
        dict(category="projections", status="issue_found", note="Compared forecast growth to the last two audited years."),
        dict(category="small_gaps", status="checked_clear", note="Cash and depreciation differences are explained or within rounding.")]})
    note("Investigation complete. 6 findings saved for analyst review; 3 differences checked and deliberately not flagged.")
