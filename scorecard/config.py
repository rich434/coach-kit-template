"""Settings for one campaign's coach scorecard.

Everything campaign-specific (servers, coaches, channel and role naming, LaunchPoint program, check-in standard)
lives in campaigns/<name>.json; pick the file with CAMPAIGN=<name> (default: the only file in campaigns/).
Thresholds below are the defaults; a campaign file can override any of them under "thresholds".
"""
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent


def load_env():
    """Read KEY=value lines from ENV_FILE (if set) without overriding real env vars. On Railway, set variables directly."""
    path = os.environ.get("ENV_FILE")
    if path and Path(path).exists():
        for line in Path(path).read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env()


def _campaign_file():
    name = os.environ.get("CAMPAIGN", "").strip()
    files = sorted(p for d in ("campaigns", "campaigns/local") for p in (ROOT / d).glob("*.json")
                   if not p.name.startswith("_"))         # campaigns/local/ is gitignored: settings you keep private
    if name:
        local = ROOT / "campaigns" / "local" / f"{name}.json"
        return local if local.exists() else ROOT / "campaigns" / f"{name}.json"
    if len(files) == 1:
        return files[0]
    raise SystemExit(f"Set CAMPAIGN to one of: {', '.join(p.stem for p in files)}")


CAMPAIGN_FILE = _campaign_file()
C = json.loads(CAMPAIGN_FILE.read_text())

CAMPAIGN_NAME = C["name"]
CAMPAIGN_SLUG = CAMPAIGN_FILE.stem
ET = ZoneInfo(C.get("timezone", "America/New_York"))      # the campaign's clock (name kept from the original build)

# Servers. The creator server holds the coaches' team categories; the staff server (optional) holds each coach's
# channel with management (escalations) and their automations channel (call recaps).
CREATOR_GUILD = os.environ.get("CREATOR_GUILD_ID", C["creator_server"].get("id", ""))   # resolved by name when empty
CREATOR_GUILD_NAME = C["creator_server"]["name"]
_staff = C.get("staff_server") or {}
STAFF_GUILD = os.environ.get("STAFF_GUILD_ID", _staff.get("id", ""))
STAFF_GUILD_NAME = _staff.get("name", "")
STAFF_COACH_CATEGORY = _staff.get("coach_category", "")
AUTOMATIONS_CATEGORY_ID = str(_staff.get("automations_category_id", ""))
STAFF_ANNOUNCEMENT_CHANNELS = tuple(_staff.get("announcement_channels", []))

# LaunchPoint (read-only)
LAUNCHPOINT_API = "https://dashboard.launchpointhq.com/api/v1"
PROGRAM_ID = C.get("launchpoint_program_id", "")

# Naming patterns. {slug}, {first}, {name} are filled from the coach entry.
TEAM_CATEGORY_PATTERNS = C.get("team_categories", ["{first}'s Creators"])
TEAM_ROLE_PATTERN = C.get("team_role", "{first}'s Creators")
NEW_CREATOR_PARENT = C.get("new_creator_channel", "new-creators")     # threads under channels containing this = creator spaces
TEAM_CHANNEL_PREFIXES = tuple(C.get("team_channel_prefixes", ["📢", "🗣", "📆", "📚", "👥", "📜", "📣"]))
TRIAL_ROLE = C.get("trial_role", "")
SHARED_CREATOR_ROLE = C.get("shared_creator_role", "")

# Coaches: slug, first, name, emoji, optional staff_channel (their channel in the staff server)
COACHES = [{**c, "bts": c.get("staff_channel", "")} for c in C["coaches"]]


def _fill(pattern, coach):
    return pattern.format(slug=coach["slug"], first=coach["first"], name=coach["name"], bts=coach.get("bts") or coach["slug"])


def team_role(coach_or_slug):
    """The role that marks a coach's creators (lower case, as roles are compared)."""
    coach = coach_or_slug if isinstance(coach_or_slug, dict) else next(c for c in COACHES if c["slug"] == coach_or_slug)
    return _fill(TEAM_ROLE_PATTERN, coach).lower()


