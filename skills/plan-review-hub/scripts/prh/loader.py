"""What the hub shows: plans (generic and OpenSpec), nested hubs, findings audits
and research docs, read from disk on every call (the version poll's folder lookup,
plan_dir, aside)."""
import hashlib
import json
import os
import re
import stat
import sys

from .config import CFG, REPO, _abs, read_text
from .markdown import md_file_to_html
from .state import state_dir


# ─── plan loading ──────────────────────────────────────────────────────────────

def _infer_title_tagline(text):
    """Extract title from first # heading and tagline from first plain paragraph."""
    title, tagline = "", ""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"^#\s+(.+)$", line.strip())
        if m:
            title = m.group(1).strip()
            for rest in lines[i+1:]:
                rest = rest.strip()
                if rest and not rest.startswith("#"):
                    tagline = rest
                    break
            break
    return title or "Untitled plan", tagline


# ─── nested hubs ───────────────────────────────────────────────────────────────
# A plan entry is a SUB-HUB when its directory itself contains a `plans/` subtree:
#
#   plans/<leaf>/plan.json            -> leaf plan   (flat mode, unchanged)
#   plans/<sub>/plans/<leaf>/...      -> sub-hub containing its own plans
#   plans/<sub>/plan.json             -> optional metadata (title/tagline) for the sub-hub
#
# A sub-hub is routed and keyed by its directory name (an `id` in its plan.json is
# ignored) and never takes part in leaf lookups, so it cannot shadow a leaf plan.
# This recurses to arbitrary depth. A hub level is addressed by its tuple of
# directory segments: () is the root hub, ("a","b") is plans/a/plans/b/plans.
# Routing: /hub/<a>/<b> for a nested index, /hub/<a>/<b>/plan/<leaf> for a leaf.
# `plan` is reserved by that routing: a sub-hub directory named `plan` is skipped.
# Hub and plan directories that resolve (via symlinks) outside plansDir are too.
# State keys: root-level keys stay bare ids (backward compatible with existing
# state files); nested keys are "a/b/leaf", stored under _state_name(key).

_SEG_RE = re.compile(r"[A-Za-z0-9._-]+")


def hub_plans_dir(segments):
    """Directory holding the plans for a hub level."""
    d = _abs(CFG["plansDir"])
    for seg in segments:
        d = os.path.join(d, seg, "plans")
    return d


def _within(root, real):
    return os.path.commonpath([root, real]) == root


def _within_plans_dir(path):
    """True when path, with symlinks resolved, is still under plansDir."""
    return _within(os.path.realpath(_abs(CFG["plansDir"])), os.path.realpath(path))


def _stat(path, follow=True):
    try:
        return os.stat(path) if follow else os.lstat(path)
    except (OSError, ValueError):  # what os.path.isfile and isdir take for "no"
        return None


def _entries(plans_dir, warn=True):
    """(name, folder, is_hub, plan.json's file_version or None) for each plan or
    sub-hub folder a level lists, in name order, warning about each one it skips.
    Only symlinks are resolved: an entry that is not one is inside plansDir when
    its level is, so an entry costs three stats rather than an lstat per path
    component of each of its paths."""
    if not os.path.isdir(plans_dir):
        return
    root = os.path.realpath(_abs(CFG["plansDir"]))
    inside = _within(root, os.path.realpath(plans_dir))
    with os.scandir(plans_dir) as it:
        entries = sorted(it, key=lambda e: e.name)
    for entry in entries:
        try:
            if not entry.is_dir():  # a symlink followed, as os.path.isdir does
                continue
            link = entry.is_symlink()
        except OSError:  # os.path.isdir's "no"
            continue
        name, pdir = entry.name, entry.path
        sub = os.path.join(pdir, "plans")
        st = _stat(sub, follow=False)
        sub_link = bool(st) and stat.S_ISLNK(st.st_mode)
        if sub_link:
            st = _stat(sub)
        is_hub = bool(st) and stat.S_ISDIR(st.st_mode)
        st = _stat(os.path.join(pdir, "plan.json"))
        json_version = file_version(st) if st and stat.S_ISREG(st.st_mode) else None
        if not json_version and not is_hub:
            continue
        here = _within(root, os.path.realpath(pdir)) if link else inside
        if here and is_hub and sub_link:
            here = _within(root, os.path.realpath(sub))
        if is_hub and name == "plan":
            reason = "'plan' is a reserved sub-hub name"
        elif not here:
            reason = "resolves outside the plans directory"
        else:
            yield name, pdir, is_hub, json_version
            continue
        if warn:
            print(f"  [warning] skipping {pdir}: {reason}", file=sys.stderr)


