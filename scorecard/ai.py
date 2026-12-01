"""The five judgment checks, done by Claude through the Anthropic API. Every result is cached in the database,
so re-scoring a day never pays twice for the same input."""
import base64
import hashlib
import json
import threading
import urllib.request
from typing import List, Literal, Optional

import anthropic
from pydantic import BaseModel

from . import config, db

_client = None


def client():
    global _client
    if _client is None:
        _client = anthropic.Anthropic(max_retries=8)   # reads ANTHROPIC_API_KEY; coaches score in parallel, so 429s retry
    return _client


# --- what each check costs -------------------------------------
# Every Claude answer's token counts are added up per check and model; run_daily logs the total and saves it (kv
# "ai_cost:<date>"). Prices are $ per million tokens: (input, output, cache write, cache read).
PRICES = {"claude-opus-5-5": (4.00, 20.00, 5.00, 0.20), "claude-sonnet-5-5": (2.00, 10.00, 2.50, 0.10),
          "claude-haiku-5-5": (0.10, 0.50, 0.125, 0.01)}
USAGE = {}                       # (check, model) → [calls, input, output, cache write, cache read]
_usage_lock = threading.Lock()


def _track(check, model, resp):
    u = getattr(resp, "usage", None)
    if u is None:
        return
    row = [1, u.input_tokens or 0, u.output_tokens or 0,
           getattr(u, "cache_creation_input_tokens", 0) or 0, getattr(u, "cache_read_input_tokens", 0) or 0]
    with _usage_lock:
        cur = USAGE.setdefault((check, model), [0, 0, 0, 0, 0])
        for i, v in enumerate(row):
            cur[i] += v


def cost_of(model, row):
    pin, pout, pw, pr = PRICES.get(model, PRICES["claude-opus-5-5"])
    return (row[1] * pin + row[2] * pout + row[3] * pw + row[4] * pr) / 1e6


def usage_report():
    """([{check, model, calls, input, output, cache_write, cache_read, cost}], total $), most expensive first."""
    with _usage_lock:
        rows = [{"check": k[0], "model": k[1], "calls": v[0], "input": v[1], "output": v[2], "cache_write": v[3],
                 "cache_read": v[4], "cost": round(cost_of(k[1], v), 4)} for k, v in USAGE.items()]
    rows.sort(key=lambda r: -r["cost"])
    return rows, round(sum(r["cost"] for r in rows), 4)


# Prompt versions: the cache key uses the check's VERSION, not its live prompt text, so a cosmetic edit
# (typo, wording) keeps every saved grade. Bump a check's version only when its rules really change: that regrades
# everything for it (a full rescore cost ~$4 on Nov 13). Version 1 keys hash the prompt text frozen in prompt_v1.json,
# so the grades saved before versions existed still match.
PROMPT_VERSION = {"reply": 1, "escalation": 1, "relay": 1, "match": 1, "answer": 1, "creator": 1, "trial_tone": 1}
_V1 = None


def _key(kind, payload):
    """Cache key over the input, the check's prompt version and its model; changing the version or model re-runs it."""
    global _V1
    model = {
        "reply": config.MODEL_CHECKS, "escalation": config.MODEL_JUDGE, "relay": config.MODEL_CHECKS,
        "match": config.MODEL_CHECKS, "answer": config.MODEL_JUDGE, "creator": config.MODEL_CREATOR,
        "trial_tone": config.MODEL_CREATOR,
    }[kind]
    v = PROMPT_VERSION[kind]
    if v == 1:
        if _V1 is None:
            import os
            _V1 = json.load(open(os.path.join(os.path.dirname(__file__), "prompt_v1.json")))
        basis = _V1[kind]
    else:
        basis = f"{kind} prompt v{v}"
    blob = json.dumps([basis, model, payload], sort_keys=True, ensure_ascii=False)
    return kind + ":" + hashlib.sha256(blob.encode()).hexdigest()[:40]


def _per_item(kind, items, size, run):
    """Cache each item's verdict on its own. Batch-level keys missed whenever one
    message in a batch changed, so every run regraded nearly everything. Only uncached items go to Claude, in batches of
    `size`; run(batch) → {id: verdict}."""
    result, todo = {}, []
    for it in items:
        k = _key(kind, {"one": it})
        c = db.cache_get(k)
        if c is None:
            todo.append((k, it))
        else:
            result[it["id"]] = c
    for i in range(0, len(todo), size):
        batch = todo[i:i + size]
        out = run([it for _, it in batch])
        for k, it in batch:
            if it["id"] in out:
                db.cache_put(k, out[it["id"]])
                result[it["id"]] = out[it["id"]]
    return result


