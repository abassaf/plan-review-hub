"""What the hub shows: plans (generic and OpenSpec), nested hubs, findings audits
and research docs, read from disk on every call."""
import contextlib
import errno
import functools
import hashlib
import json
import os
import re
import stat
import sys

from .config import CFG, REPO, _abs, read_text
from .markdown import _within, hub_assets_root, md_file_to_html
from .mockups import HUB_ASSET_TYPES, shown_mock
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


# the plan.json fields the pages read as text
_TEXT_FIELDS = ("id", "num", "title", "tagline", "branch", "effort", "risk", "headline")


def _metadata(p, is_hub=False):
    """A parsed plan.json without its null text fields, which count as left out, and
    without a sub-hub's id, which is ignored. ValueError when it is not an object, or
    a text field holds anything else: the caller treats that as unreadable."""
    if not isinstance(p, dict):
        raise ValueError("plan.json is not an object")
    p = {k: v for k, v in p.items()
         if k not in _TEXT_FIELDS or v is not None and not (is_hub and k == "id")}
    if not all(isinstance(p.get(k, ""), str) for k in _TEXT_FIELDS):
        raise ValueError("a text field of plan.json is not a string")
    return p


def _open_regular(path, flags):
    """An opener for a resolved path that gives only a regular file: whatever has taken
    its place since it was checked is not waited for, followed or read."""
    fd = os.open(path, flags | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(errno.EINVAL, "not a regular file", path)
    return fd


def _read_plan_json(pdir, is_hub=False):
    """pdir's plan.json, wherever it links, as the plans are loaded and the version poll
    reads it: checked (_metadata), or {} when there is no such file. Raises when it
    cannot be read or is not valid."""
    path = os.path.join(pdir, "plan.json")
    if not os.path.isfile(path):
        return {}
    if os.path.islink(path):  # O_NOFOLLOW would refuse it; resolving every path is slow
        path = os.path.realpath(path)
    return _metadata(json.loads(read_text(path, opener=_open_regular)), is_hub)


def hub_plans_dir(segments):
    """Directory holding the plans for a hub level."""
    d = _abs(CFG["plansDir"])
    for seg in segments:
        d = os.path.join(d, seg, "plans")
    return d


def _within_plans_dir(path):
    """True when path, with symlinks resolved, is still under plansDir."""
    return _within(os.path.realpath(_abs(CFG["plansDir"])), os.path.realpath(path))


def _entries(plans_dir):
    """(name, folder, is_hub) for each plan or sub-hub folder a level lists, in name
    order, warning about each one it skips."""
    if not os.path.isdir(plans_dir):
        return
    root = os.path.realpath(_abs(CFG["plansDir"]))
    with os.scandir(plans_dir) as it:
        entries = sorted(it, key=lambda e: e.name)
    for entry in entries:
        try:
            if not entry.is_dir():  # a symlink followed, as os.path.isdir does
                continue
        except OSError:  # os.path.isdir's "no"
            continue
        name, pdir = entry.name, entry.path
        sub = os.path.join(pdir, "plans")
        is_hub = os.path.isdir(sub)
        if not is_hub and not os.path.isfile(os.path.join(pdir, "plan.json")):
            continue
        # Every folder is resolved, whatever it is: a Windows junction is no
        # symlink to is_symlink, but realpath follows it.
        if is_hub and name == "plan":
            reason = "'plan' is a reserved sub-hub name"
        elif not _within(root, os.path.realpath(pdir)) or (is_hub and not _within(root, os.path.realpath(sub))):
            reason = "resolves outside the plans directory"
        else:
            yield name, pdir, is_hub
            continue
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
            t = _metadata(json.loads(read_text(pjson)), is_hub=True).get("title")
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
    for name, pdir, is_hub in _entries(plans_dir):
        try:
            p = _read_plan_json(pdir, is_hub)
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


_OPENSPEC_DOCS = ("proposal.md", "design.md", "tasks.md")  # shown when plan.json names none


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
        try:
            p = _read_plan_json(cdir)
        except Exception:
            p = {}
        # infer title/tagline from proposal.md if not set
        proposal_path = os.path.join(cdir, "proposal.md")
        if "title" not in p or "tagline" not in p:
            proposal_text = ""
            if os.path.isfile(proposal_path) and _doc_in_plan(cdir, proposal_path):
                proposal_text = read_text(proposal_path)
            inf_title, inf_tagline = _infer_title_tagline(proposal_text)
            p.setdefault("title", inf_title)
            p.setdefault("tagline", inf_tagline)
        for k, v in (("id", name), ("num", f"{len(plans)+1:02d}"), ("branch", ""), ("effort", ""),
                     ("risk", ""), ("headline", ""), ("decisions", [])):
            p.setdefault(k, v)
        # docs: use all md files that exist in the change dir
        if "docs" not in p:
            p["docs"] = [d for d in _OPENSPEC_DOCS if os.path.isfile(os.path.join(cdir, d))]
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


_parsed = functools.lru_cache(maxsize=256)(json.loads)  # by text, 16 KiB of UTF-8 at most; read-only results


def plan_dir(key):
    """find_plan(key)'s folder, for the version poll that every open plan sends every
    few seconds. It reads the level's plan.json files as find_plan does, but parses
    only text it has not seen before and builds no plans."""
    hub_raw, sep, leaf = key.rpartition("/")
    segs = resolve_hub(hub_raw) if sep else ()
    if segs is None:
        return None
    if segs or CFG["source"] != "openspec":
        dirs, listed = {}, False
        for name, pdir, is_hub in _entries(hub_plans_dir(segs)):
            if not is_hub:
                try:
                    text = read_text(os.path.join(pdir, "plan.json"))
                    p = _metadata(_parsed(text) if len(text.encode("utf-8")) <= 16384 else json.loads(text))
                except Exception:  # skipped, as _load_generic skips it
                    continue
                dirs[p.get("id", name)] = pdir  # the last of an id wins, as in leaf_plans
            listed = True
        if listed or segs or CFG["source"] == "generic":
            return dirs.get(leaf)
    return (find_plan(key) or {}).get("_dir")  # the root's OpenSpec plans


def file_version(st):
    """What tells one version of a file from the next without reading it: a file
    replaced with text of the same size and its old mtime has a new inode, and one
    rewritten in place and given its old mtime back has a new ctime (not on Windows,
    where ctime is when the file was made)."""
    return st.st_mtime_ns, st.st_size, st.st_ino, st.st_ctime_ns


def _shown_files(pdir, folder, key):
    """(label, stat) of the documents and mockups plan.json names for the plan's page,
    in whatever hidden or linked folder. A name no file can have, a file outside the
    plan folder, and anything but a regular file is left out."""
    def found(name):
        try:
            real = os.path.realpath(os.path.join(pdir, name))
            if not _within(folder, real):
                return None
            st = os.lstat(real)
        except (OSError, ValueError):  # missing, or a name with "\0" or a lone surrogate
            return None
        return st if stat.S_ISREG(st.st_mode) else None

    def listed(value):
        return value if isinstance(value, list) else []

    try:
        meta = _read_plan_json(pdir)
    except Exception:  # the page takes defaults too, or is not shown
        meta = {}
    openspec = os.path.dirname(pdir) == os.path.join(REPO, "openspec", "changes")
    docs = meta.get("docs", list(_OPENSPEC_DOCS) if openspec else [])
    for name in listed(docs):
        st = found(name) if isinstance(name, str) else None
        if st:
            yield "doc " + name, st
    mocks = [m.get("file") if isinstance(m, dict) else m for m in listed(meta.get("mockups"))]
    mocks += [o.get("preview") for d in listed(meta.get("decisions")) if isinstance(d, dict)
              for o in listed(d.get("options")) if isinstance(o, dict)]
    for rel in mocks:
        full = shown_mock(pdir, key, rel) if isinstance(rel, str) else None
        if full:
            with contextlib.suppress(OSError):
                yield "mock " + rel, os.stat(full)


HUB_ASSETS_MAX = 2000  # entries of the hub assets folder the version poll looks at


def _hub_asset_versions():
    """(label, stat) of each file /hub-assets/ can serve, whether or not a page shows
    it: whatever form a URL takes, its file is one of these, so no document has to be
    read for URLs. A link to a folder inside counts as itself, since it says which of
    them a URL through it serves. The walk stops after HUB_ASSETS_MAX files and folder
    links, in name order, folder by folder."""
    root = hub_assets_root()
    if not root:
        return
    left = HUB_ASSETS_MAX
    for folder, dirs, files in os.walk(root):
        # os.walk goes into a Windows junction, wherever it leads
        dirs[:] = sorted(d for d in dirs if _within(root, os.path.realpath(os.path.join(folder, d))))
        for name in sorted(files + [d for d in dirs if os.path.islink(os.path.join(folder, d))]):
            if not left:
                return
            left -= 1
            path = real = os.path.join(folder, name)
            try:
                st = os.lstat(path)
                if stat.S_ISLNK(st.st_mode):
                    real = os.path.realpath(path)
                    if not _within(root, real):
                        continue
                    target = os.stat(real)
                    if not stat.S_ISDIR(target.st_mode):
                        st = target
            except OSError:
                continue
            servable = stat.S_ISREG(st.st_mode) and os.path.splitext(real)[1].lower() in HUB_ASSET_TYPES
            if servable or stat.S_ISLNK(st.st_mode):
                yield "asset " + path[len(root) + 1:], st


def plan_version(plan_dir, key):
    """Short hash of the names and file versions in a plan folder (dot files aside), of
    the documents and mockups its page shows (_shown_files, under the plan's key) and
    of the hub assets, so an open page can tell that something changed without being
    rendered. No link is followed to a file the page cannot show, and a folder that
    resolves outside the directory it is listed from counts for nothing."""
    seen = []
    folder, listing = os.path.realpath(plan_dir), os.path.realpath(_listing(plan_dir))
    if _within(listing, folder):
        for root, dirs, files in os.walk(plan_dir):
            # os.walk goes into a Windows junction, wherever it leads
            dirs[:] = sorted(d for d in dirs if not d.startswith(".")
                             and _within(folder, os.path.realpath(os.path.join(root, d))))
            for name in sorted(files):
                if name.startswith("."):
                    continue
                path = os.path.join(root, name)
                rel = os.path.relpath(path, plan_dir)
                try:
                    st = os.lstat(path)
                    if stat.S_ISLNK(st.st_mode):
                        # its target counts only where the page can show it (plan.json is
                        # read from anywhere in the listing); otherwise just the link
                        target = os.path.realpath(path)
                        if _within(listing if rel == "plan.json" else folder, target):
                            st = os.stat(target)
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode):  # no FIFO, socket or device
                    seen.append(f"{rel} {file_version(st)}")
        for found in (_shown_files(plan_dir, folder, key), _hub_asset_versions()):
            seen += [f"{label} {file_version(st)}" for label, st in found]
    return hashlib.sha1("\n".join(seen).encode("utf-8", "surrogatepass")).hexdigest()[:12]


