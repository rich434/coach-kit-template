"""Turn a recap written in our small markdown format into a Discord embed.

Format the recaps already use:
    ## Title                     → embed title
    -# subtitle                  → first line of the description (small text isn't needed inside an embed)
    plain paragraph              → more description
    ### Section (N)              → a field; the lines under it are the field value
The text version stays the source of truth (dry-run logs, call_notices); this only changes how it looks in Discord.
"""
import re

GREEN, AMBER, RED, BLUE, PURPLE, GREY = 0x57F287, 0xFEE75C, 0xED4245, 0x5865F2, 0x9B59B6, 0x99AAB5
FIELD_MAX, DESC_MAX, TOTAL_MAX = 1024, 4096, 5800
RECAP_FOOTER = "Counts time in the same voice channel as you · 10+ min = attended"


def _clean(line):
    return line[3:] if line.startswith("-# ") else line


def _fit(value, limit=FIELD_MAX):
    """Shorten a field value to Discord's limit, ending with "… +N more" instead of cutting a name in half."""
    if len(value) <= limit:
        return value
    sep = "\n" if "\n" in value else ", "
    items = value.split(sep)
    out = []
    for i, item in enumerate(items):
        tail = f"{sep}… +{len(items) - i} more"
        if len(sep.join(out + [item])) + len(tail) > limit:
            return sep.join(out) + tail
        out.append(item)
    return value[:limit]


def build(text, color=GREY, footer=None, title=None):
    """Embed dict for discord.Embed.from_dict, or None if the text doesn't fit an embed."""
    desc, fields = [], []
    for block in text.split("\n\n"):
        lines = block.split("\n")
        head = lines[0]
        if head.startswith("## ") and title is None and not desc and not fields:
            title = head[3:].strip()
            desc += [_clean(x) for x in lines[1:]]
        elif head.startswith("### "):
            body = lines[1:]
            # a "-#" note above a list reads as an italic caption; a "-#" line on its own is just the value
            value = "\n".join(f"*{x[3:]}*" if x.startswith("-# ") and len(body) > 1 else _clean(x) for x in body).strip() or "—"
            fields.append({"name": head[4:].strip(), "value": _fit(value), "inline": False})
        else:
            desc += [""] + [_clean(x) for x in lines] if desc else [_clean(x) for x in lines]
    e = {"color": color}
    if title:
        e["title"] = title[:256]
    d = "\n".join(desc).strip()
    if d:
        e["description"] = d[:DESC_MAX]
    if fields:
        e["fields"] = fields[:25]
    if footer:
        e["footer"] = {"text": footer}
    size = len(e.get("title", "")) + len(e.get("description", "")) + sum(len(f["name"]) + len(f["value"]) for f in fields)
    return e if size <= TOTAL_MAX and len(fields) <= 25 else None


def color_for(kind, text):
    """Green when creators came, amber when none did, red when the coach wasn't on; blue group call, purple extras."""
    if kind == "group":
        return BLUE
    if "weren't in a voice channel" in text:
        return RED
    if re.search(r"none of your creators", text):
        return AMBER
    return GREEN
