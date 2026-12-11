"""What the hub shows: plans (generic and OpenSpec), nested hubs, findings audits
and research docs, read from disk on every call."""
import functools
import hashlib
import json
import os
import re
import stat
import sys
import urllib.parse

from .config import CFG, REPO, _abs, read_text
from .hub_assets import hub_asset_versions
from .markdown import _within, md_file_to_html
from .mockups import mock_url, resolve_mock_path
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


# Container fields: one of the wrong type counts as left out, as null does, and an
# item of the wrong type in a list is skipped on its own, so one bad entry hides
# nothing else. An object's own text fields follow plan.json's rule one level down:
# null counts as left out, and any other non-string, or a required field missing,
# makes the object itself wrong-shaped.

def _list_of(item):
    """A cleaner for a list: its items that item() keeps, or None when it is no list."""
    return lambda value: [x for x in map(item, value) if x is not None] if isinstance(value, list) else None


def _shape(text=(), required=(), fields=()):
    """A cleaner for one kind of object: the object, without its null text fields and
    with each container field run through its cleaner (fields: (name, cleaner) pairs)
    and left out when that gives None, or None when the object is wrong-shaped."""
    def clean(value):
        if not isinstance(value, dict):
            return None
        value = {k: v for k, v in value.items() if not (k in text and v is None)}
        if not all(k in value for k in required) or not all(isinstance(value.get(k, ""), str) for k in text):
            return None
        for name, cleaner in fields:
            if name in value:
                kept = cleaner(value[name])
                if kept is None:
                    del value[name]
                else:
                    value[name] = kept
        return value
    return clean


def _text_or(cleaner):
    """A cleaner for an item that may be a string, or an object cleaner() keeps."""
    return lambda v: v if isinstance(v, str) else cleaner(v)


_option = _shape(text=("v", "value", "label", "preview"), required=("label",))
_decision = _shape(text=("id", "q", "question", "help", "notePlaceholder"), required=("id",),
                   fields=(("options", _list_of(_option)),))
# a review plan's before/after entry is an object, which only a review page reads
_plan_containers = _shape(fields=(
    ("docs", _list_of(_text_or(lambda v: v if isinstance(v, dict) else None))),
    ("mockups", _list_of(_text_or(_shape(text=("file", "title", "caption"))))),
    ("decisions", _list_of(_decision))))

_diff_lines = _list_of(_text_or(_shape(text=("text", "kind"))))
_finding_fields = _shape(text=("file", "explanation", "verdict", "ref"),
                         fields=(("before", _diff_lines), ("after", _diff_lines)))


def _finding(value):
    """A finding _finding_fields keeps. Its status shows as written, whatever it is,
    but one that is a list or an object, which picks no section, skips it."""
    value = _finding_fields(value)
    return None if value is None or isinstance(value.get("status"), (list, dict)) else value

# an audit's own text fields are as a plan's: one that is not a string leaves it unlisted
_audit = _shape(text=("id", "title", "planId", "why", "summary"),
                fields=(("findings", _list_of(_finding)), ("pattern", _shape(text=("buggy", "correct")))))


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
        pjson = os.path.join(pdir, "plan.json")
        p = {}
        if os.path.isfile(pjson):
            try:
                p = _plan_containers(_metadata(json.loads(read_text(pjson)), is_hub))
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
                p = _plan_containers(_metadata(json.loads(read_text(pjson_path))))
            except Exception:
                p = {}
        # infer title/tagline from proposal.md if not set
        proposal_path = os.path.join(cdir, "proposal.md")
        if "title" not in p or "tagline" not in p:
            p["_infer_from_proposal"] = True
            proposal_text = ""
            if os.path.isfile(proposal_path) and _doc_in_plan(cdir, proposal_path):
                try:
                    proposal_text = read_text(proposal_path)
                except (OSError, UnicodeDecodeError):  # gone or no longer a regular file, or undecodable
                    pass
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


_parsed = functools.lru_cache(maxsize=256)(json.loads)  # by text, 16 KiB of UTF-8 at most; read-only results


def plan_dir(key):
    """find_plan(key)'s folder."""
    return (plan_for_version(key) or {}).get("_dir")


def plan_for_version(key):
    """Find just the polled plan, using the same metadata checks as find_plan."""
    hub_raw, sep, leaf = key.rpartition("/")
    segs = resolve_hub(hub_raw) if sep else ()
    if segs is None:
        return None
    if segs or CFG["source"] != "openspec":
        plan, listed = None, False
        for name, pdir, is_hub in _entries(hub_plans_dir(segs)):
            if not is_hub:
                try:
                    text = read_text(os.path.join(pdir, "plan.json"))
                    p = _metadata(_parsed(text) if len(text.encode("utf-8")) <= 16384 else json.loads(text))
                except Exception:  # skipped, as _load_generic skips it
                    continue
                if p.get("id", name) == leaf:  # the last of an id wins, as in leaf_plans
                    plan = dict(_plan_containers(p), _dir=pdir)
            listed = True
        if listed or segs or CFG["source"] == "generic":
            return plan
    return find_plan(key)  # the root's OpenSpec plans


