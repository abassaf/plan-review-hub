#!/usr/bin/env python3
"""Turn a git branch into a review-mode plan folder for plan-review-hub.

For each head branch it creates a new folder <plans>/<id>/ holding:

    before/<path>   each changed text file at the merge-base
    after/<path>    each changed text file at the head
    summary.md      commits and per-file line counts
    plan.json       kind "review", the SHAs, the PR link and one docs entry
                    per changed file; written last

The repository is only read: rev-parse, merge-base, diff, cat-file and log on
refs and objects that already exist. Nothing is fetched (every git transport
is switched off), checked out or written inside it. Inherited GIT_*
variables are dropped, so --repo alone picks the repository. A shallow
repository, one with a grafts file or alternates, and a --plans folder
inside the repository's git storage are refused before anything is written.

First run only: an existing <plans>/<id>/ is refused, whatever it holds.
Refreshing a plan is not supported yet.

The folder's contract is in docs/plan-format.md (Review plans); the generator is
documented in references/review-mode.md.
"""

import argparse
import datetime
import json
import ntpath
import os
import re
import subprocess
import sys
import unicodedata

# Git runs with every inherited GIT_* variable removed (GIT_DIR,
# GIT_WORK_TREE, GIT_INDEX_FILE, GIT_OBJECT_DIRECTORY, GIT_CONFIG*, GIT_TRACE*
# and the rest), then only these set. No git call may fetch: GIT_NO_LAZY_FETCH
# stops a partial clone fetching missing objects (Git 2.45.1+), and
# GIT_ALLOW_PROTOCOL set but empty allows no transport at all, so older gits
# cannot fetch either. "0" switches each trace2 target off and, being
# non-empty, overrides a trace2.*Target setting in the global or system config.
GIT_ENV = {"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C",
           "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "",
           "GIT_TRACE2": "0", "GIT_TRACE2_EVENT": "0", "GIT_TRACE2_PERF": "0"}
_PR_SUFFIX = re.compile(r"^(.+?)=(https?://\S+)$")
_ASCII_WS = " \t\r\n\x0b\x0c"  # str.strip() and split() would also take U+00A0 and other spaces
_ID = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_WIN_CHARS = re.compile(r'[<>:"|?*\\\x00-\x1f]')
_WIN_DEVICES = {"CON", "PRN", "AUX", "NUL"} | {d + n for d in ("COM", "LPT") for n in "123456789\u00b9\u00b2\u00b3"}


class ReviewError(Exception):
    pass


class GitError(ReviewError):
    pass


def git(repo, *args, binary=False, quiet=False):
    """Run a read-only git command in repo and return its stdout. No pager,
    and replace refs are ignored, so the review shows the commits as stored;
    the per-command flags that neutralise repository config are in _DIFF and
    the log call. With quiet=True, a warning from git (anything on stderr,
    such as an ambiguous ref name) is an error too."""
    cmd = ["git", "--no-pager", "--no-replace-objects", "-C", repo, "-c", "core.fsmonitor=false",
           "-c", "core.quotepath=off", "-c", "core.bigFileThreshold=512m",
           "-c", "core.warnAmbiguousRefs=true", *args]
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_ENV)
    proc = subprocess.run(cmd, capture_output=True, env=env)
    if proc.returncode != 0 or quiet and proc.stderr:
        msg = proc.stderr.decode("utf-8", "replace").strip()
        raise GitError("git %s failed: %s" % (" ".join(args[:3]), msg))
    return proc.stdout if binary else proc.stdout.decode("utf-8", "replace")


def slug(text):
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    if not s:
        raise ReviewError("cannot make an id from %r; pass --id" % text)
    return s


