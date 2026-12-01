# Set up your own coach page

This repo is an example. You make your own copy, change it however you like, and run it on your own Railway account.
You end up with a private page that shows who's waiting on your reply, new creators to welcome, who hasn't posted,
and your week's numbers. It only reads Discord and LaunchPoint: it never posts to creators, kicks or changes anything.
The only message it sends is a call recap to your own automations channel, if you set one up.

## What you need

| What | Notes |
| --- | --- |
| Your Discord bot, already in the creator server | **Server Members Intent** and **Message Content Intent** on (Developer Portal → your bot → Bot). Its role needs View Channel + Read Message History on your team categories and the community channels |
| Your bot token | The one you already use. Don't press Reset Token unless you mean to replace it everywhere |
| Your LaunchPoint API key | From your program admin. Treat it like a password |
| A Railway account | railway.app, Hobby plan (about $5/month for this) |
| An Anthropic API key (optional) | console.anthropic.com. Without it, replies are checked with simple rules instead of Claude |

## 1. Your own copy of the code

On this repo's GitHub page click **Use this template** → **Create a new repository** → name it, set it
to **Private** → **Create**. It's now your codebase: nothing you change touches the original, and its changes don't
reach yours unless you copy them in.

## 2. Your settings file

In your new repo, copy `campaigns/_example.json` (or `_example_staff_server.json` if your campaign has a staff
server) to `campaigns/me.json` (GitHub: open the file → copy its contents → **Add file** → **Create new file**).
Your program admin gives you the campaign's values (server name, LaunchPoint program ID, category and role names,
channels). In `me.json`:

- In `coaches`, put only yourself.
- `welcome_message`: the welcome you send new creators (`{first}` becomes their first name), or leave it empty.
- `staff_server`: set to `null` unless your bot is also in the staff server and you want call recaps in your automations channel.

It holds no secrets, so commit it. Keys go in Railway (step 3), never in the repo.

## 3. Railway

1. railway.app → **New Project** → **Deploy from GitHub repo** → your repo. This first service is the **dashboard**.
2. In the project: **+ New** → **Database** → **PostgreSQL**.
3. **+ New** → **GitHub Repo** → your repo again. Rename this one **worker**.

Variables (each service's **Variables** tab; paste values yourself, never into chat):

| Variable | dashboard | worker |
| --- | --- | --- |
| `CAMPAIGN` = `me` | ✓ | ✓ |
| `DATABASE_URL` → **Add reference** → Postgres → `DATABASE_URL` | ✓ | ✓ |
| `COACH_LINK_SECRET` = 20+ random characters (password manager) | ✓ | |
| `DISCORD_TOKEN` | | ✓ |
| `LAUNCHPOINT_API_KEY` | | ✓ |
| `ANTHROPIC_API_KEY` (optional) | | ✓ |
| `NOTIFY_MODE` = `live` (only if you set up `staff_server` for recaps) | | ✓ |

Settings:

| | Start command | Other |
| --- | --- | --- |
| dashboard | `python coach_links.py; streamlit run dashboard.py --server.port $PORT --server.address 0.0.0.0 --server.headless true` | **Networking → Generate Domain** (before the first deploy finishes, or redeploy after) |
| worker | `python worker.py` | No domain, no cron. Restart policy **Always**, **1 replica** |

The worker runs the call listener all the time and a scan at 6 AM, 12 PM, 4 PM, 8 PM and 11 PM (change with
`SCAN_HOURS`, e.g. `8,14,20`). On the first deploy it scans right away; that takes a few minutes. Its log should end
the scan with `Done.` and a `LaunchPoint:` line saying how many of your creators' videos were matched. If it says it
can't read some channels, ask your program admin to give your bot's role access to them.

## 4. Your link

Open the dashboard service → **Deployments** → the latest one → **Deploy Logs**. The first line is your name and a
link ending in `?key=…`. That's your page: bookmark it and add it to your phone's home screen. Don't share it:
anyone with the link sees your creators. Changing `COACH_LINK_SECRET` replaces the link.

## Changing things

It's your code. Thresholds (reply hours, check-in times…) are in `me.json` under `thresholds`
(see `scorecard/config.py` for names and defaults). The page is `dashboard.py`; the lists at the top come from
`scorecard/coach_live.py`. Push to your repo and Railway redeploys.

## Try it on your Mac first (optional)

```bash
git clone https://github.com/<you>/<your-repo>.git && cd <your-repo>
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
printf 'CAMPAIGN=me\nDISCORD_TOKEN=...\nLAUNCHPOINT_API_KEY=...\n' > .env      # never commit .env
ENV_FILE=.env .venv/bin/python run_daily.py --days 1
ENV_FILE=.env LOCAL_NO_KEY=1 .venv/bin/streamlit run dashboard.py --server.address 127.0.0.1
```