def _parse(model, schema, system, content, max_tokens=8000, effort="low"):
    resp = client().messages.parse(
        model=model, max_tokens=max_tokens, system=system,
        output_config={"effort": effort},
        messages=[{"role": "user", "content": content}],
        output_format=schema,
    )
    _track(schema.__name__, model, resp)
    if resp.stop_reason == "refusal" or resp.parsed_output is None:
        raise RuntimeError(f"Claude returned no result (stop_reason={resp.stop_reason})")
    return resp.parsed_output


# --- 1. schedule images -------------------------------------------------------
class Slot(BaseModel):
    start: str                     # "HH:MM", 24-hour, in the schedule's timezone
    end: Optional[str] = None
    note: Optional[str] = None


class Day(BaseModel):
    day: Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    checkins: List[str]            # every check-in time that day, "HH:MM" 24-hour
    office_hours: List[Slot]
    one_on_ones: List[Slot]


class Schedule(BaseModel):
    is_schedule: bool              # False if the image is not a weekly coaching schedule
    timezone: str                  # IANA name, e.g. America/New_York
    days: List[Day]


SCHEDULE_PROMPT = """This image should be a UGC coach's weekly schedule (a grid of days with check-in times, 1-on-1s and office hours).
Read it exactly. Return every check-in time per day (morning, midday, night or however they are labelled), every office-hours
slot and every 1-on-1 slot, as 24-hour HH:MM. Use the timezone printed on the schedule as an IANA name (e.g. "Eastern Time"
-> America/New_York, "Pacific Time" -> America/Los_Angeles); if none is printed, use America/New_York.
Leave a day's lists empty when the cell is blank. Leave out any slot whose time isn't written as a clock time (e.g. "TBD"). If the image is not a weekly schedule, set is_schedule to false."""


def read_schedule(image_url, cache_id):
    cached = db.get_schedule(cache_id)
    if cached is not None:
        return cached
    req = urllib.request.Request(image_url, headers={"User-Agent": "Mozilla/5.0"})
    raw = urllib.request.urlopen(req, timeout=60).read()
    media = "image/png" if raw[:4] == b"\x89PNG" else "image/jpeg" if raw[:2] == b"\xff\xd8" else "image/webp"
    out = _parse(config.MODEL_VISION, Schedule, SCHEDULE_PROMPT, [
        {"type": "image", "source": {"type": "base64", "media_type": media,
                                     "data": base64.standard_b64encode(raw).decode()}},
        {"type": "text", "text": "Read this schedule."},
    ], effort="medium")
    return out.model_dump()


# --- 2. reply quality ----------------------------------------------------------
class ReplyVerdict(BaseModel):
    id: str
    first_needing_reply: int       # index of the first creator message that needs a response; -1 if none does
    is_question: bool              # creator asked something or needed something from the coach
    verdict: Literal["substantive", "acknowledgement_only", "no_answer"]


class ReplyVerdicts(BaseModel):
    items: List[ReplyVerdict]


REPLY_PROMPT = """You review a UGC coach's replies to their creators on Discord. For each item you get the creator's message(s)
and the coach's next reply (or none).
- first_needing_reply: the creator's messages are a numbered list. Give the index of the first one that needs a response
  from the coach, or -1 if none does. Messages needing no response: thanks, "ok", "bet", "no worries", emoji-only, sign-offs.
  Questions, requests, problems, videos/screenshots/drafts sent for review, and updates expecting acknowledgement need one.
- is_question: true if the creator asked a question, asked for help/feedback, or reported a problem that needs a response.
  Status updates, "thanks", "ok", posted links with no ask, and greetings are false.
- verdict (judge only the reply): "substantive" if it answers the question or gives a clear next step or resource;
  "acknowledgement_only" if it is just "ok", "got it", an emoji, or "will check" with no follow-through in the reply;
  "no_answer" if there is no reply or the reply ignores what was asked.
  Giving what was asked for counts as substantive even when terse: a credit/promo code, a link, a file, an approval
  ("approved", "yes you can post this"), or a direct yes/no to a yes/no question. The reply may be several messages
  joined with " / ". Coaches and creators use casual slang; judge substance, not tone.
Return one entry per item id."""


