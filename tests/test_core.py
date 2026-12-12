import sys, os, types, pathlib, tempfile
os.environ["DD_DB"] = os.path.join(tempfile.mkdtemp(), "test.sqlite")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from backend import store, agent, tools, financial as fin
from evals.score import score
from fastapi.testclient import TestClient

store.init()

def test_agent_has_no_decision_tools():
    names = {t["name"] for t in tools.TOOL_SCHEMAS}
    assert not any(w in n for n in names for w in ("accept", "approve", "reject", "decide", "pay"))

def test_fabricated_quote_is_rejected():
    store.reset_deal("vertex"); rid = store.new_run("vertex", "test", "x")
    tb = tools.ToolBox(tools.DataRoom("vertex"), rid, "vertex", store)
    bad = tb.call("save_finding", dict(title="t", workstream="Financial", severity="High", confidence=.9, summary="s",
        evidence=[dict(doc_id="01_cim", passage_id="CIM-02", quote="Revenue was $99,999K")], question_for_management="q"))
    assert "error" in bad and not store.findings("vertex")

def test_wrong_passage_id_is_rejected():
    ok, _ = tools.DataRoom("vertex").verify("01_cim", "CIM-99", "anything"); assert not ok

def test_valuation_math_is_deterministic():
    assert fin.dcf(fin.SELLER_CASE)["enterprise_value"] == fin.dcf(fin.SELLER_CASE)["enterprise_value"]
    assert fin.calculate("cagr", [38700, 46100, 2]) == 0.091428
    assert fin.irr([-100, 110]) - 0.10 < 1e-4

def test_offline_run_scores_clean_and_no_decoys():
    agent.run("vertex", mode="offline"); s = score()
    assert s["detection"]["recall"] == 1.0 and s["detection"]["decoys_flagged"] == []
    assert s["traceability"]["traceable_pct"] == 1.0

def test_valuation_moves_only_on_analyst_acceptance():
    c = TestClient(__import__("backend.app", fromlist=["app"]).app)
    c.post("/api/investigate", json={"mode": "offline"})
    assert c.get("/api/valuation").json()["delta_equity"] == 0          # agent output alone changes nothing
    fs = c.get("/api/findings").json(); debt = next(f for f in fs if f["adjustment"] and f["adjustment"]["type"] == "net_debt")
    r = c.post(f"/api/findings/{debt['id']}/decision", json={"decision": "accepted"}).json()["valuation"]
    assert r["delta_equity"] == -3100
    r = c.post(f"/api/findings/{debt['id']}/decision", json={"decision": "accepted", "override_value": 4000}).json()["valuation"]
    assert r["delta_equity"] == -1400                                    # analyst override wins
    r = c.post(f"/api/findings/{debt['id']}/decision", json={"decision": "rejected"}).json()["valuation"]
    assert r["delta_equity"] == 0

# --- live loop with a scripted stub client (no API spend): bad quote -> error -> retry -> done
def _blk(**k): return types.SimpleNamespace(**k)
class StubClient:
    def __init__(self):
        self.n = 0; self.messages = self
    def create(self, **kw):
        self.n += 1; u = _blk(input_tokens=1000, output_tokens=200)
        good = dict(title="Revenue gap", workstream="Financial", severity="High", confidence=.9, summary="s", question_for_management="q",
                    evidence=[dict(doc_id="01_cim", passage_id="CIM-02", quote="FY2025 revenue was $48,200K")])
        bad = {**good, "evidence": [dict(doc_id="01_cim", passage_id="CIM-02", quote="revenue was $50,000K")]}
        if self.n == 1: return _blk(content=[_blk(type="tool_use", id="a", name="save_finding", input=bad)], stop_reason="tool_use", usage=u)
        if self.n == 2: return _blk(content=[_blk(type="tool_use", id="b", name="save_finding", input=good)], stop_reason="tool_use", usage=u)
        return _blk(content=[_blk(type="text", text="Done. Checked revenue only.")], stop_reason="end_turn", usage=u)

def test_live_loop_recovers_from_bad_quote_and_tracks_cost():
    agent.run("vertex", mode="live", client=StubClient())
    fs, run = store.findings("vertex"), store.latest_run("vertex")
    assert len(fs) == 1 and fs[0]["evidence"][0]["verified"]
    assert run["mode"] == "live" and run["input_tokens"] == 3000 and run["cost_usd"] > 0