def safe_target(root, rel, path=os.path):
    """The file rel (a "/"-separated git path) names inside root; raises when
    it could land elsewhere.

    Refuses empty and absolute paths, "." and ".." segments, backslashes and
    NUL. With Windows paths (ntpath, the default on Windows) it also refuses
    drive or stream syntax (":"), characters Windows forbids, device names
    such as CON or com1.txt, and segments ending in a dot or space. The
    joined path must stay inside root, checked on every platform."""
    parts = rel.split("/")
    bad = (not rel or rel.startswith("/") or "\\" in rel or "\0" in rel
           or any(p in ("", ".", "..") for p in parts))
    if path is ntpath:
        bad = bad or any(_WIN_CHARS.search(p) or p.endswith((".", " "))
                         or p.split(".")[0].rstrip(" ").upper() in _WIN_DEVICES for p in parts)
    root = path.normpath(path.abspath(root))
    target = path.normpath(path.join(root, *parts))
    try:
        inside = path.normcase(path.commonpath([root, target])) == path.normcase(root)
    except ValueError:  # another drive
        inside = False
    if bad or not inside:
        raise ReviewError("refusing unsafe path %r: it would escape the plan folder" % rel)
    return target


def alias_key(path):
    """Paths with equal keys name one file on a case-insensitive or
    normalising file system such as APFS."""
    return unicodedata.normalize("NFC", path).casefold()


def quote(text, prose=False):
    """Branch-controlled text for summary.md, in double quotes, on one line.
    Backslash and double quote are backslash-escaped; other characters are
    written as \\xNN, \\uNNNN or \\UNNNNNNNN. For a name (a ref, path or link)
    that is every character outside printable ASCII, as git shows paths by
    default (core.quotepath), so two different names never look the same.
    For prose (a commit subject) it is only control and format characters,
    line and paragraph separators and spaces other than U+0020, so the text
    stays readable."""
    out = []
    for c in text:
        if c in '\\"':
            out.append("\\" + c)
        elif " " <= c <= "~" or prose and unicodedata.category(c) not in ("Cc", "Cf", "Zl", "Zp", "Zs"):
            out.append(c)
        else:
            n = ord(c)
            out.append("\\x%02x" % n if n < 0x100 else "\\u%04x" % n if n < 0x10000 else "\\U%08x" % n)
    return '"%s"' % "".join(out)


def label(ref):
    """A ref for the hub's title, tagline and branch fields, which are shown
    as HTML text: escaped as a name, and spaces too, since HTML merges a run
    of them. The exact ref is kept in the plan's review object."""
    return quote(ref)[1:-1].replace(" ", "\\x20")


def parse_head(spec):
    """"branch" or "branch=https://pr-url" -> (branch, pr or None). Only
    ASCII whitespace is trimmed: a ref name may hold any other space."""
    spec = spec.strip(_ASCII_WS)
    m = _PR_SUFFIX.match(spec)
    if m:
        return m.group(1), m.group(2)
    return spec, None


def read_branches(path):
    """A --branches file: one head per line, "branch", "branch=url" or
    "branch url", split on ASCII whitespace only. Blank lines and lines
    starting with # are ignored. A UTF-8 byte-order mark at the start of the
    file is not part of the first line."""
    heads = []
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip(_ASCII_WS)
            if not line or line.startswith("#"):
                continue
            fields = re.split("[%s]+" % _ASCII_WS, line)
            if len(fields) == 2 and re.match(r"https?://", fields[1]):
                heads.append((fields[0], fields[1]))
            elif len(fields) == 1:
                heads.append(parse_head(fields[0]))
            else:
                raise ReviewError("bad line in %s: %r" % (path, line))
    return heads


def resolve(repo, ref):
    """The commit ref names. Refused when git warns, as it does when a short
    name matches more than one ref (a tag and a branch, say)."""
    try:
        return git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}", quiet=True).strip()
    except GitError as exc:
        raise ReviewError("%r is not exactly one commit in %s: %s\nIf the name is ambiguous, give the full "
                          "ref, such as refs/heads/<name>. No fetch is done, so use an existing local ref."
                          % (ref, repo, exc))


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


# Each flag pins what a repository's config could otherwise change: rename
# detection and its limit, diff.relative, colour, external diff and textconv
# programs, diff.ignoreSubmodules, diff.algorithm (it changes line counts)
# and diff.orderFile. -z output is never quoted and has no a/ b/ prefixes.
_DIFF = ("diff", "-z", "-M", "-l1000", "--no-relative", "--no-color", "--no-ext-diff",
         "--no-textconv", "--ignore-submodules=none", "--diff-algorithm=myers", "-O/dev/null")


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


