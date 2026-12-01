"""Attendance posts as Discord embed cards, same look as the scorecard recaps. Uses scorecard.embeds' format rules; a section longer than one field (1024 chars) continues in the
next field, and a report longer than one embed continues in more cards, so nothing is cut with "… +N more"."""
from scorecard.embeds import GREEN, _clean, FIELD_MAX

CARD_MAX = 5500          # Discord allows 6000 per message; keep headroom


def _units(body):
    """Lines grouped so a split never separates a name from its quote line, and ```ansi rows stay fenced."""
    out, code = [], None
    wide = []
    for line in body:                     # a very long comma list (names) is broken into field-sized lines
        while len(line) > FIELD_MAX - 40 and ", " in line[:FIELD_MAX - 40]:
            cut = line.rindex(", ", 0, FIELD_MAX - 40)
            wide.append(line[:cut + 1])
            line = line[cut + 2:]
        wide.append(line)
    for line in wide:
        if code is not None:
            if line == "```":
                out += [["```ansi", row, "```"] for row in code]
                code = None
            else:
                code.append(line)
        elif line.startswith("```"):
            code = []
        elif line.startswith("-# ") and out and not out[-1][0].startswith("```"):
            out[-1].append(line)
        else:
            out.append([line])
    return out


def _value(lines, many):
    return "\n".join(f"*{x[3:]}*" if x.startswith("-# ") and many else _clean(x) for x in lines).strip() or "—"


def _fields(name, body):
    """One or more fields for a "### Section" block; consecutive ansi rows are merged back into one code block."""
    many = len(body) > 1
    chunks, cur = [], []
    for u in _units(body):
        trial = _merge(cur + u)
        if cur and len(_value(trial, many)) > FIELD_MAX:
            chunks.append(_merge(cur))
            cur = list(u)
        else:
            cur = trial
    if cur or not chunks:
        chunks.append(_merge(cur))
    return [{"name": name if i == 0 else "\u200b", "value": _value(c, many)[:FIELD_MAX], "inline": False}
            for i, c in enumerate(chunks)]


def _merge(lines):
    """Join adjacent ```ansi blocks: [..., "```", "```ansi", ...] → one block."""
    out = []
    for x in lines:
        if x == "```ansi" and out and out[-1] == "```":
            out.pop()
        else:
            out.append(x)
    return out


def cards(text, color=GREEN, footer=None):
    """Embed dicts (discord.Embed.from_dict) for a recap in our markdown format: "## title", "-# subtitle", "### Section"."""
    title, desc, fields = None, [], []
    for block in text.split("\n\n"):
        lines = block.split("\n")
        if lines[0].startswith("## ") and title is None and not desc and not fields:
            title, desc = lines[0][3:].strip(), [_clean(x) for x in lines[1:]]
        elif lines[0].startswith("### "):
            fields += _fields(lines[0][4:].strip(), lines[1:])
        elif fields:                      # a note after the sections ("Anyone else … non-excused") → footer
            footer = " · ".join(x for x in [" ".join(_clean(x) for x in lines), footer] if x)
        else:
            desc += ([""] if desc else []) + [_clean(x) for x in lines]
    out, cur, size = [], {"color": color}, 0
    if title:
        cur["title"] = title[:256]
        size += len(cur["title"])
    if desc:
        cur["description"] = "\n".join(desc).strip()[:4096]
        size += len(cur["description"])
    for f in fields:
        n = len(f["name"]) + len(f["value"])
        if cur.get("fields") and (size + n > CARD_MAX or len(cur["fields"]) >= 25):
            out.append(cur)
            cur, size = {"color": color}, 0
        cur.setdefault("fields", []).append(f)
        size += n
    out.append(cur)
    if footer:
        out[-1]["footer"] = {"text": footer}
    return out



