import json
IN_PRICE, OUT_PRICE = 2.0, 10.0   # USD per million tokens; confirm on Anthropic's pricing page
runs = json.load(open("evals/last_eval.json"))
print(f"{'run':>3} {'findings':>8} {'tokens in':>10} {'tokens out':>10} {'cost $':>8} {'min':>6} | {'tok/finding':>11} {'sec/finding':>11} {'$/finding':>9}")
tot = dict(n=0, i=0, o=0, m=0.0)
for k, r in enumerate(runs, 1):
    n = r["traceability"]["findings"]; t = r["time_and_roi"]
    i, o, m = t["tokens"]["input"], t["tokens"]["output"], t["agent_minutes"]
    cost = i / 1e6 * IN_PRICE + o / 1e6 * OUT_PRICE
    print(f"{k:>3} {n:>8} {i:>10,} {o:>10,} {cost:>8.3f} {m:>6.2f} | {(i+o)/n:>11,.0f} {m*60/n:>11.1f} {cost/n:>9.4f}")
    tot["n"] += n; tot["i"] += i; tot["o"] += o; tot["m"] += m
c = tot["i"] / 1e6 * IN_PRICE + tot["o"] / 1e6 * OUT_PRICE
print(f"AVG per run: {tot['i']/len(runs):,.0f} in / {tot['o']/len(runs):,.0f} out tokens, {tot['m']/len(runs):.2f} min, ${c/len(runs):.3f}")
print(f"AVG per finding: {(tot['i']+tot['o'])/tot['n']:,.0f} tokens, {tot['m']*60/tot['n']:.1f} sec, ${c/tot['n']:.4f}")
