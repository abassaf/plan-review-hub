#!/usr/bin/env python3
"""Turn a git branch into a review-mode plan folder for plan-review-hub.

For each head branch it writes <plans>/<id>/:

    plan.json         kind "review", the SHAs, the PR link and one docs entry
                      per changed file
    summary.md        commits and per-file line counts
    snapshots/<run>/  one complete snapshot per run: before/<path> and
                      after/<path> per changed text file, and a manifest

The repository is only read: rev-parse, merge-base, diff, cat-file and log on
refs and objects that already exist. Nothing is fetched (every git transport
is switched off), checked out or written inside it.

A re-run writes a new snapshot folder, switches plan.json to it by atomic
rename and removes the run folders it no longer references. It keeps the id,
title, decisions, your fields and docs entries, and every file outside
snapshots/ except plan.json and summary.md.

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
LOCK = ".review-lock"          # held while a run writes the plan folder
SNAPSHOTS = "snapshots"        # one folder per run, all the generator's
MANIFEST = ".prh-snapshot"     # in each run folder: every file the run wrote there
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
    """The repository's identity: its top level (git dir when bare), real
    path. Decoded strictly: a path that is not valid UTF-8 is refused, as two
    such paths could otherwise read as one."""
    try:
        out = git(repo, "rev-parse", "--show-toplevel", binary=True)
    except ReviewError:
        out = git(repo, "rev-parse", "--absolute-git-dir", binary=True)
    try:
        top = os.path.realpath(out[:-1].decode("utf-8") if out.endswith(b"\n") else out.decode("utf-8"))
        top.encode("utf-8")  # a resolved link may still hold undecodable bytes
    except UnicodeError:
        raise ReviewError("the repository path %r is not valid UTF-8; review_branch.py does not "
                          "support such paths, move or rename the repository" % out)
    return top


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


def load_existing(plan_dir):
    """The plan folder's plan.json, or None for a new plan. Refuses a folder
    that holds anything but a well-formed review plan of this layout."""
    pj = os.path.join(plan_dir, "plan.json")
    snaps = os.path.join(plan_dir, SNAPSHOTS)
    if os.path.islink(snaps) or (os.path.lexists(snaps) and not os.path.isdir(snaps)):
        raise ReviewError("%s is not a plain folder; refusing to write there" % snaps)
    if not os.path.isfile(pj):
        if set(os.listdir(plan_dir)) - {LOCK, SNAPSHOTS}:
            raise ReviewError("%s exists without a plan.json; refusing to write there" % plan_dir)
        return None
    try:
        with open(pj, encoding="utf-8") as f:
            data = json.load(f)
    except ValueError as exc:
        raise ReviewError("%s is not valid JSON (%s); fix it or move it away" % (pj, exc))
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
    if problems:
        raise ReviewError("%s: %s; fix it by hand, nothing was changed" % (pj, "; ".join(problems)))
    if not isinstance(review.get("snapshot"), str):
        raise ReviewError("%s was written by an earlier version of review_branch.py (it has no "
                          "review.snapshot); delete it or use a new --id" % plan_dir)
    return data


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


def _now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def take_lock(plan_dir):
    """Create the plan folder's lock file, or refuse when it exists."""
    path = os.path.join(plan_dir, LOCK)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        with open(path, encoding="utf-8", errors="replace") as f:
            holder = f.read().strip()
        raise ReviewError("%s is locked by another run (%s); delete %s if no run is active"
                          % (plan_dir, holder, path))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("pid %d, started %s\n" % (os.getpid(), _now()))
    return path


def write_new(path, data):
    """Create path and write data. Never opens a file that already exists."""
    with open(path, "xb") as f:
        f.write(data)


def remove_snapshot(folder):
    """Delete a run folder the generator wrote; True when it is gone.

    Only regular files its manifest lists are unlinked, and only through real
    folders inside it (checked by real path). Folders are removed only when
    empty, and the manifest goes last, so a run that stops here is finished
    by the next one. A folder without a manifest is left alone unless it is
    empty (a run that stopped before writing one, or after removing it)."""
    if os.path.islink(folder):
        return False
    manifest = os.path.join(folder, MANIFEST)
    try:
        if os.path.islink(manifest):
            raise OSError
        with open(manifest, encoding="utf-8") as f:
            listed = json.load(f)
    except (OSError, ValueError):
        listed = None
    if not isinstance(listed, list):
        return _rmdir(folder)
    root = os.path.realpath(folder)
    dirs = set()
    for rel in listed:
        try:
            parts = safe_rel_path(rel).split("/")
        except (ReviewError, AttributeError):
            continue
        path = os.path.join(folder, *parts)
        if os.path.realpath(os.path.dirname(path)) != os.path.join(root, *parts[:-1]):
            continue  # reached through a link
        if os.path.isfile(path) and not os.path.islink(path):
            os.unlink(path)
        dirs.update("/".join(parts[:n]) for n in range(1, len(parts)))
    for rel in sorted(dirs, key=lambda d: -d.count("/")):
        path = os.path.join(folder, *rel.split("/"))
        if not os.path.islink(path):
            _rmdir(path)
    os.unlink(manifest)
    return _rmdir(folder)


