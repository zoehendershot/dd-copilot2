# AI Due Diligence Copilot (prototype)

When a company is for sale, an analyst has to check the seller's claims against the company's records. This prototype shows an AI agent doing the first pass: it reads the seller's documents and leaves a **ranked list of findings**, each with the exact quotes that prove it. **The agent recommends; the analyst decides.**

DS 5320, P4 Agentic AI for the Workplace  
Team: Zoe Hendershot, Kylie Stephens, Tara Udani, Teagan Britten, Karina Mehta

> **Everything in the example is fictional.** Vertex Compute (an AI-chip maker for sale in "Project Starlight") and its numbers are invented.

## Run it (about 2 minutes, no API key needed)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn backend.app:app --port 8000
```

Open http://localhost:8000 and click **Run investigation**.

By default this runs **offline mode**, a simple rule-based stand-in so the app works without an API key. It is **not an AI**. To use the real Claude agent, set a key before starting the server (`export ANTHROPIC_API_KEY=your-key`) and choose **live** mode. Never put your key in a file or commit it.

Check that everything works:

```bash
pytest tests -q                              # runs the tests (no API cost)
python -m evals.run --mode live --repeat 3   # scores the real agent (uses API credits)
python -m evals.per_claim                    # tokens, time and cost per finding
```

## What you can do in the demo

1. **Run investigation.** The agent reads all 7 documents on its own.
2. **Read a finding.** Each one shows what the seller says, what the records show, and the proof quotes. Findings are ranked by how many dollars they put at stake.
3. **Open the source.** Click any cited document to see the exact passage.
4. **Decide.** Accept, reject (you must give a reason), ask for more info, or override the agent's number.
5. **Repair mistakes.** Ask the agent to re-check a finding, or add a problem it missed.
6. **See what the agent checked.** A panel shows which areas it covered, so gaps are visible.

The second page, **Agent activity and results** (`/insights`), shows every step the agent took and how accurate it was.

## How it works

```
Seller's documents  ->  Agent (Claude)  ->  Findings  ->  Analyst reviews and decides
                         uses tools:
                         read and search documents
                         calculate (code does the math)
                         run valuation (Python model)
                         save finding (quotes must match the source)
```

The line between agent and human is enforced in code, not just in the prompt:

- The agent has **no tool to accept or reject anything**, so only the analyst can change the outcome.
- A finding is **rejected if its quote is not word for word in the source document**. The agent sees the error and tries again.
- **All math is done by code** (`backend/financial.py`), never by the language model.
- The revised valuation uses **accepted findings only**.
- Every tool call is logged.

### Ranking by dollars at stake

For findings that change a valuation input, `backend/materiality.py` re-runs the valuation in Python and measures how much equity value changes, as a share of the seller's version:

| Tier | Share of equity value |
|---|---|
| Critical | 10% or more |
| High | 5% to 10% |
| Medium | 1% to 5% |
| Low | under 1% |

Findings with no dollar figure (for example a contract clause) are marked "not quantified" and ranked by the agent's own severity rating. Each finding is measured on its own, so the amounts overlap and do not add up.

### Spotting what the agent did not find

In real life there is no answer key, so a missed problem looks like a clean result. Two safeguards help:

- Before it finishes, the agent must report on 7 areas (revenue, add-backs, customers, contracts, debt, forecast, small differences).
- Code checks those claims against which documents the agent actually opened, and flags gaps in amber.

This makes gaps visible. It does not prove that nothing was missed.

## The example deal

The seller asks $118.9M for Vertex Compute. Six problems are planted in the documents, along with three harmless differences the agent should **not** flag. The answer key is in `data/vertex/ground_truth.json`, and no agent tool can read it.

| Planted problem | Where it shows up |
|---|---|
| Revenue is overstated ($48.2M claimed vs $46.1M audited) | CIM, management report, notes |
| A "one-time" legal cost happens every year | CIM, financials, management report |
| The biggest customer is 22% of sales, not under 10% | CIM, customer revenue list |
| That customer can cancel if the company is sold | Contract summary |
| $3.1M of equipment leases are missing from debt | CIM, notes |
| 18% growth is projected, but history is about 9% | CIM, financials |

With all corrections applied, the equity value drops from $118.9M to about $70M.

## Results so far

Three live runs with Claude Sonnet 5.5 on this one deal found **4 or 5 of the 6** planted problems, with **no false alarms** and **every quote verified**. Run the evaluation yourself for current numbers, including tokens, time and cost. Prices live in `config.json` ($2 per million input tokens, $10 per million output tokens, from Anthropic's pricing page). Three runs on one fictional deal is a small sample, so treat the results as suggestive.

## Limits

- The deal is fictional and the documents are plain text (no PDFs or spreadsheets).
- Search is keyword-based.
- The live agent is not consistent from run to run. A person must stay in the loop.
- Offline mode is not an AI.
- No login: anyone who can open the page can run the agent and spend API credits. Run it locally only.

## What's in the repo

| Folder | What it holds |
|---|---|
| `backend/` | the agent, its tools, the valuation model, ranking and the API |
| `frontend/` | the analyst's web pages |
| `data/vertex/` | the fictional documents and the hidden answer key |
| `evals/` | scoring scripts |
| `tests/` | automated tests |
