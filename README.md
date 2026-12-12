# AI Due Diligence Copilot (prototype)

An analyst opens a deal. An agent has already investigated the seller's data room and left a **ranked queue of findings**, each tied to the **exact passages** behind it. **The agent recommends; the analyst decides.** The revised valuation moves only when the analyst accepts a finding.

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

Repairing inference errors: the analyst can reject with a reason, mark "needs more info" (the finding carries a question for management), or **override the agent's proposed number** and watch the valuation update.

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
- **`/` (the demo)**: only the review flow. Run the investigation, read each finding (seller says vs records show, with proof), accept, reject or ask for more info. No financials on screen. Add `?mode=offline` to force the no-AI demo.
- **`/insights` (behind the scenes)**: price bridge, business case calculator, scorecard, summary table and the agent's activity log. Use it for the pitch and process book, not the live demo.

## Repairing the agent's mistakes
- **Add a finding the agent missed** (link under the finding list): give a title, pick the document, and paste the exact quote. The quote is checked word for word against the document, so your finding has the same proof standard as the agent's. You can optionally set a number (profit, debt, sales, growth), and the price updates. Findings you add are shown as "Added by you", counted separately on the Scorecard, and never counted toward the agent's accuracy.
- **Ask the agent to re-check this** (under the decision buttons): type what to look at again. In live mode Claude re-investigates with its tools and either explains why the finding stands or revises it, in which case the finding goes back to your queue as pending, with the old version kept. In offline mode it only re-verifies the quotes and says so. The agent still cannot accept anything.

## Business case (on /insights, for the pitch)
An editable calculator: price protection per year (default assumes only 1% of deal price), analyst hours saved, a value-based fee (default 0.05% of deal price), buyer return per $1 of fees, and margin on AI cost. Every default is an assumption. The deal in the demo has planted problems, so its 21% price drop is an illustration, not a forecast. Replace the defaults with evidence from your user tests before presenting.

## Test metrics (Test metrics tab, `python -m evals.run`)

| Brief's metric | How it is measured |
|---|---|
| Time savings | agent runtime + analyst review time measured in the UI vs a manual baseline |
| Financial accuracy | valuation inputs within tolerance of the answer key; revised EV error |
| ROI / cost efficiency | API cost (from token usage) + analyst time vs manual cost |
| Human intervention | accept / reject / needs-info / edited rates, seconds per decision |
| False positives / risks | precision, recall, decoys flagged, missed issues |
| Evidence traceability | every quote re-verified verbatim against the source docs |

**Assumptions to replace before you present:** `baseline_manual_hours` (14), `analyst_hourly_cost_usd` (85) and token prices in `config.json` are placeholders. Take the manual baseline from your user-testing sessions and check current Anthropic pricing. The UI warns when average review time is under 15 s because that is click-through, not review.

## Suggested next steps (beyond the minimum)

1. Run `--mode live --repeat 5` and report mean and spread of recall, false positives and cost. Run-to-run variance is itself a finding.
2. Compare Sonnet vs Haiku by changing `live_model` in `config.json`.
3. Failure cases to try: delete the lease note (does it still invent one?), add a second decoy that looks like a real discrepancy, truncate a document, reword the CIM so keyword search misses.
4. Have your two test users decide findings in the UI; use their review times for the time-savings and intervention numbers.

## Limits

Synthetic data and plain-text documents (no PDF/Excel parsing). Keyword search, no embeddings. Single deal, no auth, local only. Sensitivity grid is returned by `/api/valuation` but not yet charted.

## Layout
`backend/` agent, tools, DCF engine, API · `frontend/index.html` analyst UI · `data/vertex/` documents, answer key · `evals/` scoring and CLI · `tests/`