def _rmdir(path):
    """Remove path if it is an empty folder; True when it is gone."""
    try:
        os.rmdir(path)
        return True
    except OSError:
        return False


def clean_snapshots(plan_dir, keep):
    """Remove every run folder under snapshots/ not named in keep. Anything
    else there is left alone and listed in a warning."""
    snaps = os.path.join(plan_dir, SNAPSHOTS)
    with os.scandir(snaps) as it:
        names = sorted(e.name for e in it)
    left = [n for n in names if n not in keep and not remove_snapshot(os.path.join(snaps, n))]
    if left:
        print("review_branch: warning: left alone in %s (not written by review_branch.py, or "
              "holding files it did not write): %s" % (snaps, ", ".join(left)), file=sys.stderr)


def referenced(plan):
    """Names of the run folders plan.json points at."""
    refs = [plan["review"].get("snapshot")]
    for d in plan["docs"]:
        refs += [d.get("before"), d.get("after")] if isinstance(d, dict) else [d]
    return {r.split("/")[1] for r in refs if isinstance(r, str) and r.startswith(SNAPSHOTS + "/")}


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

    try:
        files = changed_files(repo, merge_base, head_sha)
        for f in files:  # validate every path before anything is read or written
            safe_rel_path(f["path"])
            safe_rel_path(f["old"])
        check_aliases(files)
        outputs = {}  # run-folder-relative path -> bytes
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

    plan_dir = os.path.join(os.path.abspath(plans), plan_id)
    if os.path.islink(plan_dir) or (os.path.lexists(plan_dir) and not os.path.isdir(plan_dir)):
        raise ReviewError("%s is not a plain folder; refusing to write there" % plan_dir)
    os.makedirs(plan_dir, exist_ok=True)
    lock = take_lock(plan_dir)
    try:
        existing = load_existing(plan_dir)
        old_review = (existing or {}).get("review", {})
        for key, now in (("repo", top), ("head", head)):
            if key in old_review and old_review[key] != now:
                raise ReviewError("%s was generated for %s %r, not %r; pass --id to make a distinct plan"
                                  % (plan_dir, key, old_review[key], now))
        run = "%s-%s" % (_now().replace(":", "").replace("-", ""), os.urandom(4).hex())
        snap = SNAPSHOTS + "/" + run

        review = dict(old_review)  # keeps fields added by hand
        review.update({"repo": top, "base": base, "baseSha": base_sha, "head": head,
                       "headSha": head_sha, "mergeBase": merge_base, "pr": pr, "snapshot": snap})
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
        plan["generatedAt"] = _now()
        kept = [d for d in plan.get("docs", [])
                if d != "summary.md" and not (isinstance(d, dict) and d.get("generated") is True)]
        entries = []
        for f in files:
            e = {"path": f["path"], "status": "binary" if f["binary"] else f["status"]}
            if f["binary"]:
                e["change"] = f["status"]
                e["before"] = e["after"] = None
            else:
                e["before"] = None if f["status"] == "A" else "%s/before/%s" % (snap, f["old"])
                e["after"] = None if f["status"] == "D" else "%s/after/%s" % (snap, f["path"])
                e["added"], e["removed"] = f["added"], f["removed"]
            if f["status"] == "R":
                e["old"] = f["old"]
            e["oldMode"] = None if f["old_mode"] == "000000" else f["old_mode"]
            e["newMode"] = None if f["new_mode"] == "000000" else f["new_mode"]
            e["generated"] = True
            entries.append(e)
        plan["docs"] = ["summary.md"] + kept + entries
        plan.setdefault("decisions", [])

        # plan.json and summary.md are written in the new run folder too, then
        # renamed into place: plan.json last, the switch to the new snapshot.
        outputs["summary.md.tmp"] = summary_md(plan["title"], review, files, commits).encode("utf-8")
        outputs["plan.json.tmp"] = (json.dumps(plan, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        run_dir = os.path.join(plan_dir, SNAPSHOTS, run)
        try:
            os.makedirs(os.path.dirname(run_dir), exist_ok=True)
            os.mkdir(run_dir)
            # the manifest first, so it covers everything a stopped run leaves
            write_new(os.path.join(run_dir, MANIFEST), json.dumps(sorted(outputs)).encode("utf-8"))
            for rel in sorted(outputs):
                path = os.path.join(run_dir, *rel.split("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                write_new(path, outputs[rel])
            os.replace(os.path.join(run_dir, "summary.md.tmp"), os.path.join(plan_dir, "summary.md"))
            os.replace(os.path.join(run_dir, "plan.json.tmp"), os.path.join(plan_dir, "plan.json"))
            clean_snapshots(plan_dir, referenced(plan))
        except OSError as exc:
            raise ReviewError("%s\nThe refresh of %s stopped; plan.json still points at a complete "
                              "snapshot. Run the same command again." % (exc, plan_dir))
    finally:
        os.unlink(lock)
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
