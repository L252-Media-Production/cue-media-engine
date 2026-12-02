#!/usr/bin/env python3
"""The download channel (dl.cuemestage.com, packaging/README.md "Downloads"), checked without network, Docker or AWS.

    python tests/test_download_tree.py          # exit 0 = all pass (the YAML checks skip, with the reason, without PyYAML)

  * packaging/stage-download-tree.py is RUN on two fake .deb files (amd64, arm64; and, for the back-fill, the four old
    debian12/debian13 names), their frozen requirements and a matching SHA256SUMS in a temp
    folder: the staged tree is exactly releases/<version>/ (+ latest/ for a final release, none for a pre-release); latest/ names
    carry no version; latest.json has the platforms with the right sha256, size and url (from --base-url) and the version;
    cache-control.json marks releases/ immutable and latest/ 300 seconds, in upload order with latest.json last.
  * a wrong checksum, a missing platform, a duplicate platform, new and old names mixed, a .deb of another version and --latest on an rc version each exit
    non-zero with a readable message.
  * .github/workflows/publish-downloads.yml: parses, triggers only on release: published and workflow_dispatch, contents: read
    (needs PyYAML); never `set -x`, never echoes a secret's name, references only the six configuration names, every `uses:`
    pinned to a 40-character SHA, no `sync` or `rm` against the bucket (plain text: always run).
"""
import hashlib, json, re, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "packaging" / "stage-download-tree.py"
WORKFLOW = ROOT / ".github" / "workflows" / "publish-downloads.yml"
PLATFORMS = ("amd64", "arm64")
OLD_PLATFORMS = ("debian12_amd64", "debian12_arm64", "debian13_amd64", "debian13_arm64")   # 2.9.1 / 2.9.2 back-fill
BASE = "https://dl.example.test/"
CONFIG_NAMES = {"R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET", "DL_BASE_URL"}
SECRET_NAMES = ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")

try:
    import yaml
except ImportError:
    yaml = None


