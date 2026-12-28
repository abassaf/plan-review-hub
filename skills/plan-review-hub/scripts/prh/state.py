"""Reviewer state under stateDir: feedback, progress (with the verdict mirror), and
the per-page annotation and removed-cut logs, including their legacy file names."""
import contextlib
import datetime
import hashlib
import io
import json
import os
import re
import shutil
import stat
import threading
import uuid

from . import tokens
from .cite import preserve_ids
from .config import CFG, _abs, read_text


# ─── state helpers ─────────────────────────────────────────────────────────────

def state_dir():
    return _abs(CFG["stateDir"])


def feedback_dir():
    # Paths only: a reader never makes a folder. _replace_file and _append_line
    # make the one they write into.
    return os.path.join(state_dir(), "feedback")


def feedback_file_path(key):
    """Feedback file for a plan key. A bare root-level id keeps its exact original
    filename (backward compatible); a nested 'a/b/leaf' key uses _state_name."""
    k = str(key or "")
    name = k if "/" not in k else _state_name(k)
    return os.path.join(feedback_dir(), f"{name}.json")


class UnreadableReview(Exception):
    """A saved review exists but cannot be read or parsed."""


def get_feedback(plan_id, strict=False):
    """A plan's saved review, or None when it has none. A file that cannot be read
    or parsed counts as none too, unless strict: then it raises UnreadableReview,
    so a save never replaces a review it could not see."""
    path = feedback_file_path(plan_id)
    legacy = "/" in str(plan_id) and not os.path.isfile(path)
    if legacy:
        path = os.path.join(feedback_dir(), f"{_safe_key(plan_id)}.json")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):  # null, a list or a scalar is no review
            raise ValueError("not a review")
        # a bare or legacy flattened name can be shared: only accept this plan's own
        # review (an unowned one counts as the bare plan's)
        if legacy:
            owners = (plan_id,)
        elif "/" not in str(plan_id):
            owners = (plan_id, None, "")
        else:
            owners = None  # a nested plan's own file
        if owners and data.get("planId") not in owners:
            return None
        if not _shallow(data):  # too deep to write out again (/submit refuses one)
            raise ValueError("not a review")
        return data
    except Exception:
        if strict:
            raise UnreadableReview() from None
        return None


def preserve_shared_feedback(key):
    """Before `key` overwrites a legacy flattened file holding a nested plan's
    review, copy that review to its owner's own file, unless it already has one."""
    path = feedback_file_path(key)
    try:
        with open(path, encoding="utf-8") as f:
            owner = json.load(f).get("planId")
    except (OSError, ValueError, AttributeError):
        return
    if owner == key or "/" not in str(owner):
        return
    dest = feedback_file_path(owner)
    if not os.path.exists(dest):
        shutil.copyfile(path, dest + ".tmp")
        os.replace(dest + ".tmp", dest)


