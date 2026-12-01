# Coach kit

A coach-only scorecard for any Launchpoint campaign. It was cut down from a larger admin
scorecard and keeps only what a coach uses day to day:

- **Their own page** (`dashboard.py`). Each coach's link opens only their own page; there is no admin or
  all-coaches view and no coach ranking. Top to bottom:
  - **Today:** creators asking them something, new creators to welcome, creators they've messaged today, creators
    who posted today. Refreshes every 2 minutes.
  - **Asks you something / Other replies waiting:** creators who spoke last, longest wait first. "Asks" = a
    question, an @ of the coach, a problem, pay or leaving, or a long message. "ok", "thanks" and emoji are left out;
    a coach reaction clears an item. Open in Discord or Mark read (hidden until they write again).
  - **New creators to welcome:** spaces opened in the last 7 days with no staff message yet (red after 24 h), plus
    a copyable `welcome_message` from the campaign file if one is set.
  - **Posting checks:** 3+ days with no post, past day 5 with no first post (P4), missed yesterday, day 3–5 first
    post due, warming up.
  - **This month:** their own views, videos, creators and views per video.
  - **Their numbers** for the week, **What to fix**, and the **creators table**, with flags under each name
    (idle, missed yesterday, no first post, warming up, asked you something).
  `scorecard/coach_live.py` builds these lists; `scorecard/spaces.py` saves the snapshot they need on every scan.
  Messages are live when the voice listener's live capture runs; posts are as of the last scan.
- **The daily scan** (`run_daily.py`): reads Discord and LaunchPoint and scores every coach.
- **Call tracking and recaps** (`voice_logger.py`): logs voice joins and leaves on the creator server. If the campaign
  has a staff server, it posts a recap to each coach's automations channel after their office hours and the group call.

Left out on purpose: cuts, offboarding, `/pass`, `/relegate`, the coach draft, the QCL tracker, the CPM review,
messages to management, coach themes and meeting attendance. Nothing here can kick anyone, change a role, a channel
or a thread, or write to LaunchPoint. The only things it writes are its own database and the call recaps.

## One campaign = one settings file

`campaigns/<campaign>.json` holds everything campaign-specific. Start from `campaigns/_example.json` (one
"<First>'s Creators" category and role per coach, no staff server) or `campaigns/_example_staff_server.json` (team
roles like `brand-<slug>`, a trial role, a staff server for call recaps). Settings you'd rather not commit can go in
`campaigns/local/<campaign>.json` (gitignored); `CAMPAIGN=<campaign>` finds them there first.

| Setting | What it is |
| --- | --- |
| `creator_server` | Discord server the creators are in (`name`, optional `id`) |
| `staff_server` | Optional. Coach ↔ management server: `coach_category` + each coach's `staff_channel` (ghosting escalations are checked there), `automations_channel` pattern for recaps. `null` = no escalation metric, no recaps |
| `launchpoint_program_id` | The campaign's LaunchPoint program (views, CPM, onboarding queue) |
| `team_categories` | Discord categories that hold a coach's creator channels, e.g. `"{first}'s Creators"` |
| `team_role` | Role that marks a coach's creators, e.g. `"{first}'s Creators"` or `"brand-{slug}"` |
| `new_creator_channel` | Threads under channels whose name contains this count as creator spaces (trial threads) |
| `staff_roles`, `admin_roles` | Roles treated as staff (not creators) |
| `community_channels`, `wins_channels`, `campaign_announcement_channels`, `update_channels` | Channel names read for the community, wins and announcement metrics |
| `sop_checkins`, `group_call`, `call_hosts` | Check-in standard when a coach posts no schedule; optional weekly group call |
| `thresholds` | Overrides for any default in `scorecard/config.py`, e.g. `{"reply_hours": 12}` |
| `coaches` | `slug`, `first`, `name`, `emoji`, optional `staff_channel` |

Patterns can use `{slug}`, `{first}`, `{name}`.

Coaches setting up their own copy: see **[COACH_SETUP.md](COACH_SETUP.md)**.

## Run it on a Mac

```bash
cd coach-kit
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
CAMPAIGN=<campaign> ENV_FILE=.env .venv/bin/python run_daily.py --no-ai --days 1
CAMPAIGN=<campaign> COACH_LINK_SECRET=<secret> .venv/bin/streamlit run dashboard.py
CAMPAIGN=<campaign> COACH_LINK_SECRET=<secret> .venv/bin/python coach_links.py https://<dashboard-domain>
```

Variables: `CAMPAIGN`, `DISCORD_TOKEN`, `LAUNCHPOINT_API_KEY`, `ANTHROPIC_API_KEY` (reply, answer and creator
checks; skip with `--no-ai`), `DATABASE_URL` (default: `<campaign>.db` here), `COACH_LINK_SECRET` (dashboard only,
16+ characters), `NOTIFY_MODE` (`dry` / `live` / `off`, voice listener).

## Permissions it needs (and nothing more)

Use its **own Discord bot**, not RichBot (RichBot has Manage Roles / Manage Channels and, in some servers,
Administrator):

- Creator server: **View Channel** + **Read Message History** on the coach team categories, their creator channels
  and the community/announcement channels. Intents: Server Members, Message Content (for live capture), Voice States.
- Staff server (only if used): View + Read History on the coaches' channels; **Send Messages** only in the
  automations channels (recaps).
- No Manage, Kick, Ban, Moderate or Administrator permission anywhere. Invite it with
  `permissions=66560` (View Channel + Read Message History), then give Send Messages on the automations channels
  only.
- Per-creator channels with their own permissions need the bot's role added (View + History), as RichBot did.

LaunchPoint: a key that can read the campaign's program (creators, posts, onboarding). The code never calls a write
endpoint.

## Deploy (Railway)

Two services from this repo plus Postgres, all with the same `CAMPAIGN` and `DATABASE_URL`:

| Service | Start command | Notes |
| --- | --- | --- |
| dashboard | `python coach_links.py; streamlit run dashboard.py --server.port $PORT --server.address 0.0.0.0 --server.headless true` | domain on; `COACH_LINK_SECRET`; prints the coach links to its deploy log |
| worker | `python worker.py` | always on, 1 replica; `DISCORD_TOKEN`, `LAUNCHPOINT_API_KEY`, optional `ANTHROPIC_API_KEY`, `SCAN_HOURS` |

`worker.py` runs the call listener and the scans (`SCAN_HOURS`, default 6,12,16,20,23 in the campaign's time zone).
Step by step for a coach: [COACH_SETUP.md](COACH_SETUP.md).