def resolve_hub(raw):
    """'a/b' -> ('a','b') for an addressable nested hub, else None. The one check
    shared by GET routing and /submit: canonical safe segments (no empty, dot or
    reserved ones), spelled exactly as on disk (so a case-insensitive filesystem
    cannot fork state), and every level is a directory under plansDir."""
    segs = tuple(str(raw).split("/"))
    if any(s in (".", "..", "plan") or not _SEG_RE.fullmatch(s) for s in segs):
        return None
    for i in range(1, len(segs) + 1):
        parent = hub_plans_dir(segs[:i - 1])
        if not (os.path.isdir(parent) and segs[i - 1] in os.listdir(parent)):
            return None
        plans_dir = hub_plans_dir(segs[:i])
        if not (os.path.isdir(plans_dir) and _within_plans_dir(os.path.dirname(plans_dir))
                and _within_plans_dir(plans_dir)):
            return None
    return segs


def scoped_key(segments, pid):
    """Annotation/feedback key for a plan. Root-level -> bare id (unchanged)."""
    return "/".join(tuple(segments) + (pid,)) if segments else pid


def hub_url(segments):
    return "/" if not segments else "/hub/" + "/".join(segments)


def plan_url(segments, pid):
    return f"/plan/{pid}" if not segments else "/hub/" + "/".join(segments) + f"/plan/{pid}"


def hub_title(segments):
    """Display title for a hub level: the sub-hub's plan.json title, else its dir name."""
    if not segments:
        return CFG.get("title") or "Plan Review Hub"
    pdir = os.path.dirname(hub_plans_dir(segments))  # strip trailing /plans
    pjson = os.path.join(pdir, "plan.json")
    if os.path.isfile(pjson):
        try:
            t = (json.loads(read_text(pjson)) or {}).get("title")
            if t:
                return t
        except Exception:
            pass
    return segments[-1].replace("-", " ").title()


def leaf_plans(plans):
    """{id: plan} of a level's reviewable plans, leaving out its sub-hubs."""
    return {p["id"]: p for p in plans if not p.get("_is_hub")}


def load_plans(segments=()):
    """Return ordered list of plan dicts for a hub level.

    segments=() is the root hub and preserves the original source/auto behaviour.
    Nested levels are always generic-style (<plansDir>/<seg>/plans/<id>/)."""
    if segments:
        return _load_generic(hub_plans_dir(segments))

    source = CFG["source"]
    plans_dir = _abs(CFG["plansDir"])
    openspec_dir = os.path.join(REPO, "openspec", "changes")

    if source == "generic":
        return _load_generic(plans_dir)
    if source == "openspec":
        return _load_openspec(openspec_dir)
    # auto
    generic = _load_generic(plans_dir)
    if generic:
        return generic
    if os.path.isdir(openspec_dir):
        return _load_openspec(openspec_dir)
    return []


