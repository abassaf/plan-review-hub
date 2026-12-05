"""Reviewer state under stateDir: feedback, progress (with the verdict mirror), and
the per-page annotation and removed-cut logs, including their legacy file names."""
import datetime
import hashlib
import io
import json
import os
import re
import shutil
import threading
import time
import uuid

from .config import CFG, _abs


# ─── state helpers ─────────────────────────────────────────────────────────────

def state_dir():
    return _abs(CFG["stateDir"])


def feedback_dir():
    d = os.path.join(state_dir(), "feedback")
    os.makedirs(d, exist_ok=True)
    return d


def feedback_file_path(key):
    """Feedback file for a plan key. A bare root-level id keeps its exact original
    filename (backward compatible); a nested 'a/b/leaf' key uses _state_name."""
    k = str(key or "")
    name = k if "/" not in k else _state_name(k)
    return os.path.join(feedback_dir(), f"{name}.json")


def get_feedback(plan_id):
    path = feedback_file_path(plan_id)
    legacy = "/" in str(plan_id) and not os.path.isfile(path)
    if legacy:
        path = os.path.join(feedback_dir(), f"{_safe_key(plan_id)}.json")
    if not os.path.isfile(path):
        return None
    try:
        with open(path) as f:
            data = json.load(f)
        # a bare or legacy flattened name can be shared: only accept this plan's own
        # review (an unowned one counts as the bare plan's)
        if legacy:
            owners = (plan_id,)
        elif "/" not in str(plan_id):
            owners = (plan_id, None, "")
        else:
            return data
        return data if data.get("planId") in owners else None
    except Exception:
        return None


def preserve_shared_feedback(key):
    """Before `key` overwrites a legacy flattened file holding a nested plan's
    review, copy that review to its owner's own file, unless it already has one."""
    path = feedback_file_path(key)
    try:
        with open(path) as f:
            owner = json.load(f).get("planId")
    except (OSError, ValueError, AttributeError):
        return
    if owner == key or "/" not in str(owner):
        return
    dest = feedback_file_path(owner)
    if not os.path.exists(dest):
        shutil.copyfile(path, dest + ".tmp")
        os.replace(dest + ".tmp", dest)


def _replace_file(path, text, encoding=None):
    """Rewrite path in one step, so a reader on another thread never sees half a file."""
    with open(path + ".tmp", "w", encoding=encoding) as fh:
        fh.write(text)
    os.replace(path + ".tmp", path)


_feedback_lock = threading.Lock()


def save_feedback(key, data, composed=None):
    """Write a submitted review and mirror its verdict into progress.json.

    composed is when the reviewer sent it (server clock), given for a save that may
    have waited in their browser: False, changing nothing, if a newer review of this
    plan was saved after that."""
    with _feedback_lock:
        path = feedback_file_path(key)
        if (composed is not None and get_feedback(key) is not None and os.path.isfile(path)
                and os.path.getmtime(path) > composed + 1):
            return False
        preserve_shared_feedback(key)
        _replace_file(path, json.dumps(data, indent=2))
        if composed is not None:
            os.utime(path, (time.time(), composed))
        # Keep hub index badge in sync: progress.json is what the badge prefers
        # once any entry exists (e.g. agent-seeded not_started). Mirror verdict now.
        apply_verdict_to_progress(key, data.get("verdict"))
    return True


_once_lock = threading.Lock()


def applied_once(client_id, apply):
    """Run apply() once per client id. A save retried because its reply was lost
    gets the first reply back and changes nothing, even if the note it made has
    since been edited or removed. A reply with ok false is not remembered."""
    if not client_id:
        return apply()
    path = os.path.join(state_dir(), "client-ids.jsonl")
    with _once_lock:
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if rec.get("cid") == client_id:
                        return rec["reply"]
        reply = apply()
        if reply.get("ok", True):
            os.makedirs(state_dir(), exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"cid": client_id, "reply": reply}) + "\n")
    return reply


