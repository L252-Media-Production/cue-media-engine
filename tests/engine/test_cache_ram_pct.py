"""2.9.1 track cache limit from cache_ram_pct (config.json), in-process with the fake clock and fake /proc/meminfo files.

The limit is the smaller of cache_ram_pct percent of MemTotal (default 25, clamped to 10..90, not a number = 25, one log line) and MemTotal minus
a reserve (1 GB, 2 GB above 25 %). A cache_mb left in config.json is an extra cap with one deprecation WARNING and is never written back.
RAM unknown and no cache_mb: 768 MB (the old default).
"""
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from harness.engine import EngineCase          # noqa: E402

MIB, GIB = 1048576, 1024 ** 3


def meminfo(d, total_gib, name="meminfo"):
    """A fake /proc/meminfo (kB values, like the kernel's), as in test_cache_limit.py."""
    total_kb = int(total_gib * GIB / 1024)
    p = Path(d) / name
    p.write_text(f"MemTotal:       {total_kb} kB\nMemFree:        {total_kb // 4} kB\nMemAvailable:   {int(total_kb * 0.7)} kB\n")
    return str(p)


class PctCase(EngineCase):
    LIB = {"a.wav": 60, "b.wav": 60}
    PLAYLISTS = [{"name": "A", "tracks": ["a.wav", "b.wav"]}]

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.cache = self.app.mod("cache")
        self.H = self.app.mod("health")

    def machine(self, total_gib, sysconf=False, name="meminfo"):
        self.cache.set_machine(meminfo(self.dir, total_gib, name=name) if total_gib else str(self.dir / "no-meminfo"), sysconf=sysconf)

    def limit(self, pct="keep", gib=None):
        """(limit, by, printed lines) for cache_ram_pct = pct (None = the key absent, "keep" = as it is) on a machine of gib GiB."""
        if gib is not None:
            self.machine(gib, name=f"meminfo-{gib}")
        if pct is None:
            self.P.CFG.pop("cache_ram_pct", None)
        elif pct != "keep":
            self.P.CFG["cache_ram_pct"] = pct
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            info = self.cache.limit_info()
            self.assertEqual(self.cache.limit_bytes(), info["limit"])          # a second computation: nothing more is logged
        return info["limit"], info["by"], [line for line in out.getvalue().splitlines() if line]