def _load_generic(plans_dir):
    """Load plans from <plansDir>/<id>/plan.json subdirectories.

    A subdirectory that contains its own plans/ subtree is loaded as a SUB-HUB
    (marked _is_hub) even when it has no plan.json; plan.json remains optional
    metadata for it. Leaf loading is unchanged."""
    plans = []
    for name, pdir, is_hub, json_version in _entries(plans_dir):
        pjson = os.path.join(pdir, "plan.json")
        p = {}
        if json_version:
            try:
                p = json.loads(read_text(pjson))
            except Exception:
                # a leaf with unreadable plan.json is skipped (as before); a sub-hub
                # still renders using defaults so the level stays navigable
                if not is_hub:
                    continue
                p = {}
        if is_hub:
            p["id"] = name
        for k, v in (("id", name), ("num", f"{len(plans)+1:02d}"), ("title", name.replace("-", " ").title()),
                     ("tagline", ""), ("branch", ""), ("effort", ""), ("risk", ""), ("headline", ""),
                     ("docs", []), ("decisions", [])):
            p.setdefault(k, v)
        p["_dir"] = pdir
        p["_is_hub"] = is_hub
        if is_hub:
            p["_child_count"] = _count_children(pdir)
        plans.append(p)
    return plans


def _count_children(pdir):
    """How many plan entries a sub-hub directly contains (for the index subtitle)."""
    return sum(1 for _ in _entries(os.path.join(pdir, "plans")))


def _load_openspec(changes_dir):
    """Load plans from openspec/changes/<id>/ directories."""
    if not os.path.isdir(changes_dir):
        return []
    plans = []
    for name in sorted(os.listdir(changes_dir)):
        cdir = os.path.join(changes_dir, name)
        if not os.path.isdir(cdir):
            continue
        # optional plan.json inside the change dir
        pjson_path = os.path.join(cdir, "plan.json")
        p = {}
        if os.path.isfile(pjson_path):
            try:
                p = json.loads(read_text(pjson_path))
            except Exception:
                p = {}
        # infer title/tagline from proposal.md if not set
        proposal_path = os.path.join(cdir, "proposal.md")
        if "title" not in p or "tagline" not in p:
            proposal_text = ""
            if os.path.isfile(proposal_path):
                proposal_text = read_text(proposal_path)
            inf_title, inf_tagline = _infer_title_tagline(proposal_text)
            p.setdefault("title", inf_title)
            p.setdefault("tagline", inf_tagline)
        for k, v in (("id", name), ("num", f"{len(plans)+1:02d}"), ("branch", ""), ("effort", ""),
                     ("risk", ""), ("headline", ""), ("decisions", [])):
            p.setdefault(k, v)
        # docs: use all md files that exist in the change dir
        if "docs" not in p:
            candidate_docs = ["proposal.md", "design.md", "tasks.md"]
            p["docs"] = [d for d in candidate_docs if os.path.isfile(os.path.join(cdir, d))]
        p["_dir"] = cdir
        plans.append(p)
    return plans


def find_plan(key):
    """The leaf plan a key ('leaf' or 'sub/leaf') names, or None."""
    hub_raw, sep, leaf = key.rpartition("/")
    segs = resolve_hub(hub_raw) if sep else ()
    if segs is None:
        return None
    return leaf_plans(load_plans(segs)).get(leaf)


_leaf_dirs = {}  # a level's plans folder -> (its stamp, {leaf id: plan folder})


def plan_dir(key):
    """find_plan(key)'s folder, for the version poll that every open plan sends every
    few seconds. Like plan_version, it goes by file versions: a level's plan.json
    files are read again only when the folder list or one of them changes, so a
    poll costs stats rather than reading every plan.json."""
    hub_raw, sep, leaf = key.rpartition("/")
    segs = resolve_hub(hub_raw) if sep else ()
    if segs is None:
        return None
    level = hub_plans_dir(segs)
    stamp = (CFG["source"], tuple((name, hub, version) for name, _, hub, version in _entries(level, warn=False)))
    known = _leaf_dirs.get(level)
    if known and known[0] == stamp:
        return known[1].get(leaf)
    plans = _load_generic(level) if segs or CFG["source"] != "openspec" else []
    if not plans and not segs and CFG["source"] != "generic":  # the root's OpenSpec plans
        return (find_plan(key) or {}).get("_dir")
    dirs = {pid: p["_dir"] for pid, p in leaf_plans(plans).items()}
    _leaf_dirs[level] = (stamp, dirs)
    return dirs.get(leaf)