def _replace_file(path, text, encoding="utf-8"):
    """Rewrite path in one step, so a reader on another thread never sees half a file,
    and a write cut short leaves the old one as it was. The temporary file has a name
    of its own, so a stray folder or another writer cannot block it. Bytes a log was
    read with as surrogate escapes go back as they were. A file that exists keeps its
    mode, as an in-place write keeps it, so a private review stays private."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = None  # made as open() makes any file: 0666 less the umask
    if os.name != "nt":  # Windows has only a read-only flag, which would block the replace
        with contextlib.suppress(FileNotFoundError):
            mode = stat.S_IMODE(os.stat(path).st_mode)
    # a fixed length whatever path's name, so a name near the limit still fits;
    # "x" makes it only if new, never wider than the file it replaces
    tmp = os.path.join(os.path.dirname(path), f".{uuid.uuid4().hex}.tmp")
    fh = open(tmp, "x", encoding=encoding, errors="surrogateescape",  # if this fails, tmp is not ours
              opener=lambda p, flags: os.open(p, flags, 0o666 if mode is None else mode))
    try:
        with fh:
            if mode is not None:
                os.chmod(tmp, mode)  # the umask may have narrowed it
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


_feedback_lock = threading.Lock()


def review_rev(review):
    """Short hash of a stored review (None when there is none). The plan page sends
    back the one its form was built from, so /submit can tell that it is stale."""
    return hashlib.sha1(json.dumps(review, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def save_feedback(key, data, rev=None):
    """Write a submitted review and mirror its verdict into progress.json. Returns
    (True, the saved review's rev), or (False, the stored review's rev), changing
    nothing, when rev is given and the stored review is no longer the one it names."""
    with _feedback_lock:
        previous = get_feedback(key, strict=True)
        current = review_rev(previous)
        if rev is not None and rev != current:
            return False, current
        preserve_ids(previous, data)
        preserve_shared_feedback(key)
        _replace_file(feedback_file_path(key), json.dumps(data, indent=2))
        # Keep hub index badge in sync: progress.json is what the badge prefers
        # once any entry exists (e.g. agent-seeded not_started). Mirror verdict now.
        apply_verdict_to_progress(key, data.get("verdict"))
    return True, review_rev(data)


_hub_id_lock = threading.Lock()


def hub_id():
    """This hub's random id, made once in <stateDir>/hub-id. Pages carry it and send
    it with each save, so another hub later at the same address refuses them. Like
    the token, the id is bound to the state directory's canonical path (hub-id.for):
    a copy elsewhere, or an id with no record, gets a fresh one, and so does one
    where either file will not decode, or whose file is empty or holds anything but
    an id: a page with no id would have nothing for the other hub to refuse."""
    sd = state_dir()
    path = os.path.join(sd, "hub-id")

    def read():
        with open(path, encoding="utf-8") as fh:
            got = fh.read().strip()
        if not re.fullmatch("[0-9a-f]{16}", got):
            raise ValueError("not a hub id")  # replaced, as one that will not decode is
        return got

    def make():
        os.makedirs(sd, exist_ok=True)
        _replace_file(path, uuid.uuid4().hex[:16])
        tokens.mark_made_for(sd, "hub-id")
        return read()  # what is on disk: another hub on this folder may have written since

    with _hub_id_lock:
        try:
            if os.path.isfile(path) and tokens.made_for(sd, "hub-id") == os.path.realpath(sd):
                return read()
        except ValueError:  # either file garbled, or no id in it: replaced, as an id with no record is
            pass
        try:
            return make()
        except ValueError:  # garbled or emptied again before it was read: once more, no further
            return make()


class UnreadableProgress(Exception):
    """progress.json exists but cannot be read, parsed, or is not an object."""


def get_progress(strict=False):
    """The saved progress, {} when there is none. A file that cannot be read counts
    as none too, unless strict: then it raises UnreadableProgress, so a write never
    replaces entries it could not see."""
    path = os.path.join(state_dir(), "progress.json")
    try:
        data = json.loads(read_text(path))  # agents write it too
        if not isinstance(data, dict):
            raise ValueError("not progress")
        return data
    except FileNotFoundError:  # no isfile() first: it calls a file it cannot stat missing
        return {}
    except Exception:
        if strict:
            raise UnreadableProgress() from None
        return {}


_progress_lock = threading.Lock()


# Implementation has begun — do not overwrite these with a pure review verdict.
_IMPLEMENTATION_STATES = frozenset({"in_progress", "ready_to_ship", "blocked", "done", "done_merged"})
_VERDICT_LABELS = {
    "approve":              "Approve",
    "approve_with_changes": "Approve with changes",
    "hold":                 "Hold",
    "reject":               "Reject",
}


def write_progress(progress):
    """Atomically rewrite <stateDir>/progress.json."""
    path = os.path.join(state_dir(), "progress.json")
    os.makedirs(state_dir(), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(progress, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def apply_verdict_to_progress(plan_id, verdict):
    """Mirror a submitted verdict into progress.json so the hub badge updates.

    If implementation has already started (_IMPLEMENTATION_STATES), keep
    that state and only record the last verdict. Otherwise set state/label to the
    verdict (including when a prior not_started entry would have hidden the chip).

    A progress file that cannot be read is left as it was; the review is still saved.
    """
    if not plan_id or not verdict:
        return
    label = _VERDICT_LABELS.get(verdict, str(verdict).replace("_", " ").title())
    with _progress_lock:
        try:
            progress = get_progress(strict=True)
        except UnreadableProgress:  # writing would drop every other plan's entry
            print("  [progress] could not read the saved progress; left as it was")
            return
        entry = dict(progress.get(plan_id) or {})
        current = entry.get("state")
        entry["verdict"] = verdict
        if current not in _IMPLEMENTATION_STATES:
            entry["state"] = verdict
            entry["label"] = label
            entry.setdefault("done", [])
            entry.setdefault("remaining", [])
        progress[plan_id] = entry
        write_progress(progress)


# ─── annotation / review layer (feedback + removed) ────────────────────────────
# A select-text annotation layer that wraps the plan/audit content containers
# (any element carrying data-srckey). Two actions per selection: leave FEEDBACK
# (blue) or mark REMOVE/cut (red). Persisted server-side as append-only jsonl in
# the state dir, replayed on load, re-anchored by char offsets with a text
# fallback. Ported from the loop-engineering draft review hub; post-specific bits
# (LinkedIn cards, "see more" clamp, share-card image route) were left behind.

# Writers hold these, and so do readers: an append or a first copy from a legacy log
# is never seen half-written. Re-entrant, as a writer reads the log it changes.
_anno_lock = threading.RLock()
_removed_lock = threading.RLock()


def _safe_key(key):
    """Filesystem-safe annotation file key (no path traversal)."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", (key or "general"))[:120]


