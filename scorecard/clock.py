"""The scan's clock. Normally the real time. A re-score from saved data sets it to when that data
was pulled, so "no reply yet after N h" and "silent for 24 h" are judged against the data's own moment, not hours later."""
import time
from datetime import datetime

from . import config

_fixed = None


def set_fixed(ts):
    global _fixed
    _fixed = ts


def now():
    return _fixed if _fixed is not None else time.time()


def now_et():
    return datetime.fromtimestamp(now(), config.ET)


def today():
    return now_et().date()