def file_version(st):
    """What tells one version of a file from the next without reading it: a file
    replaced with text of the same size and its old mtime has a new inode, and one
    rewritten in place and given its old mtime back has a new ctime (not on Windows,
    where ctime is when the file was made)."""
    return st.st_mtime_ns, st.st_size, st.st_ino, st.st_ctime_ns


def plan_version(plan_dir):
    """Short hash of the names and file versions in a plan folder (dot files aside),
    so an open page can tell that the plan changed without rendering it."""
    seen = []
    for root, dirs, files in os.walk(plan_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(files):
            if name.startswith("."):
                continue
            path = os.path.join(root, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            seen.append(f"{os.path.relpath(path, plan_dir)} {file_version(st)}")
    return hashlib.sha1("\n".join(seen).encode("utf-8", "surrogateescape")).hexdigest()[:12]


def plan_doc_html(plan, filename):
    """A plan document rendered, or None if it is missing or empty, or the
    entry is not a file name (a review plan's before/after entry, which only
    a review-mode page can show)."""
    pdir = plan.get("_dir", "")
    if not isinstance(filename, str):
        return None
    path = os.path.join(pdir, filename)
    if not pdir or not os.path.isfile(path) or not os.path.getsize(path):
        return None
    return md_file_to_html(path)


# ─── audit loading ─────────────────────────────────────────────────────────────
# A "findings audit" renders cross-file code findings (the same bug/anti-pattern
# repeated across many files) as before/after diffs with a per-finding status.
# Audits are standalone artefacts; an audit may optionally name a planId to link
# it to a plan. They are loaded from <auditsDir> (default <stateDir>/audits).

def audits_dir():
    if CFG.get("auditsDir"):
        return _abs(CFG["auditsDir"])
    return os.path.join(state_dir(), "audits")


def _normalise_audit(a, fallback_id):
    a.setdefault("id", fallback_id)
    for k, v in (("title", a["id"].replace("-", " ").title()), ("planId", None), ("pattern", {}),
                 ("why", ""), ("summary", ""), ("findings", [])):
        a.setdefault(k, v)
    return a


def load_audits():
    """Return ordered list of audit dicts from the audits directory."""
    d = audits_dir()
    if not os.path.isdir(d):
        return []
    audits = []
    for name in sorted(os.listdir(d)):
        if not name.endswith(".json"):
            continue
        path = os.path.join(d, name)
        try:
            a = json.loads(read_text(path))
        except Exception:
            continue
        if not isinstance(a, dict):
            continue
        audits.append(_normalise_audit(a, name[:-len(".json")]))
    return audits


def audit_counts(audit):
    """Return (fixed, bug, fine, total) counts derived from findings."""
    statuses = [f.get("status", "bug") for f in audit.get("findings", [])]
    fixed, fine = statuses.count("fixed"), statuses.count("fine")
    return fixed, len(statuses) - fixed - fine, fine, len(statuses)


# ─── research docs ─────────────────────────────────────────────────────────────
# Markdown files in <plans_parent>/research/ (or <stateDir>/research/) are served
# as styled reference pages at /docs/<id> and linked from the hub index.

def research_dir():
    candidate = os.path.join(os.path.dirname((_abs(CFG["plansDir"]).rstrip(os.sep) or os.sep)), "research")
    if os.path.isdir(candidate):
        return candidate
    return os.path.join(state_dir(), "research")


def load_research_docs():
    d = research_dir()
    if not os.path.isdir(d):
        return []
    docs = []
    for fname in sorted(os.listdir(d)):
        if not fname.endswith(".md"):
            continue
        fpath = os.path.join(d, fname)
        try:
            text = read_text(fpath, "utf-8")
        except Exception:
            continue
        doc_id = fname[:-3]
        title, tagline = _infer_title_tagline(text)
        docs.append({"id": doc_id, "title": title, "tagline": tagline, "path": fpath})
    return docs
