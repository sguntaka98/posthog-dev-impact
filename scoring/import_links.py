"""Stage 3a: imp(q, p) = 1 if PR q adds an import that resolves to a non-test file PR p created.

Streams the window's master diffs once (Python, TS, TSX) in merge order.
Python and TS imports are resolved, including relative imports and tsconfig path aliases.
Output: output/cache/import_links.json  -> [[q, p], ...]  (time/author filters applied at scoring)
"""
import os
import posixpath
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import GIT_DIR, SKIP_FILE, WINDOW_START, jl, load_cache, save

TS_ALIASES = [("~/", "frontend/src/"), ("lib/", "frontend/src/lib/"), ("scenes/", "frontend/src/scenes/"),
              ("products/", "products/"), ("@posthog/lemon-ui/", "frontend/@posthog/lemon-ui/src/"),
              ("storybook/", ".storybook/"), ("public/", "frontend/public/")]
TS_IMPORT = re.compile(r"""(?:from\s+|import\s*\(\s*|^\s*import\s+|require\(\s*)['"]([^'"]+)['"]""")
PY_FROM = re.compile(r"^\s*from\s+(\.*[\w.]*)\s+import\s+(.+)$")
PY_IMPORT = re.compile(r"^\s*import\s+([\w.]+)")


def module_key(path):
    """File path -> import key (path without extension, package dirs for __init__/index)."""
    path = re.sub(r"/__init__\.py$", "", path)
    return re.sub(r"(/index)?\.(tsx?|jsx?|py)$", "", path)


def resolve(importer, line):
    """Import line in `importer` -> candidate module keys."""
    keys = []
    if importer.endswith((".ts", ".tsx", ".js", ".jsx")):
        for spec in TS_IMPORT.findall(line):
            if spec.startswith("."):
                keys.append(posixpath.normpath(posixpath.join(posixpath.dirname(importer), spec)))
            else:
                for a, b in TS_ALIASES:
                    if spec.startswith(a):
                        keys.append(b + spec[len(a):])
                        break
        return [re.sub(r"(/index)?\.(tsx?|jsx?)$", "", k) for k in keys]
    if importer.endswith(".py"):
        m = PY_FROM.match(line)
        if m:
            mod, names = m.group(1), m.group(2)
            dots = len(mod) - len(mod.lstrip("."))
            mod = mod.lstrip(".")
            base = posixpath.dirname(importer)
            for _ in range(max(0, dots - 1)):
                base = posixpath.dirname(base)
            root = ((base + "/") if dots else "") + mod.replace(".", "/")
            root = root.rstrip("/")
            keys.append(root)
            for name in re.findall(r"\b(\w+)\b", names.split("#")[0])[:30]:
                keys.append(f"{root}/{name}")
        else:
            m = PY_IMPORT.match(line)
            if m:
                keys.append(m.group(1).replace(".", "/"))
    return keys


def main():
    prs = load_cache("prs.json")
    sha2pr = {r["sha"]: r["pr_number"] for r in jl("extended/git_derived/master_commits.jsonl.gz") if r.get("pr_number")}
    proc = subprocess.Popen(
        ["git", "-C", GIT_DIR, "log", "--first-parent", "--reverse", f"--since={WINDOW_START}", "-p", "-U0",
         "--no-renames", "--no-color", "--format=COMMIT %H", "master", "--", "*.py", "*.ts", "*.tsx"],
        stdout=subprocess.PIPE, text=True, errors="replace")
    created, links, cur, f = {}, set(), None, None
    for line in proc.stdout:
        if line.startswith("COMMIT "):
            cur = sha2pr.get(line[7:47])
            cur = cur if cur and str(cur) in prs else None
            continue
        if cur is None:
            continue
        if line.startswith("diff --git "):
            f = line.split(" b/", 1)[1].strip()
            continue
        if line.startswith("new file mode"):
            if f and not SKIP_FILE.search(f):
                created[module_key(f)] = cur
            continue
        if line.startswith("+") and not line.startswith("+++") and f and "import" in line or (
                line.startswith("+") and "require(" in line):
            for k in resolve(f, line[1:]):
                p = created.get(k)
                if p and p != cur:
                    links.add((cur, p))
    proc.wait()
    save("import_links.json", sorted(links))
    print(f"new non-test files tracked: {len(created)}; import links (any author): {len(links)}")


if __name__ == "__main__":
    main()
