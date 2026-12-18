"""
One small HTTP helper for every venue: retries, polite pacing, and a raw-response cache.

Every response is saved to samebet/raw/ exactly as the API returned it, so a rerun reuses it
and anyone can check where a number came from.
"""
import hashlib, json, os, time
import requests

from . import config

_last = {}
_session = requests.Session()
_session.headers["User-Agent"] = "samebet/0.1 (Princeton ECE 473 class project)"
LOG = []   # (venue, url, status) for the run log


def _cache_path(venue, url, params):
    key = json.dumps([url, sorted((params or {}).items())], default=str)
    h = hashlib.sha1(key.encode()).hexdigest()[:20]
    return os.path.join(config.RAW, venue, h + ".json")


def _now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def get_json(venue, url, params=None, headers=None, rate=5.0, cache=True, tries=6, timing=None):
    """GET url and return its JSON (None on 404 or repeated failure).
    timing: optional dict, filled with when the last attempt was sent ("req") and its answer
    arrived ("recv"), both UTC with milliseconds, plus the HTTP status."""
    path = _cache_path(venue, url, params)
    if cache and os.path.exists(path):
        with open(path) as f:
            return json.load(f)["body"]
    for attempt in range(tries):
        wait = 1.0 / rate - (time.monotonic() - _last.get(venue, 0))
        if wait > 0:
            time.sleep(wait)
        _last[venue] = time.monotonic()
        if timing is not None:
            timing["req"] = _now()
        try:
            r = _session.get(url, params=params, headers=headers, timeout=60)
            if timing is not None:
                timing["recv"], timing["status"] = _now(), r.status_code
        except requests.RequestException as e:
            LOG.append((venue, url, f"error {type(e).__name__}"))
            time.sleep(min(30, 2 ** attempt))
            continue
        LOG.append((venue, r.url.split("?")[0], r.status_code))
        if r.status_code == 200:
            body = r.json()
            if cache:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path + ".tmp", "w") as f:
                    json.dump({"url": url, "params": params, "body": body}, f)
                os.replace(path + ".tmp", path)
            return body
        if r.status_code in (400, 401, 403, 404):
            return None
        time.sleep(min(30, 2 ** attempt))   # 429 or 5xx: back off and retry
    return None
