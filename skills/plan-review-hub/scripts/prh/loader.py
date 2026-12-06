"""What the hub shows: plans (generic and OpenSpec), nested hubs, findings audits
and research docs, read from disk on every call."""
import hashlib
import json
import os
import re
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


def is_sub_hub_dir(pdir):
    """True when this plan directory is itself a hub (contains a plans/ subtree)."""
    return os.path.isdir(os.path.join(pdir, "plans"))


def hub_plans_dir(segments):
    """Directory holding the plans for a hub level."""
    d = _abs(CFG["plansDir"])
    for seg in segments:
        d = os.path.join(d, seg, "plans")
    return d


def _within_plans_dir(path):
    """True when path, with symlinks resolved, is still under plansDir."""
    root = os.path.realpath(_abs(CFG["plansDir"]))
    return os.path.commonpath([root, os.path.realpath(path)]) == root


def _is_listable(pdir, is_hub):
    """Discovery filter for one plan or sub-hub directory; warns when skipping."""
    if is_hub and os.path.basename(pdir) == "plan":
        reason = "'plan' is a reserved sub-hub name"
    elif not _within_plans_dir(pdir) or (is_hub and not _within_plans_dir(os.path.join(pdir, "plans"))):
        reason = "resolves outside the plans directory"
    else:
        return True
    print(f"  [warning] skipping {pdir}: {reason}", file=sys.stderr)
    return False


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


def is_sub_hub_name(plans, name):
    """True when this level has a sub-hub in the directory called name."""
    return any(p.get("_is_hub") and p["id"] == name for p in plans)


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
    if not os.path.isdir(plans_dir):
        return []
    plans = []
    for name in sorted(os.listdir(plans_dir)):
        pdir = os.path.join(plans_dir, name)
        if not os.path.isdir(pdir):
            continue
        pjson = os.path.join(pdir, "plan.json")
        is_hub = is_sub_hub_dir(pdir)
        has_json = os.path.isfile(pjson)
        if not has_json and not is_hub:
            continue
        if not _is_listable(pdir, is_hub):
            continue
        p = {}
        if has_json:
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
        p.setdefault("id", name)
        p.setdefault("num", f"{len(plans)+1:02d}")
        p.setdefault("title", name.replace("-", " ").title())
        p.setdefault("tagline", "")
        p.setdefault("branch", "")
        p.setdefault("effort", "")
        p.setdefault("risk", "")
        p.setdefault("headline", "")
        p.setdefault("docs", [])
        p.setdefault("decisions", [])
        p["_dir"] = pdir
        p["_is_hub"] = is_hub
        if is_hub:
            p["_child_count"] = _count_children(pdir)
        plans.append(p)
    return plans


def _count_children(pdir):
    """How many plan entries a sub-hub directly contains (for the index subtitle)."""
    sub = os.path.join(pdir, "plans")
    if not os.path.isdir(sub):
        return 0
    n = 0
    for name in sorted(os.listdir(sub)):
        d = os.path.join(sub, name)
        is_hub = is_sub_hub_dir(d)
        if os.path.isdir(d) and (os.path.isfile(os.path.join(d, "plan.json")) or is_hub) and _is_listable(d, is_hub):
            n += 1
    return n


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
        p.setdefault("id", name)
        p.setdefault("num", f"{len(plans)+1:02d}")
        p.setdefault("branch", "")
        p.setdefault("effort", "")
        p.setdefault("risk", "")
        p.setdefault("headline", "")
        p.setdefault("decisions", [])
        # docs: use all md files that exist in the change dir
        if "docs" not in p:
            candidate_docs = ["proposal.md", "design.md", "tasks.md"]
            p["docs"] = [d for d in candidate_docs if os.path.isfile(os.path.join(cdir, d))]
        p["_dir"] = cdir
        plans.append(p)
    return plans


def find_plan(key, root_plans):
    """The leaf plan a key ('leaf' or 'sub/leaf') names, or None."""
    hub_raw, sep, leaf = key.rpartition("/")
    segs = resolve_hub(hub_raw) if sep else ()
    if segs is None:
        return None
    return leaf_plans(load_plans(segs) if segs else root_plans).get(leaf)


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
    a.setdefault("title", a["id"].replace("-", " ").title())
    a.setdefault("planId", None)
    a.setdefault("pattern", {})
    a.setdefault("why", "")
    a.setdefault("summary", "")
    a.setdefault("findings", [])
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


def get_audit(audit_id):
    for a in load_audits():
        if a["id"] == audit_id:
            return a
    return None


def audit_counts(audit):
    """Return (fixed, bug, fine, total) counts derived from findings."""
    fixed = bug = fine = 0
    for f in audit.get("findings", []):
        st = f.get("status", "bug")
        if st == "fixed":
            fixed += 1
        elif st == "fine":
            fine += 1
        else:
            bug += 1
    return fixed, bug, fine, len(audit.get("findings", []))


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
            text = open(fpath, encoding="utf-8").read()
        except Exception:
            continue
        doc_id = fname[:-3]
        title, tagline = _infer_title_tagline(text)
        docs.append({"id": doc_id, "title": title, "tagline": tagline, "path": fpath})
    return docs


def get_research_doc(doc_id):
    for d in load_research_docs():
        if d["id"] == doc_id:
            return d
    return None
