#!/usr/bin/env python3
"""Turn a git branch into a review-mode plan folder for plan-review-hub.

For each head branch it writes <plans>/<id>/:

    plan.json     kind "review", the SHAs, the PR link and one docs entry per
                  changed file
    summary.md    commits and per-file line counts
    before/<path> the file at the merge-base (text files only)
    after/<path>  the file at the head (text files only)

The repository is only read: rev-parse, merge-base, diff, cat-file and log on
refs and objects that already exist. Nothing is fetched (every git transport
is switched off), checked out or written inside it. Re-running refreshes only
what the generator wrote itself and keeps everything else: the id, title,
decisions, hand-written files and docs entries, and any fields you added. A
refresh that is interrupted is finished by running it again.

The contract is documented in references/review-mode.md.
"""

import argparse
import datetime
import json
import os
import re
import stat
import subprocess
import sys
import unicodedata

# No git call may fetch: GIT_NO_LAZY_FETCH stops a partial clone fetching
# missing objects (Git 2.45.1+), and GIT_ALLOW_PROTOCOL set but empty allows
# no transport at all, so older gits cannot fetch either.
GIT_ENV = {"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C",
           "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""}
PENDING = ".review-pending.json"   # what an unfinished run was writing or removing
STAGING = ".review-staging"        # new files before they are moved into place
_PR_SUFFIX = re.compile(r"^(.+?)=(https?://\S+)$")
_ID = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


class ReviewError(Exception):
    pass


class GitError(ReviewError):
    pass


def git(repo, *args, binary=False):
    """Run a read-only git command in repo and return its stdout."""
    cmd = ["git", "-C", repo, "-c", "core.fsmonitor=false", "-c", "core.quotepath=off", *args]
    env = dict(os.environ, **GIT_ENV)
    proc = subprocess.run(cmd, capture_output=True, env=env)
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip()
        raise GitError("git %s failed: %s" % (" ".join(args[:3]), msg))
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


def alias_key(path):
    """Paths with equal keys name one file on a case-insensitive or
    normalising file system such as APFS."""
    return unicodedata.normalize("NFC", path).casefold()


def show(text):
    """Text for summary.md: control characters escaped, table pipes escaped."""
    return "".join("\\x%02x" % ord(c) if unicodedata.category(c) == "Cc" else c
                   for c in text).replace("|", "\\|")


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


def repo_top(repo):
    """The repository's identity: its top level (git dir when bare), real path."""
    try:
        top = git(repo, "rev-parse", "--show-toplevel")
    except ReviewError:
        top = git(repo, "rev-parse", "--absolute-git-dir")
    return os.path.realpath(top[:-1] if top.endswith("\n") else top)  # only git's newline


def decode_paths(out):
    """git diff -z output as text. A path that is not valid UTF-8 is refused:
    two such names could otherwise read as one."""
    try:
        return out.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ReviewError("a changed path is not valid UTF-8 (near %r); review_branch.py does not "
                          "support such names, rename the file" % out[max(0, exc.start - 20):exc.end + 20])


_DIFF = ("diff", "-z", "-M", "--no-color", "--no-ext-diff", "--no-textconv",
         "--ignore-submodules=none")


def changed_files(repo, merge_base, head):
    """Changed files between two commits as dicts with status, path, old,
    full blob ids, modes and line counts (None for binary)."""
    raw = decode_paths(git(repo, *_DIFF, "--raw", "--no-abbrev", merge_base, head, binary=True)).split("\0")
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
                      "new_mode": new_mode, "old_sha": old_sha, "new_sha": new_sha,
                      "added": None, "removed": None})
    # numstat gives line counts and git's own binary verdict ("-").
    stats = decode_paths(git(repo, *_DIFF, "--numstat", merge_base, head, binary=True)).split("\0")
    counts = {}
    i = 0
    while i < len(stats) - 1:
        fields = stats[i].split("\t", 2)  # a path may itself hold a tab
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


def blob(repo, sha):
    return git(repo, "cat-file", "blob", sha, binary=True)