def _hashed(key):
    """Whether key's logs have a name of their own: a nested key, or a bare one that
    _safe_key changes, so two keys could share its _safe_key name."""
    k = str(key or "")
    return "/" in k or _safe_key(k) != k


def _state_name(key):
    """State filename stem. A bare key _safe_key leaves as it is keeps its original
    name; any other key adds a hash of the full key, so flattening or truncation
    cannot merge two pages. Its _safe_key name is its legacy log."""
    k = str(key or "")
    if not _hashed(k):
        return k
    return f"{_safe_key(k)[:100]}~{hashlib.sha1(k.encode('utf-8')).hexdigest()[:12]}"


def _part_of(srckey, key):
    """Whether srckey names a text root of page key's own: a review page gives each
    changed file's side the key "<page>#<side>:<path>", side a, b or u, and a path.
    A bare key holds no "#"."""
    return (isinstance(srckey, str) and len(srckey) > len(key) + 3
            and srckey.startswith(tuple(f"{key}#{side}:" for side in "abu")))


def _owns_record(rec, key):
    """Whether page key owns rec: whether its page shows rec once rec is in its log,
    and so whether a change made on it may touch rec. A plain bare key's file is
    kept whole and can still hold other keys' records from the old flattened
    naming; a hashed key only ever writes its own file."""
    return _hashed(key) or rec.get("srckey") in (key, None, "") or _part_of(rec.get("srckey"), key)


def _owned_lines(lines, key):
    """The lines of a shared log (a bare key's file, or the legacy one a hashed key
    falls back to) that belong to key. Records are owned by their srckey, and count
    as any bare key's without one (which of the bare keys sharing a legacy name
    wrote it is not recorded, so each still sees it); an older cut undo or edit
    event without one follows the nearest add of that id before it."""
    owners = (key,) if "/" in str(key) else (key, None, "")
    owned, cuts = [], {}
    for line in lines:
        rec = _record(line) or {}
        owner = rec.get("srckey")
        if rec.get("op") == "add":
            cuts[str(rec.get("id"))] = owner
        elif rec.get("op") in ("remove", "edit") and "srckey" not in rec:
            owner = cuts.get(str(rec.get("id")))
        if owner in owners or _part_of(owner, key):
            owned.append(line)
    return owned


def _open_jsonl(path, key, rewrite=False):
    """A page's jsonl log as a file object (empty if none), minus other keys'
    records. A hashed key with no file yet falls back to its legacy one, its
    _safe_key name. rewrite=True keeps a bare file whole, so rewriting it loses nothing."""
    nested = _hashed(key)
    legacy = nested and not os.path.isfile(path)
    if legacy:
        path = os.path.join(os.path.dirname(path), f"{_safe_key(key)}.jsonl")
    if not os.path.isfile(path):
        return io.StringIO()
    # a byte that is not UTF-8 is read as a surrogate escape, so the line can be
    # skipped (_record) and still be written back as it was (_replace_file)
    with open(path, encoding="utf-8", errors="surrogateescape") as fh:
        lines = fh.read().split("\n")
    if legacy or not (nested or rewrite):
        lines = _owned_lines(lines, key)
    return io.StringIO("\n".join(lines))


def _carry_legacy_log(path, key):
    """Before the first append under the new name, copy any legacy records across."""
    if _hashed(key) and not os.path.isfile(path):
        text = _open_jsonl(path, key).read().strip()
        if text:
            _replace_file(path, text + "\n")