def get_progress():
    path = os.path.join(state_dir(), "progress.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path) as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


_progress_lock = threading.Lock()


# Implementation has begun — do not overwrite these with a pure review verdict.
_IMPLEMENTATION_STATES = frozenset({"in_progress", "done", "done_merged"})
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
    with open(tmp, "w") as f:
        json.dump(progress, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def apply_verdict_to_progress(plan_id, verdict):
    """Mirror a submitted verdict into progress.json so the hub badge updates.

    If implementation has already started (in_progress / done / done_merged), keep
    that state and only record the last verdict. Otherwise set state/label to the
    verdict (including when a prior not_started entry would have hidden the chip).
    """
    if not plan_id or not verdict:
        return
    label = _VERDICT_LABELS.get(verdict, str(verdict).replace("_", " ").title())
    with _progress_lock:
        progress = get_progress()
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

_anno_lock = threading.Lock()


_removed_lock = threading.Lock()


def _safe_key(key):
    """Filesystem-safe annotation file key (no path traversal)."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", (key or "general"))[:120]


def _state_name(key):
    """State filename stem. Bare keys keep their original name; nested keys add a
    hash of the full key so flattening or truncation cannot merge two plans."""
    k = str(key or "")
    if "/" not in k:
        return _safe_key(k)
    return f"{_safe_key(k)[:100]}~{hashlib.sha1(k.encode('utf-8')).hexdigest()[:12]}"


def _owns_record(rec, key):
    """Whether a change made on page key may touch rec. A bare key's file is kept
    whole and can still hold a nested plan's records from the old flattened naming;
    a nested key only ever rewrites its own."""
    return "/" in str(key) or rec.get("srckey") in (key, None, "")


def _owned_lines(lines, key):
    """The lines of a shared log (a bare key's file, or the legacy flattened one a
    nested key falls back to) that belong to key. Records are owned by their
    srckey, and count as the bare plan's without one; an older cut undo or edit
    event without one follows the nearest add of that id before it."""
    owners = (key,) if "/" in str(key) else (key, None, "")
    owned, cuts = [], {}
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            rec = None
        rec = rec if isinstance(rec, dict) else {}
        owner = rec.get("srckey")
        if rec.get("op") == "add":
            cuts[str(rec.get("id"))] = owner
        elif rec.get("op") in ("remove", "edit") and "srckey" not in rec:
            owner = cuts.get(str(rec.get("id")))
        if owner in owners:
            owned.append(line)
    return owned


def _open_jsonl(path, key, rewrite=False):
    """A page's jsonl log as a file object (empty if none), minus other keys'
    records. A nested key with no file yet falls back to the legacy flattened one.
    rewrite=True keeps a bare file whole, so rewriting it loses nothing."""
    nested = "/" in str(key)
    legacy = nested and not os.path.isfile(path)
    if legacy:
        path = os.path.join(os.path.dirname(path), f"{_safe_key(key)}.jsonl")
    if not os.path.isfile(path):
        return io.StringIO()
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().split("\n")
    if legacy or not (nested or rewrite):
        lines = _owned_lines(lines, key)
    return io.StringIO("\n".join(lines))


def _carry_legacy_log(path, key):
    """Before the first append under the new name, copy any legacy records across."""
    if "/" in str(key) and not os.path.isfile(path):
        text = _open_jsonl(path, key).read().strip()
        if text:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")


def annotations_dir():
    d = os.path.join(state_dir(), "annotations")
    os.makedirs(d, exist_ok=True)
    return d


def annotation_path(key):
    return os.path.join(annotations_dir(), f"{_state_name(key)}.jsonl")


def removed_dir():
    d = os.path.join(state_dir(), "annotations-removed")
    os.makedirs(d, exist_ok=True)
    return d


def removed_path(key):
    """Per-page removed/cut event log (decision: removed_scope = per_page)."""
    return os.path.join(removed_dir(), f"{_state_name(key)}.jsonl")


def _anno_id(rec):
    """Stable id for a feedback annotation: its own id if present, else a content
    hash so notes written before ids existed can still be targeted for removal."""
    if rec.get("id"):
        return rec["id"]
    basis = "|".join((
        rec.get("ts", ""), rec.get("kind", ""), rec.get("text", ""),
        rec.get("selection", ""), rec.get("srckey", ""),
    ))
    return "f_" + hashlib.sha1(basis.encode("utf-8")).hexdigest()[:12]


def new_anno_id():
    return "fb_" + uuid.uuid4().hex[:12]


def load_annotations(key):
    """Selection-anchored feedback notes for one page key (plan id / audit id)."""
    p = annotation_path(key)
    notes = []
    with _open_jsonl(p, key) as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            rec["id"] = _anno_id(rec)
            notes.append(rec)
    return notes


def append_annotation(key, rec):
    """Append one feedback note to a page's log."""
    with _anno_lock:
        _carry_legacy_log(annotation_path(key), key)
        with open(annotation_path(key), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")


def remove_annotation(key, rid):
    """Delete the note whose effective id == rid by rewriting the jsonl without it.
    Returns how many lines were removed; unparseable lines are preserved as-is."""
    p = annotation_path(key)
    with _anno_lock:
        kept, removed = [], 0
        with _open_jsonl(p, key, rewrite=True) as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                try:
                    rec = json.loads(s)
                except json.JSONDecodeError:
                    kept.append(s)
                    continue
                if _owns_record(rec, key) and _anno_id(rec) == rid:
                    removed += 1
                    continue
                kept.append(s)
        if removed:
            _replace_file(p, ("\n".join(kept) + "\n") if kept else "", "utf-8")
    return removed


def edit_annotation(key, rid, new_text):
    """Edit a feedback note in place: rewrite the jsonl with the matching record's text
    updated (mirrors remove_annotation's rewrite pattern). Returns how many were edited."""
    p = annotation_path(key)
    with _anno_lock:
        out, edited = [], 0
        with _open_jsonl(p, key, rewrite=True) as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                try:
                    rec = json.loads(s)
                except json.JSONDecodeError:
                    out.append(s)
                    continue
                if _owns_record(rec, key) and _anno_id(rec) == rid:
                    rec["text"] = new_text
                    rec["edited_ts"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    out.append(json.dumps(rec))
                    edited += 1
                else:
                    out.append(s)
        if edited:
            _replace_file(p, ("\n".join(out) + "\n") if out else "", "utf-8")
    return edited


def _is_foreign_cut(path, key, rid):
    """True when page key's log holds the cut rid only for other owners."""
    owned = []
    with _open_jsonl(path, key, rewrite=True) as fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and rec.get("op") == "add" and str(rec.get("id")) == rid:
                owned.append(_owns_record(rec, key))
    return bool(owned) and not any(owned)


def _append_removed_event(key, ev):
    """Append-only event log for removed/cut passages (add / remove-undo), per page.
    Returns the event written, or None for an undo or edit of another owner's cut."""
    ev = dict(ev)
    if ev.get("op") != "add":
        ev["srckey"] = key  # ids can collide in a shared log, so record the owner
    ev.setdefault("ts", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    with _removed_lock:
        path = removed_path(key)
        _carry_legacy_log(path, key)
        if ev.get("op") != "add" and _is_foreign_cut(path, key, str(ev.get("id"))):
            return None
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev) + "\n")
    return ev


def load_removed(key):
    """Replay one page's removed-cut event log into its current ordered set."""
    p = removed_path(key)
    items, order = {}, []
    with _open_jsonl(p, key) as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            op = ev.get("op")
            if op == "add":
                i = ev.get("id")
                if not i:
                    continue
                items[i] = {
                    "id": i,
                    "srckey": ev.get("srckey", ""),
                    "srclabel": ev.get("srclabel", ""),
                    "text": ev.get("text", ""),
                    "gstart": ev.get("gstart"),
                    "gend": ev.get("gend"),
                    "reason": ev.get("reason", ""),
                    "ts": ev.get("ts", ""),
                }
                if i not in order:
                    order.append(i)
            elif op == "remove":
                i = ev.get("id")
                if i in items:
                    del items[i]
                    if i in order:
                        order.remove(i)
            elif op == "edit":
                i = ev.get("id")
                if i in items:
                    items[i]["reason"] = ev.get("reason", "")
    return [items[i] for i in order if i in items]
