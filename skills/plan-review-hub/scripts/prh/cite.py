"""Version 1 text-quote anchors and citation tokens."""
import json
import re


WHITESPACE = re.compile(r"[\u0009-\u000d \u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+")
ID = re.compile(r"c[1-9][0-9]{0,5}")
TOKEN = re.compile(r"\[((?:\\[\[\]\\]|[^\[\]\\\r\n\u2028\u2029])+)\]\(#cite=(c[1-9][0-9]{0,5})\)")
ANCHOR = {"v", "doc", "rev", "section", "start", "end", "exact", "prefix", "suffix", "apart"}
CITATION_RULES = (
    "Resolve each anchor in its named document. Use start/end only after verifying an identical "
    "normalised rendered-text rev and matching the quote and both clips. For a changed or unverified rev, "
    "require apart=true, one full exact match with both saved clips, and every other occurrence to differ "
    "on both sides. With sole=true, the quote's only occurrence also counts if either saved clip matches in "
    "full, unless that clip has 31 or more UTF-16 units and occurs again. Otherwise mark the location unresolved and keep the saved quote as context."
)


def units(s, errors="surrogatepass"):
    return len(s.encode("utf-16-le", errors)) // 2


def scalar(s, limit):
    try:
        return isinstance(s, str) and units(s, "strict") <= limit
    except UnicodeEncodeError:
        return False


def text(s, limit, outer=False):
    return scalar(s, limit) and WHITESPACE.sub(" ", s) == s and (
        outer or not (s.startswith(" ") or s.endswith(" ")))


def integer(n, low, high):
    return type(n) in (int, float) and low <= n <= high and int(n) == n


def valid_anchor(a):
    if not isinstance(a, dict) or a.keys() - {"sole"} != ANCHOR or not integer(a["v"], 1, 1):
        return False
    rev = a["rev"]
    if not isinstance(rev, str) or not re.fullmatch(r"[1-9][0-9]{0,8}:[0-9a-f]{16}", rev):
        return False
    n = int(rev.partition(":")[0])
    start, end, doc = a["start"], a["end"], a["doc"]
    return (
        isinstance(a["apart"], bool) and a.get("sole", True) is True and scalar(doc, 4096) and
        doc.partition(":")[0] in ("md", "diff", "audit", "research") and bool(doc.partition(":")[2]) and
        n <= 100_000_000 and integer(start, 0, n - 1) and integer(end, start + 1, n) and
        text(a["exact"], 8000) and units(a["exact"]) == end - start and
        text(a["section"], 256) and text(a["prefix"], min(start, 32), outer=True) and
        text(a["suffix"], min(n - end, 32), outer=True)
    )


def integer_offsets(anchor):
    return {**anchor, "start": int(anchor["start"]), "end": int(anchor["end"])}


def annotation_anchor(field):
    """A malformed optional anchor leaves an otherwise valid legacy note."""
    if not field or len(field) > 96 * 1024:
        return {}
    try:
        if len(field.encode("utf-8")) > 96 * 1024:
            return {}
        anchor = json.loads(field)
    except (ValueError, RecursionError):
        return {}
    return {"anchor": integer_offsets(anchor)} if valid_anchor(anchor) else {}


def tokens(s):
    offset, last = 0, 0
    for m in TOKEN.finditer(s):
        offset += units(s[last:m.start()])
        last = m.start()
        if scalar(m[1], len(m[1]) * 2):
            yield m[2], offset


def validate_review(data, decisions):
    data.pop("citationRules", None)
    if "citationSeq" in data and not integer(data["citationSeq"], 0, 999_999):
        raise ValueError("invalid citation sequence")
    if "citations" not in data:
        return
    citations = data["citations"]
    if not isinstance(citations, dict) or len(citations) > 200:
        raise ValueError("invalid citations map")
    review_notes = {"notes": data.get("notes", "")}
    review_notes.update({f"decisionNotes.{key}": value for key, value in
                         (data.get("decisionNotes") or {}).items() if key in decisions})
    allowed = {"notes"} | {f"decisionNotes.{key}" for key in decisions}
    found, kept = {}, {}
    for cid, citation in citations.items():
        if not ID.fullmatch(cid) or not isinstance(citation, dict) or citation.keys() != {"anchor", "target", "label", "at"}:
            raise ValueError("invalid citation")
        target, offset = citation["target"], citation["at"]
        if not (valid_anchor(citation["anchor"]) and text(citation["label"], 320) and
                isinstance(target, str) and target in allowed and integer(offset, 0, 2**53 - 1)):
            raise ValueError("invalid citation")
        field = review_notes.get(target, "")
        if not isinstance(field, str):
            raise ValueError("invalid citation target")
        if target not in found:
            by_id = {}
            for token, at in tokens(field):
                by_id.setdefault(token, set()).add(at)
            found[target] = by_id
        positions = found[target].get(cid)
        if positions:
            if offset not in positions:
                raise ValueError("invalid citation position")
            kept[cid] = {**citation, "anchor": integer_offsets(citation["anchor"]), "at": int(offset)}
    data["citations"] = kept
    if kept:
        data["citationRules"] = CITATION_RULES


def preserve_ids(previous, data):
    """Called inside the review write lock, after the revision check."""
    previous = previous or {}
    old = previous.get("citations")
    old = old if isinstance(old, dict) else {}
    seq = previous.get("citationSeq")
    seq = int(seq) if integer(seq, 0, 999_999) else 0
    seq = max(seq, max((int(cid[1:]) for cid in old if ID.fullmatch(cid)), default=0))
    new = data.get("citations", {})
    for cid, cite in new.items():
        before = old.get(cid)
        if int(cid[1:]) <= seq and (not isinstance(before, dict) or before.get("anchor") != cite["anchor"]):
            raise ValueError("a citation id was already used; reload to reconcile this draft")
    high = max(seq, int(data.get("citationSeq", 0)), max((int(cid[1:]) for cid in new), default=0))
    if high:
        data["citationSeq"] = high
