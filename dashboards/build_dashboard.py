"""Build dashboards/impact-dashboard.html from the blend ranking and the pipeline caches.

Inputs:  output/engineer_scores.csv (ranking, also embedded as a download), docs/impact-formulas.pdf
         (embedded as a download), output/cache/* (for build-on links)
Output:  dashboards/impact-dashboard.html (single self-contained file)

Build-on links decompose Q1 exactly: credit(o -> b) = sum over o's PRs p of min(1, w_b(p)) / e_p,
so the credits into each origin engineer add up to their S1_built_on.
"""
import base64
import collections
import csv
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scoring"))
from common import CACHE, E_MIN, H, M_LINES, OUT, load_cache, ts  # noqa: E402


def ranking():
    rows = []
    with open(os.path.join(OUT, "engineer_scores.csv")) as f:
        for r in csv.DictReader(f):
            rows.append({
                "rank": int(r["rank"]), "name": r["engineer"], "kind": r["kind"], "impact": float(r["impact_score"]),
                "z": {"z1": float(r["Z1_built_on"]), "z2": float(r["Z2_fixed_others"]),
                      "z3": float(r["Z3_reviews_led_to_change"]), "z4": float(r["Z4_issues_closed"]),
                      "z5": float(r["Z5_centrality"]), "zneg": float(r["Zneg_broke_something"])},
                "s": {"s1": float(r["S1_built_on"]), "s2": float(r["S2_fixed_others"]),
                      "s3": float(r["S3_reviews_led_to_change"]), "s4": float(r["S4_issues_closed"]),
                      "s5": float(r["S5_centrality"]), "sneg": float(r["Sneg_broke_something"])},
                "prs": int(r["merged_prs"]), "fix": int(r["fix_prs"]), "auto": int(r["fully_autonomous_prs"]),
                "roots": int(r["root_review_comments"]), "builders": int(r["distinct_devs_built_on_you"]),
            })
    return rows


def build_on_edges():
    prs = {int(k): v for k, v in load_cache("prs.json").items()}
    P = {n: p for n, p in prs.items() if p["contributor"]}
    a = {n: p["contributor"] for n, p in P.items()}
    t = {n: ts(p["merged_at"]) for n, p in P.items()}
    T = max(t.values())
    e = {n: max(E_MIN, min(1.0, (T - t[n]) / H)) for n in P}
    blame = {}
    with open(os.path.join(CACHE, "blame_links.jsonl")) as f:
        for line in f:
            r = json.loads(line)
            blame[r["q"]] = {int(k): v for k, v in r["origins"].items()}
    imports = collections.defaultdict(set)
    for q, p in load_cache("import_links.json"):
        imports[q].add(p)
    hz = H.total_seconds()
    acc = collections.defaultdict(collections.Counter)
    for q in P:
        if P[q]["type"] in ("fix", "revert"):
            continue
        cand = {p for p, n in blame.get(q, {}).items() if n >= M_LINES} | imports.get(q, set())
        links = [p for p in cand if p in P and p != q and 0 < (t[q] - t[p]).total_seconds() <= hz and a[p] != a[q]]
        for p in links:
            acc[p][a[q]] += 1.0 / len(links)
    credit, npr = collections.Counter(), collections.Counter()
    for p, per_dev in acc.items():
        for b, w in per_dev.items():
            credit[(a[p], b)] += min(1.0, w) / e[p]
            npr[(a[p], b)] += 1
    return [{"o": o, "b": b, "w": round(c, 2), "n": npr[(o, b)]} for (o, b), c in credit.items() if c >= 0.05]


def main():
    rows = ranking()
    edges = build_on_edges()
    names = {r["name"] for r in rows}
    s1 = {r["name"]: r["s"]["s1"] for r in rows}
    got = collections.Counter()
    for x in edges:
        got[x["o"]] += x["w"]
    worst = max((abs(got[n] - s1[n]) for n in names), default=0)
    html = open(os.path.join(HERE, "template.html")).read()
    csv_path, pdf_path = os.path.join(OUT, "engineer_scores.csv"), os.path.join(ROOT, "docs", "impact-formulas.pdf")
    b64 = lambda p: base64.b64encode(open(p, "rb").read()).decode()
    generated = datetime.datetime.fromtimestamp(os.path.getmtime(csv_path)).strftime("%-d %b %Y, %H:%M")
    html = (html.replace("__DATA__", json.dumps(rows)).replace("__EDGES__", json.dumps(edges))
            .replace("__CSV_B64__", b64(csv_path)).replace("__PDF_B64__", b64(pdf_path)).replace("__GENERATED__", generated))
    out = os.path.join(HERE, "impact-dashboard.html")
    with open(out, "w") as f:
        f.write(html)
    print(f"{len(rows)} engineers, {len(edges)} build-on links "
          f"({sum(1 for x in edges if x['o'] in names and x['b'] in names)} between ranked engineers); "
          f"max |sum(links) - S1| = {worst:.2f} (links under 0.05 dropped)  ->  {out}")


if __name__ == "__main__":
    main()
