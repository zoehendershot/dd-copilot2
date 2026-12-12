import json, os
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from . import store, agent, financial as fin
from .tools import DataRoom, DATA
from evals.score import score

ROOT = Path(__file__).resolve().parent.parent
DEAL = "vertex"
app = FastAPI(title="Due Diligence Copilot")
store.init()
SEV = {"High": 0, "Medium": 1, "Low": 2}

def ranked():
    fs = store.findings(DEAL)
    return sorted(fs, key=lambda f: (SEV[f["severity"]], -f["confidence"], f["id"]))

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

@app.get("/api/trace")
def trace():
    r = store.latest_run(DEAL)
    return store.trace(r["id"]) if r else []

@app.get("/api/metrics")
def metrics(): return score(DEAL)

@app.get("/")
def index(): return FileResponse(ROOT / "frontend" / "index.html")
app.mount("/static", StaticFiles(directory=ROOT / "frontend"), name="static")