def file_version(st):
    """What tells one version of a file from the next without reading it: a file
    replaced with text of the same size and its old mtime has a new inode, and one
    rewritten in place and given its old mtime back has a new ctime (not on Windows,
    where ctime is when the file was made)."""
    return st.st_mtime_ns, st.st_size, st.st_ino, st.st_ctime_ns


def plan_version(plan):
    """Hash the plan's metadata and the local files its page can show."""
    from .review import file_entries, snapshot_versions

    pdir = plan["_dir"]
    files = {}

    def add(label, path):
        if path:
            try:
                st = os.stat(path)
                if stat.S_ISREG(st.st_mode):
                    files[label] = file_version(st)
            except (OSError, ValueError):
                pass

    # plan.json may itself be linked, as in plan discovery.
    add(("metadata", ""), os.path.join(pdir, "plan.json"))
    docs = plan.get("docs", [])
    if plan.get("_infer_from_proposal"):
        docs = [*docs, "proposal.md"]
    folder = _plan_folder(pdir) if docs else None
    if folder:
        for name in docs:
            doc = resolve_plan_doc(pdir, name, folder=folder)
            if doc:
                files[("doc", name)] = file_version(doc[1])

    def mockup(name):
        rel = urllib.parse.unquote(mock_url("", name).partition("/-/")[2]) if name else ""
        if rel:
            add(("mock", rel), resolve_mock_path(pdir, rel))

    for entry in plan.get("mockups", []):
        mockup(entry.get("file") if isinstance(entry, dict) else entry)
    for decision in plan.get("decisions", []):
        for option in decision.get("options", []):
            mockup(option.get("preview"))
    if plan.get("kind") == "review":
        for n, entry in enumerate(file_entries(plan)):
            for side, st in snapshot_versions(pdir, entry):
                files[("snapshot", n, side)] = file_version(st)
    version = hashlib.sha1(repr(sorted(files.items())).encode())
    # Combine per-path hashes independently of enumeration order. Each asset is
    # visited once and no sort or size cutoff is needed.
    assets = 0
    for name, st in hub_asset_versions():
        fingerprint = file_version(st) if isinstance(st, os.stat_result) else st
        digest = hashlib.sha1(repr((name, fingerprint)).encode()).digest()
        assets ^= int.from_bytes(digest, "big")
    version.update(assets.to_bytes(20, "big"))
    return version.hexdigest()[:12]


def plan_listing(pdir):
    """The directory a plan folder is listed from: OpenSpec's changes, or plansDir."""
    changes = os.path.join(REPO, "openspec", "changes")
    return changes if os.path.dirname(pdir) == changes else _abs(CFG["plansDir"])


def _doc_in_plan(pdir, path):
    """True when a plan's document, links resolved, is inside its plan folder, and
    that folder inside the directory the plan is listed from, as for mockups."""
    folder = _plan_folder(pdir)
    return folder and _within(folder, os.path.realpath(path))


def _plan_folder(pdir):
    folder = os.path.realpath(pdir)
    return folder if _within(os.path.realpath(plan_listing(pdir)), folder) else None


def resolve_plan_doc(pdir, filename, *, folder=None):
    """Path and stat for a plan document the page can read."""
    if not pdir or not isinstance(filename, str):
        return None
    try:
        filename.encode("utf-8")
        folder = folder or _plan_folder(pdir)
        path = os.path.join(pdir, filename)
        if folder and _within(folder, os.path.realpath(path)):
            st = os.stat(path)
            if stat.S_ISREG(st.st_mode) and st.st_size and os.access(path, os.R_OK):
                return path, st
    except (OSError, ValueError):
        pass
    return None


def plan_doc_html(plan, filename):
    """A plan document rendered, or None if it is missing, empty or unreadable, or resolves
    outside its plan folder, or the entry is not a file name (a review plan's
    before/after entry, which only a review-mode page can show)."""
    doc = resolve_plan_doc(plan.get("_dir", ""), filename)
    try:
        return md_file_to_html(doc[0]) if doc else None
    except OSError:  # gone or not a regular file since a check, or undecodable: left out as missing
        return None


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
            a = _audit(json.loads(read_text(path)))
        except Exception:
            continue
        if a is None:  # not an object, or a text field is not a string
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