def _append_line(path, line):
    """Append one record to a jsonl log. A last record left without its newline (a
    crash or a full disk mid-append) is ended first, so the two never run together."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.isfile(path) and os.path.getsize(path):
        with open(path, "rb") as fh:
            fh.seek(-1, os.SEEK_END)
            if fh.read(1) != b"\n":
                line = "\n" + line
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def annotation_path(key):
    return os.path.join(state_dir(), "annotations", f"{_state_name(key)}.jsonl")


def removed_path(key):
    """Per-page removed/cut event log (decision: removed_scope = per_page)."""
    return os.path.join(state_dir(), "annotations-removed", f"{_state_name(key)}.jsonl")


def _anno_id(rec):
    """Stable id for a feedback annotation: its own id if present, else a content
    hash so notes written before ids existed can still be targeted for removal.
    A deleted note's tombstone has none: nothing can edit or remove it."""
    if rec.get("deleted"):
        return None
    if rec.get("id"):
        return rec["id"]
    basis = "|".join((
        rec.get("ts", ""), rec.get("kind", ""), rec.get("text", ""),
        rec.get("selection", ""), rec.get("srckey", ""),
    ))
    # surrogatepass: text with a lone surrogate ("\ud800") hashes too; other text as before
    return "f_" + hashlib.sha1(basis.encode("utf-8", "surrogatepass")).hexdigest()[:12]


def new_anno_id():
    return "fb_" + uuid.uuid4().hex[:12]


def _shallow(obj):
    """Whether the object or array obj nests at most 99 arrays and objects deep, obj
    itself included; what the innermost one holds does not count. Python 3.15 parses
    JSON far deeper than it can write out again, so deeper is not taken as a record."""
    level = [obj]
    for _ in range(99):
        level = [v for o in level for v in (o.values() if isinstance(o, dict) else o)
                 if isinstance(v, (dict, list))]
        if not level:
            return True
    return False


def _record(line):
    """The JSON object on one jsonl line, or None. Every reader of a log (a page's
    GET, a retry's duplicate check, a rewrite, the owner filter) asks this, so they
    all agree on which lines are records. A blank or unparseable line is none, and
    so is one that is not UTF-8 (read as surrogate escapes), one nested too deep to
    parse or write out, and JSON that is not an object."""
    try:
        line.encode("utf-8")
        rec = json.loads(line.strip())
    except (ValueError, RecursionError):  # UnicodeEncodeError is a ValueError
        return None
    if not isinstance(rec, dict):
        return None
    # fewer than 100 brackets cannot make 100 arrays and objects, so most lines skip the walk
    return rec if line.count("[") + line.count("{") < 100 or _shallow(rec) else None


def _records(fh):
    """The records in a jsonl log, as _record reads them."""
    for line in fh:
        rec = _record(line)
        if rec is not None:
            yield rec


def load_annotations(key, tombstones=False):
    """Selection-anchored feedback notes for one page key (plan id / audit id), and
    with tombstones=True the records of deleted notes too (see remove_annotation)."""
    p = annotation_path(key)
    notes = []
    with _anno_lock, _open_jsonl(p, key) as fh:
        for rec in _records(fh):
            if not rec.get("deleted"):
                rec["id"] = _anno_id(rec)
            elif not tombstones:
                continue
            notes.append(rec)
    return notes


def append_annotation(key, rec, cid=""):
    """Append one feedback note to a page's log, and return it, or None, writing
    nothing, when the page would not show it (see _owns_record). The note keeps the
    browser's client ids for it in "cids", so a retried add returns the note it
    made the first time instead of adding another, even once the note is deleted."""
    with _anno_lock:
        for note in load_annotations(key, tombstones=True) if cid else ():
            if cid in note.get("cids", ()):
                return note
        if not _owns_record(rec, key):  # its page would not show it
            return None
        if cid:
            rec = dict(rec, cids=[cid])
        _carry_legacy_log(annotation_path(key), key)
        _append_line(annotation_path(key), json.dumps(rec))
    return rec