def summary_md(review, files, commits):
    """summary.md. All branch text (refs, the repository path, the PR link,
    commit subjects and file paths) is quoted on its own line of a fenced
    text block, after a fixed label, a SHA or a status. So no line can close
    the fence, and none of it is read as Markdown."""
    added = sum(f["added"] or 0 for f in files)
    removed = sum(f["removed"] or 0 for f in files)
    lines = ["# Review summary", "",
             "%d file%s changed, +%d −%d lines." % (len(files), "" if len(files) == 1 else "s", added, removed), "",
             "```text",
             "repository   %s" % quote(review["repo"]),
             "head         %s at %s" % (quote(review["head"]), review["headSha"][:12]),
             "base         %s at %s" % (quote(review["base"]), review["baseSha"][:12]),
             "merge-base   %s" % review["mergeBase"][:12]]
    if review["pr"]:
        lines.append("pull request %s" % quote(review["pr"]))
    lines += ["```", ""]
    if commits:
        lines += ["## Commits", "", "```text"] + ["%s %s" % (c[:12], quote(s, prose=True))
                                                   for c, s in commits] + ["```", ""]
    if files:
        lines += ["## Files", "", "```text"]
        for f in files:
            name = quote(f["path"])
            if f["status"] == "R":
                name = "%s → %s" % (quote(f["old"]), name)
            counts = "binary" if f["binary"] else "+%d −%d" % (f["added"] or 0, f["removed"] or 0)
            lines.append("%s %-12s %s" % (f["status"], counts, name))
        lines += ["```", ""]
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


def refuse_existing(plan_dir):
    return ReviewError("%s already exists. Refresh isn't supported yet: use a new --id, or move "
                       "the old folder away." % plan_dir)


def git_storage(repo):
    """Refuse a shallow repository, one with a grafts file and one that
    borrows objects from alternates, then return the real paths of the
    repository's git storage: its git directory, common directory and object
    directory."""
    out = git(repo, "rev-parse", "--is-shallow-repository", "--absolute-git-dir", "--git-common-dir",
              "--git-path", "objects", "--git-path", "info/grafts", binary=True).split(b"\n")
    if len(out) != 6 or out[5]:
        raise ReviewError("could not read the git directories of %s" % repo)
    git_dir, common, objects, grafts = (os.path.realpath(os.path.join(repo, os.fsdecode(p))) for p in out[1:5])
    if out[0] == b"true":
        raise ReviewError("%s is a shallow repository: its history is cut short, so the merge-base and the "
                          "before files could be wrong. Fetch the full history first (for example git -C %s "
                          "fetch --unshallow) and run again." % (repo, repo))
    if os.path.lexists(grafts):
        raise ReviewError("%s has a grafts file, %s, which rewrites history, so the merge-base and the "
                          "before files could be wrong. Review from a clone without one, or remove the "
                          "grafts file if it is yours, and run again." % (repo, grafts))
    alternates = os.path.join(objects, "info", "alternates")
    try:
        borrows = os.stat(alternates).st_size > 0  # any content, even a comment: not parsed
    except FileNotFoundError:
        borrows = False
    if borrows:
        raise ReviewError("%s borrows objects from other repositories (%s). review_branch.py does not "
                          "support alternates: review from a clone that holds its own objects, such "
                          "as one made with git clone --no-local." % (repo, alternates))
    return [git_dir, common, objects]


def check_destination(parent, storage):
    """Refuse a plans folder (already a real path) at or inside any of the
    storage folders. Compared by file identity, so a case variant on a
    case-insensitive file system is caught too."""
    stats = [os.stat(d) for d in storage if os.path.isdir(d)]
    p = parent
    while True:
        if os.path.isdir(p) and any(os.path.samestat(os.stat(p), st) for st in stats):
            raise ReviewError("refusing to write the plan under %s: %s is inside the repository's git "
                              "storage. Use a --plans folder outside it, such as review-hub/plans in the "
                              "work tree." % (parent, p))
        up = os.path.dirname(p)
        if up == p:
            return
        p = up


