# Impact scoring pipeline

Implements the formulas in `docs/impact-formulas.tex` using only the GitHub data in `data/`.
Each stage caches its output in `output/cache/`. The headline ranking is `output/engineer_scores.csv`: the blend, which weights totals and per-PR rates
equally. The two inputs are also written out: `output/engineer_scores_totals.csv` (totals per person)
and `output/engineer_scores_rates.csv` (per-PR rates, shrunk toward the pooled rate).

Run from the repo root, in order:

```bash
python3 scoring/build_prs.py        # P and contributor attribution a(p)           ~10 s
python3 scoring/blame_links.py      # blame links n(q,p), 10 workers (WORKERS=N)    ~12 min
python3 scoring/import_links.py     # imports of newly created files imp(q,p)      ~1 min
python3 scoring/centrality.py       # file centrality c(f) at the window start     ~10 s
python3 scoring/reviews_issues.py   # Q3 review outcomes and Q4 closed issues      ~10 s
python3 scoring/score.py            # totals, per-PR rate and blended rankings     ~5 s
```

`blame_links.py` resumes from where it stopped. Delete `output/cache/blame_links.jsonl` to recompute from scratch.
Parameters (H, m, α, γ, λ_self, weights, eligibility floor) live at the top of `scoring/common.py`.
