# AI Due Diligence Copilot (prototype)

An analyst opens a deal. An agent has already investigated the seller's data room and left a **ranked queue of findings**, each tied to the **exact passages** behind it. **The agent recommends; the analyst decides.** Nothing the agent suggests is applied until the analyst accepts it (the revised valuation is computed from accepted findings only).

Course: DS 5320, P4 Agentic AI for the Workplace. Team: Zoe, Kylie, Tara, Teagan, Karina.

## Quick start (no API key needed)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn backend.app:app --port 8000      # open http://localhost:8000
```
Click **Run investigation** (mode: offline). To use Claude: `export ANTHROPIC_API_KEY=...` before starting uvicorn, then choose **Mode: live**.

```bash
pytest tests -q                              # 7 tests, no API spend
python -m evals.run --mode offline           # plumbing check
python -m evals.run --mode live --repeat 3   # the real evaluation (spends API credits; cost printed per run)
```

> **Offline mode is a deterministic rule-based stand-in, not an LLM.** It was written against the planted issues, so its 100% score proves the UI, verifier and scoring work. It is NOT evidence that Claude can do the task. Report live-mode numbers in the process book.

## How it works

```
Data room (7 docs, every passage has an ID like [CIM-04])
        |
   Agent (Claude tool-use loop)  --tools-->  list/read/search docs | calculate | run_valuation | save_finding
        |                                          |                        |              |
        |                                   exact arithmetic        Python DCF engine   evidence verifier:
        v                                   (LLM never does math)                       quote must appear
   Findings (SQLite)  <---------------------------------------------------------------  verbatim in the cited passage
        |
   Analyst UI: queue (severity/workstream/confidence) | decision panel | evidence panel with highlighted passage
        |            accept / reject / needs info / override the agent's number
   Revised valuation = seller case + ACCEPTED findings only
