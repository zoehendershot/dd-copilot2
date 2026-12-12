"""CLI: python -m evals.run [--mode offline|live] [--repeat N]. Prints the metrics table."""
import argparse, json
from backend import store, agent
from evals.score import score
ap = argparse.ArgumentParser(); ap.add_argument("--mode", default="auto"); ap.add_argument("--repeat", type=int, default=1)
a = ap.parse_args(); store.init(); results = []
for i in range(a.repeat):
    agent.run("vertex", mode=a.mode); r = score(); results.append(r)
    d, f, t = r["detection"], r["financial_accuracy"], r["traceability"]
    print(f"run {i+1} [{r['run']['mode']}] recall={d['recall']} precision={d['precision']} FP={d['false_positives']} "
          f"numeric={f['numeric_inputs_correct']}/{f['numeric_inputs_total']} EVerr={f['ev_error_pct']:.1%} traceable={t['traceable_pct']:.0%} "
          f"cost=${r['time_and_roi']['api_cost_usd']}")
json.dump(results, open("evals/last_eval.json", "w"), indent=2); print("saved evals/last_eval.json")