# ---------------- add-a-missed-finding and re-check
def _client():
    c = TestClient(__import__("backend.app", fromlist=["app"]).app); c.post("/api/investigate", json={"mode": "offline"}); return c

def test_analyst_can_add_missed_finding_with_verified_quote():
    c = _client()
    ok = c.post("/api/findings", json=dict(title="Warranty reserve looks low", seller_claim="Reserve is adequate", evidence_shows="Only $320K reserved",
        doc_id="06_notes_to_financials", quote="$320K of accrued warranty"))
    assert ok.status_code == 200
    f = next(x for x in c.get("/api/findings").json() if x["id"] == ok.json()["id"])
    assert f["source"] == "analyst" and f["status"] == "accepted" and f["evidence"][0]["passage_id"] == "NTS-03"

def test_added_finding_with_invented_quote_is_rejected():
    c = _client()
    bad = c.post("/api/findings", json=dict(title="x", doc_id="01_cim", quote="Revenue was definitely $99,999K"))
    assert bad.status_code == 400 and "word for word" in bad.json()["detail"]

def test_added_finding_can_move_valuation_and_is_not_scored_as_agent():
    c = _client(); before = c.get("/api/valuation").json()["delta_equity"]
    c.post("/api/findings", json=dict(title="Debt higher", doc_id="01_cim", quote="Net debt at Dec 31, 2025 was $2,600K", adjustment_type="net_debt", adjustment_value=4000))
    assert c.get("/api/valuation").json()["delta_equity"] == before - 1400
    m = c.get("/api/metrics").json()
    assert m["human_intervention"]["analyst_added"] == 1 and m["detection"]["precision"] == 1.0

def test_offline_recheck_reverifies_and_records_note():
    c = _client(); fid = c.get("/api/findings").json()[0]["id"]
    r = c.post(f"/api/findings/{fid}/recheck", json={"note": "Is 22% right?", "mode": "offline"}).json()
    assert r["recheck"]["note"] == "Is 22% right?" and r["recheck"]["changed"] is False and "re-verified" in r["recheck"]["reply"]

def test_empty_recheck_note_rejected():
    c = _client(); fid = c.get("/api/findings").json()[0]["id"]
    assert c.post(f"/api/findings/{fid}/recheck", json={"note": "  ", "mode": "offline"}).status_code == 400

class RecheckStub:
    def __init__(self, revise): self.n = 0; self.revise = revise; self.messages = self
    def create(self, **kw):
        self.n += 1; u = _blk(input_tokens=500, output_tokens=100)
        if self.revise and self.n == 1:
            inp = dict(title="Revised: Cirrus share is 22%", workstream="Commercial", severity="High", confidence=.8, summary="s2", seller_claim="a", evidence_shows="b",
                       question_for_management="q", evidence=[dict(doc_id="03_customer_revenue", passage_id="CUS-02", quote="Cirrus Cloud | 10,140 | 22.0%")])
            return _blk(content=[_blk(type="tool_use", id="r", name="save_finding", input=inp)], stop_reason="tool_use", usage=u)
        return _blk(content=[_blk(type="text", text="I re-read the ledger. " + ("I changed it." if self.revise else "The original stands."))], stop_reason="end_turn", usage=u)

def test_live_recheck_revises_finding_and_returns_it_to_queue():
    c = _client(); f0 = next(x for x in c.get("/api/findings").json() if x["adjustment"] is None); fid = f0["id"]
    c.post(f"/api/findings/{fid}/decision", json={"decision": "accepted"})
    r = agent.recheck("vertex", fid, "check the denominator", client=RecheckStub(revise=True))
    assert r["status"] == "pending" and r["title"].startswith("Revised") and r["recheck"]["changed"] and r["recheck"]["previous"]["title"] == f0["title"]
    assert len(r["revisions"]) == 1 and store.latest_run("vertex")["input_tokens"] >= 500

def test_live_recheck_can_keep_original_and_keeps_analyst_decision():
    c = _client(); f0 = c.get("/api/findings").json()[0]; fid = f0["id"]
    c.post(f"/api/findings/{fid}/decision", json={"decision": "accepted"})
    r = agent.recheck("vertex", fid, "are you sure?", client=RecheckStub(revise=False))
    assert r["title"] == f0["title"] and r["status"] == "accepted" and r["recheck"]["changed"] is False
