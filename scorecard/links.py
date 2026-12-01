"""Coach page keys. Each coach's link is ?key=<coach_key(slug)>; the keys come from COACH_LINK_SECRET (and the
campaign), so one secret can't open another campaign's pages and changing it revokes every link."""
import hashlib
import hmac
import os

from . import config


def coach_key(slug):
    secret = os.environ.get("COACH_LINK_SECRET", "")
    if len(secret) < 16:
        raise SystemExit("COACH_LINK_SECRET is missing or shorter than 16 characters")
    msg = f"{config.CAMPAIGN_SLUG}:coach:{slug}".encode()
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()[:24]
