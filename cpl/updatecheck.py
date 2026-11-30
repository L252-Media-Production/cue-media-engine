"""Update notice (2.9.2): once a day, ask the download site whether a newer release exists. Notice only: it never downloads, installs or
restarts anything, never touches Health, push, Companion or the audio, and shows nothing when there is no update.

  * One plain HTTPS GET of LATEST_URL (`latest.json`, staged by packaging/stage-download-tree.py: {"version", "published", "release_url",
    "files"}), `User-Agent: CueME/<version>`, no other identifiers, 10 s timeout, at most 64 KB, JSON only. Anything else is ignored.
  * Schedule: the first request a random 1 to 10 minutes after start (a rack of machines does not ask together), then every 24 hours; a slot
    whose request failed is tried once more after 1 hour. config.json `update_check: false` = no request at all.
  * It runs on its own daemon thread (`start()`), never in the main tick or on the event loop; tests drive `step()` with the fake clock and
    pass `fetch` / `rand` / `log`. Failures are silent for the user: one `log` line per failure kind per day.
"""
import json, random, re, socket, threading, urllib.error, urllib.request
from datetime import datetime, timezone
from urllib.parse import urlsplit

from cpl import clock

LATEST_URL = "https://dl.cuemestage.com/cue-media-engine/latest/latest.json"
TIMEOUT_S = 10.0
MAX_BYTES = 64 * 1024
FIRST_MIN_S, FIRST_MAX_S = 60.0, 600.0       # the first request: a random delay of 1 to 10 minutes after start
EVERY_S = 24 * 3600.0                        # then once a day
RETRY_S = 3600.0                             # a failed slot is tried once more after an hour
IDLE_S = 60.0                                # the thread wakes at least this often (cheap: a comparison)
BUSY_S = 5.0                                 # a track is being started: ask again this much later
LOG_EVERY_S = 24 * 3600.0                    # a failure kind is logged at most once a day
_VER_RE = re.compile(r"\d{1,6}(?:\.\d{1,6}){0,3}")