def judge_replies(pairs):
    """pairs: [{"id", "creator", "reply"}] → {id: {"is_question", "verdict"}}"""
    def run(batch):                             # batches of 25 keep each answer well under the output limit
        out = _parse(config.MODEL_CHECKS, ReplyVerdicts, REPLY_PROMPT, json.dumps(batch, ensure_ascii=False),
                     max_tokens=16000)
        return {v.id: {"first_needing_reply": v.first_needing_reply, "is_question": v.is_question,
                       "verdict": v.verdict} for v in out.items}
    return _per_item("reply", pairs, 25, run)


# --- 2b. answer quality rubric ---------------------------------------
# Built from the Launchpoint SOPs Communicating With Creators, Maintaining Authority and the coaching guide.
class AnswerGrade(BaseModel):
    id: str
    g1_answers: bool               # gate: resolves the question or gives a definite next step
    g2_hard_line_ok: bool          # gate: no hard-line miss (brief hard lines, giving away an agreed standard)
    applicable: List[Literal["Q1", "Q2", "Q3", "Q4", "Q5", "Q6", "Q7"]]
    earned: List[Literal["Q1", "Q2", "Q3", "Q4", "Q5", "Q6", "Q7"]]
    note: str                      # one short sentence: the main thing to fix, or why it's strong


class AnswerGrades(BaseModel):
    items: List[AnswerGrade]


RUBRIC = {
    "G1": "Doesn't answer the question",
    "G2": "Misses a hard line",
    "Q1": "Not direct or definitive",
    "Q2": "Not actionable or specific",
    "Q3": "Not focused (Rule of Three, one task at a time)",
    "Q4": "Didn't hold the standard on an excuse",
    "Q5": "Advised without diagnosing",
    "Q6": "Video feedback missing the format",
    "Q7": "No real voice or value to the creator",
}

ANSWER_PROMPT = """You grade a UGC coach's replies to their creators on Discord against Launchpoint's coaching SOPs (Communicating With Creators, Maintaining Authority,
the coaching guide). Each item has the creator's
message(s), the coach's first reply (several messages joined with " / "), and rest_of_conversation: what was said
in the next few hours. Grade the coach's whole handling of the question across the reply and the rest of the
conversation: a clarifying or diagnostic question ("is that from yesterday?", "send a screenshot") followed by an answer
is good coaching, and an answer that arrives later in the conversation counts. Banter in the first reply is fine if the
question is handled after. Coaches and creators use casual slang; casual is fine, judge substance and leadership.

GATES (false fails the reply outright)
- g1_answers: true if the reply resolves the question or gives a definite next step (what happens, who does it, when).
  A clarifying or diagnostic question counts as the next step when the creator's issue is unclear.
  Giving what was asked counts, even when terse: a link, code, file, approval ("approved", "yes you can post this"),
  a direct yes/no to a yes/no question. False for "ok", "got it", an emoji, "will check" with nothing after, or a reply
  that ignores what was asked.
- g2_hard_line_ok: false only if the reply approves or waves through a brief hard line (money screenshots or quick-cash
  claims, working for a competitor, missing disclosure, botting, trademarked/client-banned content), or gives away an
  agreed standard in response to an excuse ("no problem, get back to it whenever", "let me know when you can make up
  the days"). Otherwise true.

QUALITY POINTS. First decide which apply (list them in `applicable`), then which the reply earns (`earned`, a subset).
Q1, Q2, Q3 and Q7 always apply. Q4, Q5, Q6 apply only in their situation.
- Q1 Direct and definitive: speaks with conviction. Not earned if it hedges ("I think so", "maybe", "not sure but")
  or uses a banned phrase: "just checking in", "how's it going", "just following up", "I think so".
- Q2 Actionable and specific: after reading, the creator knows exactly what to do: the exact text, setting, format,
  brief section, link or timestamp. Not earned for "make it better", "follow the brief" with no pointer to what part,
  "try new hooks". A complete direct answer to a simple factual question earns it.
- Q3 Focused: three points or fewer; when assigning work, one task at a time. Not earned for a list of 5+ asks or a
  wall of text that buries what matters.
- Q4 Holds the standard (applies when the creator gives an excuse, misses posts, or asks for an exception): acknowledges
  the person, restates the agreed standard (e.g. 7 posts a week), offers a middle ground such as batch-creating ahead,
  and asks for a yes/no commitment or the root cause ("can you clarify what's going on?"). Logistics may bend; rules don't.
- Q5 Diagnoses before advising (applies when the creator reports low views, a stalled or banned account, or tracking
  problems): asks for a screenshot / analytics / account health or names the root cause before prescribing.
- Q6 Video feedback format (applies when the coach reviews a video or draft): one real positive if there is one,
  numbered or clearly separated fixes, the reason in viewer terms, the exact replacement, and the path to approval
  ("once you fix these I'll approve"). A plain "approved" on a video that meets the bar earns it; "looks good" on a
  video with obvious issues does not.
- Q7 Real voice, value to the creator: reads like a person who cares, ties to what the creator wants (views, pay,
  getting better, fun); earnings framing is fine. Not earned for robotic/ChatGPT-sounding text or loose motivation with
  no substance ("lock in", "GO BIG", "bet u got this", "let's have a great week"). A short, warm, human answer earns it.

note: one short sentence naming the main thing to fix (or what made it strong). Return one entry per item id."""