class Defaults(PctCase):
    def test_default_is_25_and_in_cfg(self):
        self.assertEqual(self.P.CFG["cache_ram_pct"], 25)
        self.assertNotIn("cache_mb", self.P.CFG)                               # removed as a default

    def test_default_gives_the_2_8_1_share_rule(self):
        # 2.8.1 on these machines with a cache_mb above the share (the NUC had 12288): min(25 % of MemTotal, MemTotal - 1 GB)
        for gib, want in ((4, GIB), (16, 4 * GIB), (31, int(31 * GIB) // 4)):
            for pct in (None, 25):
                lim, by, said = self.limit(pct, gib)
                total = self.cache.machine_ram()
                self.assertEqual((lim, by, said), (want, "share", []), (gib, pct))
                self.assertEqual(lim, min(int(total * 0.25), total - GIB))  # the 2.8.1 formula, exactly

    def test_no_meminfo(self):
        self.machine(None)                                                     # Windows: no /proc/meminfo, no sysconf
        self.assertEqual(self.limit(50)[:2], (768 * MIB, "fallback"))
        self.cache.set_machine(str(self.dir / "no-meminfo"), sysconf=True)     # macOS: os.sysconf gives the RAM
        total = self.cache.machine_ram()
        if total:
            self.assertEqual(self.limit(25)[0], max(64 * MIB, min(total // 4, total - GIB)))


class Share(PctCase):
    def test_50_on_16_gb(self):
        self.assertEqual(self.limit(50, 16), (8 * GIB, "share", []))

    def test_reserve_is_2_gb_above_25(self):
        self.assertEqual(self.limit(25, 1.2)[:2], (int(1.2 * GIB / 1024) * 1024 - GIB, "spare"))    # 1 GB reserve at 25
        self.assertEqual(self.limit(50, 4)[:2], (2 * GIB, "share"))            # 2 GB share, 4 GB - 2 GB left: they meet (the share is named)
        self.assertEqual(self.limit(60, 4)[:2], (2 * GIB, "spare"))            # 2.4 GB share, but 2 GB must stay for the system
        self.assertEqual(self.limit(90, 16)[:2], (14 * GIB, "spare"))
        self.assertEqual(self.limit(26, 3)[:2], (3 * GIB * 26 // 100, "share"))
        self.assertEqual(self.limit(40, 3)[:2], (GIB, "spare"))                # 1.2 GB share, 3 GB - 2 GB = 1 GB
        self.assertEqual(self.limit(90, 2)[:2], (64 * MIB, "spare"))           # nothing to spare: the 64 MB floor

    def test_clamped_with_one_log_line(self):
        for pct, used in ((0, 10), (5, 10), (95, 90), (10, 10), (90, 90), (9, 10), (91, 90), (-5, 10), (50.4, 50), ("50", 50)):
            lim, by, said = self.limit(pct, 31)
            self.assertEqual(self.cache.limit_parts(pct, None)["pct"], used, pct)
            self.assertEqual(lim, min(int(31 * GIB) * used // 100, int(31 * GIB) - (2 * GIB if used > 25 else GIB)), pct)
            self.assertEqual(len(said), 0 if pct in (10, 90, 50.4, "50") else 1, (pct, said))
            if said:
                self.assertIn("cache_ram_pct", said[0])
                self.assertIn(f"uses {used} %", said[0])
        self.assertEqual(self.limit(0, 31)[2], [])                              # the same bad value again: not logged again

    def test_not_a_number(self):
        for bad in ("lots", None, True, [], {}, "", "nan", float("inf")):
            self.P.CFG["cache_ram_pct"] = bad
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.machine(16, name="m16")
                info = self.cache.limit_info()
                self.cache.limit_info()
            said = out.getvalue().splitlines()
            self.assertEqual((info["pct"], info["limit"], info["by"]), (25, 4 * GIB, "share"), repr(bad))
            self.assertEqual(len(said), 1, (bad, said))
            self.assertIn("uses 25 %", said[0])

    def test_header_readout_follows(self):
        self.limit(50, 16)
        self.assertEqual(self.cache.mem_info()["cache_budget"], 8 * GIB)
        self.fake.t += 2
        self.assertEqual(self.app.mod("warm").ram_info()["budget_mb"], 8192.0)


class NoCacheMb(PctCase):
    CONFIG = {"cache_ram_pct": 50}

    def test_config_without_cache_mb(self):
        self.assertEqual(self.P.CFG["cache_ram_pct"], 50)                      # read from config.json at start
        self.assertNotIn("cache_mb", self.P.CFG)
        f = self.dir / "config.json"
        self.assertEqual(self.limit(gib=16), (8 * GIB, "share", []))
        self.P.save_config_keys({"var_prefix": "mp_"})                          # another setting saved: neither key is created
        data = json.loads(f.read_text())
        self.assertNotIn("cache_mb", data)
        self.assertEqual(data["cache_ram_pct"], 50)


class LegacyCacheMb(PctCase):
    CONFIG = {"cache_mb": 2048}

    def test_honoured_as_a_cap_warned_once_never_rewritten(self):
        f = self.dir / "config.json"
        before = f.read_bytes()
        lim, by, said = self.limit(gib=16)
        self.assertEqual((lim, by), (2 * GIB, "setting"))
        self.assertEqual(len(said), 1, said)
        self.assertTrue(said[0].startswith("WARNING: config.json has cache_mb (2048), which is deprecated"), said)
        self.assertIn("cache_ram_pct", said[0])
        for _ in range(3):
            self.assertEqual(self.limit(gib=16)[2], [])                        # once only
        self.fake.t += 2
        self.P.health_report(force=True)
        self.assertEqual(f.read_bytes(), before)                                # computing the limit never writes config.json
        self.assertNotIn("cache_ram_pct", json.loads(f.read_text()))
        self.assertEqual(self.limit(gib=4)[:2], (GIB, "share"))                 # below the share it no longer counts
        self.assertEqual(self.limit(gib=31)[:2], (2 * GIB, "setting"))
        self.machine(None)
        self.assertEqual(self.limit()[:2], (2 * GIB, "setting"))                # RAM unknown: the legacy setting, not the 768 MB fallback

    def test_bad_legacy_value_is_ignored(self):
        self.P.CFG["cache_mb"] = "big"
        lim, by, said = self.limit(gib=16)
        self.assertEqual((lim, by), (4 * GIB, "share"))
        self.assertTrue(any("cache_mb 'big' is not a number" in s for s in said), said)


class HealthMessage(PctCase):
    def test_full_message_by_rule(self):
        def text(by):
            return self.H.check_cache({"measured": True, "full": True, "used": 1, "limit": 2, "by": by})["text"]
        self.assertIn("raise cache_ram_pct in config.json and restart", text("share"))
        self.assertIn("raise cache_ram_pct", text(None))                        # older callers without "by"
        self.assertNotIn("cache_ram_pct", text("spare"))
        self.assertIn("Remove cache_mb", text("setting"))
        self.assertNotIn("cache_ram_pct", text("fallback"))
        for by in ("share", "spare", "setting", "fallback", None):
            self.assertEqual(self.H.check_cache({"measured": True, "full": True, "used": 1, "limit": 2, "by": by})["status"], "warn")
            self.assertNotIn("raise cache_mb", text(by))

    async def test_row_shows_the_new_limit(self):
        self.limit(50, 16)
        await self.load("a.wav")
        self.fake.t += 2
        rep = self.P.health_report(force=True)
        row = next(c for c in rep["checks"] if c["id"] == "cache")
        used = self.cache.cache_bytes()
        self.assertEqual(row["note"], f"{used / MIB:,.0f} MB of 8,192 MB")
        self.assertIn(f"Track cache memory: {used / MIB:,.0f} MB of 8,192 MB", self.P.health_report_text())


if __name__ == "__main__":
    unittest.main()
