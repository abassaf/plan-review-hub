"""Citation anchors as the server takes them: on a comment or cut, and in a review's
citations map. assets/anchors.js makes them; docs/plan-format.md describes them."""
import json
import re

# a notes field cites cN with a markdown link to #cite=cN: anchors.js A.token and A.split
TOKEN = re.compile(r"\[(?:\\[^\n\r\u2028\u2029]|[^\\\[\]\n])*\]\(#cite=(c[0-9]{1,6})\)")
CITATION_ID = re.compile(r"c[0-9]{1,6}")
MOST_CITATIONS = 200
_TEXT = {"doc": 1000, "section": 2000, "exact": 8000, "prefix": 32, "suffix": 32}


def _units(text):
    """Its length as JavaScript counts it, in UTF-16 code units."""
    return len(text.encode("utf-16-le")) // 2


def _whole(n):
    """n as an int when JSON's number n is one (JavaScript reads 1.0 as 1), else None."""
    if type(n) is int or type(n) is float and n.is_integer():
        return int(n)
    return None


def clean_anchor(value):
    """The anchor in value (a dict, or JSON text of one) with only its known fields,
    or None when it is not a version 1 anchor: the same rules as anchors.js A.valid,
    which scripts/anchor_cases.json holds both to."""
    if isinstance(value, str):
        try:
            value = json.loads(value) if value else None
        except ValueError:
            return None
    if not isinstance(value, dict) or _whole(value.get("v")) != 1:
        return None
    anchor = {"v": 1}
    for key, most in _TEXT.items():
        text = value.get(key)
        if not isinstance(text, str) or _units(text) > most:
            return None
        anchor[key] = text
    start, end = _whole(value.get("start")), _whole(value.get("end"))
    flags = {k: value[k] for k in ("unique", "uniqueContext") if k in value}
    if not (anchor["doc"] and anchor["exact"] and start is not None and end is not None
            and 0 <= start < end <= 10**8 and all(type(f) is bool for f in flags.values())):
        return None
    anchor.update(start=start, end=end, **flags)
    return anchor


def clean_citations(review, decision_ids):
    """A submitted review's citations, keyed cN: each with its anchor, its target
    ("notes", or "decisionNotes.<id>" for one of the plan's decisions) and its label.
    One whose chip is no longer in its target's text is dropped. ValueError for a
    citation the plan page could not have sent."""
    given = review.get("citations")
    if given is None:
        return {}
    if not isinstance(given, dict) or len(given) > MOST_CITATIONS:
        raise ValueError(f"citations must be an object of at most {MOST_CITATIONS}")
    texts = {"notes": review.get("notes")}
    if isinstance(review.get("decisionNotes"), dict):
        texts.update((f"decisionNotes.{k}", v) for k, v in review["decisionNotes"].items())
    targets = {"notes"} | {f"decisionNotes.{d}" for d in decision_ids}
    cited = {t: set(TOKEN.findall(v)) for t, v in texts.items() if isinstance(v, str)}
    kept = {}
    for cid, c in given.items():
        c = c if isinstance(c, dict) else {}
        anchor, target, label = clean_anchor(c.get("anchor")), c.get("target"), c.get("label", "")
        if not (CITATION_ID.fullmatch(cid) and anchor and isinstance(target, str) and target in targets
                and isinstance(label, str) and len(label) <= 2000):
            raise ValueError(f"citation {cid[:20]!r} is not a valid citation")
        if cid in cited.get(target, ()):
            kept[cid] = {"anchor": anchor, "target": target, "label": label}
    return kept