def _owned_ok(rel):
    """A path the generator may own: summary.md or a snapshot under before/ or after/."""
    if rel == "summary.md":
        return True
    side, _, rest = rel.partition("/")
    if side not in ("before", "after") or not rest:
        return False
    try:
        safe_rel_path(rel)
    except ReviewError:
        return False
    return True


def _owned_list(value):
    return isinstance(value, list) and all(isinstance(w, str) and _owned_ok(w) for w in value)


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except ValueError as exc:
        raise ReviewError("%s is not valid JSON (%s); fix it or move it away" % (path, exc))


def load_existing(plan_dir):
    """(plan, pending) for a plan folder. plan is its plan.json, or None for a
    new plan; pending is the .review-pending.json an interrupted run left, or
    None. Refuses a folder that holds something other than a well-formed
    review plan."""
    pj, pp = os.path.join(plan_dir, "plan.json"), os.path.join(plan_dir, PENDING)
    if os.path.islink(plan_dir) or (os.path.exists(plan_dir) and not os.path.isdir(plan_dir)):
        raise ReviewError("%s is not a plain folder; refusing to write there" % plan_dir)
    pending = _read_json(pp) if os.path.lexists(pp) else None
    if pending is not None and not (isinstance(pending, dict) and _owned_list(pending.get("paths"))
                                    and all(isinstance(pending.get(k), str) for k in ("repo", "head"))):
        raise ReviewError("%s is damaged; nothing was changed" % pp)
    if os.path.isfile(pj):
        data = _read_json(pj)
        if not isinstance(data, dict) or data.get("kind") != "review":
            raise ReviewError("%s is not a review plan; refusing to overwrite it" % plan_dir)
        review = data.get("review", {})
        problems = []
        if not isinstance(data.get("docs", []), list):
            problems.append("docs is not a list")
        elif not all(isinstance(d, (str, dict)) for d in data.get("docs", [])):
            problems.append("a docs entry is neither a string nor an object")
        if not isinstance(data.get("decisions", []), list):
            problems.append("decisions is not a list")
        if not isinstance(review, dict):
            problems.append("review is not an object")
        else:
            for k in ("repo", "head"):  # the plan's identity
                if not isinstance(review.get(k), str):
                    problems.append("review.%s is missing or not a string" % k)
            if not _owned_list(review.get("written", [])):
                problems.append("review.written is not a list of summary.md, before/ and after/ paths")
        if problems:
            raise ReviewError("%s: %s; fix it by hand, nothing was changed" % (pj, "; ".join(problems)))
        return data, pending
    if pending is None and os.path.isdir(plan_dir) and os.listdir(plan_dir):
        raise ReviewError("%s exists without a plan.json; refusing to overwrite it" % plan_dir)
    return None, pending


def summary_md(title, review, files, commits):
    pr = review["pr"]
    lines = ["# %s" % show(title), "",
             "- **Repository:** `%s`" % show(review["repo"]),
             "- **Head:** `%s` at `%s`" % (show(review["head"]), review["headSha"][:12]),
             "- **Base:** `%s` at `%s`" % (show(review["base"]), review["baseSha"][:12]),
             "- **Merge-base:** `%s`" % review["mergeBase"][:12]]
    if pr:
        lines.append("- **Pull request:** [%s](%s)" % (pr, pr))
    added = sum(f["added"] or 0 for f in files)
    removed = sum(f["removed"] or 0 for f in files)
    lines += ["", "%d file%s changed, +%d −%d lines." % (
        len(files), "" if len(files) == 1 else "s", added, removed), ""]
    if commits:
        lines += ["## Commits", ""] + ["- `%s` %s" % (c[:12], show(s)) for c, s in commits] + [""]
    if files:
        lines += ["## Files", "", "| Status | File | Added | Removed |", "| --- | --- | --- | --- |"]
        for f in files:
            name = "`%s`" % show(f["path"])
            if f["status"] == "R":
                name = "`%s` → `%s`" % (show(f["old"]), show(f["path"]))
            if f["binary"]:
                lines.append("| %s, binary | %s | – | – |" % (f["status"], name))
            else:
                lines.append("| %s | %s | +%d | −%d |" % (f["status"], name, f["added"] or 0, f["removed"] or 0))
        lines.append("")
    return "\n".join(lines)


