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
    r = c.post(f"/api/findings/{debt['id']}/decision", json={"decision": "rejected", "note": "Seller provided a reconciliation"}).json()["valuation"]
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
    assert run["mode"] == "live" and run["input_tokens"] >= 3000 and run["cost_usd"] > 0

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

# ---------------- coverage: how a person learns what the agent did NOT check
from backend import coverage

def test_offline_run_reports_full_coverage_without_warnings():
    agent.run("vertex", mode="offline"); c = coverage.compute("vertex")
    assert len(c["categories"]) == 7 and c["warnings"] == 0 and c["unopened"] == []
    assert any(x["status"] == "checked_clear" for x in c["categories"])

def _fresh_toolbox():
    store.reset_deal("vertex"); rid = store.new_run("vertex", "test", "x")
    return tools.ToolBox(tools.DataRoom("vertex"), rid, "vertex", store)

def test_claiming_a_check_without_opening_the_document_is_flagged():
    tb = _fresh_toolbox(); tb.call("read_document", {"doc_id": "01_cim"})
    tb.call("report_coverage", {"items": [dict(category="contracts", status="checked_clear", note="looked fine")]})
    c = {x["id"]: x for x in coverage.compute("vertex")["categories"]}
    assert "never opened" in c["contracts"]["warning"] and "05_contract_summary" in c["contracts"]["warning"]
    assert c["revenue"]["warning"] == "The agent did not report on this."     # silence is also surfaced

def test_not_checked_and_issue_without_finding_are_flagged():
    tb = _fresh_toolbox()
    for d in tb.room.docs: tb.call("read_document", {"doc_id": d})
    tb.call("report_coverage", {"items": [dict(category="debt", status="not_checked", note="ran out of time"),
                                          dict(category="customers", status="issue_found", note="x")]})
    c = {x["id"]: x for x in coverage.compute("vertex")["categories"]}
    assert "did not check" in c["debt"]["warning"] and "no finding was saved" in c["customers"]["warning"]

def test_coverage_endpoint_and_score_expose_warnings():
    c = _client()
    assert c.get("/api/coverage").json()["warnings"] == 0 and c.get("/api/metrics").json()["coverage"]["warnings"] == 0


def test_reject_requires_a_reason():
    c = _client(); fid = c.get("/api/findings").json()[0]["id"]
    assert c.post(f"/api/findings/{fid}/decision", json={"decision": "rejected"}).status_code == 400
    assert c.post(f"/api/findings/{fid}/decision", json={"decision": "rejected", "note": "  "}).status_code == 400
    assert c.post(f"/api/findings/{fid}/decision", json={"decision": "rejected", "note": "Already reconciled"}).status_code == 200
    f = next(x for x in c.get("/api/findings").json() if x["id"] == fid)
    assert f["status"] == "rejected" and f["decision_note"] == "Already reconciled"


class ForgetfulStub:
    """Saves nothing, ends its turn without reporting coverage; then complies when reminded."""
    def __init__(self): self.n = 0; self.messages = self; self.reminded = False
    def create(self, **kw):
        self.n += 1; u = _blk(input_tokens=100, output_tokens=50)
        last = kw["messages"][-1]["content"]
        if isinstance(last, str) and "report_coverage" in last:
            self.reminded = True
            items = [dict(category=c, status="not_checked", note="n/a") for c in ("revenue","addbacks","customers","contracts","debt","projections","small_gaps")]
            return _blk(content=[_blk(type="tool_use", id="c", name="report_coverage", input={"items": items})], stop_reason="tool_use", usage=u)
        if self.reminded: return _blk(content=[_blk(type="text", text="Done.")], stop_reason="end_turn", usage=u)
        return _blk(content=[_blk(type="text", text="I looked around.")], stop_reason="end_turn", usage=u)

def test_agent_is_reminded_once_if_it_forgets_to_report_coverage():
    stub = ForgetfulStub(); agent.run("vertex", mode="live", client=stub)
    assert stub.reminded
    cats = coverage.compute("vertex")["categories"]
    assert all("did not report" not in " ".join(c.get("warnings", [])) for c in cats)


class StrictStub:
    """Mimics the API's rule: every tool_use must be answered by tool_results in the very next user message.
    First reply is cut off mid-turn (stop_reason max_tokens) yet still contains tool calls."""
    def __init__(self): self.n = 0; self.messages = self
    def create(self, **kw):
        self.n += 1; u = _blk(input_tokens=100, output_tokens=50); m = kw["messages"]
        for i, x in enumerate(m):
            if x["role"] == "assistant":
                ids = [b.id for b in x["content"] if getattr(b, "type", "") == "tool_use"]
                if ids:
                    nxt = m[i + 1]["content"] if i + 1 < len(m) else []
                    assert isinstance(nxt, list) and {r["tool_use_id"] for r in nxt if r.get("type") == "tool_result"} == set(ids), "400: tool_use without tool_result"
        if self.n == 1:
            return _blk(content=[_blk(type="tool_use", id="x1", name="list_documents", input={}), _blk(type="tool_use", id="x2", name="list_documents", input={})], stop_reason="max_tokens", usage=u)
        if self.n == 2: return _blk(content=[_blk(type="text", text="done")], stop_reason="end_turn", usage=u)
        items = [dict(category=c, status="not_checked", note="n/a") for c in ("revenue","addbacks","customers","contracts","debt","projections","small_gaps")]
        if self.n == 3: return _blk(content=[_blk(type="tool_use", id="c", name="report_coverage", input={"items": items})], stop_reason="tool_use", usage=u)
        return _blk(content=[_blk(type="text", text="ok")], stop_reason="end_turn", usage=u)

def test_truncated_turn_with_tool_calls_does_not_break_the_conversation():
    stub = StrictStub(); agent.run("vertex", mode="live", client=stub)
    assert stub.n == 4 and store.latest_run("vertex")["status"] == "done"

# ---------------- financial materiality ranks the queue by dollars at stake
from backend import materiality

def test_materiality_tiers_come_from_equity_impact_not_from_the_llm():
    base = materiality.base_equity()
    big = materiality.of(dict(adjustment=dict(type="growth"), impact_equity=-0.25 * base, severity="Low"), base)
    mid = materiality.of(dict(adjustment=dict(type="net_debt"), impact_equity=-0.026 * base, severity="High"), base)
    assert big["tier"] == "Critical" and big["quantified"]          # agent's own 'Low' severity is ignored when dollars are known
    assert mid["tier"] == "Medium" and abs(mid["pct"] - 0.026) < 1e-9

def test_unquantified_findings_fall_back_to_severity_and_say_so():
    m = materiality.of(dict(adjustment=None, impact_equity=None, severity="High"), 100000)
    assert m["tier"] == "High" and not m["quantified"] and "Not quantified" in m["basis"]
    rev = materiality.of(dict(adjustment=dict(type="base_revenue"), impact_equity=0, severity="High"), 100000)
    assert not rev["quantified"]                                    # a $0 valuation effect must not read as 'Low'

def test_queue_is_sorted_by_materiality():
    c = _client(); fs = c.get("/api/findings").json()
    keys = [(materiality.ORDER[f["materiality"]["tier"]], 0 if f["materiality"]["quantified"] else 1, -(f["materiality"]["dollars_k"] or 0)) for f in fs]
    assert keys == sorted(keys) and fs[0]["materiality"]["tier"] == "Critical"