class Refused(Exception):
    """The answer is not usable. `kind` is the failure kind (one log line per kind per day)."""

    def __init__(self, kind, detail=""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind


def parse_version(s):
    """'2.9.10' -> (2, 9, 10). None for anything else: a pre-release ('2.9.2~rc1', '2.9.2-rc1'), letters, empty, not a string."""
    if not isinstance(s, str) or not _VER_RE.fullmatch(s):
        return None
    return tuple(int(x) for x in s.split("."))


def is_newer(latest, installed):
    """True only when both are plain release numbers and `latest` is higher (2.9.10 > 2.9.9, 2.10.0 > 2.9.9; 2.9 == 2.9.0)."""
    a, b = parse_version(latest), parse_version(installed)
    if a is None or b is None:
        return False
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def safe_release_url(u):
    """The release page link, checked before it goes into the page: https, a host, one line, no quotes or angle brackets. Else None."""
    if not isinstance(u, str) or not 0 < len(u) <= 2048 or any(c.isspace() or ord(c) < 32 or c in "\"'<>\\`" for c in u):
        return None
    try:
        p = urlsplit(u)
        p.port
    except ValueError:
        return None
    if p.scheme != "https" or not p.hostname or p.username or p.password:
        return None
    return u


def parse_doc(raw):
    """The bytes of latest.json -> (version, release_url). Raises Refused for anything unusable."""
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Refused("json", "not valid JSON")
    if not isinstance(doc, dict):
        raise Refused("json", "not a JSON object")
    ver = doc.get("version")
    if parse_version(ver) is None:
        raise Refused("version", "no plain release number")
    url = safe_release_url(doc.get("release_url"))
    if url is None:
        raise Refused("release_url", "missing or not https")
    return ver, url


def http_get(url, user_agent, timeout=TIMEOUT_S, limit=MAX_BYTES):
    """The real request: GET with only a User-Agent and Accept header. Returns the body (bytes); raises Refused with the failure kind."""
    req = urllib.request.Request(url, headers={"User-Agent": user_agent, "Accept": "application/json"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if r.status != 200:
                raise Refused("http", f"HTTP {r.status}")
            ctype = (r.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                raise Refused("content_type", ctype or "none")
            body = r.read(limit + 1)
            if len(body) > limit:
                raise Refused("too_big", f"more than {limit} bytes")
            return body
    except Refused:
        raise
    except urllib.error.HTTPError as e:
        raise Refused("http", f"HTTP {e.code}")
    except (socket.timeout, TimeoutError):
        raise Refused("timeout")
    except urllib.error.URLError as e:
        if isinstance(e.reason, (socket.timeout, TimeoutError)):
            raise Refused("timeout")
        if isinstance(e.reason, socket.gaierror):
            raise Refused("dns", str(e.reason)[:80])
        raise Refused("network", str(e.reason)[:80])
    except (OSError, ValueError) as e:
        raise Refused("network", str(e)[:80])


class Checker:
    """The update notice. `enabled()` reads the setting (config.json `update_check`); `installed` is APP_VERSION.
    `fetch(url, user_agent)` returns the body or raises Refused; `rand(a, b)` picks the first delay; `log(msg)` gets the failure lines;
    `busy()` is True while a track is being started (the request then waits BUSY_S)."""

    def __init__(self, enabled, installed, url=LATEST_URL, fetch=http_get, rand=random.uniform, log=print, busy=lambda: False):
        self.enabled, self.installed, self.url, self.busy = enabled, installed, url, busy
        self.fetch, self.rand, self.log = fetch, rand, log
        self.user_agent = f"CueME/{installed}"
        self.due = None                    # monotonic time of the next request; None until the first step()
        self.slot = None                   # the scheduled time of the current 24-hour slot
        self.retried = False               # the current slot already had its one retry
        self.requests = 0                  # how many requests were made (tests)
        self.result = (None, None, None)   # (latest version, release_url, checked ISO UTC): replaced as a whole, so a reader never sees half of it
        self._logged = {}                  # failure kind -> monotonic time of its last log line
        self._thread = None
        self._lock = threading.Lock()      # one request at a time (the thread, or a test calling check_now)

    # ---- the schedule
    def step(self):
        """Run the request if it is due. Returns the seconds the thread may sleep. Never raises."""
        now = clock.monotonic()
        if self.due is None:
            self.due = self.slot = now + self.rand(FIRST_MIN_S, FIRST_MAX_S)
        if not self.enabled():
            return IDLE_S
        if now < self.due:
            return min(self.due - now, IDLE_S)
        if self.busy():
            return BUSY_S
        ok = self.check_now()
        if ok or self.retried:
            self.slot += EVERY_S
            while self.slot <= now:        # a machine that slept for days: the next slot is in the future
                self.slot += EVERY_S
            self.due, self.retried = self.slot, False
        else:
            self.due, self.retried = now + RETRY_S, True
        return min(max(self.due - now, 0.0), IDLE_S)

    def check_now(self):
        """One request; True when a usable answer came back. Failures are logged once per kind per day and otherwise ignored."""
        if not self.enabled():
            return False
        with self._lock:
            self.requests += 1
            try:
                ver, url = parse_doc(self.fetch(self.url, self.user_agent))
            except Refused as e:
                self._log_fail(e.kind, str(e))
                return False
            except Exception as e:             # never let the thread die
                self._log_fail("error", repr(e)[:120])
                return False
            checked = datetime.fromtimestamp(clock.time(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            self.result = (ver, url, checked)
            return True

    def _log_fail(self, kind, text):
        now = clock.monotonic()
        last = self._logged.get(kind)
        if last is None or now - last >= LOG_EVERY_S:
            self._logged[kind] = now
            self.log(f"Update check [debug]: no answer ({text}); trying again later")

    # ---- the thread
    def start(self):
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, daemon=True, name="updatecheck")
            self._thread.start()

    def _run(self):
        while True:
            try:
                wait = self.step()
            except Exception:                  # step() does not raise; this is only a guard so the thread never ends
                wait = IDLE_S
            clock.sleep(max(wait, 1.0))

    # ---- what the page reads
    def info(self):
        """GET /api/update: {enabled, installed, latest, available, checked, release_url}. release_url is only given with an update."""
        latest, url, checked = self.result
        avail = bool(self.enabled()) and is_newer(latest, self.installed)
        return {"enabled": bool(self.enabled()), "installed": self.installed, "latest": latest, "available": avail,
                "checked": checked, "release_url": url if avail else None}
