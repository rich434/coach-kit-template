"""Print each coach's private dashboard link. Usage: CAMPAIGN=<name> COACH_LINK_SECRET=... python coach_links.py [base url]
On Railway the base url defaults to the service's domain; the dashboard's start command runs this first, so the link
is in the deploy log (visible only to people in the Railway project). Never post the links anywhere shared."""
import os
import sys

from scorecard import config
from scorecard.links import coach_key

if __name__ == "__main__":
    dom = os.environ.get("RAILWAY_PUBLIC_DOMAIN")      # set by Railway once the service has a domain
    base = (sys.argv[1] if len(sys.argv) > 1 else f"https://{dom}" if dom else "http://localhost:8501").rstrip("/")
    for c in config.COACHES:
        print(f"{c['name']:<24} {base}/?key={coach_key(c['slug'])}")
