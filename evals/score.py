"""Scores a run against the hidden answer key. Maps to the six test metrics in the project brief."""
import json
from pathlib import Path
from backend import store, coverage, financial as fin
from backend.tools import DataRoom
ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.load(open(ROOT / "config.json"))

def _gt(deal_id): return json.load(open(ROOT / "data" / deal_id / "ground_truth.json"))

def match(finding, gt_items):
    cited = {e["passage_id"] for e in finding["evidence"]}
    best, best_hits = None, 0
    for g in gt_items:
        hits = len(cited & set(g["anchors"]))
        if hits > best_hits: best, best_hits = g, hits
    return best

def score(deal_id="vertex"):
    gt, run, allf = _gt(deal_id), store.latest_run(deal_id), store.findings(deal_id)
    fs = [f for f in allf if f.get("source") != "analyst"]      # score the AGENT only; analyst-added findings are reported separately
    if not run: return {"error": "no run yet"}
    room = DataRoom(deal_id)
    issues = [g for g in gt["issues"] if g["type"] == "issue"]
    decoys = [g for g in gt["issues"] if g["type"] == "decoy"]
    matched, tp, decoy_hits, unmatched = {}, [], [], []
    for f in fs:
        g = match(f, gt["issues"])
        if g is None: unmatched.append(f)
        elif g["type"] == "decoy": decoy_hits.append((f, g))
        else:
            matched.setdefault(g["gt_id"], f)
            tp.append(f)
    found = set(matched)
    missed = [g for g in issues if g["gt_id"] not in found]
    n = len(fs)
    detection = dict(true_positives=len(found), issues_total=len(issues), missed=[g["label"] for g in missed],
        recall=round(len(found) / len(issues), 3), precision=round(len(found) / n, 3) if n else None,
        false_positives=len(decoy_hits) + len(unmatched) + (len(tp) - len(found)),
        decoys_flagged=[g["label"] for _, g in decoy_hits], decoys_total=len(decoys), unmatched=[f["title"] for f in unmatched])
    # numeric accuracy on findings that carry a valuation input
    num_items, num_ok, errs = [g for g in issues if g["adjustment"]], 0, []
    for g in num_items:
        f = matched.get(g["gt_id"]); a = g["adjustment"]
        if f and f.get("adjustment") and f["adjustment"]["type"] == a["type"]:
            err = abs(f["adjustment"]["value"] - a["value"])
            if err <= a["tolerance"]: num_ok += 1
            errs.append(err / abs(a["value"]))
    fin_acc = dict(numeric_inputs_correct=num_ok, numeric_inputs_total=len(num_items), accuracy=round(num_ok / len(num_items), 3),
                   mean_abs_pct_error=round(sum(errs) / len(errs), 4) if errs else None)
    adjs = [dict(f["adjustment"], mode="set") for f in fs if f.get("adjustment")]
    v = fin.revised_valuation(adjs)["revised"]
    fin_acc["revised_ev"] = v["enterprise_value"]; fin_acc["expected_ev"] = gt["expected_revised_enterprise_value"]
    fin_acc["ev_error_pct"] = round(abs(v["enterprise_value"] - gt["expected_revised_enterprise_value"]) / gt["expected_revised_enterprise_value"], 4)
    # traceability: re-verify every quote against the source documents, independent of the agent's own check
    ev = [e for f in fs for e in f["evidence"]]
    ok = sum(room.verify(e["doc_id"], e["passage_id"], e["quote"])[0] for e in ev)
    trace = dict(evidence_items=len(ev), verified=ok, traceable_pct=round(ok / len(ev), 3) if ev else None,
                 findings_with_2plus_sources=sum(len({e["doc_id"] for e in f["evidence"]}) >= 2 for f in fs), findings=n)
    # human intervention
    decided = [f for f in fs if f["status"] != "pending"]
    acc = [f for f in decided if f["status"] == "accepted"]
    human = dict(decided=len(decided), accepted=len(acc), rejected=sum(f["status"] == "rejected" for f in decided),
        needs_info=sum(f["status"] == "needs_info" for f in decided),
        analyst_added=len(allf) - len(fs), rechecks=sum(bool(f.get("recheck")) for f in fs), rechecks_changed=sum(bool((f.get("recheck") or {}).get("changed")) for f in fs), edited=sum(f.get("override_value") is not None for f in decided),
        accept_rate=round(len(acc) / len(decided), 3) if decided else None,
        edit_rate=round(sum(f.get("override_value") is not None for f in decided) / len(decided), 3) if decided else None,
        mean_review_seconds=round(sum(f["review_seconds"] or 0 for f in decided) / len(decided), 1) if decided else None)
    # time savings and ROI (assumption-driven, labelled)
    review_min = (sum(f["review_seconds"] or 0 for f in decided) / 60) if decided else n * 3.0
    review_basis = "measured in UI" if decided else "assumed 3 min/finding (no decisions yet)"
    agent_min = (run["seconds"] or 0) / 60
    manual_h, rate = CONFIG["baseline_manual_hours"], CONFIG["analyst_hourly_cost_usd"]
    with_ai_h = (agent_min + review_min) / 60
    cost_ai = run["cost_usd"] + with_ai_h * rate
    cost_manual = manual_h * rate
    roi = dict(manual_hours_assumed=manual_h, agent_minutes=round(agent_min, 2), review_minutes=round(review_min, 1), review_basis=review_basis,
        hours_saved=round(manual_h - with_ai_h, 2), time_saved_pct=round(1 - with_ai_h / manual_h, 3), api_cost_usd=round(run["cost_usd"], 4),
        cost_with_ai_usd=round(cost_ai, 2), cost_manual_usd=round(cost_manual, 2), roi_multiple=round((cost_manual - cost_ai) / cost_ai, 2),
        tokens=dict(input=run["input_tokens"], output=run["output_tokens"]), run_mode=run["mode"], note=CONFIG["baseline_note"])
    cov = coverage.compute(deal_id)
    cov_s = dict(categories=len(cov["categories"]), warnings=cov["warnings"], details=[c["warning"] for c in cov["categories"] if c["warning"]])
    return dict(coverage=cov_s, run=dict(id=run["id"], mode=run["mode"], model=run["model"]), detection=detection, financial_accuracy=fin_acc,
                traceability=trace, human_intervention=human, time_and_roi=roi)