def grade_answers(items):
    """items: [{"id", "creator", "reply"}] → {id: {"verdict", "missed", "note"}}. verdict: strong / substantive /
    weak / not_an_answer. Strong = gates pass and every applicable point earned; substantive = gates pass and at least
    two thirds earned."""
    def run(batch):
        out = _parse(config.MODEL_JUDGE, AnswerGrades, ANSWER_PROMPT, json.dumps(batch, ensure_ascii=False),
                     max_tokens=16000, effort="medium")
        cached = {}
        for g in out.items:
            applicable = sorted(set(g.applicable) | {"Q1", "Q2", "Q3", "Q7"})
            earned = [q for q in applicable if q in set(g.earned)]
            missed = ([] if g.g1_answers else ["G1"]) + ([] if g.g2_hard_line_ok else ["G2"]) + \
                     [q for q in applicable if q not in earned]
            if not (g.g1_answers and g.g2_hard_line_ok):
                verdict = "not_an_answer"
            elif len(earned) == len(applicable):
                verdict = "strong"
            elif len(earned) * 3 >= len(applicable) * 2:
                verdict = "substantive"
            else:
                verdict = "weak"
            cached[g.id] = {"verdict": verdict, "missed": missed, "note": g.note,
                            "points": f"{len(earned)}/{len(applicable)}"}
        return cached
    return _per_item("answer", items, 15, run)



# --- 5. was a silent creator raised with management? ----------------------------------------
class EscalationMatch(BaseModel):
    creator_key: str
    message_id: Optional[str] = None


class EscalationMatches(BaseModel):
    items: List[EscalationMatch]


MATCH_PROMPT = """Creators below have gone silent. Messages below are what their coach posted in a private staff channel.
For each creator, return the id of a message where the coach raises that creator to management (flags them as silent,
inactive, not posting, or asks to cut/remove them). Coaches use nicknames, first names or partial names. Use null if none."""


def match_escalations(creators, messages):
    """creators: [{"creator_key", "names"}], messages: [{"id", "text"}] → {creator_key: message_id|None}"""
    if not creators or not messages:
        return {}
    payload = {"creators": creators, "messages": messages}
    key = _key("match", payload)
    cached = db.cache_get(key)
    if cached is not None:
        return cached
    out = _parse(config.MODEL_CHECKS, EscalationMatches, MATCH_PROMPT, json.dumps(payload, ensure_ascii=False))
    result = {m.creator_key: m.message_id for m in out.items}
    db.cache_put(key, result)
    return result



class BurstCheck(BaseModel):
    id: str
    needs_reply: bool              # ends with a question or an action step for the creator


class Goal(BaseModel):
    goal: str                      # short, in the creator's terms ("5 posts a day", "hit 100k views on one video")
    set_on: str                    # YYYY-MM-DD
    status: Literal["met", "on_track", "behind", "missed", "unclear"]
    evidence: str                  # one short line: the numbers or message that decided it


class Commitment(BaseModel):
    kind: Literal["posting", "call"]   # only these two are tracked
    said: str                      # short paraphrase of what they said they'd do
    said_on: str                   # YYYY-MM-DD
    due: Optional[str] = None      # YYYY-MM-DD when a time was given or clearly implied
    status: Literal["kept", "broken", "pending", "unclear"]
    evidence: str


