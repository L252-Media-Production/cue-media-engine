"""2.9.2 update notice (cpl/updatecheck.py, GET /api/update). The fake clock drives the schedule and a local HTTP server stands in for
dl.cuemestage.com: no test touches the real network. The engine cases check that nothing of it runs in tick() and that /api/state and Health
are the same with and without an available update."""
import json
import statistics
import sys
import threading
import time as real_time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from cpl import clock                            # noqa: E402
from cpl import updatecheck as U                 # noqa: E402
from harness.engine import EngineCase            # noqa: E402

DOC = {"version": "2.9.2", "published": "2026-12-01T10:00:00Z", "release_url": "https://github.com/example/cue-media-engine/releases/tag/v2.9.2",
       "files": {"debian13_amd64": {"url": "https://dl.example.com/x.deb", "sha256": "0" * 64, "size": 1}}}


class Fake:
    def __init__(self):
        self.t = 1_800_000_000.0

    def monotonic(self):
        return self.t

    def time(self):
        return self.t

    def sleep(self, s):
        self.t += s


class Site:
    """A local stand-in for the download site. `answer` = (status, content type, body bytes, delay seconds); every request is recorded."""

    def __init__(self):
        self.answer = (200, "application/json", json.dumps(DOC).encode(), 0.0)
        self.requests = []                       # (path, {header: value})
        self.release = threading.Event()         # set() lets a held request finish (delay = "hold")
        self.started = threading.Event()
        site = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                site.requests.append((self.path, dict(self.headers.items())))
                site.started.set()
                status, ctype, body, delay = site.answer
                if delay == "hold":
                    site.release.wait(10)
                elif delay:
                    real_time.sleep(delay)
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/cue-media-engine/latest/latest.json"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.release.set()
        self.srv.shutdown()
        self.srv.server_close()


class Compare(unittest.TestCase):
    def test_versions(self):
        self.assertTrue(U.is_newer("2.9.10", "2.9.9"))
        self.assertTrue(U.is_newer("2.10.0", "2.9.9"))
        self.assertTrue(U.is_newer("3.0.0", "2.99.99"))
        self.assertTrue(U.is_newer("2.9.2", "2.9.1"))
        self.assertFalse(U.is_newer("2.9.1", "2.9.1"))           # equal
        self.assertFalse(U.is_newer("2.9.0", "2.9.1"))           # older
        self.assertFalse(U.is_newer("2.9.9", "2.9.10"))
        self.assertFalse(U.is_newer("2.9", "2.9.0"))             # the same number written shorter
        for pre in ("2.9.2~rc1", "2.9.2-rc1", "2.10.0~ci.abc", "3.0.0-beta"):
            self.assertFalse(U.is_newer(pre, "2.9.1"), pre)      # a pre-release is ignored ...
            self.assertFalse(U.is_newer("2.9.3", pre), pre)      # ... on either side
        for bad in ("", "garbage", "v2.9.2", "2.9.2 ", "2..9", "2.9.x", None, 292, 2.92, [2, 9, 2], "1.2.3.4.5", "9" * 7):
            self.assertFalse(U.is_newer(bad, "2.9.1"), repr(bad))
            self.assertIsNone(U.parse_version(bad), repr(bad))

    def test_release_url(self):
        self.assertEqual(U.safe_release_url(DOC["release_url"]), DOC["release_url"])
        for bad in ("javascript:alert(1)", "http://github.com/x", "JavaScript:alert(1)", "data:text/html,x", "https://", "//github.com/x",
                    "https://user:pw@github.com/x", 'https://x.com/"><script>', "https://x.com/a b", "https://x.com/\n", "", None, 5, "https://x.com:99999/"):
            self.assertIsNone(U.safe_release_url(bad), repr(bad))


