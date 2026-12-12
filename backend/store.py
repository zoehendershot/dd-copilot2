import json, os, sqlite3, time, threading
from pathlib import Path
DB = Path(os.environ.get("DD_DB") or Path(__file__).resolve().parent.parent / "dd.sqlite")
_lock = threading.Lock()

def conn():
    c = sqlite3.connect(DB, check_same_thread=False); c.row_factory = sqlite3.Row; return c

def init():
    with _lock, conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, deal_id TEXT, mode TEXT, model TEXT, started REAL, seconds REAL,
            input_tokens INT DEFAULT 0, output_tokens INT DEFAULT 0, cost_usd REAL DEFAULT 0, status TEXT, error TEXT);
        CREATE TABLE IF NOT EXISTS findings(id INTEGER PRIMARY KEY, run_id INT, deal_id TEXT, data TEXT,
            status TEXT DEFAULT 'pending', decision_note TEXT, override_value REAL, review_seconds REAL, decided_at REAL);
        CREATE TABLE IF NOT EXISTS trace(id INTEGER PRIMARY KEY, run_id INT, ts REAL, kind TEXT, name TEXT, payload TEXT);
        """)

def reset_deal(deal_id):
    with _lock, conn() as c:
        c.execute("DELETE FROM findings WHERE deal_id=?", (deal_id,))
        c.execute("DELETE FROM trace WHERE run_id IN (SELECT id FROM runs WHERE deal_id=?)", (deal_id,))
        c.execute("DELETE FROM runs WHERE deal_id=?", (deal_id,))

def new_run(deal_id, mode, model):
    with _lock, conn() as c:
        cur = c.execute("INSERT INTO runs(deal_id,mode,model,started,status) VALUES(?,?,?,?,?)", (deal_id, mode, model, time.time(), "running"))
        return cur.lastrowid

def finish_run(run_id, status, error=None, usage=None, cost=0.0):
    with _lock, conn() as c:
        r = c.execute("SELECT started FROM runs WHERE id=?", (run_id,)).fetchone()
        u = usage or {}
        c.execute("UPDATE runs SET status=?,error=?,seconds=?,input_tokens=?,output_tokens=?,cost_usd=? WHERE id=?",
                  (status, error, time.time() - r["started"], u.get("input", 0), u.get("output", 0), cost, run_id))

def log(run_id, kind, name, payload):
    with _lock, conn() as c:
        c.execute("INSERT INTO trace(run_id,ts,kind,name,payload) VALUES(?,?,?,?,?)", (run_id, time.time(), kind, name, json.dumps(payload, default=str)))

def add_finding(run_id, deal_id, data, status="pending", note=None):
    with _lock, conn() as c:
        cur = c.execute("INSERT INTO findings(run_id,deal_id,data,status,decision_note) VALUES(?,?,?,?,?)", (run_id, deal_id, json.dumps(data), status, note))
        return cur.lastrowid

def get_finding(fid):
    with _lock, conn() as c:
        r = c.execute("SELECT * FROM findings WHERE id=?", (fid,)).fetchone()
    return _row(r) if r else None

def replace_finding(fid, data):
    """Agent revised a finding after an analyst re-check request: new content, back to the analyst's queue."""
    with _lock, conn() as c:
        c.execute("UPDATE findings SET data=?,status='pending',override_value=NULL,review_seconds=NULL,decided_at=NULL WHERE id=?", (json.dumps(data), fid))

def patch_finding(fid, **kv):
    with _lock, conn() as c:
        r = c.execute("SELECT data FROM findings WHERE id=?", (fid,)).fetchone()
        d = json.loads(r["data"]); d.update(kv)
        c.execute("UPDATE findings SET data=? WHERE id=?", (json.dumps(d), fid))

def add_usage(run_id, inp, out, cost):
    with _lock, conn() as c:
        c.execute("UPDATE runs SET input_tokens=input_tokens+?,output_tokens=output_tokens+?,cost_usd=cost_usd+? WHERE id=?", (inp, out, cost, run_id))

def _row(r):
    d = json.loads(r["data"]); d.update(id=r["id"], run_id=r["run_id"], status=r["status"], decision_note=r["decision_note"],
        override_value=r["override_value"], review_seconds=r["review_seconds"]); return d

def findings(deal_id, run_id=None):
    with _lock, conn() as c:
        if run_id is None:
            r = c.execute("SELECT MAX(id) m FROM runs WHERE deal_id=?", (deal_id,)).fetchone()["m"]
            if r is None: return []
            run_id = r
        rows = c.execute("SELECT * FROM findings WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
    return [_row(r) for r in rows]

def decide(fid, status, note, override, review_seconds):
    with _lock, conn() as c:
        c.execute("UPDATE findings SET status=?,decision_note=?,override_value=?,review_seconds=?,decided_at=? WHERE id=?",
                  (status, note, override, review_seconds, time.time(), fid))

def latest_run(deal_id):
    with _lock, conn() as c:
        r = c.execute("SELECT * FROM runs WHERE deal_id=? ORDER BY id DESC LIMIT 1", (deal_id,)).fetchone()
    return dict(r) if r else None

def trace(run_id):
    with _lock, conn() as c:
        rows = c.execute("SELECT * FROM trace WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
    return [dict(r, payload=json.loads(r["payload"])) for r in rows]
