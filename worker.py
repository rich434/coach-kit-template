"""One always-on process for a coach's own setup: runs the voice listener (call tracking, recaps, live messages) and
the daily scan on a schedule, so Railway needs just two services (this + the dashboard) and no cron job.

  SCAN_HOURS   hours (campaign time zone) to start a scan, default "6,12,16,20,23"
  python worker.py

The scan runs as its own process (run_daily.py); a scan that's still going when the next hour comes is not started
twice. The listener is restarted if it exits. Nothing here posts or changes anything on Discord or LaunchPoint.
"""
import os
import subprocess
import sys
import time
from datetime import datetime

from scorecard import config, db

HOURS = sorted({int(h) for h in os.environ.get("SCAN_HOURS", "6,12,16,20,23").split(",") if h.strip()})
HERE = os.path.dirname(os.path.abspath(__file__))


def log(msg):
    print(f"{datetime.now(config.ET):%Y-%m-%d %H:%M:%S} worker  {msg}", flush=True)


def start(script, *args):
    return subprocess.Popen([sys.executable, os.path.join(HERE, script), *args], cwd=HERE)


def main():
    db.engine()                                    # create tables before either child starts
    listener = start("voice_logger.py") if os.environ.get("DISCORD_TOKEN") else None
    scan, last_slot = None, None
    # first deploy: no finished scan yet → start one now instead of waiting for the next slot
    with db.engine().connect() as c:
        never = c.execute(db.runs.select().where(db.runs.c.status == "ok").limit(1)).first() is None
    if never:
        log("No finished scan yet: starting one now")
        scan = start("run_daily.py")
    log(f"Scans at {', '.join(f'{h}:00' for h in HOURS)} ({config.ET.key})")
    while True:
        now = datetime.now(config.ET)
        slot = (now.date(), now.hour)
        if now.hour in HOURS and slot != last_slot:
            last_slot = slot
            if scan is not None and scan.poll() is None:
                log("Previous scan still running: skipping this slot")
            else:
                log("Starting scan")
                scan = start("run_daily.py")
        if scan is not None and scan.poll() is not None:
            log(f"Scan finished (exit {scan.returncode})")
            scan = None
        if listener is not None and listener.poll() is not None:
            log(f"Listener exited ({listener.returncode}); restarting in 30 s")
            time.sleep(30)
            listener = start("voice_logger.py")
        time.sleep(20)


if __name__ == "__main__":
    main()
