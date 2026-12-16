"""Tools the agent can call. Deliberately NO tool to accept/reject findings or change the valuation:
the agent recommends, the analyst decides (enforced in code, not by prompt)."""
import re, json
from pathlib import Path
from . import financial as fin

DATA = Path(__file__).resolve().parent.parent / "data"
PID = re.compile(r"^\[([A-Z]+-\d+)\]\s*(.*)$")

class DataRoom:
    def __init__(self, deal_id):
        self.dir = DATA / deal_id / "docs"
        self.docs, self.passages = {}, {}
        for p in sorted(self.dir.glob("*.md")):
            did = p.stem
            self.docs[did] = p.read_text()
            self.passages[did] = {}
            for line in self.docs[did].splitlines():
                m = PID.match(line.strip())
                if m: self.passages[did][m.group(1)] = m.group(2)

    def doc_of(self, passage_id):
        for d, ps in self.passages.items():
            if passage_id in ps: return d

    @staticmethod
    def _norm(s): return re.sub(r"\s+", " ", s).strip().lower()

    def verify(self, doc_id, passage_id, quote):
        """Evidence must exist verbatim in the cited passage. This is the traceability guarantee."""
        text = self.passages.get(doc_id, {}).get(passage_id)
        if text is None: return False, f"passage {passage_id} not found in {doc_id}"
        if self._norm(quote) not in self._norm(text): return False, f"quote not found verbatim in {passage_id}; passage reads: {text}"
        return True, "ok"

    def find_quote(self, doc_id, quote):
        """Return the passage id whose text contains the quote verbatim, else None."""
        q = self._norm(quote)
        if len(q) < 8: return None
        for pid, txt in self.passages.get(doc_id, {}).items():
            if q in self._norm(txt): return pid
        return None

    def search(self, query, k=6):
        terms = [t for t in re.findall(r"[a-z0-9%$]+", query.lower()) if len(t) > 2]
        scored = []
        for d, ps in self.passages.items():
            for pid, txt in ps.items():
                s = sum(txt.lower().count(t) for t in terms)
                if s: scored.append((s, d, pid, txt))
        scored.sort(reverse=True)
        return [dict(doc_id=d, passage_id=p, text=t) for _, d, p, t in scored[:k]]

TOOL_SCHEMAS = [
 {"name": "list_documents", "description": "List all documents in the deal data room.", "input_schema": {"type": "object", "properties": {}}},
 {"name": "read_document", "description": "Read one document in full. Every citable passage starts with an ID like [CIM-04].",
  "input_schema": {"type": "object", "properties": {"doc_id": {"type": "string"}}, "required": ["doc_id"]}},
 {"name": "search_documents", "description": "Keyword search across all passages. Returns doc_id, passage_id, text.",
  "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}},
 {"name": "calculate", "description": "Exact arithmetic. ops: sum, diff, ratio, pct_diff (a vs b), share, cagr (start,end,years), mean. NEVER do arithmetic yourself.",
  "input_schema": {"type": "object", "properties": {"op": {"type": "string"}, "values": {"type": "array", "items": {"type": "number"}}}, "required": ["op", "values"]}},
 {"name": "run_valuation", "description": "Run the DCF engine on the seller case with optional overrides (what-if). Overrides keys: base_revenue, base_ebitda, growth, net_debt, wacc. Returns EV and equity value in USD thousands.",
  "input_schema": {"type": "object", "properties": {"overrides": {"type": "object"}}}},
 {"name": "report_coverage", "description": "Call ONCE, right before you finish. Report honestly on every category you were expected to cover. A category you did not look at must be 'not_checked'. Your report is cross-checked against which documents you actually opened.",
  "input_schema": {"type": "object", "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
     "category": {"type": "string", "enum": ["revenue", "addbacks", "customers", "contracts", "debt", "projections", "small_gaps"]},
     "status": {"type": "string", "enum": ["issue_found", "checked_clear", "not_checked"]},
     "note": {"type": "string", "description": "One plain-English line, e.g. what you compared and what you concluded."}}, "required": ["category", "status", "note"]}}}, "required": ["items"]}},
 {"name": "save_finding", "description": "Save one finding for analyst review. Every evidence item must quote the cited passage VERBATIM or the save is rejected. Include an adjustment only when the finding implies a specific change to a valuation input.",
  "input_schema": {"type": "object", "properties": {
     "title": {"type": "string"},
     "workstream": {"type": "string", "enum": ["Financial", "Commercial", "Legal", "Debt-like items", "Valuation"]},
     "severity": {"type": "string", "enum": ["High", "Medium", "Low"]},
     "confidence": {"type": "number", "description": "0 to 1"},
     "summary": {"type": "string", "description": "What the documents claim vs what the evidence shows, with computed figures."},
     "seller_claim": {"type": "string", "description": "One plain-English line: what the seller says. No jargon."},
     "evidence_shows": {"type": "string", "description": "One plain-English line: what the records actually show. No jargon."},
     "evidence": {"type": "array", "items": {"type": "object", "properties": {"doc_id": {"type": "string"}, "passage_id": {"type": "string"}, "quote": {"type": "string"}}, "required": ["doc_id", "passage_id", "quote"]}},
     "adjustment": {"type": "object", "properties": {"type": {"type": "string", "enum": ["base_revenue", "base_ebitda", "net_debt", "growth"]}, "value": {"type": "number"}}},
     "question_for_management": {"type": "string"}},
   "required": ["title", "workstream", "severity", "confidence", "summary", "seller_claim", "evidence_shows", "evidence", "question_for_management"]}},
]

