#!/usr/bin/env python3
"""Turn a git branch into a review-mode plan folder for plan-review-hub.

For each head branch it writes <plans>/<id>/:

    plan.json     kind "review", the SHAs, the PR link and one docs entry per
                  changed file
    summary.md    commits and per-file line counts
    before/<path> the file at the merge-base (text files only)
    after/<path>  the file at the head (text files only)

The repository is only read: rev-parse, merge-base, diff, show and log on refs
that already exist. Nothing is fetched, checked out or written inside it.
Re-running refreshes the snapshots, summary and review fields and keeps the
folder, id, title and decisions, so verdicts and annotations stay attached.

The contract is documented in references/review-mode.md.
"""

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

GIT_ENV = {"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
_PR_SUFFIX = re.compile(r"^(.+?)=(https?://\S+)$")
_ID = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


class ReviewError(Exception):
    pass


def git(repo, *args, binary=False):
    """Run a read-only git command in repo and return its stdout."""
    cmd = ["git", "-C", repo, "-c", "core.fsmonitor=false", "-c", "core.quotepath=off", *args]
    env = dict(os.environ, **GIT_ENV)
    proc = subprocess.run(cmd, capture_output=True, env=env)
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip()
        raise ReviewError("git %s failed: %s" % (" ".join(args[:3]), msg))
    return proc.stdout if binary else proc.stdout.decode("utf-8", "replace")


def slug(text):
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    if not s:
        raise ReviewError("cannot make an id from %r; pass --id" % text)
    return s


def safe_rel_path(path):
    """Return path if it stays inside a folder when joined to it, else raise.

    Refuses empty and absolute paths, "." and ".." segments, backslashes and
    NUL, so before/<path> and after/<path> can never land outside the plan.
    """
    parts = path.split("/")
    if (not path or path.startswith("/") or "\\" in path or "\0" in path
            or any(p in ("", ".", "..") for p in parts)):
        raise ReviewError("refusing unsafe path %r: it would escape the plan folder" % path)
    return path


def parse_head(spec):
    """"branch" or "branch=https://pr-url" -> (branch, pr or None)."""
    m = _PR_SUFFIX.match(spec.strip())
    if m:
        return m.group(1), m.group(2)
    return spec.strip(), None


def read_branches(path):
    """A --branches file: one head per line, "branch", "branch=url" or
    "branch url". Blank lines and lines starting with # are ignored."""
    heads = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            fields = line.split()
            if len(fields) == 2 and re.match(r"https?://", fields[1]):
                heads.append((fields[0], fields[1]))
            elif len(fields) == 1:
                heads.append(parse_head(fields[0]))
            else:
                raise ReviewError("bad line in %s: %r" % (path, line))
    return heads


def resolve(repo, ref):
    try:
        return git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip()
    except ReviewError:
        raise ReviewError("%r is not a commit in %s (no fetch is done; use an existing local ref)"
                          % (ref, repo))


def changed_files(repo, merge_base, head):
    """Changed files between two commits as dicts with status, path, old,
    blob SHAs, modes and line counts (None for binary)."""
    raw = git(repo, "diff", "--raw", "-z", "-M", "--no-color", "--no-ext-diff",
              "--no-textconv", merge_base, head).split("\0")
    files = []
    i = 0
    while i < len(raw) - 1:
        meta = raw[i].lstrip(":").split()
        if len(meta) < 5:
            break
        old_mode, new_mode, old_sha, new_sha, status = meta[:5]
        code = status[0]
        if code in "RC":
            old, path = raw[i + 1], raw[i + 2]
            i += 3
        else:
            old, path = raw[i + 1], raw[i + 1]
            i += 2
        if code == "T" or code not in "ADMR":
            code = "M"
        files.append({"status": code, "path": path, "old": old, "old_mode": old_mode,
                      "new_mode": new_mode, "added": None, "removed": None})
    # numstat gives line counts and git's own binary verdict ("-").
    stats = git(repo, "diff", "--numstat", "-z", "-M", "--no-color", "--no-ext-diff",
                "--no-textconv", merge_base, head).split("\0")
    counts = {}
    i = 0
    while i < len(stats) - 1:
        fields = stats[i].split("\t")
        if len(fields) == 3 and fields[2] == "":
            path = stats[i + 2]
            i += 3
        else:
            path = fields[2] if len(fields) == 3 else ""
            i += 1
        counts[path] = (fields[0], fields[1])
    for f in files:
        a, r = counts.get(f["path"], ("-", "-"))
        if a != "-":
            f["added"], f["removed"] = int(a), int(r)
    return files


def is_text(data):
    if b"\0" in data[:8192]:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def blob(repo, sha, path):
    return git(repo, "show", "--no-textconv", "%s:%s" % (sha, path), binary=True)


def load_existing(plan_dir):
    """The plan.json of an existing folder, or None for a new one. Refuses a
    folder that holds something other than a review plan."""
    pj = os.path.join(plan_dir, "plan.json")
    if os.path.islink(plan_dir) or (os.path.exists(plan_dir) and not os.path.isdir(plan_dir)):
        raise ReviewError("%s is not a plain folder; refusing to write there" % plan_dir)
    if os.path.isfile(pj):
        with open(pj, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or data.get("kind") != "review":
            raise ReviewError("%s is not a review plan; refusing to overwrite it" % plan_dir)
        return data
    if os.path.isdir(plan_dir) and os.listdir(plan_dir):
        raise ReviewError("%s exists without a plan.json; refusing to overwrite it" % plan_dir)
    return None


def write_atomic(path, text):
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def remove_tree(path):
    if os.path.islink(path) or os.path.isfile(path):
        os.unlink(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


def summary_md(title, review, files, commits):
    pr = review["pr"]
    lines = ["# %s" % title, "",
             "- **Repository:** `%s`" % review["repo"],
             "- **Head:** `%s` at `%s`" % (review["head"], review["headSha"][:12]),
             "- **Base:** `%s` at `%s`" % (review["base"], review["baseSha"][:12]),
             "- **Merge-base:** `%s`" % review["mergeBase"][:12]]
    if pr:
        lines.append("- **Pull request:** [%s](%s)" % (pr, pr))
    added = sum(f["added"] or 0 for f in files)
    removed = sum(f["removed"] or 0 for f in files)
    lines += ["", "%d file%s changed, +%d −%d lines." % (
        len(files), "" if len(files) == 1 else "s", added, removed), ""]
    if commits:
        lines += ["## Commits", ""] + ["- `%s` %s" % (c[:12], s) for c, s in commits] + [""]
    if files:
        lines += ["## Files", "", "| Status | File | Added | Removed |", "| --- | --- | --- | --- |"]
        for f in files:
            name = "`%s`" % f["path"]
            if f["status"] == "R":
                name = "`%s` → `%s`" % (f["old"], f["path"])
            if f["binary"]:
                lines.append("| %s, binary | %s | – | – |" % (f["status"], name))
            else:
                lines.append("| %s | %s | +%d | −%d |" % (f["status"], name, f["added"] or 0, f["removed"] or 0))
        lines.append("")
    return "\n".join(lines)


def build_review(repo, base, head, pr, plans, plan_id=None, title=None):
    """Write or refresh one review plan folder and return its path."""
    repo = os.path.abspath(repo)
    head_sha = resolve(repo, head)
    base_sha = resolve(repo, base)
    try:
        merge_base = git(repo, "merge-base", base_sha, head_sha).strip()
    except ReviewError:
        raise ReviewError("%s and %s share no history" % (base, head))
    plan_id = plan_id or slug(head)
    if not _ID.match(plan_id):
        raise ReviewError("bad id %r: use lowercase letters, digits, '.', '_' and '-'" % plan_id)

    files = changed_files(repo, merge_base, head_sha)
    for f in files:  # validate every path before anything is written
        safe_rel_path(f["path"])
        safe_rel_path(f["old"])
    for side, key, skip in (("before", "old", "A"), ("after", "path", "D")):
        seen = {}  # paths differing only by case would overwrite each other on macOS
        for f in files:
            k = f[key].casefold()
            if f["status"] != skip and seen.setdefault(k, f[key]) != f[key]:
                raise ReviewError("%s and %s differ only by case; refusing to snapshot them"
                                  % (seen[k], f[key]))

    plan_dir = os.path.join(os.path.abspath(plans), plan_id)
    existing = load_existing(plan_dir)
    os.makedirs(plan_dir, exist_ok=True)
    staging = tempfile.mkdtemp(prefix=".staging-", dir=plan_dir)
    try:
        for f in files:
            gitlink = "160000" in (f["old_mode"], f["new_mode"])
            before = after = None
            if not gitlink and f["status"] != "A":
                before = blob(repo, merge_base, f["old"])
            if not gitlink and f["status"] != "D":
                after = blob(repo, head_sha, f["path"])
            f["binary"] = (gitlink or f["added"] is None
                           or not all(is_text(x) for x in (before, after) if x is not None))
            if f["binary"]:
                f["added"] = f["removed"] = None
                continue
            for side, rel, data in (("before", f["old"], before), ("after", f["path"], after)):
                if data is None:
                    continue
                dest = os.path.join(staging, side, *rel.split("/"))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "wb") as out:
                    out.write(data)
        for side in ("before", "after"):
            remove_tree(os.path.join(plan_dir, side))
            if os.path.isdir(os.path.join(staging, side)):
                os.rename(os.path.join(staging, side), os.path.join(plan_dir, side))
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    log = git(repo, "log", "--no-color", "--format=%H%x00%s", "%s..%s" % (merge_base, head_sha))
    commits = [tuple(l.split("\0", 1)) for l in log.splitlines() if "\0" in l]
    review = {"repo": repo, "base": base, "baseSha": base_sha, "head": head,
              "headSha": head_sha, "mergeBase": merge_base, "pr": pr}
    plan = dict(existing or {})
    plan["id"] = plan_id
    plan["kind"] = "review"
    plan["title"] = title or plan.get("title") or "Review: %s" % head
    added = sum(f["added"] or 0 for f in files)
    removed = sum(f["removed"] or 0 for f in files)
    plan["tagline"] = "%d file%s changed, +%d −%d, %s against %s." % (
        len(files), "" if len(files) == 1 else "s", added, removed, head, base)
    plan["branch"] = head
    plan["review"] = review
    plan["generatedAt"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    extra_docs = [d for d in plan.get("docs", []) if isinstance(d, str) and d != "summary.md"]
    entries = []
    for f in files:
        e = {"path": f["path"], "status": "binary" if f["binary"] else f["status"]}
        if f["binary"]:
            e["change"] = f["status"]
            e["before"] = e["after"] = None
        else:
            e["before"] = None if f["status"] == "A" else "before/" + f["old"]
            e["after"] = None if f["status"] == "D" else "after/" + f["path"]
            e["added"], e["removed"] = f["added"], f["removed"]
        if f["status"] == "R":
            e["old"] = f["old"]
        entries.append(e)
    plan["docs"] = ["summary.md"] + extra_docs + entries
    plan.setdefault("decisions", [])
    write_atomic(os.path.join(plan_dir, "summary.md"), summary_md(plan["title"], review, files, commits))
    write_atomic(os.path.join(plan_dir, "plan.json"), json.dumps(plan, indent=2, ensure_ascii=False) + "\n")
    return plan_dir


def main(argv=None):
    p = argparse.ArgumentParser(
        description="Write a review-mode plan folder per head branch (read-only on the repo).",
        epilog="Example: review_branch.py --repo ~/code/site --base origin/main "
               "--head t3/refresh-site=https://github.com/o/r/pull/17 --plans review-hub/plans")
    p.add_argument("--repo", required=True, help="path to the git repository (only read)")
    p.add_argument("--base", required=True, help="base ref, e.g. origin/main; diffs start at its merge-base with each head")
    p.add_argument("--head", action="append", default=[], metavar="REF[=PR_URL]",
                   help="head ref to review, optionally followed by =<PR link>; repeat for several heads")
    p.add_argument("--branches", metavar="FILE",
                   help="file with one head per line: 'ref', 'ref=PR_URL' or 'ref PR_URL'; # starts a comment")
    p.add_argument("--plans", required=True, help="plans directory; each head gets <plans>/<id>/")
    p.add_argument("--id", help="plan id (only with a single head); default: the head ref, slugged")
    p.add_argument("--title", help="plan title (only with a single head); default 'Review: <head>', kept on re-runs")
    args = p.parse_args(argv)

    heads = [parse_head(h) for h in args.head]
    try:
        if args.branches:
            heads += read_branches(args.branches)
        if not heads:
            p.error("give at least one --head or a --branches file")
        if (args.id or args.title) and len(heads) != 1:
            p.error("--id and --title need exactly one head")
        ids = [args.id or slug(h) for h, _ in heads]
        if len(set(ids)) != len(ids):
            raise ReviewError("two heads map to the same id: %s" % ", ".join(sorted(ids)))
        for (head, pr), pid in zip(heads, ids):
            out = build_review(args.repo, args.base, head, pr, args.plans, pid, args.title)
            print(out)
    except (ReviewError, OSError, ValueError) as exc:
        print("review_branch: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
