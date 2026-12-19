"""Stage 4: review outcomes (Q3) and closed issues (Q4).

Q3: a root inline comment c by human reviewer r on PR q (r is neither a(q) nor q's author)
    counts when its thread is outdated AND q got a later non-merge commit not made by r
    and not made by automation. A `posthog[bot]` commit on a posthog-bot PR counts as the
    author's agent responding.
Q4: issues closed by p (GitHub closing links on both sides + "fixes #N" in the body), minus
    `self-driving` work orders, bot-opened issues and issues opened by a(p).
Outputs: output/cache/reviews.json, output/cache/issues.json
"""
import collections
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import WINDOW_START, is_bot, jl, load_cache, save, ts


def main():
    prs = {int(k): v for k, v in load_cache("prs.json").items()}
    ident = load_cache("identity.json")
    e2l, n2l = ident["email_to_login"], ident["name_to_login"]
    ess, pr_authors = {}, set()
    for r in jl("extended/prs/pr_essential.jsonl.gz"):
        pr_authors.add((r.get("author") or {}).get("login"))
        if r["number"] in prs and r["state"] == "MERGED":
            ess[r["number"]] = r
    branch = {}
    for fn in ("extended/git_derived/pr_branch_commits.jsonl.gz", "extended/prs/pr_commits_backfill.jsonl.gz"):
        for r in jl(fn):
            branch.setdefault(r["number"], r["commits"])

    # ---------------- Q3 ----------------
    led, roots = collections.Counter(), collections.Counter()
    seen = set()
    for fn in ("extended/review_comments/review_comments.jsonl.gz",
               "extended/review_comments/review_comments_older_prs.jsonl.gz"):
        for r in jl(fn):
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            q = int(r["pull_request_url"].rsplit("/", 1)[1])
            if q not in ess or not prs[q]["contributor"] or r.get("in_reply_to_id"):
                continue
            u = r.get("user") or {}
            rv = u.get("login")
            if not rv or is_bot(rv, u.get("type")) or rv in (prs[q]["contributor"], prs[q]["author"]):
                continue
            roots[rv] += 1
            threads = [t for t in ess[q]["reviewThreads"]["nodes"]
                       if t["path"] == r["path"] and t["originalLine"] == r.get("original_line")]
            if not any(t["isOutdated"] for t in threads):
                continue
            tc = ts(r["created_at"])
            for c in branch.get(q, []):
                if ts(c["committer_date"]) <= tc or len(c.get("parents") or []) > 1:
                    continue
                em, nm = (c.get("author_email") or "").lower(), (c.get("author_name") or "").lower()
                if (c.get("author_login") or e2l.get(em) or n2l.get(nm)) == rv:
                    continue
                if "[bot]" in em + nm and not (prs[q]["author"] == "posthog" and "posthog[bot]" in em + nm):
                    continue
                if re.match(r"(?i)merge (branch|remote)", c.get("message") or ""):
                    continue
                led[rv] += 1
                break
    save("reviews.json", {"led_to_change": led, "root_comments": roots})
    print(f"Q3: {sum(led.values())} comments led to change, {len(led)} reviewers; "
          f"{sum(roots.values())} root comments by {len(roots)} reviewers")

    # ---------------- Q4 ----------------
    issues = {r["number"]: r for r in jl("extended/issues/issue_essential.jsonl.gz")}
    pairs = set()
    for n, p in prs.items():
        for i in p["closing_issues"] + p["body_issue_refs"]:
            pairs.add((n, i))
    for i, r in issues.items():
        for x in r["closedByPullRequestsReferences"]["nodes"]:
            if x["number"] in prs:
                pairs.add((x["number"], i))
    out, excl = collections.defaultdict(list), collections.Counter()
    for n, i in sorted(pairs):
        if i not in issues or not prs[n]["contributor"]:
            continue
        ir = issues[i]
        ia = (ir.get("author") or {}).get("login")
        if any(l["name"] == "self-driving" for l in ir["labels"]["nodes"]):
            excl["self-driving"] += 1
        elif is_bot(ia, (ir.get("author") or {}).get("__typename")):
            excl["bot-opened"] += 1
        elif ia == prs[n]["contributor"]:
            excl["self-opened"] += 1
        else:
            out[n].append({"issue": i, "ext": ia not in pr_authors})
    save("issues.json", out)
    print(f"Q4: {sum(len(v) for v in out.values())} qualifying PR-issue links on {len(out)} PRs; excluded {dict(excl)}")


if __name__ == "__main__":
    main()