class ToolBox:
    def __init__(self, room: DataRoom, run_id: int, deal_id: str, store, replace_id=None):
        self.room, self.run_id, self.deal_id, self.store, self.replace_id = room, run_id, deal_id, store, replace_id
        self.saved = []

    def call(self, name, args):
        try:
            out = getattr(self, "t_" + name)(**args)
        except Exception as e:
            out = {"error": f"{type(e).__name__}: {e}"}
        self.store.log(self.run_id, "tool", name, {"args": args, "result": out})
        return out

    def t_list_documents(self): return [{"doc_id": d, "title": t.splitlines()[0].lstrip("# ")} for d, t in self.room.docs.items()]
    def t_read_document(self, doc_id):
        if doc_id not in self.room.docs: return {"error": f"unknown doc {doc_id}"}
        return self.room.docs[doc_id]
    def t_search_documents(self, query): return self.room.search(query)
    def t_calculate(self, op, values): return {"result": fin.calculate(op, values)}
    def t_run_valuation(self, overrides=None):
        a = fin.apply_adjustments([{"type": k, "value": v} for k, v in (overrides or {}).items() if k in fin.Assumptions.__dataclass_fields__])
        r = fin.dcf(a); return {k: r[k] for k in ("enterprise_value", "equity_value", "ebitda_margin", "implied_ev_ebitda")}

    def t_report_coverage(self, items):
        from .coverage import IDS
        bad = [i.get('category') for i in items if i.get('category') not in IDS]
        return {'recorded': len(items), 'unknown_categories': bad, 'missing': [c for c in IDS if c not in {i.get('category') for i in items}]}

    def t_save_finding(self, title, workstream, severity, confidence, summary, evidence, question_for_management, adjustment=None, seller_claim="", evidence_shows=""):
        if not evidence: return {"error": "at least one evidence item required"}
        checked, errs = [], []
        for e in evidence:
            ok, msg = self.room.verify(e["doc_id"], e["passage_id"], e["quote"])
            checked.append({**e, "verified": ok}); 
            if not ok: errs.append(f"{e['doc_id']}/{e['passage_id']}: {msg}")
        if errs: return {"error": "evidence verification failed, fix quotes and retry", "details": errs}
        impact = None
        if adjustment:
            adj = {"type": adjustment["type"], "mode": "set", "value": float(adjustment["value"])}
            impact = fin.revised_valuation([adj])["delta_equity"]
            adjustment = adj
        data = dict(seller_claim=seller_claim, evidence_shows=evidence_shows, title=title, workstream=workstream, severity=severity, confidence=round(float(confidence), 2), summary=summary,
                    evidence=checked, adjustment=adjustment, impact_equity=impact, question_for_management=question_for_management)
        if self.replace_id:   # analyst asked for a re-check: revise in place, keep the old version for comparison
            old = self.store.get_finding(self.replace_id)
            data["revisions"] = (old.get("revisions") or []) + [{k: old.get(k) for k in ("title", "summary", "seller_claim", "evidence_shows", "adjustment", "severity", "confidence")}]
            data["recheck"] = old.get("recheck")
            self.store.replace_finding(self.replace_id, data); fid = self.replace_id
        else:
            fid = self.store.add_finding(self.run_id, self.deal_id, data)
        self.saved.append(fid)
        return {"saved": True, "finding_id": fid, "standalone_equity_impact": impact}
