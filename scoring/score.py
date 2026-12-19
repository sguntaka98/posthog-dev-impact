"""Stage 5: combine the cached components into per-engineer scores (docs/impact-formulas.tex).

Outputs: output/engineer_scores.csv         HEADLINE: blend, the average of the standardized total and rate
         output/engineer_scores_totals.csv  totals per person (the original rule)
         output/engineer_scores_rates.csv   per-PR rates, shrunk toward the pooled rate
"""
import collections
import csv
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import (ALPHA, CACHE, CONFIG_FILE, E_MIN, GAMMA, H, LAMBDA_SELF, M_LINES, MIN_PRS,
                    MIN_REVIEW_COMMENTS, OUT, SKIP_FILE, WEIGHTS, load_cache, ts)

UNATTRIBUTED = "agent:posthog-unattributed"
KAPPA_PRS = 10  # prior strength for per-PR rates, in PRs
RATE_LABELS = [("S1", "built_on_per_pr"), ("S2", "fixed_others_per_pr"), ("S3", "reviews_total"),
               ("S4", "issues_per_pr"), ("S5", "centrality_per_pr"), ("Sneg", "broke_something_per_pr")]


def main():
    prs = {int(k): v for k, v in load_cache("prs.json").items()}
    P = {n: p for n, p in prs.items() if p["contributor"]}
    a = {n: p["contributor"] for n, p in P.items()}
    t = {n: ts(p["merged_at"]) for n, p in P.items()}
    T = max(t.values())
    e = {n: max(E_MIN, min(1.0, (T - t[n]) / H)) for n in P}
    is_fix = {n: P[n]["type"] in ("fix", "revert") for n in P}

    blame = {}
    with open(os.path.join(CACHE, "blame_links.jsonl")) as f:
        for line in f:
            r = json.loads(line)
            blame[r["q"]] = {int(k): v for k, v in r["origins"].items()}
    imports = collections.defaultdict(set)
    for q, p in load_cache("import_links.json"):
        imports[q].add(p)
    cent = load_cache("centrality.json")["files"]
    reviews = load_cache("reviews.json")
    issues = {int(k): v for k, v in load_cache("issues.json").items()}

    def in_horizon(later, earlier):
        return earlier in P and earlier != later and 0 < (t[later] - t[earlier]).total_seconds() <= H.total_seconds()

    S = {k: collections.Counter() for k in ("S1", "S2", "S3", "S4", "S5", "Sneg")}
    builders = collections.defaultdict(set)

    # ---- Q1: others built on your code ----
    acc = collections.defaultdict(collections.Counter)  # origin p -> {other dev: sum of w(q,p)}
    for q in P:
        if is_fix[q]:
            continue
        cand = {p for p, n in blame.get(q, {}).items() if n >= M_LINES} | imports.get(q, set())
        links = [p for p in cand if in_horizon(q, p) and a[p] != a[q]]
        for p in links:
            acc[p][a[q]] += 1.0 / len(links)
    for p, per_dev in acc.items():
        S["S1"][a[p]] += sum(min(1.0, w) for w in per_dev.values()) / e[p]
        builders[a[p]].update(per_dev)

    # ---- Q2 and Negative: fixes linked to earlier PRs by blame or revert ----
    charge = collections.Counter()
    for f in P:
        if not is_fix[f]:
            continue
        revs = set(P[f]["revert_refs"])
        origins = [p for p in set(blame.get(f, {})) | revs
                   if in_horizon(f, p) and (blame.get(f, {}).get(p, 0) >= M_LINES or p in revs)]
        if any(a[p] != a[f] for p in origins):
            S["S2"][a[f]] += 1
        for p in origins:
            v = 1.0 if p in revs else 1.0 / len(origins)
            charge[p] += (1.0 if a[f] != a[p] else LAMBDA_SELF) * v
    for p, c in charge.items():
        S["Sneg"][a[p]] += c / e[p]

    # ---- Q3: reviews that led to changes ----
    for r, n in reviews["led_to_change"].items():
        S["S3"][r] += n

    # ---- Q4: issues closed ----
    for p, lst in issues.items():
        if p in P:
            S["S4"][a[p]] += sum(1 + ALPHA * x["ext"] for x in lst)

    # ---- Q5: centrality of what you changed ----
    for p, pr in P.items():
        cs = [cent[f]["c"] for f, _ in pr["files"]
              if f in cent and not SKIP_FILE.search(f) and not CONFIG_FILE.search(f)]
        S["S5"][a[p]] += (max(cs) if cs else 0.0) ** GAMMA

    # ---- eligibility, log-standardize, combine ----
    n_prs = collections.Counter(a.values())
    n_fix = collections.Counter(a[n] for n in P if is_fix[n])
    n_auto = collections.Counter(a[n] for n in P if P[n]["autonomy"] == "fully")
    roots = reviews["root_comments"]
    people = (set(n_prs) | set(roots)) - {UNATTRIBUTED}
    D = sorted(d for d in people if n_prs[d] >= MIN_PRS or roots.get(d, 0) >= MIN_REVIEW_COMMENTS)

    write_ranking("engineer_scores_totals.csv", D, S, S, n_prs, n_fix, n_auto, roots, builders, T, len(people))

    # ---- per-PR rate variant ----
    # PR-based components become a shrunk rate: (S_k + kappa * mu_k) / (n_d + kappa), where mu_k is
    # the pooled rate over eligible engineers. Q3 stays a total: reviewing is not tied to your own PRs.
    D_rate = [d for d in D if n_prs[d] >= MIN_PRS]
    R = {k: collections.Counter() for k in S}
    for k in S:
        if k == "S3":
            R[k] = S[k]
            continue
        mu = sum(S[k][d] for d in D_rate) / sum(n_prs[d] for d in D_rate)
        for d in D_rate:
            R[k][d] = (S[k][d] + KAPPA_PRS * mu) / (n_prs[d] + KAPPA_PRS)
    write_ranking("engineer_scores_rates.csv", D_rate, R, S, n_prs, n_fix, n_auto, roots, builders, T, len(people),
                  prefix="rate", labels=RATE_LABELS)

    # ---- blend: equal-weight average of the standardized total and rate ----
    # Averaging z-scores (not raw values) gives "how much" and "how good per PR" equal say; in log space
    # the PR count varies far more across people than per-PR rates do, so raw-value blends are volume-led.
    Zt, Zr = zscores(S, D_rate), zscores(R, D_rate)
    Zb = {z: {d: (Zt[z][d] + Zr[z][d]) / 2 for d in D_rate} for z in Zt}
    write_ranking("engineer_scores.csv", D_rate, R, S, n_prs, n_fix, n_auto, roots, builders, T, len(people),
                  prefix="rate", labels=RATE_LABELS, Z=Zb)

