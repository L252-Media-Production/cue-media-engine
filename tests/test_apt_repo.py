#!/usr/bin/env python3
"""The apt repository (https://dl.cuemestage.com/apt, packaging/APT.md), checked without network, Docker or a real key.

    python tests/test_apt_repo.py          # exit 0 = all pass; a class whose tool is missing is SKIPPED with the reason

  * packaging/apt-repo.py as a library: stanzas from canned control text (fields kept, Filename/Size/MD5sum/SHA1/SHA256 added
    last), the suite mapping (a new name <pkg>_<ver>_<arch>.deb = all four suites bookworm, trixie, jammy, noble; the old debian12 = bookworm, debian13 = trixie; anything else an error), merging (same Package+Version
    replaced, a new version added, old versions kept, sorted by Debian version order), Packages.gz deterministic.
  * Release (no tool needed): every hash and size matches the files, Date and the field names, Architectures exactly the
    architectures that have a Packages file.
  * real .deb files made with `dpkg-deb --build` (needs dpkg-deb): `add` copies into pool/ and indexes them; adding the same file
    twice gives a byte-identical tree; a newer version keeps the older one; a different file under an existing pool name, a
    wrong architecture or a wrong --version is refused; Debian version order equals `dpkg --compare-versions`.
  * signing (needs gpg, gpgv, gpgconf): a throw-away ed25519 key (certify-only primary + signing subkey, passphrase) in a
    temporary GNUPGHOME; only the subkey is exported and imported from an environment variable into a second temporary home;
    InRelease and Release.gpg verify; a one-byte change in Release fails verification; a key that does not belong to the
    public key is refused; both temporary homes are gone afterwards.
  * .github/workflows/publish-apt.yml: plain text (always run) and structure (needs PyYAML).
"""
import gzip, hashlib, importlib.util, json, os, re, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "packaging" / "apt-repo.py"
WORKFLOW = ROOT / ".github" / "workflows" / "publish-apt.yml"
SECRETS = {"R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "APT_GPG_PRIVATE_KEY", "APT_GPG_PASSPHRASE"}
VARS = {"R2_BUCKET"}
SECRET_ENV = SECRETS | {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"}

try:
    import yaml
except ImportError:
    yaml = None

_spec = importlib.util.spec_from_file_location("apt_repo", SCRIPT)
apt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(apt)

HAVE_DPKG = bool(shutil.which("dpkg-deb"))
HAVE_GPG = all(shutil.which(t) for t in ("gpg", "gpgv", "gpgconf"))

CONTROL = """Package: cue-media-engine
Version: 2.9.2
Architecture: amd64
Maintainer: L252 <dev@example.test>
Depends: python3 (>= 3.11), python3 (<< 3.12)
Description: playlist audio player
 for live AV work.
 .
 Second paragraph.
"""


def run(*args, env=None):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True, env=env)


def snapshot(folder):
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(Path(folder).rglob("*")) if p.is_file()}


def stanza(version, arch="amd64", pkg="cue-media-engine", extra=""):
    return f"Package: {pkg}\nVersion: {version}\nArchitecture: {arch}\n{extra}Filename: pool/x_{version}.deb\nSize: 1\nSHA256: 00"


