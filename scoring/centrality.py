"""Stage 3b: file centrality c(f) at the window-start snapshot s0.

  r_imp  = percentile of PageRank in the import graph at s0 (Python, TS, TSX)
  r_co   = percentile of PageRank in the co-change graph over the 6 months before s0
           (commits with 2..50 non-skipped files, edge weight 1/(|F_k|-1))
  r_auth = percentile of distinct contributors who changed the file in those 6 months
  c(f)   = mean of the available ranks; files absent at s0 get 0.
Percentiles are "share of files with a strictly lower value", so files with no signal get 0.
Output: output/cache/centrality.json -> {path: {"c":..., "imp":..., "co":..., "auth":...}}
"""
import collections
import os
import sys
from datetime import timedelta

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import CONFIG_FILE, SKIP_FILE, WINDOW_START, git, jl, load_cache, save, ts
from import_links import module_key, resolve

CODE_EXT = (".py", ".ts", ".tsx")
IMPORT_GREP = (r"^\s*(from\s+[.\w]+\s+import|import\s+[\w.]+)|from\s+['\"][^'\"]+['\"]|"
               r"^\s*import\s+['\"]|import\(\s*['\"]|require\(\s*['\"]")


def pagerank(n, src, dst, w, d=0.85, iters=60):
    src, dst, w = np.asarray(src), np.asarray(dst), np.asarray(w, dtype=float)
    out = np.bincount(src, weights=w, minlength=n)
    pr = np.full(n, 1.0 / n)
    for _ in range(iters):
        contrib = np.where(out[src] > 0, pr[src] * w / np.maximum(out[src], 1e-12), 0.0)
        new = np.bincount(dst, weights=contrib, minlength=n)
        dangling = pr[out == 0].sum()
        new = (1 - d) / n + d * (new + dangling / n)
        if np.abs(new - pr).sum() < 1e-10:
            pr = new
            break
        pr = new
    return pr


def percentile(values):
    """value -> share of entries strictly lower."""
    v = np.asarray(values, dtype=float)
    order = np.sort(v)
    return np.searchsorted(order, v, side="left") / len(v)


def main():
    s0 = git("rev-list", "-1", "--first-parent", f"--before={WINDOW_START}T00:00:00Z", "master").stdout.strip()
    files = [f for f in git("ls-tree", "-r", "--name-only", s0).stdout.splitlines()
             if not SKIP_FILE.search(f) and not CONFIG_FILE.search(f)]
    idx = {f: i for i, f in enumerate(files)}
    print(f"s0={s0[:10]}  source files at s0 (no tests/config/etc.): {len(files)}")

    # ---- import graph ----
    code = [f for f in files if f.endswith(CODE_EXT)]
    key2file = {}
    for f in code:
        key2file.setdefault(module_key(f), f)
    out = git("grep", "-I", "--full-name", "-P", "-e", IMPORT_GREP, s0, "--", "*.py", "*.ts", "*.tsx").stdout
    edges = set()
    for line in out.splitlines():
        try:
            _, path, content = line.split(":", 2)
        except ValueError:
            continue
        if path not in idx:
            continue
        for k in resolve(path, content):
            tgt = key2file.get(k)
            if tgt and tgt != path:
                edges.add((idx[path], idx[tgt]))
    cidx = [idx[f] for f in code]
    pr_imp = pagerank(len(files), [a for a, _ in edges], [b for _, b in edges], [1.0] * len(edges))
    r_imp = dict(zip(cidx, percentile(pr_imp[cidx])))
    print(f"import edges: {len(edges)}")

    # ---- co-change graph and author breadth (6 months before s0) ----
    t0 = ts(WINDOW_START + "T00:00:00Z")
    since = t0 - timedelta(days=183)
    commits = {}
    for r in jl("extended/git_derived/master_commits.jsonl.gz"):
        t = ts(r["committer_date"])
        if since <= t < t0:
            commits[r["sha"]] = r["author_email"].lower()
    ident = load_cache("identity.json")["email_to_login"]
    pair_w = collections.defaultdict(float)
    authors = collections.defaultdict(set)
    n_commits = 0
    for r in jl("extended/git_derived/master_changes.jsonl.gz"):
        if r["sha"] not in commits:
            continue
        fs = sorted({idx[x["path"]] for x in r["files"] if x["path"] in idx})
        who = ident.get(commits[r["sha"]], commits[r["sha"]])
        for i in fs:
            authors[i].add(who)
        if 2 <= len(fs) <= 50:
            n_commits += 1
            w = 1.0 / (len(fs) - 1)
            for a in range(len(fs)):
                for b in range(a + 1, len(fs)):
                    pair_w[(fs[a], fs[b])] += w
    src, dst, w = [], [], []
    for (a, b), x in pair_w.items():
        src += [a, b]; dst += [b, a]; w += [x, x]
    pr_co = pagerank(len(files), src, dst, w)
    has_co = np.zeros(len(files), bool)
    has_co[list({s for s in src})] = True
    pr_co[~has_co] = 0.0
    r_co = percentile(pr_co)
    r_auth = percentile([len(authors.get(i, ())) for i in range(len(files))])
    print(f"co-change commits used: {n_commits}; co-change edges: {len(pair_w)}")

    cent = {}
    for f, i in idx.items():
        ranks = [r_co[i], r_auth[i]] + ([r_imp[i]] if i in r_imp else [])
        cent[f] = {"c": round(float(np.mean(ranks)), 4), "imp": round(float(r_imp[i]), 4) if i in r_imp else None,
                   "co": round(float(r_co[i]), 4), "auth": round(float(r_auth[i]), 4)}
    save("centrality.json", {"s0": s0, "files": cent})
    top = sorted(cent.items(), key=lambda x: -x[1]["c"])[:12]
    print("most central files:")
    for f, v in top:
        print(f"  {v['c']:.3f}  {f}")


if __name__ == "__main__":
    main()
