"""Shared loaders, filters and contributor attribution for the impact scoring pipeline.

Formulas: docs/impact-formulas.tex. Every stage writes its output to output/cache/ so
later stages (and re-runs) don't recompute expensive passes.
"""
import glob
import gzip
import json
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
GIT_DIR = os.path.join(DATA, "git", "posthog.git")
CACHE = os.path.join(ROOT, "output", "cache")
OUT = os.path.join(ROOT, "output")
os.makedirs(CACHE, exist_ok=True)

WINDOW_START = "2026-09-18"
H = timedelta(days=30)          # observation horizon
M_LINES = 3                     # minimum non-trivial lines for a blame link
E_MIN = 1 / 3                   # exposure floor
ALPHA = 1.0                     # extra weight for issues from people who never opened a PR
GAMMA = 2.0                     # centrality exponent
LAMBDA_SELF = 0.5               # penalty weight for fixing your own code
WEIGHTS = {"Z1": 0.40, "Z2": 0.10, "Z3": 0.20, "Z4": 0.10, "Z5": 0.20, "Zneg": -0.20}
MIN_PRS, MIN_REVIEW_COMMENTS = 5, 10

# Accounts that are automation, not engineers (rule 3). `posthog` is handled separately
# because it opens agent PRs that are attributed to a human or to an agent dev.
AUTOMATION = {
    "posthog-js-upgrader", "scheduled-actions-posthog", "releaser-posthog-cli", "releaser-hog",
    "tests-posthog", "renovate", "trunk-io", "stamphog", "deployment-status-posthog",
    "github-actions", "pr-assigner-resolver-posthog", "dependabot", "inkeep", "claude",
    "force-merge-posthog", "copilot-pull-request-reviewer", "copilot",
}
AI_TRAILER = re.compile(r"(?i)claude|codex|cursor|copilot|gpt|gemini|devin|\[bot\]|noreply@anthropic|openai")

# Files that say nothing about impact: tests, snapshots, generated code, docs, lockfiles, migrations, assets.
SKIP_FILE = re.compile(
    r"(\.lock$|lock\.(json|yaml)$|\.ambr$|__snapshots__|\.snap$|snapshots\.yml$|/migrations/|"
    r"\.(svg|png|jpg|jpeg|gif|webp|ico|md|mdx)$|generated|schema\.json$|"
    r"(^|/)tests?/|(^|/)test_|_test\.|\.test\.|\.spec\.|\.stories\.)"
)
# Configuration and manifest files are touched by everyone for mechanical reasons (dependency
# bumps, module lists, regenerated registries), so blame links and centrality both ignore them.
CONFIG_FILE = re.compile(r"(\.(json|ya?ml|toml|txt|ini|cfg|csv|env|lock|xml|plist)$|(^|/)\.[^/]+/|(^|/)[^./]+$)")
# Lines that carry no logic: blank, comments, imports, bracket-only, docstring fences.
TRIVIAL_LINE = re.compile(
    r"^\s*($|#|//|/\*|\*|\*/|import\s|from\s+\S+\s+import|export\s+\*\s+from|[{}()\[\],;:]+$|\"\"\"|''')"
)


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def jl(path):
    with gzip.open(os.path.join(DATA, path), "rt") as f:
        for line in f:
            yield json.loads(line)


def git(*args, check=False):
    p = subprocess.run(["git", "-C", GIT_DIR, *args], capture_output=True, text=True, errors="replace")
    if check and p.returncode:
        raise RuntimeError(p.stderr)
    return p


def is_bot(login, typ=None):
    login = login or ""
    return typ == "Bot" or login.endswith("[bot]") or login in AUTOMATION


def pr_type(title):
    if re.match(r"\s*revert", title or "", re.I):
        return "revert"
    m = re.match(r"\s*(\w+)", title or "")
    return m.group(1).lower() if m else "other"


def autonomy(body):
    m = re.search(r"\*\*Autonomy:\*\*\s*([^\n]+)", body or "")
    if not m:
        return "none"
    v = m.group(1).lower()
    if "fully autonomous" in v and "human-driven" not in v:
        return "fully"
    return "human" if "human" in v else "other"


def save(name, obj):
    with open(os.path.join(CACHE, name), "w") as f:
        json.dump(obj, f)


def load_cache(name):
    with open(os.path.join(CACHE, name)) as f:
        return json.load(f)


def cached(name):
    return os.path.exists(os.path.join(CACHE, name))