def check_aliases(files):
    """Refuse two snapshot paths that would name one file (or a file and a
    folder) on a case-insensitive or Unicode-normalising file system."""
    for side, key, skip in (("before", "old", "A"), ("after", "path", "D")):
        names, dirs = {}, {}
        for f in files:
            if f["status"] == skip:
                continue
            p = f[key]
            names.setdefault(alias_key(p), []).append(p)
            parts = p.split("/")
            for n in range(1, len(parts)):
                dirs.setdefault(alias_key("/".join(parts[:n])), "/".join(parts[:n]))
        for k, paths in names.items():
            other = paths[1] if len(paths) > 1 else dirs.get(k)
            if other is not None:
                raise ReviewError("%r and %r would be the same %s/ snapshot on a case-insensitive "
                                  "or normalising file system; refusing to snapshot them"
                                  % (paths[0], other, side))


def _lstat(path):
    try:
        return os.lstat(path)
    except OSError:
        return None


def check_ownership(plan_dir, new_paths, owned):
    """Before anything is written: return the stale files to remove, and
    refuse if a new file would land on something the generator does not own.

    A path counts as the generator's only when it is listed in owned and is a
    regular file reached through real folders inside the plan folder (by real
    path). Owned paths that are anything else are left alone, never removed.
    A folder may give way to a new file only when it holds nothing but stale
    owned files (or nothing at all)."""
    root = os.path.realpath(plan_dir)

    def full(rel):
        return os.path.join(plan_dir, *rel.split("/"))

    files = {}  # owned rel -> (st_dev, st_ino) of the file it names
    for rel in owned:
        st = _lstat(full(rel))
        if (st and stat.S_ISREG(st.st_mode) and os.path.realpath(os.path.dirname(full(rel)))
                == os.path.join(root, *rel.split("/")[:-1])):
            files[rel] = (st.st_dev, st.st_ino)
    stale = sorted(rel for rel in files if rel not in new_paths)
    stale_ids = {files[rel] for rel in stale}

    def only_stale(path):
        return all(
            only_stale(e.path) if e.is_dir(follow_symlinks=False)
            else e.is_file(follow_symlinks=False)
            and (e.stat(follow_symlinks=False).st_dev, e.stat(follow_symlinks=False).st_ino) in stale_ids
            for e in os.scandir(path))

    for rel in sorted(new_paths):
        parts = rel.split("/")
        for n in range(1, len(parts) + 1):
            path = full("/".join(parts[:n]))
            st = _lstat(path)
            if st is None:
                break
            last = n == len(parts)
            if stat.S_ISDIR(st.st_mode) and not last:
                continue
            # an owned file (APFS: under another case too), a stale file in the
            # way of a folder, or a folder of stale files
            if stat.S_ISREG(st.st_mode) and (st.st_dev, st.st_ino) in (
                    set(files.values()) if last else stale_ids):
                break
            if last and stat.S_ISDIR(st.st_mode) and only_stale(path):
                break
            raise ReviewError("%s already exists and was not written by review_branch.py; "
                              "move it away or rename it, nothing was changed" % path)
    return stale


