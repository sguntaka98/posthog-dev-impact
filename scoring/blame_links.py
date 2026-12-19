"""Stage 2: blame links n(q, p) for every in-window PR q.

For fix/revert PRs ("fix" mode) we blame the lines q removed or rewrote.
For other PRs ("build" mode) we blame the lines q rewrote plus the two anchor lines
around each pure insertion; pure deletions are ignored.
Only non-trivial lines in non-skipped, non-config files count. `--since` limits blame to the last
31 days, which is all the 30-day horizon needs; lines older than that come back as
`boundary` and are ignored.

Output: output/cache/blame_links.jsonl  (one record per PR; resumable)
"""
import collections
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import CACHE, CONFIG_FILE, SKIP_FILE, TRIVIAL_LINE, WINDOW_START, git, jl, load_cache, ts

OUT_PATH = os.path.join(CACHE, "blame_links.jsonl")
MAX_FILES = 400
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
TOO_SHORT = re.compile(r"has only (\d+) lines?")


def hunk_ranges(sha, mode):
    diff = git("diff", "-U0", "--no-renames", "--no-color", f"{sha}^", sha).stdout
    ranges, f = collections.defaultdict(list), None
    for line in diff.splitlines():
        if line.startswith("--- "):
            f = None if line == "--- /dev/null" else line[6:]
            continue
        m = HUNK.match(line)
        if not (m and f) or SKIP_FILE.search(f) or CONFIG_FILE.search(f):
            continue
        s = int(m.group(1))
        n = int(m.group(2)) if m.group(2) is not None else 1
        k = int(m.group(4)) if m.group(4) is not None else 1
        if mode == "fix":
            if n > 0:
                ranges[f].append((s, s + n - 1))
        elif k > 0:
            ranges[f].append((s, s + n - 1) if n > 0 else (max(1, s), max(1, s) + 1))
    return ranges


def blame_file(sha, f, rs, since):
    for _ in range(2):
        args = [x for a, b in rs for x in ("-L", f"{a},{b}")]
        p = git("blame", "--line-porcelain", "-w", f"--since={since}", *args, f"{sha}^", "--", f)
        if p.returncode == 0:
            return p.stdout
        m = TOO_SHORT.search(p.stderr)
        if not m:
            return ""
        last = int(m.group(1))
        rs = [(a, min(b, last)) for a, b in rs if a <= last]
        if not rs:
            return ""
    return ""


def process(pr, sha2pr):
    sha, mode = pr["sha"], ("fix" if pr["type"] in ("fix", "revert") else "build")
    since = max(ts(pr["merged_at"]) - timedelta(days=31), ts(WINDOW_START + "T00:00:00Z") - timedelta(days=1))
    ranges = hunk_ranges(sha, mode)
    capped = len(ranges) > MAX_FILES
    origins, boundary, trivial = collections.Counter(), 0, 0
    for f, rs in list(ranges.items())[:MAX_FILES]:
        out = blame_file(sha, f, sorted(set(rs)), since.strftime("%Y-%m-%dT%H:%M:%SZ"))
        cur, is_boundary = None, False
        for line in out.splitlines():
            if len(line) > 41 and line[40] == " " and re.match(r"^[0-9a-f]{40} ", line):
                cur, is_boundary = line[:40], False
            elif line == "boundary":
                is_boundary = True
            elif line.startswith("\t"):
                if is_boundary:
                    boundary += 1
                elif TRIVIAL_LINE.match(line[1:]):
                    trivial += 1
                else:
                    p = sha2pr.get(cur)
                    if p:
                        origins[p] += 1
    return {"q": pr["number"], "mode": mode, "origins": dict(origins), "files": len(ranges),
            "capped": capped, "boundary_lines": boundary, "trivial_lines": trivial}


def main():
    prs = load_cache("prs.json")
    sha2pr = {r["sha"]: r["pr_number"] for r in jl("extended/git_derived/master_commits.jsonl.gz") if r.get("pr_number")}
    done = set()
    if os.path.exists(OUT_PATH):
        with open(OUT_PATH) as f:
            done = {json.loads(l)["q"] for l in f if l.strip()}
    todo = [p for p in prs.values() if p["sha"] and p["contributor"] and p["number"] not in done]
    todo.sort(key=lambda p: p["merged_at"])
    print(f"{len(done)} done, {len(todo)} to do", flush=True)
    t0 = time.time()
    with open(OUT_PATH, "a") as out, ThreadPoolExecutor(int(os.environ.get("WORKERS", 11))) as ex:
        futs = [ex.submit(process, p, sha2pr) for p in todo]
        for i, fut in enumerate(as_completed(futs), 1):
            out.write(json.dumps(fut.result()) + "\n")
            if i % 500 == 0:
                out.flush()
                el = time.time() - t0
                print(f"{i}/{len(todo)}  {el/60:.1f} min elapsed, ~{el/i*(len(todo)-i)/60:.0f} min left", flush=True)
    print("done", flush=True)


if __name__ == "__main__":
    main()
