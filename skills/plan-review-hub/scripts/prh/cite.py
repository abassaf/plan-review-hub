"""Citation anchors as the server takes them: on a comment or cut, and in a review's
citations map. assets/anchors.js makes them; docs/plan-format.md describes them."""
import json
import re

# a notes field cites cN with a markdown link to #cite=cN (anchors.js token)
TOKEN = re.compile(r"\]\(#cite=(c\d+)\)")
_TEXT = {"doc": 1000, "section": 2000, "exact": 8000, "prefix": 32, "suffix": 32}


def clean_anchor(value):
    """The anchor in value (a dict, or JSON text of one) with only its known fields,
    or None when it is not a version 1 anchor."""
    if isinstance(value, str):
        try:
            value = json.loads(value) if value else None
        except ValueError:
            return None
    if not isinstance(value, dict) or value.get("v") != 1:
        return None
    anchor = {"v": 1}
    for key, most in _TEXT.items():
        text = value.get(key, "")
        if not isinstance(text, str) or len(text) > most:
            return None
        anchor[key] = text
    start, end = value.get("start"), value.get("end")
    if not (anchor["doc"] and anchor["exact"] and type(start) is int and type(end) is int and 0 <= start <= end):
        return None
    anchor.update(start=start, end=end)
    return anchor


def clean_citations(review):
    """A submitted review's citations, keyed cN: each with its anchor, its target
    ("notes" or "decisionNotes.<decision id>") and its label. One whose token is no
    longer in its target's text (the chip was deleted) is dropped. ValueError for a
    citation the plan page could not have sent."""
    given = review.get("citations")
    if given is None:
        return {}
    if not isinstance(given, dict):
        raise ValueError("citations must be an object")
    texts = {"notes": review.get("notes")}
    if isinstance(review.get("decisionNotes"), dict):
        texts.update((f"decisionNotes.{k}", v) for k, v in review["decisionNotes"].items())
    cited = {t: set(TOKEN.findall(v)) for t, v in texts.items() if isinstance(v, str)}
    kept = {}
    for cid, c in given.items():
        anchor = clean_anchor(c.get("anchor")) if isinstance(c, dict) else None
        target, label = (c.get("target"), c.get("label", "")) if isinstance(c, dict) else (None, None)
        if not (re.fullmatch(r"c\d{1,6}", cid) and anchor and isinstance(target, str)
                and isinstance(label, str) and len(label) <= 2000):
            raise ValueError(f"citation {cid[:20]!r} is not a valid citation")
        if cid in cited.get(target, ()):
            kept[cid] = {"anchor": anchor, "target": target, "label": label}
    return kept