def make_assets(folder, version="2.9.1", platforms=PLATFORMS, extra=()):
    """Fake Release files: one .deb (distinct content and size) + frozen requirements per platform, and SHA256SUMS."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    names = []
    for i, p in enumerate(list(platforms) + list(extra)):
        base = f"cue-media-engine_{version}_{p}"
        (folder / f"{base}.deb").write_bytes(f"fake deb {p} {i}\n".encode() * (i + 1))
        (folder / f"{base}.requirements.frozen.txt").write_text(f"numpy==2.{i}\n")
        names += [f"{base}.deb", f"{base}.requirements.frozen.txt"]
    sums = "".join(f"{hashlib.sha256((folder / n).read_bytes()).hexdigest()}  {n}\n" for n in sorted(names))
    (folder / "SHA256SUMS").write_text(sums)
    return folder


def run_stage(assets, out, version="2.9.1", latest=True, release_url="https://github.com/o/r/releases/tag/v2.9.1"):
    args = [sys.executable, str(SCRIPT), "--assets", str(assets), "--out", str(out), "--version", version, "--base-url", BASE,
            "--published", "2026-11-30T12:00:00Z"]
    if latest:
        args.append("--latest")
    if release_url:
        args += ["--release-url", release_url]
    return subprocess.run(args, capture_output=True, text=True)


def tree(out):
    return {str(p.relative_to(out)).replace("\\", "/") for p in Path(out).rglob("*") if p.is_file()}


class StageTree(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.assets = make_assets(self.t / "assets")
        self.out = self.t / "out"

    def tearDown(self):
        self.tmp.cleanup()

    def staged_ok(self, **kw):
        r = run_stage(self.assets, self.out, **kw)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def fails(self, *, assets=None, **kw):
        r = run_stage(assets or self.assets, self.out, **kw)
        self.assertNotEqual(r.returncode, 0, "expected a failure:\n" + r.stdout)
        self.assertNotIn("Traceback", r.stderr, "a readable message, not a traceback")
        self.assertTrue(r.stderr.startswith("stage-download-tree: "), r.stderr)
        return r.stderr

    def test_normal_release_tree(self):
        self.staged_ok()
        rel = "cue-media-engine/releases/2.9.1/"
        want = {"cache-control.json", rel + "SHA256SUMS", "cue-media-engine/latest/SHA256SUMS", "cue-media-engine/latest/latest.json"}
        for p in PLATFORMS:
            want |= {f"{rel}cue-media-engine_2.9.1_{p}.deb", f"{rel}cue-media-engine_2.9.1_{p}.requirements.frozen.txt",
                     f"cue-media-engine/latest/cue-media-engine_{p}.deb"}
        self.assertEqual(tree(self.out), want)
        self.assertEqual((self.out / rel / "SHA256SUMS").read_bytes(), (self.assets / "SHA256SUMS").read_bytes())
        for p in PLATFORMS:
            name = f"cue-media-engine_2.9.1_{p}.deb"
            self.assertEqual((self.out / rel / name).read_bytes(), (self.assets / name).read_bytes())

    def test_prerelease_has_no_latest(self):
        self.assets = make_assets(self.t / "rc", version="2.9.2~rc1")
        self.staged_ok(version="2.9.2~rc1", latest=False, release_url=None)
        files = tree(self.out)
        self.assertFalse([f for f in files if "/latest/" in f], files)
        self.assertEqual(len([f for f in files if f.startswith("cue-media-engine/releases/2.9.2~rc1/")]), 5)
        plan = json.loads((self.out / "cache-control.json").read_text())
        self.assertFalse([k for k in plan if "/latest/" in k])

    def test_latest_names_and_json(self):
        self.staged_ok()
        lat = self.out / "cue-media-engine" / "latest"
        for f in lat.iterdir():
            self.assertNotIn("2.9.1", f.name, "latest/ names carry no version")
        doc = json.loads((lat / "latest.json").read_text())
        self.assertEqual(set(doc), {"version", "published", "release_url", "files"})
        self.assertEqual(doc["version"], "2.9.1")
        self.assertEqual(doc["published"], "2026-11-30T12:00:00Z")
        self.assertEqual(doc["release_url"], "https://github.com/o/r/releases/tag/v2.9.1")
        self.assertEqual(set(doc["files"]), set(PLATFORMS))
        sums = {}
        for line in (lat / "SHA256SUMS").read_text().splitlines():
            h, n = line.split("  ")
            sums[n] = h
        self.assertEqual(set(sums), {f"cue-media-engine_{p}.deb" for p in PLATFORMS})
        for p in PLATFORMS:
            src = self.assets / f"cue-media-engine_2.9.1_{p}.deb"
            e = doc["files"][p]
            self.assertEqual(e["sha256"], hashlib.sha256(src.read_bytes()).hexdigest(), p)
            self.assertEqual(e["size"], src.stat().st_size, p)
            self.assertEqual(e["url"], f"https://dl.example.test/cue-media-engine/latest/cue-media-engine_{p}.deb", p)
            self.assertEqual(sums[f"cue-media-engine_{p}.deb"], e["sha256"])
            self.assertEqual((lat / f"cue-media-engine_{p}.deb").read_bytes(), src.read_bytes())

    def test_cache_control(self):
        self.staged_ok()
        plan = json.loads((self.out / "cache-control.json").read_text())
        self.assertEqual(set(plan), tree(self.out) - {"cache-control.json"}, "one entry per staged file")
        for key, v in plan.items():
            if "/releases/" in key:
                self.assertEqual(v["cache_control"], "public, max-age=31536000, immutable", key)
            else:
                self.assertIn("/latest/", key)
                self.assertEqual(v["cache_control"], "public, max-age=300", key)
            want = ("application/vnd.debian.binary-package" if key.endswith(".deb") else
                    "application/json" if key.endswith(".json") else "text/plain")
            self.assertEqual(v["content_type"], want, key)
        keys = list(plan)
        self.assertEqual(keys[-1], "cue-media-engine/latest/latest.json", "latest.json is uploaded last")
        first_latest = min(i for i, k in enumerate(keys) if "/latest/" in k)
        self.assertTrue(all("/releases/" in k for k in keys[:first_latest]), "releases/ before latest/")

    def test_wrong_checksum(self):
        (self.assets / "cue-media-engine_2.9.1_arm64.deb").write_bytes(b"tampered")
        msg = self.fails()
        self.assertIn("cue-media-engine_2.9.1_arm64.deb", msg)
        self.assertIn("checksum", msg)

    def test_deb_not_in_sums(self):
        (self.assets / "cue-media-engine_2.9.1_riscv64.deb").write_bytes(b"x")
        self.assertIn("not named in SHA256SUMS", self.fails())

    def test_missing_platform(self):
        a = make_assets(self.t / "one", platforms=PLATFORMS[:1])
        msg = self.fails(assets=a)
        self.assertIn("missing platform", msg)
        self.assertIn("arm64", msg)
        a = make_assets(self.t / "three", platforms=OLD_PLATFORMS[:3])
        msg = self.fails(assets=a)
        self.assertIn("missing platform", msg)
        self.assertIn("debian13_arm64", msg)

    def test_duplicate_platform(self):
        a = make_assets(self.t / "dup")
        make_assets(self.t / "other", version="2.9.0")
        for f in (self.t / "other").glob("*_amd64.deb"):
            f.rename(a / f.name)
        (a / "SHA256SUMS").write_text("".join(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n"
                                              for f in sorted(a.iterdir()) if f.name != "SHA256SUMS"))
        msg = self.fails(assets=a)
        self.assertIn("more than one .deb for amd64", msg)
        self.assertIn("cue-media-engine_2.9.0_amd64.deb", msg)

    def test_mixed_names_refused(self):
        a = make_assets(self.t / "mixed", platforms=PLATFORMS + OLD_PLATFORMS[:1])
        msg = self.fails(assets=a)
        self.assertIn("one Release", msg)

    def test_old_names_back_fill(self):
        """2.9.1 / 2.9.2 were published with the debianNN_ names: they stage as before, keys and latest/ names included."""
        a = make_assets(self.t / "old", version="2.9.2", platforms=OLD_PLATFORMS)
        r = run_stage(a, self.out, version="2.9.2", release_url="https://github.com/o/r/releases/tag/v2.9.2")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lat = self.out / "cue-media-engine" / "latest"
        doc = json.loads((lat / "latest.json").read_text())
        self.assertEqual(set(doc["files"]), set(OLD_PLATFORMS))
        self.assertEqual(doc["files"]["debian13_arm64"]["url"],
                         "https://dl.example.test/cue-media-engine/latest/cue-media-engine_debian13_arm64.deb")
        self.assertEqual({f.name for f in lat.glob("*.deb")}, {f"cue-media-engine_{p}.deb" for p in OLD_PLATFORMS})
        rel = self.out / "cue-media-engine" / "releases" / "2.9.2"
        self.assertEqual(len(list(rel.glob("*.deb"))), 4)

    def test_other_version(self):
        self.assertIn("expected 2.9.2", self.fails(version="2.9.2"))

    def test_latest_needs_final_version(self):
        a = make_assets(self.t / "rc", version="2.9.2~rc1")
        self.assertIn("pre-release", self.fails(assets=a, version="2.9.2~rc1"))

    def test_out_must_be_empty(self):
        self.out.mkdir()
        (self.out / "stale").write_text("x")
        self.assertIn("not empty", self.fails())


def workflow_text():
    return WORKFLOW.read_text(encoding="utf-8")


class WorkflowText(unittest.TestCase):
    """Plain-text checks: no PyYAML needed."""

    def test_no_xtrace(self):
        t = workflow_text()
        self.assertIsNone(re.search(r"\bset\s+-[A-Za-z]*x", t), "set -x would print the secrets' expansions")
        self.assertNotIn("xtrace", t)

    def test_no_secret_name_echoed(self):
        for n, line in enumerate(workflow_text().splitlines(), 1):
            if re.search(r"\b(echo|printf)\b", line):
                for s in SECRET_NAMES:
                    self.assertNotIn(s, line, f"line {n} prints {s}: {line.strip()}")

    def test_only_the_six_config_names(self):
        t = workflow_text()
        used = set(re.findall(r"\b(?:secrets|vars)\.([A-Za-z_][A-Za-z0-9_]*)", t))
        self.assertEqual(used, CONFIG_NAMES, "secrets.* / vars.* other than the configuration names")
        self.assertEqual(set(re.findall(r"\bsecrets\.([A-Za-z_][A-Za-z0-9_]*)", t)),
                         {"R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"})
        self.assertEqual(set(re.findall(r"\bvars\.([A-Za-z_][A-Za-z0-9_]*)", t)), {"R2_BUCKET", "DL_BASE_URL"})

    def test_uses_pinned_to_sha(self):
        uses = [l.strip() for l in workflow_text().splitlines() if re.match(r"^\s*(-\s*)?uses:", l)]
        self.assertTrue(uses)
        for l in uses:
            self.assertRegex(l, r"uses:\s*[\w.-]+/[\w./-]+@[0-9a-f]{40}(\s+#.*)?$", "not pinned to a full commit SHA")

    def test_never_deletes(self):
        t = workflow_text()
        self.assertNotRegex(t, r"aws\s+s3\s+(sync|rm|mv)\b")
        self.assertNotRegex(t, r"s3api\s+delete")
        self.assertNotIn("--delete", t)

    def test_checksum_env(self):
        t = workflow_text()
        self.assertIn("AWS_REQUEST_CHECKSUM_CALCULATION: when_required", t)
        self.assertIn("AWS_RESPONSE_CHECKSUM_VALIDATION: when_required", t)


@unittest.skipIf(yaml is None, "PyYAML is not installed (pip install pyyaml): workflow structure not checked")
class WorkflowYaml(unittest.TestCase):
    def setUp(self):
        self.doc = yaml.safe_load(workflow_text())

    def triggers(self):
        return self.doc.get("on", self.doc.get(True))           # YAML 1.1 reads a bare `on` key as True

    def test_triggers(self):
        on = self.triggers()
        self.assertEqual(set(on), {"release", "workflow_dispatch"})
        self.assertEqual(on["release"], {"types": ["published"]})
        self.assertIn("tag", on["workflow_dispatch"]["inputs"])

    def test_permissions(self):
        self.assertEqual(self.doc["permissions"], {"contents": "read"})
        for name, job in self.doc["jobs"].items():
            self.assertNotIn("permissions", job, f"job {name} widens the permissions")

    def test_secrets_only_in_the_upload_step(self):
        for job in self.doc["jobs"].values():
            self.assertNotIn("secrets.", json.dumps(job.get("env", {})), "secrets in job-level env")
            holders = [s.get("name") for s in job["steps"] if "${{ secrets." in json.dumps(s.get("env", {}))
                       and "!= ''" not in json.dumps(s.get("env", {}))]
            self.assertEqual(holders, ["Upload to R2"])
            for s in job["steps"]:
                self.assertNotIn("secrets.", s.get("run", ""), "a secret interpolated into a script")


if __name__ == "__main__":
    unittest.main(verbosity=2)