def remove_annotation(key, rid):
    """Delete the note whose effective id == rid by rewriting the jsonl without it.
    Returns how many lines were removed, or None if rid is only another page's note;
    unparseable lines are preserved as-is. The same rewrite leaves a tombstone with
    the note's client ids, so a retry of the add that made it cannot bring it back."""
    p = annotation_path(key)
    with _anno_lock:
        kept, removed, foreign, cids, owner = [], 0, False, [], None
        with _open_jsonl(p, key, rewrite=True) as fh:
            for line in fh:
                rec = _record(line)
                if rec is not None and _anno_id(rec) == rid:
                    if _owns_record(rec, key):
                        removed += 1
                        cids += rec.get("cids", [])
                        owner = rec.get("srckey")
                        continue
                    foreign = True
                if line.strip():  # kept as it is, like any line it cannot read
                    kept.append(line.rstrip("\n"))
        if cids:
            kept.append(json.dumps({"id": rid, "deleted": True, "srckey": owner, "cids": cids}))
        if removed:
            _replace_file(p, ("\n".join(kept) + "\n") if kept else "", "utf-8")
    return None if foreign and not removed else removed


def edit_annotation(key, rid, new_text, cid=""):
    """Edit a feedback note in place: rewrite the jsonl with the matching record's text
    updated (mirrors remove_annotation's rewrite pattern). Returns how many were edited.
    The edit's client id joins the note's "cids"; a retry of an edit already made
    changes nothing, so it cannot undo a later one."""
    p = annotation_path(key)
    with _anno_lock:
        out, edited = [], 0
        with _open_jsonl(p, key, rewrite=True) as fh:
            for line in fh:
                rec = _record(line)
                if rec is not None and _owns_record(rec, key) and _anno_id(rec) == rid:
                    edited += 1
                    if cid in rec.get("cids", ()):
                        return edited
                    rec["text"] = new_text
                    rec["edited_ts"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    if cid:
                        rec["cids"] = rec.get("cids", []) + [cid]
                    out.append(json.dumps(rec))
                elif line.strip():  # kept as it is, like any line it cannot read
                    out.append(line.rstrip("\n"))
        if edited:
            _replace_file(p, ("\n".join(out) + "\n") if out else "", "utf-8")
    return edited


def _is_foreign_cut(path, key, rid):
    """True when page key's log holds the cut rid only for other owners."""
    owned = []
    with _open_jsonl(path, key, rewrite=True) as fh:
        for rec in _records(fh):
            if rec.get("op") == "add" and str(rec.get("id")) == rid:
                owned.append(_owns_record(rec, key))
    return bool(owned) and not any(owned)


def _append_removed_event(key, ev):
    """Append-only event log for removed/cut passages (add / remove-undo), per page.
    Returns the event written, or None for an undo or edit of another owner's cut,
    or an add its page would not show (see _owns_record).
    An event with a client id ("cid") already in the log is not written again; the
    first one is returned. A new edit needs a live cut, or it returns None too."""
    ev = dict(ev)
    if not ev.get("cid"):
        ev.pop("cid", None)
    if ev.get("op") != "add":
        ev["srckey"] = key  # ids can collide in a shared log, so record the owner
    ev.setdefault("ts", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    with _removed_lock:
        path = removed_path(key)
        _carry_legacy_log(path, key)
        if ev.get("op") != "add" and _is_foreign_cut(path, key, str(ev.get("id"))):
            return None
        if ev.get("cid"):
            with _open_jsonl(path, key) as fh:
                for old in _records(fh):
                    if old.get("cid") == ev["cid"]:
                        return old
        if ev.get("op") == "add" and not _owns_record(ev, key):  # its page would not show it
            return None
        if ev.get("op") == "edit" and not any(str(c["id"]) == str(ev.get("id")) for c in load_removed(key)):
            return None
        _append_line(path, json.dumps(ev))
    return ev


def load_removed(key):
    """Replay one page's removed-cut event log into its current ordered set."""
    items = {}  # a dict keeps insertion order: a re-add of a live cut keeps its place
    with _removed_lock, _open_jsonl(removed_path(key), key) as fh:
        for ev in _records(fh):
            op, i = ev.get("op"), ev.get("id")
            try:
                hash(i)
            except TypeError:
                continue  # an id that cannot be a key (a list or an object) names no cut
            if op == "add" and i:
                items[i] = {
                    "id": i,
                    "srckey": ev.get("srckey", ""),
                    "srclabel": ev.get("srclabel", ""),
                    "text": ev.get("text", ""),
                    "gstart": ev.get("gstart"),
                    "gend": ev.get("gend"),
                    "reason": ev.get("reason", ""),
                    "ts": ev.get("ts", ""),
                    **({"anchor": ev["anchor"]} if "anchor" in ev else {}),
                }
            elif op == "remove":
                items.pop(i, None)
            elif op == "edit" and i in items:
                items[i]["reason"] = ev.get("reason", "")
    return list(items.values())
