"""Read-only LaunchPoint Public API client (key scoped to the campaign's program)."""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config

PAGE_WORKERS = 3     # pages fetched at once: each page takes ~2 s whatever its size, and the key allows
                     # 100 requests a minute, so 3 at a time (~80/min) cuts the posts pull from ~9 min to ~3


class LaunchPoint:
    def __init__(self, key=None):
        self.key = key or os.environ["LAUNCHPOINT_API_KEY"]

    def get(self, path, params=None):
        """GET. In a daily run every answer is saved as it arrives, and a resumed run or a re-score is served the
        saved answer instead of asking LaunchPoint again (flags in discord_api: SAVE_PULLS, REUSE_FROM)."""
        from . import discord_api as D
        url = config.LAUNCHPOINT_API + path
        if params:
            url += "?" + urllib.parse.urlencode(params, doseq=True)
        if not (D.SAVE_PULLS or D.REUSE_FROM is not None):
            return self._get(url, path)
        import hashlib
        from . import db
        key = hashlib.sha256(("launchpoint " + url).encode()).hexdigest()
        if D.REUSE_FROM is not None:
            try:
                hit = db.pull_get(key, D.REUSE_FROM)
            except Exception:
                hit = None
            if hit is not None:
                D.PULL_STATS["reused"] += 1
                return hit
        out = self._get(url, path)
        D.PULL_STATS["asked"] += 1
        if D.SAVE_PULLS:
            try:
                db.pull_put(key, out)
            except Exception:
                pass
        return out

    def _get(self, url, path):
        for attempt in range(6):
            req = urllib.request.Request(url, headers={"x-api-key": self.key, "User-Agent": "coach-scorecard/1.0",
                                                       "Accept": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                if e.code == 429:   # 100 requests/minute per key
                    time.sleep(10)
                    continue
                if e.code >= 500:
                    time.sleep(3 * (attempt + 1))
                    continue
                raise RuntimeError(f"LaunchPoint GET {path}: HTTP {e.code} {e.read()[:200]!r}")
            except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
                # dropped connection / reset / timeout (Nov 13, 9 PM scan: "Connection reset by peer"): wait and retry
                if attempt == 5:
                    raise RuntimeError(f"LaunchPoint GET {path}: {e}")
                time.sleep(5 * (attempt + 1))
                continue
        raise RuntimeError(f"LaunchPoint GET {path}: gave up after retries")

    def creators(self):
        """All creators visible to the key (paged by 100, the largest page this route accepts)."""
        out, page = [], 1
        while True:
            body = self.get("/creators", {"limit": 100, "page": page})
            out += body.get("data", [])
            if len(body.get("data", [])) < 100:
                return out
            page += 1

    def posts(self, from_date, to_date):
        """Program posts uploaded between the dates (YYYY-MM-DD, inclusive). Excluded posts are not returned.
        Page 1 gives the page count; the rest are fetched PAGE_WORKERS at a time. A post that shifts between pages
        while they're read is kept once."""
        from concurrent.futures import ThreadPoolExecutor
        q = {"program": config.PROGRAM_ID, "fromDate": from_date, "toDate": to_date, "limit": 500}
        first = self.get("/posts", {**q, "page": 1})
        pages = [first.get("data", [])]
        n = first.get("totalPages", 1) or 1
        if n > 1 and pages[0]:
            with ThreadPoolExecutor(PAGE_WORKERS) as ex:
                pages += list(ex.map(lambda pg: self.get("/posts", {**q, "page": pg}).get("data", []), range(2, n + 1)))
        out, seen = [], set()
        for page in pages:
            for p in page:
                if p.get("id") not in seen:
                    seen.add(p.get("id"))
                    out.append(p)
        return out


def discord_handles(creator):
    """Lower-case Discord usernames a creator linked on the program."""
    handles = set()
    for camp in creator.get("campaigns", []):
        if camp.get("programId") == config.PROGRAM_ID:
            for h in camp.get("handles", []):
                if h.get("platform") == "discord" and h.get("handle"):
                    handles.add(h["handle"].lstrip("@").lower())
    return handles


def active_on_program(creator):
    return any(c.get("programId") == config.PROGRAM_ID and c.get("contractStatus") == "active"
               for c in creator.get("campaigns", []))
