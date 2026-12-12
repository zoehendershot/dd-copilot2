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
