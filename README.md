# Coach kit

**A private page for a UGC coach: who's waiting on you, who to welcome, who isn't posting, and how your creators did this week.**

It reads your creator Discord server and your LaunchPoint program, and shows only **your** creators. It never posts
to creators, kicks anyone, or changes anything on Discord or LaunchPoint.

> The screenshots below use made-up demo data.

![The top of the coach page](docs/img/today.png)

---

## What you see

### 1. Today

Four numbers at the top, refreshed every 2 minutes:

| Tile | Meaning |
| --- | --- |
| **Asking you something** | Creators who asked you a question and haven't had an answer (the + number: other messages still waiting) |
| **New creators to welcome** | Creators who joined in the last 7 days and haven't heard from staff yet |
| **Creators you messaged today** | How many of your creators you've written to today |
| **Creators posted today** | How many posted a video today (as of the last scan) |

### 2. Your reply inbox

Creators who wrote last and are still waiting, longest wait first. It's split in two:

- **Asks you something:** a question, an @ of you, a problem, pay, leaving, or a long message.
- **Other replies:** everything else that still needs an answer.

"ok", "thanks" and emoji don't count as waiting. Reacting to the message, or pressing **Mark read**, clears it.
**Open in Discord** takes you straight to the message.

![Reply inbox](docs/img/inbox.png)

### 3. New creators to welcome

Creators whose channel opened in the last 7 days with no staff message yet (red after 24 hours). If your campaign
file has a `welcome_message`, it's shown ready to copy, with the creator's first name filled in.

### 4. Posting checks

Who needs a nudge, as of the last scan:

| Group | Meaning |
| --- | --- |
| 🔴 3+ days with no post | Posted before, nothing for 3 days or more |
| 🔴 Past day 5, no first post | Joined 5+ days ago and still no video |
| 🟠 Missed yesterday | No video yesterday |
| 🟡 Day 3–5, first post due | No video yet, should be soon |
| ⚪ Warming up | Joined in the last 2 days, or said they're warming up |

![Welcomes and posting checks](docs/img/posting.png)

### 5. Your numbers

This month's views, videos and creators, then the week: reply times, check-ins, calls, posting, top videos, and a
**What to fix** list.

![Your numbers](docs/img/numbers.png)

### 6. Your creators

One row per creator: views, videos, CPM, buy-in, last message and last post. Flags under each name show what needs
attention: *3+ days idle*, *missed yesterday*, *no first post*, *warming up*, *asked you something*.

![Creators table](docs/img/creators.png)

### Works on your phone

Add the link to your home screen and it opens like an app.

<img src="docs/img/phone.png" alt="The page on a phone" width="320">

---

## How it works

```
Discord (your creator server) ─┐
                               ├─► worker: scans 5× a day + listens live ─► database ─► your page
LaunchPoint (your program)  ───┘
```

- **worker** (`worker.py`) scans Discord and LaunchPoint at 6 AM, 12 PM, 4 PM, 8 PM and 11 PM, and listens to Discord
  between scans so the inbox stays live. It also logs who joins your voice calls.
- **dashboard** (`dashboard.py`) is your page. Your link has a private key in it, so only you can open it.
- Everything runs on your own Railway account with your own bot and your own LaunchPoint key.

---

## Set up your own

Step by step, about 20 minutes: **[COACH_SETUP.md](COACH_SETUP.md)**.

In short:

1. Click **Use this template** above → make a **private** copy.
2. Copy `campaigns/_example.json` to `campaigns/me.json` and fill in your campaign's details and your name.
3. On Railway: a Postgres database + two services from your repo (dashboard and worker).
4. Open the dashboard's deploy log: your private link is the first line.

You need:

- A Discord bot in your creator server that can **read** your creators' channels (no admin permissions).
- Your LaunchPoint API key.
- A Railway account (about $5/month).
- Optional: an Anthropic API key, for smarter reply checks.

---

## Reference

### The campaign file

`campaigns/<campaign>.json` holds everything about your campaign. Start from one of the two examples:

- `campaigns/_example.json`: one "<First>'s Creators" category and role per coach, no staff server.
- `campaigns/_example_staff_server.json`: team roles like `brand-<slug>`, a trial role, and a staff server where call
  recaps are posted.

Settings you'd rather not commit can go in `campaigns/local/<campaign>.json` (gitignored); `CAMPAIGN=<campaign>`
looks there first.

| Setting | What it is |
| --- | --- |
| `creator_server` | Discord server the creators are in (`name`, optional `id`) |
| `staff_server` | Optional. Coach ↔ management server: `coach_category`, each coach's `staff_channel`, and the `automations_channel` pattern for call recaps. `null` = no recaps |
| `launchpoint_program_id` | Your LaunchPoint program (views, CPM, onboarding queue) |
| `team_categories` | Discord categories that hold a coach's creator channels, e.g. `"{first}'s Creators"` |
| `team_role` | Role that marks a coach's creators, e.g. `"{first}'s Creators"` or `"brand-{slug}"` |
| `new_creator_channel` | Threads under channels whose name contains this count as creator spaces |
| `staff_roles`, `admin_roles` | Roles treated as staff, not creators |
| `community_channels`, `wins_channels`, `campaign_announcement_channels`, `update_channels` | Channels read for the community, wins and announcement numbers |
| `sop_checkins`, `group_call`, `call_hosts` | Check-in times used when a coach posts no schedule; optional weekly group call |
| `welcome_message` | Welcome text shown ready to copy (`{first}` = creator's first name) |
| `thresholds` | Overrides for any default in `scorecard/config.py`, e.g. `{"reply_hours": 12}` |
| `coaches` | `slug`, `first`, `name`, `emoji`, optional `staff_channel` |

Patterns can use `{slug}`, `{first}` and `{name}`.

### Variables

| Variable | Where | What |
| --- | --- | --- |
| `CAMPAIGN` | both | Name of your campaign file (`me` for `campaigns/me.json`) |
| `DATABASE_URL` | both | Postgres on Railway; defaults to a local `<campaign>.db` file |
| `COACH_LINK_SECRET` | dashboard | 16+ random characters; changing it changes your link |
| `DISCORD_TOKEN` | worker | Your bot's token |
| `LAUNCHPOINT_API_KEY` | worker | Your LaunchPoint key |
| `ANTHROPIC_API_KEY` | worker | Optional |
| `SCAN_HOURS` | worker | Optional, e.g. `8,14,20` |
| `NOTIFY_MODE` | worker | `live` to post call recaps (needs `staff_server`) |

### Bot permissions (and nothing more)

- Creator server: **View Channel** + **Read Message History** on your team categories, creator channels and the
  community/announcement channels. Intents: **Server Members**, **Message Content**, Voice States.
- Staff server (only if used): View + Read History on the coaches' channels; **Send Messages** only in the
  automations channels.
- No Manage, Kick, Ban, Moderate or Administrator permission anywhere. Invite link permissions: `66560`.
- Creator channels with their own permissions need the bot's role added (View + Read History).

### Run it on your computer

```bash
git clone https://github.com/<you>/<your-repo>.git && cd <your-repo>
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
printf 'CAMPAIGN=me\nDISCORD_TOKEN=...\nLAUNCHPOINT_API_KEY=...\n' > .env      # never commit .env
ENV_FILE=.env .venv/bin/python run_daily.py --no-ai --days 1
ENV_FILE=.env LOCAL_NO_KEY=1 .venv/bin/streamlit run dashboard.py --server.address 127.0.0.1
```

`python test_kit.py` runs the checks, including one that fails if any code tries to write to Discord or LaunchPoint.