def team_categories(coach):
    return {_fill(p, coach) for p in TEAM_CATEGORY_PATTERNS}


def automations_name(coach):
    return _fill(_staff.get("automations_channel", "{bts}-automations"), coach)


# Members with any of these roles are staff; everyone else posting in a creator channel/thread is the creator.
ADMIN_ROLES = {r.lower() for r in C.get("admin_roles", ["admin"])}
STAFF_ROLES = {r.lower() for r in C.get("staff_roles", ["admin", "coach", "content strategist", "campaign manager"])}

UPDATE_CHANNELS = tuple(C.get("update_channels", []))
COMMUNITY_CHANNELS = tuple(C.get("community_channels", []))
WINS_CHANNELS = tuple(C.get("wins_channels", []))
CAMPAIGN_ANNOUNCEMENT_CHANNELS = tuple(C.get("campaign_announcement_channels", []))

# Check-in standard when a coach has posted no schedule image
SOP_CHECKINS = C.get("sop_checkins", ["12:00", "17:00", "21:00"])
SOP_TIMEZONE = C.get("timezone", "America/New_York")
MANUAL_SCHEDULES = C.get("manual_schedules", [])
# Welcome message coaches copy for new creators ({first} = their first name); empty = no template shown
WELCOME_MESSAGE = C.get("welcome_message", "")

# Weekly group call (optional): attendance = CALL_MIN_SECONDS of it in voice
_gc = C.get("group_call") or {}
GROUP_CALL_DAYS = tuple(_gc.get("days", ()))      # datetime.weekday(): 0 = Monday
GROUP_CALL_START = _gc.get("start", "21:00")
GROUP_CALL_END = _gc.get("end", "21:30")
CALL_HOSTS = [str(h) for h in C.get("call_hosts", [])]

# Thresholds (defaults); override per campaign under "thresholds"
CHECKIN_BEFORE_MIN = 30
CHECKIN_AFTER_MIN = 60
REPLY_HOURS = 15
FIRST_CONTACT_HOURS = 24
QUIET_HOURS = 24
FOLLOWUP_HOURS = 24
REENGAGE_HOURS = 48
ESCALATE_HOURS = 72
ESCALATE_DEADLINE_HOURS = 96
ESCALATE_EARLIEST_HOURS = 48
PUSH_HOURS = 12
OH_LAST_REMINDER_MIN = 20
CALL_MIN_SECONDS = 600
VIRAL_VIEWS = 10_000
MEGA_VIEWS = 1_000_000
LP_RECHECK_DAYS = 7
RESCORE_DAYS = 5
CREATOR_REPLY_HOURS = 24
LOW_ACCOUNT_VIEWS = 200
LOW_ACCOUNT_MIN_POSTS = 3
SHOUTOUT_VIEWS = 25_000
CREATOR_AI_WORKERS = 8
for _k, _v in (C.get("thresholds") or {}).items():
    if _k.upper() not in globals():
        raise SystemExit(f"{CAMPAIGN_FILE.name}: unknown threshold {_k}")
    globals()[_k.upper()] = _v

TRACKED_PLATFORMS = ("instagram", "tiktok", "youtube", "facebook")

# Claude models: Haiku for simple yes/no checks, Opus for schedule images and judgment calls
MODEL_CHECKS = os.environ.get("SCORECARD_MODEL_CHECKS", "claude-haiku-5-5")
MODEL_CREATOR = os.environ.get("SCORECARD_MODEL_CREATOR", "claude-haiku-5-5")
MODEL_VISION = os.environ.get("SCORECARD_MODEL_VISION", "claude-opus-5-5")
MODEL_JUDGE = os.environ.get("SCORECARD_MODEL_JUDGE", "claude-opus-5-5")

DATABASE_URL = os.environ.get("DATABASE_URL") or f"sqlite:///{ROOT / (CAMPAIGN_SLUG + '.db')}"
