import json, os
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from . import store, agent, coverage, materiality, financial as fin
from .tools import DataRoom, DATA
from evals.score import score

ROOT = Path(__file__).resolve().parent.parent
DEAL = "vertex"
app = FastAPI(title="Due Diligence Copilot")
store.init()
SEV = {"High": 0, "Medium": 1, "Low": 2}

def ranked():
    """Queue order = financial materiality (dollars at stake), then the agent's own confidence."""
    fs, base = store.findings(DEAL), materiality.base_equity()
    for f in fs: f["materiality"] = materiality.of(f, base)
    return sorted(fs, key=materiality.sort_key)

class Decision(BaseModel):
    decision: str            # accepted | rejected | needs_info
    note: str = ""
    override_value: float | None = None
    review_seconds: float | None = None

class Investigate(BaseModel):
    mode: str = "auto"       # auto | live | offline

@app.get("/api/deal")
def deal():
    d = json.load(open(DATA / DEAL / "deal.json")); room = DataRoom(DEAL)
    d["documents"] = [{"doc_id": k, "title": v.splitlines()[0].lstrip("# "), "passages": len(room.passages[k])} for k, v in room.docs.items()]
    d["run"] = store.latest_run(DEAL); d["live_available"] = bool(os.environ.get("ANTHROPIC_API_KEY"))
    return d

@app.post("/api/investigate")
def investigate(req: Investigate):
    if req.mode == "live" and not os.environ.get("ANTHROPIC_API_KEY"):
        raise HTTPException(400, "ANTHROPIC_API_KEY not set; run in offline mode or export the key and restart.")
    try: agent.run(DEAL, mode=req.mode)
    except Exception as e: raise HTTPException(500, f"agent run failed: {e}")
    return {"findings": ranked(), "run": store.latest_run(DEAL)}

class NewFinding(BaseModel):
    title: str
    seller_claim: str = ""
    evidence_shows: str = ""
    doc_id: str
    quote: str
    severity: str = "High"
    adjustment_type: str | None = None
    adjustment_value: float | None = None

class Recheck(BaseModel):
    note: str
    mode: str = "auto"

@app.post("/api/findings")
def add_missed_finding(n: NewFinding):
    """Analyst adds a problem the agent missed. The quote must appear verbatim in the chosen document."""
    run = store.latest_run(DEAL)
    if not run: raise HTTPException(400, "Run the investigation first.")
    if not n.title.strip(): raise HTTPException(400, "Give the finding a short title.")
    room = DataRoom(DEAL)
    if n.doc_id not in room.docs: raise HTTPException(400, "Unknown document.")
    pid = room.find_quote(n.doc_id, n.quote)
    if not pid: raise HTTPException(400, "That text was not found word for word in the selected document. Copy it exactly from the document.")
    adj, impact = None, None
    if n.adjustment_type:
        if n.adjustment_type not in ("base_revenue", "base_ebitda", "net_debt", "growth") or n.adjustment_value is None:
            raise HTTPException(400, "Pick what to change and give a number.")
        adj = dict(type=n.adjustment_type, mode="set", value=float(n.adjustment_value))
        impact = fin.revised_valuation([adj])["delta_equity"]
    data = dict(source="analyst", title=n.title.strip(), workstream="Added by analyst", severity=n.severity if n.severity in SEV else "High", confidence=1.0,
                summary=n.evidence_shows.strip() or n.title.strip(), seller_claim=n.seller_claim.strip(), evidence_shows=n.evidence_shows.strip(),
                evidence=[dict(doc_id=n.doc_id, passage_id=pid, quote=n.quote.strip(), verified=True)], adjustment=adj, impact_equity=impact,
                question_for_management="")
    fid = store.add_finding(run["id"], DEAL, data, status="accepted", note="Added by the analyst: the agent missed this.")
    return {"id": fid}

@app.post("/api/findings/{fid}/recheck")
def recheck(fid: int, r: Recheck):
    if not r.note.strip(): raise HTTPException(400, "Tell the agent what to look at again.")
    f = store.get_finding(fid)
    if not f: raise HTTPException(404)
    if f.get("source") == "analyst": raise HTTPException(400, "You added this one yourself.")
    if r.mode == "live" and not os.environ.get("ANTHROPIC_API_KEY"): raise HTTPException(400, "ANTHROPIC_API_KEY not set.")
    try: return agent.recheck(DEAL, fid, r.note.strip(), mode=r.mode)
    except Exception as e: raise HTTPException(500, f"re-check failed: {e}")

@app.get("/api/findings")
def findings(): return ranked()

@app.get("/api/doc/{doc_id}")
def doc(doc_id: str):
    room = DataRoom(DEAL)
    if doc_id not in room.docs: raise HTTPException(404)
    lines = []
    from .tools import PID
    for ln in room.docs[doc_id].splitlines():
        m = PID.match(ln.strip())
        lines.append({"id": m.group(1), "text": m.group(2)} if m else {"id": None, "text": ln})
    return {"doc_id": doc_id, "lines": lines}

@app.post("/api/findings/{fid}/decision")
def decide(fid: int, d: Decision):
    if d.decision not in ("accepted", "rejected", "needs_info", "pending"): raise HTTPException(400, "bad decision")
    if not any(f["id"] == fid for f in store.findings(DEAL)): raise HTTPException(404)
    if d.decision == "rejected" and not (d.note or "").strip():
        raise HTTPException(400, "A reason is required to reject a finding")
    store.decide(fid, d.decision, d.note, d.override_value, d.review_seconds)
    return {"ok": True, "valuation": valuation()}

@app.get("/api/valuation")
def valuation():
    """Revised valuation uses ONLY analyst-accepted findings (with analyst overrides). Agent output alone never moves a number."""
    adjs, applied = [], []
    for f in store.findings(DEAL):
        if f["status"] == "accepted" and f.get("adjustment"):
            a = dict(f["adjustment"]); 
            if f.get("override_value") is not None: a["value"] = f["override_value"]
            adjs.append(a); applied.append(dict(finding_id=f["id"], title=f["title"], **a, overridden=f.get("override_value") is not None))
    v = fin.revised_valuation(adjs)
    bridge, prev = [], v["seller"]["equity_value"]
    for i, ap in enumerate(applied):
        cur = fin.revised_valuation(adjs[: i + 1])["revised"]["equity_value"]
        bridge.append(dict(finding_id=ap["finding_id"], title=ap["title"], delta=cur - prev, type=ap["type"])); prev = cur
    return dict(bridge=bridge, seller=v["seller"], revised=v["revised"], delta_ev=v["delta_ev"], delta_equity=v["delta_equity"], applied=applied,
                sensitivity=fin.sensitivity(fin.apply_adjustments(adjs)))

@app.get("/api/config")
def config(): return agent.CONFIG

@app.get("/api/coverage")
def get_coverage(): return coverage.compute(DEAL)

@app.get("/api/trace")
def trace():
    r = store.latest_run(DEAL)
    return store.trace(r["id"]) if r else []

@app.get("/api/metrics")
def metrics(): return score(DEAL)

@app.get("/insights")
def insights(): return FileResponse(ROOT / "frontend" / "insights.html")

@app.get("/")
def index(): return FileResponse(ROOT / "frontend" / "index.html")
app.mount("/static", StaticFiles(directory=ROOT / "frontend"), name="static")