class Schedule(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        clock.install(self.fake)
        self.site = Site()
        self.cfg = {"update_check": True}
        self.logs = []
        self.delays = []
        self.busy = False
        self.c = self.make("2.9.1")

    def tearDown(self):
        clock.install(None)
        self.site.close()

    def make(self, installed, timeout=U.TIMEOUT_S):
        def rand(a, b):
            self.delays.append((a, b))
            return 300.0
        return U.Checker(lambda: self.cfg["update_check"], installed, url=self.site.url, rand=rand, log=self.logs.append, busy=lambda: self.busy,
                         fetch=lambda url, ua: U.http_get(url, ua, timeout=timeout))

    def advance(self, s):
        self.fake.t += s
        return self.c.step()

    def test_first_request_in_window_then_daily(self):
        self.c.step()
        self.assertEqual(self.delays, [(60.0, 600.0)])            # a random 1 to 10 minutes
        self.advance(299)
        self.assertEqual(len(self.site.requests), 0)
        self.advance(1)
        self.assertEqual(len(self.site.requests), 1)
        self.advance(U.EVERY_S - 1)
        self.assertEqual(len(self.site.requests), 1)
        self.advance(1)                                          # exactly 24 hours after the first
        self.assertEqual(len(self.site.requests), 2)

    def test_default_delay_is_in_window(self):
        for _ in range(200):
            c = U.Checker(lambda: True, "2.9.1", fetch=lambda u, a: b"")
            now = clock.monotonic()
            c.step()
            self.assertGreaterEqual(c.due - now, 60.0)
            self.assertLessEqual(c.due - now, 600.0)
            self.assertEqual(c.requests, 0)

    def test_success_shows_available(self):
        info = self.c.info()
        self.assertEqual(info, {"enabled": True, "installed": "2.9.1", "latest": None, "available": False, "checked": None, "release_url": None})
        self.c.step()
        self.advance(300)
        info = self.c.info()
        self.assertTrue(info["available"])
        self.assertEqual(info["latest"], "2.9.2")
        self.assertEqual(info["release_url"], DOC["release_url"])
        self.assertEqual(info["checked"], "2027-01-15T08:05:00Z")
        self.assertEqual(self.logs, [])

    def test_what_is_sent(self):
        self.assertTrue(self.c.check_now())
        path, headers = self.site.requests[0]
        self.assertEqual(path, "/cue-media-engine/latest/latest.json")              # no query string, no identifier in the path
        self.assertEqual(headers.get("User-Agent"), "CueME/2.9.1")
        self.assertLessEqual({k.lower() for k in headers}, {"host", "user-agent", "accept", "accept-encoding", "connection"})

    def test_same_or_older_shows_nothing(self):
        for installed in ("2.9.2", "2.9.3", "2.10.0"):
            c = self.make(installed)
            self.assertTrue(c.check_now())
            info = c.info()
            self.assertFalse(info["available"], installed)
            self.assertIsNone(info["release_url"])
            self.assertEqual(info["latest"], "2.9.2")
        c = self.make("2.9.2~rc1")                               # a pre-release installed: never a notice
        c.check_now()
        self.assertFalse(c.info()["available"])

    def fails_silently(self, answer, kind, timeout=U.TIMEOUT_S):
        self.site.answer = answer
        self.c = self.make("2.9.1", timeout=timeout)
        self.c.step()
        self.advance(300)                                        # the first try fails ...
        self.assertEqual(len(self.site.requests), 1)
        self.assertFalse(self.c.info()["available"])
        self.assertIsNone(self.c.info()["checked"])
        self.assertEqual(len(self.logs), 1, self.logs)
        self.assertIn(kind, self.logs[0])
        self.advance(U.RETRY_S - 1)
        self.assertEqual(len(self.site.requests), 1)
        self.advance(1)                                          # ... it is tried once more after an hour ...
        self.assertEqual(len(self.site.requests), 2)
        self.assertEqual(len(self.logs), 1)                      # the same kind is not logged twice in a day
        self.advance(U.EVERY_S - U.RETRY_S - 1)
        self.assertEqual(len(self.site.requests), 2)
        self.advance(1)                                          # ... and then at the next 24-hour slot
        self.assertEqual(len(self.site.requests), 3)
        self.assertEqual(len(self.logs), 2)                      # a day later the kind may be logged again
        self.site.answer = (200, "application/json", json.dumps(DOC).encode(), 0.0)
        self.advance(U.RETRY_S)                                  # that slot's retry works
        self.assertEqual(len(self.site.requests), 4)
        self.assertTrue(self.c.info()["available"])

    def test_timeout(self):
        self.fails_silently((200, "application/json", json.dumps(DOC).encode(), 1.0), "timeout", timeout=0.3)

    def test_404(self):
        self.fails_silently((404, "text/html", b"not found", 0.0), "HTTP 404")

    def test_invalid_json(self):
        self.fails_silently((200, "application/json", b"{\"version\": ", 0.0), "json")

    def test_oversized(self):
        body = json.dumps({**DOC, "pad": "x" * U.MAX_BYTES}).encode()
        self.fails_silently((200, "application/json", body, 0.0), "too_big")

    def test_wrong_content_type(self):
        self.fails_silently((200, "text/html", json.dumps(DOC).encode(), 0.0), "content_type")

    def test_bad_version(self):
        self.fails_silently((200, "application/json", json.dumps({**DOC, "version": "2.9.2~rc1"}).encode(), 0.0), "version")

    def test_release_url_refused(self):
        for bad in ("javascript:alert(1)", "http://github.com/example/releases/tag/v2.9.2"):
            self.logs.clear()
            self.site.requests.clear()
            self.fails_silently((200, "application/json", json.dumps({**DOC, "release_url": bad}).encode(), 0.0), "release_url")

    def test_offline(self):
        self.site.close()                                       # nothing listens there any more
        c = self.make("2.9.1")
        self.assertFalse(c.check_now())
        self.assertFalse(c.info()["available"])
        self.assertEqual(len(self.logs), 1)

    def test_off_makes_no_request(self):
        self.cfg["update_check"] = False
        self.c.step()
        for _ in range(3 * 24 * 60):                             # three days, a minute at a time
            self.advance(60)
        self.assertFalse(self.c.check_now())
        self.assertEqual(self.site.requests, [])
        self.assertEqual(self.c.requests, 0)
        self.assertEqual(self.c.info()["enabled"], False)
        self.assertFalse(self.c.info()["available"])

    def test_waits_while_a_track_starts(self):
        self.c.step()
        self.busy = True
        self.assertEqual(self.advance(300), U.BUSY_S)
        self.assertEqual(self.site.requests, [])
        self.busy = False
        self.advance(U.BUSY_S)
        self.assertEqual(len(self.site.requests), 1)

    def test_step_never_raises(self):
        c = U.Checker(lambda: True, "2.9.1", fetch=lambda u, a: 1 / 0, rand=lambda a, b: 60.0, log=self.logs.append)
        c.step()
        self.fake.t += 60
        c.step()
        self.assertEqual(c.requests, 1)
        self.assertIn("ZeroDivisionError", self.logs[0])


class Engine(EngineCase):
    """The checker inside the player: not in tick(), not in /api/state, not in Health."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.site = Site()
        self.P.UPDATE.url = self.site.url
        self.site.answer = (200, "application/json", json.dumps({**DOC, "version": "99.0.0"}).encode(), 0.0)    # newer than any APP_VERSION
        self.patch("mem_info", lambda: {"fixed": 1})            # the process RSS moves between two calls; everything else must be equal

    async def asyncTearDown(self):
        self.site.close()
        await super().asyncTearDown()

    def test_tick_never_runs_it(self):
        calls = []
        U2 = self.P.UPDATE
        U2.step = lambda: calls.append("step") or 60.0
        U2.check_now = lambda: calls.append("check") or False
        for s in range(0, 3 * 86400, 3600):                     # three days of ticks on the fake clock
            self.at(s)
        self.assertEqual(calls, [])
        self.assertEqual(self.site.requests, [])

    def test_tick_duration_unchanged_while_a_request_is_pending(self):
        def times(n=60):
            out = []
            for i in range(n):
                t = real_time.perf_counter()
                self.P.tick()
                out.append(real_time.perf_counter() - t)
            return out
        times(20)                                                # warm up
        before = statistics.median(times())
        self.site.answer = self.site.answer[:3] + ("hold",)
        th = threading.Thread(target=self.P.UPDATE.check_now, daemon=True)
        th.start()
        self.assertTrue(self.site.started.wait(5), "the request did not reach the local site")
        during = statistics.median(times())
        self.assertTrue(th.is_alive(), "the request should still be pending while the ticks ran")
        self.site.release.set()
        th.join(5)
        self.assertTrue(self.P.UPDATE.info()["available"])
        self.assertLess(during, before * 3 + 0.002, f"tick median {before * 1e3:.3f} ms before, {during * 1e3:.3f} ms with a request pending")

    async def state_bytes(self):
        from aiohttp.test_utils import make_mocked_request
        r = await self.P.h_state(make_mocked_request("GET", "/api/state"))
        return r.body

    async def test_state_and_health_identical(self):
        self.P.CFG["input_threshold_db"] = -30.0                 # what main() sets at start (sanitize_config); the engine copy does not run main()
        await self.load("a.wav")
        self.P.play_default(0, 0)
        self.at(0.5)
        state0 = await self.state_bytes()
        health0 = json.dumps(self.P.health_report(force=True), sort_keys=True)
        vars0 = json.dumps(self.P.snapshot(), sort_keys=True)
        self.assertTrue(self.P.UPDATE.check_now())
        self.assertTrue(self.P.UPDATE.info()["available"])
        self.assertEqual(await self.state_bytes(), state0)
        self.assertEqual(json.dumps(self.P.health_report(force=True), sort_keys=True), health0)
        self.assertEqual(json.dumps(self.P.snapshot(), sort_keys=True), vars0)
        self.assertNotIn(b"99.0.0", state0)

    async def test_route(self):
        from aiohttp.test_utils import make_mocked_request
        r = await self.P.h_update(make_mocked_request("GET", "/api/update"))
        d = json.loads(r.body)
        self.assertEqual(set(d), {"enabled", "installed", "latest", "available", "checked", "release_url"})
        self.assertEqual(d["installed"], self.P.APP_VERSION)
        self.assertFalse(d["available"])
        self.assertTrue(self.P.UPDATE.check_now())
        d = json.loads((await self.P.h_update(make_mocked_request("GET", "/api/update"))).body)
        self.assertEqual((d["available"], d["latest"], d["release_url"]), (True, "99.0.0", DOC["release_url"]))
        self.assertEqual(self.P.UPDATE.user_agent, f"CueME/{self.P.APP_VERSION}")


class EngineOff(EngineCase):
    CONFIG = {"update_check": False}

    def test_off(self):
        self.assertIs(self.P.CFG["update_check"], False)
        site = Site()
        try:
            self.P.UPDATE.url = site.url
            self.assertFalse(self.P.UPDATE.check_now())
            self.assertEqual(site.requests, [])
            self.assertFalse(self.P.UPDATE.info()["enabled"])
        finally:
            site.close()


if __name__ == "__main__":
    unittest.main()