def publish(tmp, final):
    """Move the finished tmp file to final without ever replacing a file
    there: a hard link, then the temp name is removed."""
    try:
        os.link(tmp, final)
    except FileExistsError:
        raise ReviewError("%s appeared while the run was writing it and was left untouched. The "
                          "generated plan is in %s. Use a new --id, or move the folder aside." % (final, tmp))
    except OSError as exc:
        if os.name != "nt":
            raise ReviewError("cannot publish %s without risking replacing a file there: hard links "
                              "failed (%s). The generated plan is in %s." % (final, exc, tmp))
        try:  # on Windows os.rename never replaces an existing file
            os.rename(tmp, final)
        except FileExistsError:
            raise ReviewError("%s appeared while the run was writing it and was left untouched. The "
                              "generated plan is in %s. Use a new --id, or move the folder aside."
                              % (final, tmp))
        return
    os.unlink(tmp)


def write_new(path, data):
    """Create path and write data. Never opens a file that already exists."""
    with open(path, "xb") as f:
        f.write(data)


def build_review(repo, base, head, pr, plans, plan_id=None):
    """Create one review plan folder and return its path. An existing folder
    is refused and never read or changed."""
    repo = os.path.abspath(repo)
    plan_id = plan_id or slug(head)
    if not _ID.match(plan_id):
        raise ReviewError("bad id %r: use lowercase letters, digits, '.', '_' and '-'" % plan_id)
    plans = os.path.realpath(plans)  # resolved before anything is created; written only through it
    plan_dir = os.path.join(plans, plan_id)
    if os.path.lexists(plan_dir):
        raise refuse_existing(plan_dir)
    check_destination(plans, git_storage(repo))
    head_sha = resolve(repo, head)
    base_sha = resolve(repo, base)
    try:
        merge_base = git(repo, "merge-base", base_sha, head_sha).strip()
    except ReviewError:
        raise ReviewError("%s and %s share no history" % (base, head))
    top = repo_top(repo)

    try:
        files = changed_files(repo, merge_base, head_sha)
        for f in files:  # validate every path before anything is read or written
            safe_target(plan_dir, "before/" + f["old"])
            safe_target(plan_dir, "after/" + f["path"])
        check_aliases(files)
        outputs = {}  # plan-folder-relative path -> bytes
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
        log = git(repo, "log", "--no-color", "--no-show-signature", "--encoding=UTF-8",
                  "--format=%H%x00%s", "%s..%s" % (merge_base, head_sha))
    except GitError as exc:
        raise ReviewError("%s\nIf %s is a partial clone, an object this review needs is missing from "
                          "the partial clone. Nothing is fetched, so fetch it first (for example "
                          "git -C %s fetch origin %s) and run again." % (exc, repo, repo, head))
    commits = [tuple(l.split("\0", 1)) for l in log.split("\n") if "\0" in l]  # LF only: %s has none

    review = {"repo": top, "base": base, "baseSha": base_sha, "head": head,
              "headSha": head_sha, "mergeBase": merge_base, "pr": pr}
    added = sum(f["added"] or 0 for f in files)
    removed = sum(f["removed"] or 0 for f in files)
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
    plan = {"id": plan_id, "kind": "review", "title": "Review: %s" % label(head),
            "tagline": "%d file%s changed, +%d −%d, %s against %s." % (
                len(files), "" if len(files) == 1 else "s", added, removed, label(head), label(base)),
            "branch": label(head), "review": review, "generatedAt": _now(),
            "docs": ["summary.md"] + entries, "decisions": []}
    outputs["summary.md"] = summary_md(review, files, commits).encode("utf-8")

    os.makedirs(plans, exist_ok=True)
    try:
        os.mkdir(plan_dir)  # fails if anything is there now, even an empty folder
    except FileExistsError:
        raise refuse_existing(plan_dir)
    try:
        for rel in sorted(outputs):
            path = os.path.join(plan_dir, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            write_new(path, outputs[rel])
        # plan.json last: until it is in place the hub ignores the folder
        tmp = os.path.join(plan_dir, "plan.json.tmp")
        write_new(tmp, (json.dumps(plan, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
        publish(tmp, os.path.join(plan_dir, "plan.json"))
    except OSError as exc:
        raise ReviewError("%s\nThe run stopped part way and left %s without a plan.json, so the hub "
                          "ignores it. Use a new --id, or move the folder aside." % (exc, plan_dir))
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