def _listing(pdir):
    """The directory a plan folder is listed from: plansDir, or OpenSpec's changes."""
    changes = os.path.join(REPO, "openspec", "changes")
    return changes if os.path.dirname(pdir) == changes else _abs(CFG["plansDir"])


def _doc_in_plan(pdir, path):
    """True when a plan's document, links resolved, is inside its plan folder, and
    that folder inside the directory the plan is listed from, as for mockups."""
    folder = os.path.realpath(pdir)
    return _within(os.path.realpath(_listing(pdir)), folder) and _within(folder, os.path.realpath(path))


def plan_doc_html(plan, filename):
    """A plan document rendered, or None if it is missing or empty, or resolves
    outside its plan folder, or the entry is not a file name (a review plan's
    before/after entry, which only a review-mode page can show)."""
    pdir = plan.get("_dir", "")
    if not isinstance(filename, str):
        return None
    path = os.path.join(pdir, filename)
    if not pdir or not os.path.isfile(path) or not os.path.getsize(path) or not _doc_in_plan(pdir, path):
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
    root = os.path.realpath(d)
    for name in sorted(os.listdir(d)):
        if not name.endswith(".json"):
            continue
        path = os.path.join(d, name)
        if not _within(root, os.path.realpath(path)):  # linked in from outside: not listed
            continue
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
    root = os.path.realpath(d)
    for fname in sorted(os.listdir(d)):
        if not fname.endswith(".md"):
            continue
        fpath = os.path.join(d, fname)
        if not _within(root, os.path.realpath(fpath)):  # linked in from outside: not listed
            continue
        try:
            text = read_text(fpath, "utf-8")
        except Exception:
            continue
        doc_id = fname[:-3]
        title, tagline = _infer_title_tagline(text)
        docs.append({"id": doc_id, "title": title, "tagline": tagline, "path": fpath})
    return docs
