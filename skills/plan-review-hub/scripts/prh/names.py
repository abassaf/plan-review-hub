"""Names shown as text: a ref, a path or a link escaped so that two different
names never look the same. scripts/review_branch.py writes them into summary.md
and plan.json, and the review page shows a changed file's path the same way."""
import unicodedata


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
    """A name shown as HTML text (a ref in the hub's title, tagline and branch
    fields, a changed file's path on the review page): escaped as a name, and
    spaces too, since HTML merges a run of them. The exact name is kept in
    plan.json."""
    return quote(ref)[1:-1].replace(" ", "\\x20")
