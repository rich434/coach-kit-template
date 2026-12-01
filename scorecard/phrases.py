"""A coach's most-repeated phrases.

Shows whole sentences, never word fragments. Each message is split
into sentences (line breaks and . ! ?). A sentence counts once per message, so a line pasted into 30 creator channels
counts 30. A longer variant of a repeated phrase counts toward that phrase (Nov 17). Sentences that always appear together (lines of the same pasted announcement) are shown once, as the
whole paste, every line in order. Mentions, links, custom emoji and channel refs are
stripped first. Very long sentences are cut at a word boundary with "…".
"""
import re
from collections import defaultdict
from difflib import SequenceMatcher

MIN_WORDS = 3             # shorter lines ("ok", "bet", "sounds good") say nothing about the coach
MIN_MESSAGES = 3          # a sentence has to show up in at least this many messages
SIMILAR = 0.85            # wordings this close are one phrase (Nov 17)
MAX_CHARS = 1500          # full text; only runaway pastes are cut

_STRIP = re.compile(r"<@[!&]?\d+>|<#\d+>|<a?:\w+:\d+>|https?://\S+|`[^`]*`")
_SPLIT = re.compile(r"\n+|(?<=[.!?])\s+")
_WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
_LIST = re.compile(r"^\s*(?:[-*•>]+|\d+[.)]|#+)\s*")


def _sentences(text):
    """[(key, display)] for each sentence in the message, in order."""
    t = _STRIP.sub(" ", (text or "").replace("’", "'"))
    out = []
    for s in _SPLIT.split(t):
        s = re.sub(r"\s+", " ", _LIST.sub("", s)).strip(" *_~")
        words = _WORD.findall(s.lower())
        if len(words) >= MIN_WORDS:
            out.append((" ".join(words), s))
    return out


def _clip(s):
    if len(s) <= MAX_CHARS:
        return s
    return s[:MAX_CHARS].rsplit(" ", 1)[0].rstrip(",;:-") + "…"


def top_phrases(texts, n=5):
    """[(sentence, messages)] of the n most-repeated sentences, most first."""
    msgs_of = defaultdict(set)     # sentence key → message indexes
    shown, pos = {}, {}            # sentence key → display text / (first message, position in it)
    for i, text in enumerate(texts):
        for j, (k, s) in enumerate(_sentences(text)):
            msgs_of[k].add(i)
            shown.setdefault(k, s)
            pos.setdefault(k, (i, j))
    # one template, one row. Two passes over the repeated
    # sentences: (1) a longer variant counts toward a repeated phrase inside it that makes up at least half its words
    # ("heyyy let me know … today" + "… lets keep crushing"), so a generic tail like "lets get at it" doesn't swallow a
    # real template; (2) near-identical wordings ("how many posts are you putting / getting / r u getting out today")
    # merge into the most-used one. Counts are the messages containing any variant.
    base = sorted((k for k, m in msgs_of.items() if len(m) >= MIN_MESSAGES), key=lambda k: (len(k.split()), k))
    merged = {k: set(msgs_of[k]) for k in base}
    absorbed = set()
    for k in sorted(msgs_of, key=lambda k: (len(k.split()), k)):
        padded, words = f" {k} ", len(k.split())
        into = next((b for b in base if b != k and b not in absorbed and len(b.split()) * 2 >= words
                     and f" {b} " in padded), None)
        if into:
            merged[into] |= msgs_of[k]
            absorbed.add(k)
    reps = []
    for k in sorted((k for k in base if k not in absorbed), key=lambda k: (-len(merged[k]), k)):
        sm = SequenceMatcher(None, k, autojunk=False)
        for r in reps:
            sm.set_seq2(r)
            if sm.real_quick_ratio() >= SIMILAR and sm.quick_ratio() >= SIMILAR and sm.ratio() >= SIMILAR:
                merged[r] |= merged[k]
                break
        else:
            reps.append(k)
    msgs_of = {k: merged[k] for k in reps}
    cands = list(msgs_of)
    # sentences that always travel together are one pasted message: keep its first line
    groups = defaultdict(list)
    for k in cands:
        groups[frozenset(msgs_of[k])].append(k)
    picks = []
    for ms, keys in groups.items():
        keys.sort(key=lambda k: pos[k])
        text = _clip(" ".join(shown[k] for k in keys))    # the whole paste, every line
        picks.append((text, len(ms)))
    picks.sort(key=lambda x: -x[1])
    return picks[:n]
