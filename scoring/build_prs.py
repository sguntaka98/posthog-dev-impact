"""Stage 1: the set P of in-window merged PRs, each with its credited contributor a(p).

Attribution rules (docs/impact-formulas.tex):
  * PR opened from a human account -> that human, even if it declares "Fully autonomous".
  * `posthog` bot PR -> human in a non-AI Co-authored-by trailer, else first assignee;
    `self-driving` + fully autonomous -> agent dev `agent:posthog-self-driving`.
  * Other bots / automation -> dropped (contributor None).
Output: output/cache/prs.json
"""
import collections
import glob
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import (DATA, WINDOW_START, autonomy, is_bot, jl, pr_type, save, AI_TRAILER)

REVERT_REF = re.compile(
    r"(?i)\brevert(?:s|ing|ed)?\s+(?:PostHog/posthog)?#(\d{4,6})\b"
    r"|(?i:\brevert(?:s|ing|ed)?\s+)https://github\.com/PostHog/posthog/pull/(\d{4,6})"
)
REVERT_TITLE = re.compile(r'(?i)^\s*revert\s+".*\(#(\d{4,6})\)"')


def main():
    allpr, ess = {}, {}
    for r in jl("extended/prs/pr_essential.jsonl.gz"):
        allpr[r["number"]] = r
        if r["state"] == "MERGED" and (r.get("mergedAt") or "") >= WINDOW_START:
            ess[r["number"]] = r
    raw = {}
    for f in sorted(glob.glob(os.path.join(DATA, "raw", "*.json"))):
        for p in json.load(open(f))["prs"]:
            raw[p["number"]] = p
    mc = {}
    for r in jl("extended/git_derived/master_commits.jsonl.gz"):
        if r.get("pr_number"):
            mc[r["pr_number"]] = r
    changes = {r["sha"]: r["files"] for r in jl("extended/git_derived/master_changes.jsonl.gz")}

    # identity maps (git email / name -> GitHub login), from human-authored PRs
    e2l, n2l = {}, {}
    for n, r in allpr.items():
        c, a = mc.get(n), r.get("author") or {}
        if c and a.get("__typename") == "User":
            e2l.setdefault(c["author_email"].lower(), a["login"])
            n2l.setdefault(c["author_name"].lower(), a["login"])

    def contributor(r, n):
        a = r.get("author") or {}
        login = a.get("login")
        if login == "posthog":
            labels = {x["name"] for x in r["labels"]["nodes"]}
            sd = "self-driving" in labels
            if sd and autonomy(r.get("body")) == "fully":
                return "agent:posthog-self-driving", "self-driving agent"
            for t in (mc.get(n) or {}).get("trailers") or []:
                if not t.lower().startswith("co-authored-by:"):
                    continue
                who = t.split(":", 1)[1].strip()
                if AI_TRAILER.search(who):
                    continue
                em = re.search(r"<([^>]+)>", who)
                nm = re.sub(r"\s*<.*", "", who).strip().lower()
                if em and em.group(1).lower() in e2l:
                    return e2l[em.group(1).lower()], "bot PR via co-author trailer"
                if nm in n2l:
                    return n2l[nm], "bot PR via co-author trailer"
            assignees = (r.get("assignees") or {}).get("nodes") or []
            if assignees:
                return assignees[0]["login"], "bot PR via assignee"
            return ("agent:posthog-self-driving" if sd else "agent:posthog-unattributed"), "bot PR, no human found"
        if is_bot(login, a.get("__typename")):
            return None, "automation"
        return login, "author"

    prs = {}
    for n in sorted(set(ess) | set(raw)):
        r = ess.get(n) or raw[n]
        if not r.get("mergedAt") or r["mergedAt"] < WINDOW_START:
            continue
        who, how = contributor(r, n)
        c = mc.get(n)
        files = [(x["path"], x["status"]) for x in changes.get(c["sha"], [])] if c else []
        if not files:  # fall back to the API file list (no rename/add status)
            files = [(x["path"], "?") for x in (r.get("files") or {}).get("nodes") or []]
        body = r.get("body") or ""
        rev = set()
        for m in REVERT_REF.finditer(body + "\n" + r["title"]):
            rev.add(int(m.group(1) or m.group(2)))
        m = REVERT_TITLE.match(r["title"])
        if m:
            rev.add(int(m.group(1)))
        prs[n] = {
            "number": n,
            "sha": c["sha"] if c else None,
            "merged_at": r["mergedAt"],
            "title": r["title"],
            "type": pr_type(r["title"]),
            "author": (r.get("author") or {}).get("login"),
            "contributor": who,
            "attribution": how,
            "autonomy": autonomy(body),
            "ai_coauthored": any(AI_TRAILER.search(t) for t in ((c or {}).get("trailers") or [])
                                 if t.lower().startswith("co-authored-by:")),
            "files": files,
            "closing_issues": [i["number"] for i in (r.get("closingIssuesReferences") or {}).get("nodes") or []],
            "body_issue_refs": [int(x) for x in re.findall(
                r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+(?:PostHog/posthog)?#(\d+)", body)],
            "revert_refs": sorted(rev - {n}),
            "in_essential": n in ess,
        }
    save("prs.json", prs)
    save("identity.json", {"email_to_login": e2l, "name_to_login": n2l})
    att = collections.Counter(p["attribution"] for p in prs.values())
    print(f"PRs in window: {len(prs)}; with master commit: {sum(1 for p in prs.values() if p['sha'])}")
    print("attribution:", dict(att))
    print("contributors:", len({p['contributor'] for p in prs.values() if p['contributor']}))


if __name__ == "__main__":
    main()