def write_plan(plan_dir, staged, stale, pending):
    """Put staged files in place and remove stale ones, rolling forward.

    staged maps plan-relative paths to bytes; plan.json goes last, by
    os.replace, so it is never missing. pending is written first and names
    every path this run touches, so if the run stops part way the next run
    owns those files and finishes the job."""
    os.makedirs(plan_dir, exist_ok=True)
    staging = os.path.join(plan_dir, STAGING)
    if os.path.islink(staging) or (os.path.lexists(staging) and not os.path.isdir(staging)):
        raise ReviewError("%s is not a plain folder; nothing was changed" % staging)
    os.makedirs(staging, exist_ok=True)
    for name in os.listdir(staging):  # left by an interrupted run: only its own files
        os.unlink(os.path.join(staging, name))
    order = sorted(staged, key=lambda r: (r == "plan.json", r))
    for k, rel in enumerate(order):
        with open(os.path.join(staging, str(k)), "wb") as out:
            out.write(staged[rel])
    with open(os.path.join(staging, "pending"), "w", encoding="utf-8") as out:
        json.dump(pending, out)
    os.replace(os.path.join(staging, "pending"), os.path.join(plan_dir, PENDING))
    for rel in stale:
        os.unlink(os.path.join(plan_dir, *rel.split("/")))
    for rel in stale:  # prune the folders that leaves empty
        parts = rel.split("/")[:-1]
        while parts:
            try:
                os.rmdir(os.path.join(plan_dir, *parts))
            except OSError:
                break
            parts.pop()
    for k, rel in enumerate(order):
        path = os.path.join(plan_dir, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.isdir(path) and not os.path.islink(path):
            for d, _, _ in os.walk(path, topdown=False):  # emptied folders give way
                os.rmdir(d)  # never removes a file
        os.replace(os.path.join(staging, str(k)), path)
    os.unlink(os.path.join(plan_dir, PENDING))
    os.rmdir(staging)


def build_review(repo, base, head, pr, plans, plan_id=None):
    """Write or refresh one review plan folder and return its path."""
    repo = os.path.abspath(repo)
    head_sha = resolve(repo, head)
    base_sha = resolve(repo, base)
    try:
        merge_base = git(repo, "merge-base", base_sha, head_sha).strip()
    except ReviewError:
        raise ReviewError("%s and %s share no history" % (base, head))
    top = repo_top(repo)
    plan_id = plan_id or slug(head)
    if not _ID.match(plan_id):
        raise ReviewError("bad id %r: use lowercase letters, digits, '.', '_' and '-'" % plan_id)

    plan_dir = os.path.join(os.path.abspath(plans), plan_id)
    existing, pending = load_existing(plan_dir)
    old_review = (existing or {}).get("review", {})
    for ident in (old_review, pending or {}):
        for key, now in (("repo", top), ("head", head)):
            if key in ident and ident[key] != now:
                raise ReviewError("%s was generated for %s %r, not %r; pass --id to make a distinct plan"
                                  % (plan_dir, key, ident[key], now))

    try:
        files = changed_files(repo, merge_base, head_sha)
        for f in files:  # validate every path before anything is read or written
            safe_rel_path(f["path"])
            safe_rel_path(f["old"])
        check_aliases(files)
        outputs = {}  # plan-relative path -> bytes
        for f in files:
            gitlink = "160000" in (f["old_mode"], f["new_mode"])
            # git's numstat "-" already says binary: do not read those blobs
            f["binary"] = gitlink or f["added"] is None
            if f["binary"]:
                continue
            before = None if f["status"] == "A" else blob(repo, f["old_sha"])
            after = None if f["status"] == "D" else blob(repo, f["new_sha"])
            if not all(is_text(x) for x in (before, after) if x is not None):
                f["binary"] = True
                continue
            if before is not None:
                outputs["before/" + f["old"]] = before
            if after is not None:
                outputs["after/" + f["path"]] = after
        log = git(repo, "log", "--no-color", "--format=%H%x00%s", "%s..%s" % (merge_base, head_sha))
    except GitError as exc:
        raise ReviewError("%s\nIf %s is a partial clone, an object this review needs is missing from "
                          "the partial clone. Nothing is fetched, so fetch it first (for example "
                          "git -C %s fetch origin %s) and run again." % (exc, repo, repo, head))
    commits = [tuple(l.split("\0", 1)) for l in log.splitlines() if "\0" in l]

    review = dict(old_review)  # keeps fields added by hand
    review.update({"repo": top, "base": base, "baseSha": base_sha, "head": head,
                   "headSha": head_sha, "mergeBase": merge_base, "pr": pr,
                   "written": ["summary.md"] + sorted(outputs)})
    plan = dict(existing or {})
    plan["id"] = plan_id
    plan["kind"] = "review"
    plan["title"] = plan.get("title") or "Review: %s" % head
    added = sum(f["added"] or 0 for f in files)
    removed = sum(f["removed"] or 0 for f in files)
    plan["tagline"] = "%d file%s changed, +%d −%d, %s against %s." % (
        len(files), "" if len(files) == 1 else "s", added, removed, head, base)
    plan["branch"] = head
    plan["review"] = review
    plan["generatedAt"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    kept = [d for d in plan.get("docs", [])
            if d != "summary.md" and not (isinstance(d, dict) and d.get("generated") is True)]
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
        e["oldMode"] = None if f["old_mode"] == "000000" else f["old_mode"]
        e["newMode"] = None if f["new_mode"] == "000000" else f["new_mode"]
        e["generated"] = True
        entries.append(e)
    plan["docs"] = ["summary.md"] + kept + entries
    plan.setdefault("decisions", [])

    new_paths = set(review["written"])
    owned = set(old_review.get("written", [])) | set((pending or {}).get("paths", []))
    stale = check_ownership(plan_dir, new_paths, owned)
    staged = {"summary.md": summary_md(plan["title"], review, files, commits).encode("utf-8"),
              "plan.json": (json.dumps(plan, indent=2, ensure_ascii=False) + "\n").encode("utf-8")}
    staged.update(outputs)
    try:
        write_plan(plan_dir, staged, stale,
                   {"repo": top, "head": head, "paths": sorted(owned | new_paths)})
    except OSError as exc:
        raise ReviewError("%s\nThe refresh of %s stopped part way; run the same command again to "
                          "finish it." % (exc, plan_dir))
    return plan_dir


def main(argv=None):
    p = argparse.ArgumentParser(
        description="Write a review-mode plan folder per head branch (read-only on the repo).",
        epilog="Example: review_branch.py --repo ~/code/site --base origin/main --head t3/refresh-site "
               "--pr https://github.com/o/r/pull/17 --plans review-hub/plans")
    p.add_argument("--repo", required=True, help="path to the git repository (only read)")
    p.add_argument("--base", required=True, help="base ref, e.g. origin/main; diffs start at its merge-base with each head")
    p.add_argument("--head", action="append", default=[], metavar="REF[=PR_URL]",
                   help="head ref to review, optionally followed by =<PR link>; repeat for several heads")
    p.add_argument("--pr", metavar="URL", help="PR link for a single --head")
    p.add_argument("--branches", metavar="FILE",
                   help="file with one head per line: 'ref', 'ref=PR_URL' or 'ref PR_URL'; # starts a comment")
    p.add_argument("--plans", required=True, help="plans directory; each head gets <plans>/<id>/")
    p.add_argument("--id", help="plan id (only with a single head); default: the head ref, slugged")
    args = p.parse_args(argv)

    heads = [parse_head(h) for h in args.head]
    try:
        if args.branches:
            heads += read_branches(args.branches)
        if not heads:
            p.error("give at least one --head or a --branches file")
        if args.id and len(heads) != 1:
            p.error("--id needs exactly one head")
        if args.pr:
            if len(heads) != 1 or args.branches:
                p.error("--pr needs exactly one --head; use REF=URL or --branches for several")
            if heads[0][1]:
                p.error("give the PR link once: either --pr or REF=URL")
            if not re.match(r"https?://\S+$", args.pr):
                p.error("--pr must be an http(s) link")
            heads = [(heads[0][0], args.pr)]
        ids = [args.id or slug(h) for h, _ in heads]
        if len(set(ids)) != len(ids):
            raise ReviewError("two heads map to the same id: %s" % ", ".join(sorted(ids)))
        for (head, pr), pid in zip(heads, ids):
            out = build_review(args.repo, args.base, head, pr, args.plans, pid)
            print(out)
    except (ReviewError, OSError, ValueError) as exc:
        print("review_branch: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