class Stanzas(unittest.TestCase):
    def test_from_canned_control(self):
        s = apt.stanza_from_control(CONTROL, "pool/main/c/cue-media-engine/f.deb", 123, "m" * 32, "s" * 40, "h" * 64)
        lines = s.split("\n")
        self.assertEqual(lines[:4], ["Package: cue-media-engine", "Version: 2.9.2", "Architecture: amd64",
                                     "Maintainer: L252 <dev@example.test>"])
        self.assertIn("Description: playlist audio player\n for live AV work.\n .\n Second paragraph.", s)
        self.assertEqual(lines[-5:], ["Filename: pool/main/c/cue-media-engine/f.deb", "Size: 123", "MD5sum: " + "m" * 32,
                                      "SHA1: " + "s" * 40, "SHA256: " + "h" * 64])
        self.assertFalse(s.endswith("\n"))

    def test_control_fields_named_like_ours_are_replaced(self):
        s = apt.stanza_from_control(CONTROL + "Size: 9\nSHA256: bad\n continued\n", "pool/f.deb", 1, "a", "b", "c")
        self.assertEqual(s.count("Size:"), 1)
        self.assertEqual(s.count("SHA256:"), 1)
        self.assertNotIn("continued", s)

    def test_control_needs_package_version_architecture(self):
        for f in ("Package", "Version", "Architecture"):
            bad = "\n".join(l for l in CONTROL.splitlines() if not l.startswith(f + ":"))
            with self.assertRaises(apt.RepoError):
                apt.stanza_from_control(bad, "pool/f.deb", 1, "a", "b", "c")

    def test_suite_mapping(self):
        four = ["bookworm", "trixie", "jammy", "noble"]
        self.assertEqual(apt.suite_for("cue-media-engine_2.9.3_amd64.deb"), (four, "amd64"))
        self.assertEqual(apt.suite_for("/some/dir/cue-media-engine_2.9.3~rc1_arm64.deb"), (four, "arm64"))
        # the old names (2.9.1, 2.9.2 back-fill) keep their one suite
        self.assertEqual(apt.suite_for("cue-media-engine_2.9.2_debian12_amd64.deb"), (["bookworm"], "amd64"))
        self.assertEqual(apt.suite_for("cue-media-engine_2.9.2_debian13_arm64.deb"), (["trixie"], "arm64"))
        self.assertEqual(apt.suite_for("/some/dir/cue-media-engine_2.9.2~rc1_debian12_arm64.deb"), (["bookworm"], "arm64"))
        for bad in ("cue-media-engine_2.9.2_debian11_amd64.deb", "cue-media-engine_2.9.2_debian14_amd64.deb",
                    "cue-media-engine_2.9.2_ubuntu24_amd64.deb", "cue-media-engine_2.9.2_debian12_armhf.deb",
                    "cue-media-engine_2.9.2_armhf.deb", "cue-media-engine_2.9.2_amd64.tar.gz"):
            with self.assertRaises(apt.RepoError, msg=bad):
                apt.suite_for(bad)

    def test_version_order_new_above_old(self):
        self.assertGreater(apt.version_compare("2.9.3", "2.9.2"), 0)
        self.assertGreater(apt.version_compare("2.9.3", "2.9.3~rc1"), 0)

    def test_merge_replace_add_keep(self):
        old = [stanza("2.9.0"), stanza("2.9.1", extra="X-Old: yes\n")]
        merged = apt.merge_stanzas(old, [stanza("2.9.1", extra="X-New: yes\n"), stanza("2.9.2")])
        self.assertEqual([apt.field(s, "Version") for s in merged], ["2.9.0", "2.9.1", "2.9.2"])
        self.assertIn("X-New: yes", merged[1])
        self.assertNotIn("X-Old", "".join(merged))
        self.assertEqual(merged[0], old[0], "an old stanza is kept as it was")

    def test_merge_order_is_debian_version_order_and_stable(self):
        vs = ["2.9.10", "2.9.2", "2.9.2~rc1", "2.9.9", "1:0.1", "2.10.0"]
        merged = apt.merge_stanzas([stanza(v) for v in vs], [])
        self.assertEqual([apt.field(s, "Version") for s in merged], ["2.9.2~rc1", "2.9.2", "2.9.9", "2.9.10", "2.10.0", "1:0.1"])
        self.assertEqual(apt.merge_stanzas(list(reversed([stanza(v) for v in vs])), []), merged)
        other = apt.merge_stanzas([stanza("1.0", pkg="zzz"), stanza("9.0", pkg="aaa")] + merged, [])
        self.assertEqual([apt.field(s, "Package") for s in other][0], "aaa")
        self.assertEqual([apt.field(s, "Package") for s in other][-1], "zzz")

    def test_parse_render_roundtrip(self):
        st = [stanza("2.9.1", extra="Description: x\n y\n .\n z\n"), stanza("2.9.2")]
        text = apt.render_packages(st)
        self.assertTrue(text.endswith("\n\n"))
        self.assertEqual(apt.parse_packages(text), st)
        self.assertEqual(apt.parse_packages(""), [])

    def test_gzip_deterministic(self):
        a = apt.gzip_bytes(b"Package: x\n")
        self.assertEqual(a, apt.gzip_bytes(b"Package: x\n"))
        self.assertEqual(gzip.decompress(a), b"Package: x\n")
        self.assertEqual(a[4:8], b"\0\0\0\0", "mtime 0")


def write_index(repo, suite, arch, stanzas):
    p = apt.index_path(repo, suite, arch)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(apt.render_packages(stanzas))