def zscores(V, D):
    """log1p, then standardize each component over D."""
    Z = {}
    for k in V:
        x = [math.log1p(V[k][d]) for d in D]
        mu = sum(x) / len(x)
        sd = math.sqrt(sum((v - mu) ** 2 for v in x) / len(x)) or 1.0
        Z["Z" + k[1:]] = {d: (math.log1p(V[k][d]) - mu) / sd for d in D}
    return Z


def write_ranking(name, D, V, S, n_prs, n_fix, n_auto, roots, builders, T, n_people, prefix=None, labels=(), Z=None):
    """Weighted impact from z-scores (computed from V unless given) -> ranked CSV."""
    Z = Z or zscores(V, D)
    impact = {d: sum(w * Z[z][d] for z, w in WEIGHTS.items()) for d in D}
    is_rate = prefix is not None
    rows = sorted(D, key=lambda d: -impact[d])
    path = os.path.join(OUT, name)
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["rank", "engineer", "kind", "impact_score",
                    "Z1_built_on", "Z2_fixed_others", "Z3_reviews_led_to_change", "Z4_issues_closed",
                    "Z5_centrality", "Zneg_broke_something"]
                   + [f"{prefix}{k[1:]}_{lbl}" for k, lbl in labels]
                   + ["S1_built_on", "S2_fixed_others", "S3_reviews_led_to_change", "S4_issues_closed",
                      "S5_centrality", "Sneg_broke_something",
                      "merged_prs", "fix_prs", "fully_autonomous_prs", "root_review_comments", "distinct_devs_built_on_you"])
        for i, d in enumerate(rows, 1):
            w.writerow([i, d, "agent" if d.startswith("agent:") else "human", f"{impact[d]:.3f}",
                        *(f"{Z[z][d]:.3f}" for z in ("Z1", "Z2", "Z3", "Z4", "Z5", "Zneg"))]
                       + [f"{V[k][d]:.4f}" for k, _ in labels]
                       + [*(f"{S[k][d]:.2f}" for k in ("S1", "S2", "S3", "S4", "S5", "Sneg")),
                          n_prs[d], n_fix[d], n_auto[d], roots.get(d, 0), len(builders[d])])
    print(f"\n[{name}] cutoff T={T.isoformat()}  eligible engineers: {len(D)} (of {n_people} people)")
    print(f"{'rank':>4} {'engineer':28s} {'impact':>7} {'Z1':>6} {'Z2':>6} {'Z3':>6} {'Z4':>6} {'Z5':>6} {'Zneg':>6} {'PRs':>5}")
    for i, d in enumerate(rows[:20], 1):
        print(f"{i:4d} {d:28s} {impact[d]:7.2f} " + " ".join(f"{Z[z][d]:6.2f}" for z in ("Z1", "Z2", "Z3", "Z4", "Z5", "Zneg"))
              + f" {n_prs[d]:5d}")

if __name__ == "__main__":
    main()