```

Human/agent boundary, enforced in code rather than by prompt:
- The agent has **no tool** to accept, reject or change the valuation (`test_agent_has_no_decision_tools`).
- `save_finding` **rejects** any evidence whose quote is not verbatim in the cited passage (`test_fabricated_quote_is_rejected`). The agent sees the error and retries.
- All arithmetic and the DCF run in `backend/financial.py`.
- Every tool call is logged (Agent trace tab). Analyst decisions, notes, overrides and review time are stored.

Repairing inference errors: the analyst can reject (a written reason is required and saved with the decision), mark "needs more info" (the finding carries a question for management), or **override the agent's proposed number** and watch the valuation update.

## The example: a fictional AI chip company for sale
A buyer is considering Vertex Compute. The seller asks $118.9M, based on their own sales pitch. The agent checks that pitch against the audited records and the contracts, then the analyst decides what to believe. Every finding shows *Seller says* vs *Records show* in plain English, with the proof highlighted underneath.

> **All companies, people and numbers in the example are fictional.** Vertex Compute is an invented AI-chip company, not based on any real company's data.

## The synthetic deal (Project Starlight)

Six planted issues and three decoys the agent must NOT flag (answer key in `data/vertex/ground_truth.json`, which no agent tool can read):

| Planted issue | Evidence |
|---|---|
| Revenue overstated ($48.2M vs audited $46.1M; prepayments counted as revenue) | CIM-02, MGT-01, NTS-01 |
| "One-time" legal add-back is recurring | CIM-07, FIN-07, MGT-04 |
| Largest customer is 22% vs CIM claim of "<10%" | CIM-04, CUS-02 |
| Change-of-control termination right on that customer | CON-03 |
| $3.1M finance leases missing from net debt | CIM-11, NTS-03 |
| 18% projected growth vs ~9% historical | CIM-03, FIN-02 |
| *Decoys:* owner-comp add-back (supported), $20K cash gap (reconciled), $2K D&A gap (rounding) | |

Seller-case equity value is $118.9M; with all five numeric adjustments it drops to about $70M. The revenue restatement itself has no DCF effect because the model is EBITDA-driven (the UI says so).

## Two pages
- **`/` (the demo)**: the review flow. Run the investigation (the agent works on its own), read each finding (seller says vs records show, with proof), then accept, reject, ask for more info, override the agent's number, ask it to re-check, or add a problem it missed. Add `?mode=offline` to force the no-AI demo.
- **`/insights`**: "What the agent did on its own" (every step it took) and "Results and failure cases" (misses, false alarms, coverage claims, proof coverage, accuracy, tokens and cost per run).

## Ranking by financial materiality
The queue is sorted by how many dollars a finding puts at stake, not by the agent's own severity label. For a finding that corrects a valuation input, `backend/materiality.py` re-runs the DCF in Python and measures the drop in equity value **on its own** as a share of the seller-case equity value: **Critical** 10% or more, **High** 5-10%, **Medium** 1-5%, **Low** under 1%. Findings with no dollar figure (a contract clause, or a revenue restatement that does not move an EBITDA-based valuation) are marked "not quantified" and ranked by the agent's severity within their tier. Each finding says why it ranks where it does. The model never assigns the dollar figure. Impacts are measured one at a time, so they overlap and do not add up.

## Spotting what the agent did NOT find
In a real deal there is no answer key, so a missed problem looks the same as a clean result. Two safeguards:
- **"What the agent checked" panel** (demo page): before finishing, the agent must report on seven categories (revenue, add-backs, customers, contracts, debt, forecast, small differences) as *issue found*, *checked, nothing found* or *not checked*.
- **The claims are cross-checked against the tool log** (`backend/coverage.py`). If it says it checked contracts but never opened the contract document, or says nothing about a category, or reports an issue but saved no finding, the row turns amber with the reason. The Results page counts these.

This does not prove nothing was missed. It makes gaps visible so a person knows where to look, add a finding, or ask for a re-check. Another useful signal (not built): run the agent several times and treat disagreement between runs as a warning, as in our three live runs.

## Repairing the agent's mistakes
- **Add a finding the agent missed** (link under the finding list): give a title, pick the document, and paste the exact quote. The quote is checked word for word against the document, so your finding has the same proof standard as the agent's. You can optionally set a number (profit, debt, sales, growth). Findings you add are shown as "Added by you", counted separately on the Results page, and never counted toward the agent's accuracy.
- **Ask the agent to re-check this** (under the decision buttons): type what to look at again. In live mode Claude re-investigates with its tools and either explains why the finding stands or revises it, in which case the finding goes back to your queue as pending, with the old version kept. In offline mode it only re-verifies the quotes and says so. The agent still cannot accept anything.

## Evaluation (`python -m evals.run --mode live --repeat 3`, shown on the Results page)

| What is measured | How |
|---|---|
| Misses and false alarms | recall, precision, and whether the 3 harmless decoy differences were wrongly flagged |
| Number accuracy | valuation inputs within tolerance of the hidden answer key; revised enterprise value error |
| Proof behind each claim | every quote re-verified word for word against the source documents |
| Human involvement | accepted, rejected, needs info, numbers overridden, problems added, re-checks requested |
| Tokens and cost per run | token counts from the API response, priced from `config.json` |

Prices in `config.json` are inputs, not facts: confirm current rates on Anthropic's pricing page before quoting costs. Three runs on one synthetic deal is a small sample, so treat results as suggestive. Per-claim tokens and time: `python -m evals.per_claim`.

## Try next
1. Run `--mode live --repeat 5` and report the mean and spread of recall and false alarms. Run-to-run variance is itself a finding.
2. Compare prompt versions or models (`live_model` in `config.json`) and record what worked and what failed.
3. Failure cases to try: delete the lease note (does it invent one?), add a decoy that looks like a real discrepancy, reword the seller's claim so keyword search misses it.

## Limits

- The deal is synthetic and fictional. Documents are plain text, with no PDF or Excel parsing.
- Search is keyword-based, with no embeddings.
- The live agent is not consistent: in our three live runs it found 4 or 5 of the 6 planted problems, with no false alarms and every quote verified. A person must stay in the loop.
- Offline mode is a rule-based stand-in, not an AI. It only exists so the app runs without an API key.
- One deal, no login, local only. Anyone who can open the page can run the agent and spend API credits.
- The re-check feature only reconsiders with the documents in the data room.

## Layout
`backend/` agent, tools, DCF engine, API · `frontend/index.html` analyst UI · `data/vertex/` documents, answer key · `evals/` scoring and CLI · `tests/`