class Release(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"

    def tearDown(self):
        self.tmp.cleanup()

    def test_hashes_sizes_fields(self):
        write_index(self.repo, "bookworm", "amd64", [stanza("2.9.1"), stanza("2.9.2")])
        write_index(self.repo, "bookworm", "arm64", [stanza("2.9.2", "arm64")])
        r = run("release", "--repo", self.repo, "--date", 1796040000)             # 2026-11-30 12:00:00 UTC
        self.assertEqual(r.returncode, 0, r.stderr)
        text = (self.repo / "dists/bookworm/Release").read_text()
        fields, files = apt.parse_release(text)
        self.assertEqual([l.split(":")[0] for l in text.splitlines() if not l.startswith(" ")],
                         ["Origin", "Label", "Suite", "Codename", "Date", "Architectures", "Components", "Description",
                          "MD5Sum", "SHA1", "SHA256"])
        self.assertEqual(fields["Origin"], "L252 Media Production")
        self.assertEqual(fields["Label"], "Cue Media Engine")
        self.assertEqual((fields["Suite"], fields["Codename"]), ("bookworm", "bookworm"))
        self.assertEqual(fields["Date"], "Mon, 30 Nov 2026 12:00:00 UTC")
        self.assertEqual(fields["Architectures"], "amd64 arm64")
        self.assertEqual(fields["Components"], "main")
        self.assertEqual(set(files), {f"main/binary-{a}/{n}" for a in ("amd64", "arm64") for n in ("Packages", "Packages.gz")})
        base = self.repo / "dists/bookworm"
        for path, want in files.items():
            data = (base / path).read_bytes()
            self.assertEqual(want["size"], len(data), path)
            self.assertEqual(want["md5"], hashlib.md5(data).hexdigest(), path)
            self.assertEqual(want["sha1"], hashlib.sha1(data).hexdigest(), path)
            self.assertEqual(want["sha256"], hashlib.sha256(data).hexdigest(), path)
        self.assertEqual(gzip.decompress((base / "main/binary-arm64/Packages.gz").read_bytes()),
                         (base / "main/binary-arm64/Packages").read_bytes(), "Packages.gz is (re)written from Packages")
        self.assertEqual(run("check", "--repo", self.repo).returncode, 0)

    def test_architectures_exactly_present(self):
        write_index(self.repo, "trixie", "arm64", [stanza("2.9.2", "arm64")])
        (self.repo / "dists/trixie/main/binary-amd64").mkdir(parents=True)        # an empty folder is not an index
        (self.repo / "dists/bookworm/main").mkdir(parents=True)                   # a suite with no index gets no Release
        r = run("release", "--repo", self.repo, "--date", 0)
        self.assertEqual(r.returncode, 0, r.stderr)
        fields, files = apt.parse_release((self.repo / "dists/trixie/Release").read_text())
        self.assertEqual(fields["Architectures"], "arm64")
        self.assertEqual(fields["Date"], "Thu, 01 Jan 1970 00:00:00 UTC")
        self.assertFalse((self.repo / "dists/bookworm/Release").exists())

    def test_date_from_source_date_epoch(self):
        write_index(self.repo, "trixie", "amd64", [stanza("2.9.2")])
        r = run("release", "--repo", self.repo, env={**os.environ, "SOURCE_DATE_EPOCH": "86400"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Date: Fri, 02 Jan 1970 00:00:00 UTC\n", (self.repo / "dists/trixie/Release").read_text())

    def test_empty_tree_fails(self):
        r = run("release", "--repo", self.repo)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no dists", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_check_finds_a_changed_index(self):
        write_index(self.repo, "trixie", "amd64", [stanza("2.9.2")])
        self.assertEqual(run("release", "--repo", self.repo).returncode, 0)
        p = self.repo / "dists/trixie/main/binary-amd64/Packages"
        p.write_bytes(p.read_bytes().replace(b"2.9.2", b"2.9.3"))
        r = run("check", "--repo", self.repo)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("main/binary-amd64/Packages: sha256", r.stderr)
        (self.repo / "dists/trixie/main/binary-amd64/Packages.gz").unlink()
        self.assertIn("Packages.gz: listed in Release but missing", run("check", "--repo", self.repo).stderr)


def build_deb(folder, version, arch="amd64", rel="12", payload=b"", name=None, control_arch=None):
    folder = Path(folder)
    stage = folder / f"stage-{version}-{arch}-{rel}-{len(payload)}"
    (stage / "DEBIAN").mkdir(parents=True)
    (stage / "DEBIAN/control").write_text(CONTROL.replace("2.9.2", version).replace("amd64", control_arch or arch))
    (stage / "opt").mkdir()
    (stage / "opt/payload").write_bytes(payload)
    out = folder / (name or (f"cue-media-engine_{version}_{arch}.deb" if rel is None else f"cue-media-engine_{version}_debian{rel}_{arch}.deb"))
    subprocess.run(["dpkg-deb", "--root-owner-group", "-Zgzip", "--build", str(stage), str(out)], check=True, capture_output=True,
                   env={**os.environ, "SOURCE_DATE_EPOCH": "1796040000"})
    shutil.rmtree(stage)
    return out


@unittest.skipUnless(HAVE_DPKG, "dpkg-deb is not installed (apt-get install dpkg): real .deb files not checked")
class RealDebs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.repo = self.t / "repo"
        self.debs = self.t / "debs"
        self.debs.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, *debs, version=None):
        args = ["add", "--repo", self.repo] + (["--version", version] if version else []) + list(debs)
        return run(*args)

    def test_add_indexes_real_debs(self):
        d12 = build_deb(self.debs, "2.9.2", "amd64", "12", b"a")
        d13 = build_deb(self.debs, "2.9.2", "arm64", "13", b"bb")
        r = self.add(d12, d13, version="2.9.2")
        self.assertEqual(r.returncode, 0, r.stderr)
        for deb, suite, arch in ((d12, "bookworm", "amd64"), (d13, "trixie", "arm64")):
            rel = f"pool/main/c/cue-media-engine/{deb.name}"
            self.assertEqual((self.repo / rel).read_bytes(), deb.read_bytes())
            pk = apt.index_path(self.repo, suite, arch)
            st = apt.parse_packages(pk.read_text())
            self.assertEqual(len(st), 1)
            data = deb.read_bytes()
            self.assertEqual(apt.field(st[0], "Filename"), rel)
            self.assertEqual(apt.field(st[0], "Size"), str(len(data)))
            self.assertEqual(apt.field(st[0], "MD5sum"), hashlib.md5(data).hexdigest())
            self.assertEqual(apt.field(st[0], "SHA1"), hashlib.sha1(data).hexdigest())
            self.assertEqual(apt.field(st[0], "SHA256"), hashlib.sha256(data).hexdigest())
            self.assertEqual(apt.field(st[0], "Architecture"), arch)
            self.assertIn(" for live AV work.\n .\n Second paragraph.", st[0])
            self.assertEqual(gzip.decompress(pk.with_name("Packages.gz").read_bytes()), pk.read_bytes())
        self.assertFalse(apt.index_path(self.repo, "bookworm", "arm64").exists())

    def test_new_name_goes_into_all_four_suites(self):
        """One package per CPU: one pool file, a stanza in each of bookworm, trixie, jammy, noble; an arch only where it exists."""
        d = build_deb(self.debs, "2.9.3", "amd64", None, b"a")
        d2 = build_deb(self.debs, "2.9.3", "arm64", None, b"bb")
        r = self.add(d, d2, version="2.9.3")
        self.assertEqual(r.returncode, 0, r.stderr)
        pool = list((self.repo / "pool").rglob("*.deb"))
        self.assertEqual(sorted(p.name for p in pool), [d.name, d2.name], "one copy of each file, not one per suite")
        for suite in ("bookworm", "trixie", "jammy", "noble"):
            for deb, arch in ((d, "amd64"), (d2, "arm64")):
                st = apt.parse_packages(apt.index_path(self.repo, suite, arch).read_text())
                self.assertEqual(len(st), 1, (suite, arch))
                self.assertEqual(apt.field(st[0], "Filename"), f"pool/main/c/cue-media-engine/{deb.name}")
        self.assertEqual(run("release", "--repo", self.repo, "--date", 1).returncode, 0)
        for suite, label in (("bookworm", "Debian 12"), ("trixie", "Debian 13"), ("jammy", "Ubuntu 22.04"), ("noble", "Ubuntu 24.04")):
            fields, _ = apt.parse_release((self.repo / "dists" / suite / "Release").read_text())
            self.assertEqual((fields["Suite"], fields["Codename"], fields["Architectures"]), (suite, suite, "amd64 arm64"))
            self.assertEqual(fields["Description"], f"Cue Media Engine for {label}")

    def test_new_package_sorts_above_old_in_bookworm_and_trixie(self):
        """The back-filled 2.9.2 (old names) stays; 2.9.3 (new name) is the newest in bookworm and trixie, jammy/noble get only 2.9.3."""
        old12 = build_deb(self.debs, "2.9.2", "amd64", "12", b"o12")
        old13 = build_deb(self.debs, "2.9.2", "amd64", "13", b"o13")
        self.assertEqual(self.add(old12, old13).returncode, 0)
        self.assertEqual(self.add(build_deb(self.debs, "2.9.3", "amd64", None, b"n")).returncode, 0)
        got = {}
        for suite in ("bookworm", "trixie", "jammy", "noble"):
            st = apt.parse_packages(apt.index_path(self.repo, suite, "amd64").read_text())
            got[suite] = [apt.field(x, "Version") for x in st]
        self.assertEqual(got, {"bookworm": ["2.9.2", "2.9.3"], "trixie": ["2.9.2", "2.9.3"], "jammy": ["2.9.3"], "noble": ["2.9.3"]})
        st = apt.parse_packages(apt.index_path(self.repo, "bookworm", "amd64").read_text())
        self.assertTrue(apt.field(st[0], "Filename").endswith("_debian12_amd64.deb"))

    def test_idempotent(self):
        d = build_deb(self.debs, "2.9.2")
        self.assertEqual(self.add(d).returncode, 0)
        self.assertEqual(run("release", "--repo", self.repo, "--date", 1).returncode, 0)
        first = snapshot(self.repo)
        r = self.add(d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("identical, kept", r.stdout)
        self.assertEqual(run("release", "--repo", self.repo, "--date", 1).returncode, 0)
        self.assertEqual(snapshot(self.repo), first)

    def test_new_version_keeps_old(self):
        self.assertEqual(self.add(build_deb(self.debs, "2.9.1")).returncode, 0)
        self.assertEqual(self.add(build_deb(self.debs, "2.9.2")).returncode, 0)
        st = apt.parse_packages(apt.index_path(self.repo, "bookworm", "amd64").read_text())
        self.assertEqual([apt.field(s, "Version") for s in st], ["2.9.1", "2.9.2"])
        self.assertTrue((self.repo / "pool/main/c/cue-media-engine/cue-media-engine_2.9.1_debian12_amd64.deb").is_file())

    def test_refuses_a_different_file_under_an_existing_name(self):
        self.assertEqual(self.add(build_deb(self.debs, "2.9.2", payload=b"one")).returncode, 0)
        other = self.t / "other"
        other.mkdir()
        r = self.add(build_deb(other, "2.9.2", payload=b"two"))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("never overwritten", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_refuses_wrong_architecture_and_version(self):
        r = self.add(build_deb(self.debs, "2.9.2", "amd64", control_arch="arm64"))
        self.assertIn("Architecture arm64", r.stderr)
        r = self.add(build_deb(self.debs, "2.9.1", rel="13"), version="2.9.2")
        self.assertIn("expected 2.9.2", r.stderr)
        r = self.add(build_deb(self.debs, "2.9.3", name="cue-media-engine_2.9.4_debian12_amd64.deb"))
        self.assertIn("the package says 2.9.3", r.stderr)
        r = self.add(build_deb(self.debs, "2.9.2", rel="11"))
        self.assertIn("debian11", r.stderr)
        r = self.add(build_deb(self.debs, "2.9.2", rel=None, control_arch="arm64"))
        self.assertIn("Architecture arm64", r.stderr)
        self.assertFalse(self.repo.exists() and any(self.repo.rglob("Packages")), "nothing indexed after a refusal")

    @unittest.skipUnless(shutil.which("dpkg"), "dpkg is not installed")
    def test_version_order_matches_dpkg(self):
        vs = ["2.9.2", "2.9.2~rc1", "2.9.2~rc10", "2.9.2~rc2", "2.9.10", "2.9.9", "2.10.0", "1:1.0", "2.9.2-1", "2.9.2+b1",
              "2.9.2a", "2.9.2.1", "0~", "0", "2.9.02"]
        for a in vs:
            for b in vs:
                want = 0 if subprocess.run(["dpkg", "--compare-versions", a, "eq", b]).returncode == 0 else \
                    (-1 if subprocess.run(["dpkg", "--compare-versions", a, "lt", b]).returncode == 0 else 1)
                got = apt.version_compare(a, b)
                self.assertEqual((got > 0) - (got < 0), want, f"{a} vs {b}")


@unittest.skipUnless(HAVE_GPG, "gpg, gpgv or gpgconf is not installed (apt-get install gnupg gpgv): signing not checked")
class Signing(unittest.TestCase):
    """A throw-away key only: made here, in temporary homes that are deleted at the end."""
    PASS = "throw-away-test-passphrase"

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="apt-test-")
        t = Path(cls.tmp.name)
        cls.homes = [cls.mkhome(t / "maker"), cls.mkhome(t / "signer"), cls.mkhome(t / "stranger")]
        maker, _, stranger = cls.homes
        cls.pub = t / "public.asc"
        cls.secret_subkey, fpr = cls.make_key(maker, cls.pub)
        cls.other_secret, _ = cls.make_key(stranger, t / "other-public.asc")
        cls.primary = fpr

    @classmethod
    def tearDownClass(cls):
        for h in cls.homes:
            subprocess.run(["gpgconf", "--homedir", str(h), "--kill", "all"], capture_output=True)
        cls.tmp.cleanup()
        for h in cls.homes:
            assert not h.exists(), f"{h} is still there"

    @staticmethod
    def mkhome(p):
        p.mkdir(mode=0o700)
        os.chmod(p, 0o700)
        return p

    @classmethod
    def gpg(cls, home, *argv, input=None):
        r = subprocess.run(["gpg", "--homedir", str(home), "--batch", "--no-tty", "--pinentry-mode", "loopback",
                            "--passphrase-fd", "0", *argv], input=(cls.PASS + "\n").encode() + (input or b""), capture_output=True)
        if r.returncode:
            raise AssertionError(r.stderr.decode())
        return r.stdout

    @classmethod
    def make_key(cls, home, pub_out):
        """As packaging/APT.md: an ed25519 certify-only primary and a signing subkey; returns (armored secret subkey, primary)."""
        cls.gpg(home, "--quick-gen-key", "Throw-away test key <test@example.invalid>", "ed25519", "cert", "1d")
        fpr = [l.split(":")[9] for l in cls.gpg(home, "--with-colons", "--list-keys").decode().splitlines() if l.startswith("fpr:")][0]
        cls.gpg(home, "--quick-add-key", fpr, "ed25519", "sign", "1d")
        Path(pub_out).write_bytes(cls.gpg(home, "--armor", "--export", fpr))
        return cls.gpg(home, "--armor", "--export-secret-subkeys", fpr).decode(), fpr

    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.repo = Path(self.work.name) / "repo"
        write_index(self.repo, "bookworm", "amd64", [stanza("2.9.2")])
        write_index(self.repo, "trixie", "arm64", [stanza("2.9.2", "arm64")])
        self.assertEqual(run("release", "--repo", self.repo).returncode, 0)

    def tearDown(self):
        self.work.cleanup()

    def sign(self, secret=None, home=None):
        env = {**os.environ, "TEST_APT_KEY": secret or self.secret_subkey, "APT_GPG_PASSPHRASE": self.PASS}
        return run("sign", "--repo", self.repo, "--public-key", self.pub, "--gnupghome", home or self.homes[1],
                   "--import-env", "TEST_APT_KEY", env=env)

    def keyring(self):
        k = Path(self.work.name) / "keyring.gpg"
        k.write_bytes(apt.dearmor(self.pub.read_text()))
        return k

    def test_round_trip(self):
        r = self.sign()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(self.primary, r.stdout.split("with key")[1].split("\n")[0], "signed with the subkey, not the primary")
        k = self.keyring()
        for s in ("bookworm", "trixie"):
            d = self.repo / "dists" / s
            self.assertTrue((d / "InRelease").read_text().startswith("-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA512\n"))
            self.assertIn("-----BEGIN PGP SIGNATURE-----", (d / "Release.gpg").read_text())
            self.assertEqual(subprocess.run(["gpgv", "--keyring", str(k), str(d / "InRelease")], capture_output=True).returncode, 0)
            self.assertEqual(subprocess.run(["gpgv", "--keyring", str(k), str(d / "Release.gpg"), str(d / "Release")],
                                            capture_output=True).returncode, 0)
        r = run("check", "--repo", self.repo, "--public-key", self.pub)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("signatures verified", r.stdout)

        # one byte changed in Release: the detached signature fails, and check says so
        d = self.repo / "dists/bookworm"
        data = bytearray((d / "Release").read_bytes())
        i = data.index(b"Origin: L") + len("Origin: ")
        data[i] = ord("M")
        (d / "Release").write_bytes(bytes(data))
        self.assertNotEqual(subprocess.run(["gpgv", "--keyring", str(k), str(d / "Release.gpg"), str(d / "Release")],
                                           capture_output=True).returncode, 0)
        r = run("check", "--repo", self.repo, "--public-key", self.pub)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("dists/bookworm/Release.gpg: bad signature", r.stderr)
        self.assertIn("dists/bookworm/InRelease: does not carry the same text as Release", r.stderr)

        # one byte changed inside InRelease's signed text: InRelease itself fails
        t = self.repo / "dists/trixie/InRelease"
        t.write_bytes(t.read_bytes().replace(b"Label: Cue", b"Label: Cux", 1))
        self.assertNotEqual(subprocess.run(["gpgv", "--keyring", str(k), str(t)], capture_output=True).returncode, 0)
        self.assertIn("dists/trixie/InRelease: bad signature", run("check", "--repo", self.repo, "--public-key", self.pub).stderr)

    def test_refuses_a_key_that_is_not_ours(self):
        r = self.sign(secret=self.other_secret, home=self.homes[2])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("does not belong to", r.stderr)
        self.assertFalse(any(self.repo.rglob("InRelease")), "nothing signed")

    def test_needs_a_private_home_and_a_key(self):
        loose = Path(self.work.name) / "loose"
        loose.mkdir(mode=0o755)
        os.chmod(loose, 0o755)
        r = self.sign(home=loose)
        self.assertIn("mode 700", r.stderr)
        env = {**os.environ, "EMPTY_KEY": ""}
        r = run("sign", "--repo", self.repo, "--public-key", self.pub, "--gnupghome", self.homes[1], "--import-env", "EMPTY_KEY", env=env)
        self.assertIn("is empty", r.stderr)
        r = run("sign", "--repo", self.repo, "--public-key", Path(self.work.name) / "missing.asc", "--gnupghome", self.homes[1])
        self.assertIn("is missing", r.stderr)

    def test_key_files(self):
        r = run("key", "--repo", self.repo, "--public-key", self.pub)
        self.assertEqual(r.returncode, 0, r.stderr)
        want = subprocess.run(["gpg", "--dearmor"], input=self.pub.read_bytes(), capture_output=True).stdout
        self.assertEqual((self.repo / "cue-media-engine.gpg").read_bytes(), want, "the same bytes as gpg --dearmor")
        self.assertEqual((self.repo / "cue-media-engine.asc").read_bytes(), self.pub.read_bytes())
        priv = Path(self.work.name) / "private.asc"
        priv.write_text(self.secret_subkey)
        r = run("key", "--repo", self.repo, "--public-key", priv)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("PRIVATE key", r.stderr)


class ScriptText(unittest.TestCase):
    def test_passphrase_never_on_a_command_line(self):
        t = SCRIPT.read_text()
        self.assertIn('"--passphrase-fd"', t)
        self.assertNotRegex(t, r'"--passphrase"|"--passphrase-file"')
        self.assertIn('"--pinentry-mode", "loopback"', t)

    def test_standard_library_only(self):
        mods = set(re.findall(r"^import (.+)$", SCRIPT.read_text(), re.M)[0].replace(" ", "").split(","))
        self.assertTrue(all(m in sys.stdlib_module_names for m in mods), mods)
        self.assertNotRegex(SCRIPT.read_text(), r"^from (?!pathlib )", "only from pathlib import")


def workflow_text():
    return WORKFLOW.read_text(encoding="utf-8")


def step_run(name):
    m = re.search(rf"- name: {re.escape(name)}\n(.*?)(?=\n      - (name|uses):|\Z)", workflow_text(), re.S)
    assert m, name
    return m.group(1)


class WorkflowText(unittest.TestCase):
    """Plain-text checks: no PyYAML needed."""

    def test_no_xtrace(self):
        t = workflow_text()
        self.assertIsNone(re.search(r"\bset\s+-[A-Za-z]*x", t), "set -x would print the secrets' expansions")
        self.assertNotIn("xtrace", t)

    def test_no_secret_name_echoed(self):
        for n, line in enumerate(workflow_text().splitlines(), 1):
            if re.search(r"\b(echo|printf)\b", line):
                for s in SECRET_ENV:
                    self.assertNotIn(s, line, f"line {n} prints {s}: {line.strip()}")

    def test_exactly_the_configuration_names(self):
        t = workflow_text()
        self.assertEqual(set(re.findall(r"\bsecrets\.([A-Za-z_][A-Za-z0-9_]*)", t)), SECRETS)
        self.assertEqual(set(re.findall(r"\bvars\.([A-Za-z_][A-Za-z0-9_]*)", t)), VARS)

    def test_environment_and_concurrency(self):
        t = workflow_text()
        self.assertRegex(t, r"\n    environment: apt-signing\n")
        self.assertIn("concurrency:\n  group: apt-publish\n  cancel-in-progress: false\n", t)
        self.assertIn("permissions:\n  contents: read\n", t)

    def test_uses_pinned_to_sha(self):
        uses = [l.strip() for l in workflow_text().splitlines() if re.match(r"^\s*(-\s*)?uses:", l)]
        self.assertTrue(uses)
        for l in uses:
            self.assertRegex(l, r"uses:\s*[\w.-]+/[\w./-]+@[0-9a-f]{40}(\s+#.*)?$", "not pinned to a full commit SHA")
        known = set(re.findall(r"uses:\s*(\S+)", (ROOT / ".github/workflows/deb.yml").read_text()))
        for l in uses:
            self.assertIn(l.split("uses:")[1].split()[0], known, "only actions already pinned in deb.yml")

    def test_never_deletes(self):
        t = workflow_text()
        self.assertNotRegex(t, r"aws\s+s3\s+(sync|rm|mv)\b")
        self.assertNotRegex(t, r"s3api\s+delete")
        self.assertNotIn("--delete", t)

    def test_checksum_env(self):
        t = workflow_text()
        self.assertIn("AWS_REQUEST_CHECKSUM_CALCULATION: when_required", t)
        self.assertIn("AWS_RESPONSE_CHECKSUM_VALIDATION: when_required", t)

    def test_upload_order(self):
        """pool/ first, then Packages and Packages.gz, then Release, Release.gpg, InRelease, then only the key files."""
        calls = []
        for l in step_run("Upload to R2").splitlines():
            if not re.search(r'\bput(_pool)?\s+"', l) or "() {" in l or 'put "$1"' in l:
                continue
            if "put_pool" in l:
                calls.append("pool")
            elif "Packages" in l:
                calls.append("index")
            elif re.search(r'dists/\$s/(Release|Release\.gpg|InRelease)"', l):
                calls.append("signed:" + re.search(r'dists/\$s/(\S+?)"', l).group(1))
            elif "cue-media-engine.gpg" in l or "cue-media-engine.asc" in l:
                calls.append("key")
            else:
                self.fail(f"unclassified upload: {l.strip()}")
        kinds = [c.split(":")[0] for c in calls]
        self.assertEqual(kinds, sorted(kinds, key=["pool", "index", "signed", "key"].index), calls)
        self.assertEqual({c for c in calls if c.startswith("signed")}, {"signed:Release", "signed:Release.gpg", "signed:InRelease"})
        self.assertEqual(kinds.count("pool"), 1)
        self.assertGreaterEqual(kinds.count("index"), 2)
        self.assertIn("immutable", step_run("Upload to R2"))
        self.assertIn("never overwritten", step_run("Upload to R2"))

    def test_four_suites_and_four_images(self):
        t = workflow_text()
        self.assertIn("for s in bookworm trixie jammy noble; do", step_run("Fetch the published indexes"))
        self.assertIn("for img in debian:12 debian:13 ubuntu:22.04 ubuntu:24.04; do", step_run("Verify what was published"))
        self.assertIn('platforms="amd64 arm64"', step_run("Download and check the release files"))
        self.assertIn("debian12_amd64 debian12_arm64 debian13_amd64 debian13_arm64", step_run("Download and check the release files"))
        self.assertNotIn("ls repo/dists", t, "a suite that only had a 404 has no Release to upload")

    def test_signing_home_is_temporary(self):
        sign = step_run("Sign the Release files")
        self.assertIn("install -d -m 700", sign)
        self.assertIn("trap cleanup EXIT", sign)
        self.assertIn("--import-env APT_GPG_PRIVATE_KEY", sign)
        self.assertIn("if: always()", step_run("Remove the signing home"))
        self.assertNotRegex(workflow_text(), r"APT_GPG_PRIVATE_KEY\"?\s*>", "the key is never written to a file by the shell")


@unittest.skipIf(yaml is None, "PyYAML is not installed (pip install pyyaml): workflow structure not checked")
class WorkflowYaml(unittest.TestCase):
    def setUp(self):
        self.doc = yaml.safe_load(workflow_text())
        self.job = self.doc["jobs"]["publish"]

    def test_triggers(self):
        on = self.doc.get("on", self.doc.get(True))           # YAML 1.1 reads a bare `on` key as True
        self.assertEqual(set(on), {"release", "workflow_dispatch"})
        self.assertEqual(on["release"], {"types": ["published"]})
        self.assertEqual(set(on["workflow_dispatch"]["inputs"]), {"tag"})

    def test_skips_prereleases(self):
        self.assertEqual(len(self.doc["jobs"]), 1)
        self.assertIn("github.event.release.prerelease == false", self.job["if"])
        self.assertIn("isPrerelease", json.dumps(self.job["steps"]))

    def test_permissions_environment_concurrency(self):
        self.assertEqual(self.doc["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", self.job)
        self.assertEqual(self.job["environment"], "apt-signing")
        self.assertEqual(self.doc["concurrency"], {"group": "apt-publish", "cancel-in-progress": False})

    def test_secrets_only_where_needed(self):
        self.assertNotIn("secrets.", json.dumps(self.job.get("env", {})), "secrets in job-level env")
        holders = {}
        for s in self.job["steps"]:
            env = s.get("env", {})
            self.assertNotIn("secrets.", s.get("run", ""), "a secret interpolated into a script")
            for v in env.values():
                for name in re.findall(r"secrets\.(\w+)(?!\s*!=)", str(v)):
                    if "!= ''" not in str(v):
                        holders.setdefault(name, set()).add(s.get("name"))
        self.assertEqual(holders, {"APT_GPG_PRIVATE_KEY": {"Sign the Release files"}, "APT_GPG_PASSPHRASE": {"Sign the Release files"},
                                   "R2_ACCOUNT_ID": {"Upload to R2"}, "R2_ACCESS_KEY_ID": {"Upload to R2"},
                                   "R2_SECRET_ACCESS_KEY": {"Upload to R2"}})

    def test_step_order(self):
        names = [s.get("name") for s in self.job["steps"]]
        order = ["Fetch the published indexes", "Build the repository tree", "Sign the Release files", "Remove the signing home",
                 "Upload to R2", "Verify what was published"]
        self.assertEqual([n for n in names if n in order], order)


if __name__ == "__main__":
    unittest.main(verbosity=2)