class CreatorReview(BaseModel):
    bursts: List[BurstCheck]
    encouraging_ids: List[str]     # ids of the creator's community messages that support or encourage other creators
    tone_score: int                # 0–100: 100 = fully bought in and energetic, 50 = neutral, 0 = checked out / hostile
    tone_label: Literal["bought_in", "positive", "neutral", "frustrated", "checked_out", "no_messages"]
    tone_reason: str
    goals: List[Goal]
    commitments: List[Commitment]


CREATOR_PROMPT = """You review one UGC creator on a short-form video campaign ({campaign}). Creators post videos daily and are paid on
views; a coach checks in on them in a private channel. You get the last ~10 days: their private channel with the coach (who: Coach,
Staff or Creator), the creator's own messages in community channels (general, wins, suggestions), unique videos posted per day
(LaunchPoint: videos, views and video titles per day, plus month-to-date views, videos and best video), whether they attended office hours / the group call, and goals and open commitments found on earlier days.

Return:
1. bursts: for each coach/staff message burst listed in coach_bursts, needs_reply = true if it ends with a question to the creator
   or an action step the creator should take (e.g. "post 3 today", "send me your hook", "can you join OH?"). Pure announcements,
   praise or sign-offs with nothing asked are false.
2. encouraging_ids: ids of the creator's community messages that support, congratulate, help or hype up OTHER creators.
3. tone_score / tone_label / tone_reason: how bought in the creator sounds across ALL their messages (enthusiasm, ownership,
   responsiveness to feedback vs complaints, excuses, disengagement). no_messages + 50 if they wrote nothing.
4. goals: goals the CREATOR set for themselves (targets for posts, views, earnings, habits). Not instructions from the coach.
   Keep every known goal unless it is clearly replaced; update its status from the posting numbers and messages:
   met, on_track, behind, missed (deadline passed and not met), unclear (can't be measured from what you have).
5. commitments: ONLY two kinds (kind = posting / call): posting cadence (how many videos or how often they'll post: "I'll post 3
   tomorrow", "back to daily posting", "5 a day this week") and attending calls (office hours, group calls, 1:1s: "I'll be at OH",
   "see you on the group call"). A posting commitment is ONLY a number or frequency of videos with no format attached.
   If the promise names a format, workflow, video type, series or style, it is NOT a commitment, even with a number in it
   ("post 5 pixar a day", "2 website builder videos tomorrow", "3 skits tonight" are not tracked).
   Do NOT track specific workflows, formats, video types, hooks, edits or anything else
   ("I'll try the website workflow", "will fix the hook tonight", "sending it in an hour" are not commitments). Drop any open
   commitment from earlier days that isn't one of these two kinds. Keep open ones from earlier days and update them. kept = the posts, attendance or later messages
   show they did it; broken = the due time passed and the evidence shows they didn't; pending = not due yet;
   unclear = can't be checked from what you have. Posting promises are checked against videos per day, call promises against
   attendance. Ignore vague pleasantries ("will do!", "ok I'll try") unless a concrete action follows.
Dates are YYYY-MM-DD in Eastern time. Keep evidence to one short line."""



def _review_key(payload):
    """The review is re-run only when something the creator did changed.
    View counts move every scan, so they're left out of the key: new messages, new videos, calls, coach messages,
    goals/commitments carried over, or a new day ("today") still bring a fresh review. A reused review was made with
    slightly older view counts."""
    p = json.loads(json.dumps(payload))
    for v in (p.get("posting_per_day") or {}).values():
        v.pop("views", None)
    mtd = p.get("month_to_date") or {}
    mtd.pop("views", None)
    mtd.pop("best_video_views", None)
    return _key("creator", p)


def review_creator(payload):
    """One creator's review, cached (see _review_key). payload: dict built by creators.review_payload."""
    key = _review_key(payload)
    cached = db.cache_get(key)
    if cached is None:
        out = _parse(config.MODEL_CREATOR, CreatorReview, CREATOR_PROMPT.replace("{campaign}", config.CAMPAIGN_NAME), json.dumps(payload, ensure_ascii=False),
                     max_tokens=6000)
        cached = out.model_dump()
        db.cache_put(key, cached)
    return cached
