"""Recognise and render the simple frontmatter shared by plan and review cards."""
import html
import re


_FM_FIELD = re.compile(r"([A-Za-z_][A-Za-z0-9_-]*):( +)(\S(?:.*\S)?)")  # at column 0, no space at the end
_FM_QUOTED = re.compile(r"\"[^\"\\]*\"|'[^']*'")
_FM_PLAIN = re.compile(r"""[^-?:,\[\]{}#&*!|>'"%@`\s][^"'\[\]{}#*`]*""")  # no indicator first


def _fm_value(value, flow=False):
    """True for a value that means its text: quoted, plain, or a flow list of those."""
    if _FM_QUOTED.fullmatch(value):
        return True
    if not flow and value[:1] == "[" and value[-1:] == "]":
        return all(_fm_value(entry.strip(), True) for entry in value[1:-1].split(","))
    return (bool(_FM_PLAIN.fullmatch(value)) and ": " not in value and value[-1] != ":"
            and not (flow and "," in value))


def fields(lines):
    fields = [_FM_FIELD.fullmatch(line) for line in lines]
    if fields and all(m and _fm_value(m.group(3)) for m in fields):
        return [m.groups() for m in fields]
    return []


# Review and plan pages share this marker to load card.css only when needed.
CARD = "<p class='fm'>"


def spans(fields, separator):
    return separator.join("<span class='fm-k'>%s:</span>%s<span class='fm-v%s'>%s</span>" % (
        key, gap, " fm-title" if key == "title" else "", html.escape(value)) for key, gap, value in fields)
