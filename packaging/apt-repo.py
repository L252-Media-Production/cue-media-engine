#!/usr/bin/env python3
"""Build and sign the apt repository at https://dl.cuemestage.com/apt (packaging/APT.md). Used by
.github/workflows/publish-apt.yml. Standard library only; runs on Python 3.11. No network: every subcommand works on a local
folder (REPO below), which holds the part of the repository tree the job will upload.

    packaging/apt-repo.py add     --repo REPO [--version X] DEB...
    packaging/apt-repo.py release --repo REPO [--date EPOCH]
    packaging/apt-repo.py sign    --repo REPO --public-key ASC [--gnupghome DIR] [--import-env NAME] [--passphrase-env NAME]
    packaging/apt-repo.py key     --repo REPO --public-key ASC
    packaging/apt-repo.py check   --repo REPO [--public-key ASC] [--allow-missing-gz]

add      Merge .deb files into the tree. The file name decides the suites: <name>_<version>_<arch>.deb (one package per CPU,
         own Python) goes into ALL four suites bookworm, trixie, jammy, noble (one pool file, four indexes); the old
         ..._debian12_<arch>.deb -> bookworm and ..._debian13_<arch>.deb -> trixie (2.9.1, 2.9.2, back-fill) go into their one
         suite; anything else is an error. The architecture must match the package's own
         Architecture field. Each file is copied to pool/main/c/cue-media-engine/<file name> (an existing different file there is
         an error, an identical one is skipped) and its stanza (the control fields from `dpkg-deb -f`, then Filename, Size,
         MD5sum, SHA1, SHA256) goes into dists/<suite>/main/binary-<arch>/Packages: a stanza with the same Package and Version is
         replaced, every other stanza is kept (old versions stay installable), sorted by Package and then Debian version.
         Packages.gz is written next to it (deterministic: no name, mtime 0). Put the Packages files already published into the
         tree first; a missing Packages file is an empty index. --version: every .deb must carry that version.
release  Write dists/<suite>/Release for every suite that has an index: Origin, Label, Suite, Codename, Date (UTC; --date or
         SOURCE_DATE_EPOCH, else now), Architectures (exactly those with a Packages file), Components, and the MD5Sum, SHA1 and
         SHA256 lists (hash, size, path) of every index file. Packages.gz is (re)written from Packages first, so an index that
         was only downloaded (an architecture with no new package) is complete too.
sign     Sign every dists/<suite>/Release with gpg: InRelease (--clearsign) and Release.gpg (--detach-sign --armor), SHA512.
         GNUPGHOME (--gnupghome or the environment) must exist with mode 700; the caller creates and deletes it. --import-env
         first imports the secret key held in that environment variable (sent to gpg on stdin, never written to a file). The
         passphrase is read from the variable --passphrase-env (default APT_GPG_PASSPHRASE) and given to gpg through a pipe
         (--passphrase-fd), never on a command line. The signing key used is the signing-capable secret (sub)key whose fingerprint
         belongs to --public-key; if there is none, nothing is signed. Every signature is verified with gpgv against
         --public-key before the command succeeds.
key      Write cue-media-engine.gpg (binary, for Signed-By) and cue-media-engine.asc (armored) from --public-key.
check    Verify a tree (e.g. downloaded from the public URL): with --public-key, InRelease and Release.gpg verify and InRelease
         carries the same text as Release; every file listed in Release has its size and hashes (a missing one is an error;
         --allow-missing-gz lets a Packages.gz be missing, for a tree of downloaded Packages files); Packages.gz unpacks to
         Packages.

Exit 0 on success; any problem exits 1 with a message (no traceback).
"""
import argparse, base64, datetime, gzip, hashlib, io, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

ORIGIN = "L252 Media Production"
LABEL = "Cue Media Engine"
COMPONENT = "main"
SUITES = {"12": "bookworm", "13": "trixie"}            # old names (debian12_/debian13_): one suite each
ALL_SUITES = ("bookworm", "trixie", "jammy", "noble")   # new names: the one package is in all of them
SUITE_LABEL = {"bookworm": "Debian 12", "trixie": "Debian 13", "jammy": "Ubuntu 22.04", "noble": "Ubuntu 24.04"}
ARCHES = ("amd64", "arm64")
DEB_RE = re.compile(r"^(?P<name>[a-z0-9][a-z0-9.+-]*)_(?P<version>[^_/]+)_(?:debian(?P<rel>\d+)_)?(?P<arch>[a-z0-9]+)\.deb$")
ADDED_FIELDS = ("Filename", "Size", "MD5sum", "SHA1", "SHA256")
HASHES = (("MD5Sum", "md5"), ("SHA1", "sha1"), ("SHA256", "sha256"))
PUBLIC_KEY_NAME = "cue-media-engine"


class RepoError(Exception):
    pass


# ---------------------------------------------------------------- Debian version order (dpkg's algorithm)

def _char_order(c):
    if c == "~":
        return -1
    if c.isalpha():
        return ord(c)
    return ord(c) + 256


def _cmp_part(a, b):
    i = j = 0
    while i < len(a) or j < len(b):
        diff = 0
        while (i < len(a) and not a[i].isdigit()) or (j < len(b) and not b[j].isdigit()):
            ac = _char_order(a[i]) if i < len(a) and not a[i].isdigit() else 0
            bc = _char_order(b[j]) if j < len(b) and not b[j].isdigit() else 0
            if ac != bc:
                return -1 if ac < bc else 1
            i += 1
            j += 1
        while i < len(a) and a[i] == "0":
            i += 1
        while j < len(b) and b[j] == "0":
            j += 1
        while i < len(a) and a[i].isdigit() and j < len(b) and b[j].isdigit():
            if not diff:
                diff = (a[i] > b[j]) - (a[i] < b[j])
            i += 1
            j += 1
        if i < len(a) and a[i].isdigit():
            return 1
        if j < len(b) and b[j].isdigit():
            return -1
        if diff:
            return diff
    return 0


def _split_version(v):
    epoch, _, rest = v.rpartition(":") if ":" in v else ("0", "", v)
    upstream, _, revision = rest.rpartition("-") if "-" in rest else (rest, "", "")
    return int(epoch or 0), upstream, revision


def version_compare(a, b):
    """dpkg --compare-versions: <0, 0, >0."""
    ea, ua, ra = _split_version(a)
    eb, ub, rb = _split_version(b)
    if ea != eb:
        return -1 if ea < eb else 1
    return _cmp_part(ua, ub) or _cmp_part(ra, rb)


class _VersionKey:
    def __init__(self, v):
        self.v = v

    def __lt__(self, other):
        return version_compare(self.v, other.v) < 0

    def __eq__(self, other):
        return version_compare(self.v, other.v) == 0


# ---------------------------------------------------------------- stanzas and Packages

def suite_for(filename):
    """([suites], arch) from a release file name: <pkg>_<ver>_amd64.deb -> (all four suites, 'amd64');
    ..._debian12_amd64.deb -> (['bookworm'], 'amd64')."""
    m = DEB_RE.match(Path(filename).name)
    if not m:
        raise RepoError(f"{filename}: not a <package>_<version>_<arch>.deb (or old ..._debian<N>_<arch>.deb) file name")
    if m["arch"] not in ARCHES:
        raise RepoError(f"{filename}: architecture {m['arch']} is not one of {', '.join(ARCHES)}")
    if m["rel"] is None:
        return list(ALL_SUITES), m["arch"]
    if m["rel"] not in SUITES:
        raise RepoError(f"{filename}: debian{m['rel']} has no suite here (only debian12 = bookworm, debian13 = trixie)")
    return [SUITES[m["rel"]]], m["arch"]


def field(stanza, name):
    m = re.search(rf"^{re.escape(name)}:[ \t]*(.*)$", stanza, re.M | re.I)
    return m.group(1).strip() if m else None


def stanza_from_control(control, filename, size, md5, sha1, sha256):
    """The Packages stanza: the control fields as they are, then Filename, Size and the three hashes."""
    lines = [l for l in control.replace("\r\n", "\n").strip("\n").split("\n")]
    kept, skip = [], False
    for l in lines:
        if l[:1] in (" ", "\t"):
            if not skip:
                kept.append(l)
            continue
        skip = l.split(":", 1)[0].strip().lower() in {f.lower() for f in ADDED_FIELDS}
        if not skip:
            kept.append(l)
    for need in ("Package", "Version", "Architecture"):
        if not field("\n".join(kept), need):
            raise RepoError(f"{filename}: the control data has no {need} field")
    kept += [f"Filename: {filename}", f"Size: {size}", f"MD5sum: {md5}", f"SHA1: {sha1}", f"SHA256: {sha256}"]
    return "\n".join(kept)


def parse_packages(text):
    """The stanzas of a Packages file, each without its trailing newline."""
    text = text.replace("\r\n", "\n")
    return [s.strip("\n") for s in re.split(r"\n[ \t]*\n", text) if s.strip()]


def merge_stanzas(existing, new):
    """existing + new, a stanza of `new` replacing one with the same Package and Version; sorted by Package, then version."""
    out = {}
    for s in list(existing) + list(new):
        key = (field(s, "Package"), field(s, "Version"))
        if not all(key):
            raise RepoError("a Packages stanza without Package or Version:\n" + s[:200])
        out[key] = s
    return [out[k] for k in sorted(out, key=lambda k: (k[0], _VersionKey(k[1])))]


def render_packages(stanzas):
    return "".join(s + "\n\n" for s in stanzas)


def gzip_bytes(data):
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0, compresslevel=9) as g:
        g.write(data)
    return buf.getvalue()


def file_hashes(path):
    hs = {"md5": hashlib.md5(), "sha1": hashlib.sha1(), "sha256": hashlib.sha256()}
    size = 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            size += len(chunk)
            for h in hs.values():
                h.update(chunk)
    return size, {k: h.hexdigest() for k, h in hs.items()}


def deb_control(deb):
    if not shutil.which("dpkg-deb"):
        raise RepoError("dpkg-deb is needed to read the .deb control data (apt-get install dpkg)")
    r = subprocess.run(["dpkg-deb", "-f", str(deb)], capture_output=True, text=True)
    if r.returncode:
        raise RepoError(f"{deb}: dpkg-deb -f failed: {r.stderr.strip()}")
    return r.stdout


def pool_dir(package):
    prefix = package[:4] if package.startswith("lib") else package[:1]
    return f"pool/{COMPONENT}/{prefix}/{package}"


def index_path(repo, suite, arch):
    return Path(repo) / "dists" / suite / COMPONENT / f"binary-{arch}" / "Packages"


def cmd_add(args):
    repo = Path(args.repo)
    groups = {}
    for deb in args.debs:
        deb = Path(deb)
        if not deb.is_file():
            raise RepoError(f"{deb}: no such file")
        suites, arch = suite_for(deb.name)
        control = deb_control(deb)
        pkg, ver, carch = field(control, "Package"), field(control, "Version"), field(control, "Architecture")
        if carch != arch:
            raise RepoError(f"{deb.name}: the name says {arch}, the package says Architecture {carch}")
        if args.version and ver != args.version:
            raise RepoError(f"{deb.name}: version {ver}, expected {args.version}")
        name_ver = DEB_RE.match(deb.name)["version"]
        if name_ver != ver:
            raise RepoError(f"{deb.name}: the name says version {name_ver}, the package says {ver}")
        rel = f"{pool_dir(pkg)}/{deb.name}"
        dest = repo / rel
        size, h = file_hashes(deb)
        if dest.exists():
            dsize, dh = file_hashes(dest)
            if (dsize, dh["sha256"]) != (size, h["sha256"]):
                raise RepoError(f"{rel} is already in the tree with different content (pool files are never overwritten)")
            print(f"pool: {rel} (identical, kept)")
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(deb, dest)
            print(f"pool: {rel}")
        st = stanza_from_control(control, rel, size, h["md5"], h["sha1"], h["sha256"])
        for suite in suites:
            groups.setdefault((suite, arch), []).append(st)
    for (suite, arch), stanzas in sorted(groups.items()):
        p = index_path(repo, suite, arch)
        old = parse_packages(p.read_text(encoding="utf-8")) if p.exists() else []
        merged = merge_stanzas(old, stanzas)
        data = render_packages(merged).encode("utf-8")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        p.with_name("Packages.gz").write_bytes(gzip_bytes(data))
        print(f"index: {p.relative_to(repo)} ({len(old)} stanza(s) before, {len(merged)} now)")
    return 0


# ---------------------------------------------------------------- Release

def release_date(epoch=None):
    if epoch is None:
        sde = os.environ.get("SOURCE_DATE_EPOCH")
        epoch = int(sde) if sde else None
    t = datetime.datetime.now(datetime.timezone.utc) if epoch is None else datetime.datetime.fromtimestamp(int(epoch), datetime.timezone.utc)
    return t.strftime("%a, %d %b %Y %H:%M:%S UTC")


def suites_in(repo):
    d = Path(repo) / "dists"
    return sorted(p.name for p in d.iterdir() if p.is_dir()) if d.is_dir() else []


def release_text(repo, suite, epoch=None):
    base = Path(repo) / "dists" / suite
    arches = sorted(p.name[len("binary-"):] for p in (base / COMPONENT).glob("binary-*") if (p / "Packages").is_file())
    if not arches:
        return None
    files = sorted(str(p.relative_to(base)).replace("\\", "/") for a in arches for p in (base / COMPONENT / f"binary-{a}").iterdir()
                   if p.is_file() and p.name in ("Packages", "Packages.gz"))
    info = {f: file_hashes(base / f) for f in files}
    out = [f"Origin: {ORIGIN}", f"Label: {LABEL}", f"Suite: {suite}", f"Codename: {suite}", f"Date: {release_date(epoch)}",
           f"Architectures: {' '.join(arches)}", f"Components: {COMPONENT}",
           f"Description: {LABEL} for {SUITE_LABEL.get(suite, suite)}"]
    for title, key in HASHES:
        out.append(f"{title}:")
        out += [f" {info[f][1][key]} {info[f][0]:>16} {f}" for f in files]
    return "\n".join(out) + "\n"


def cmd_release(args):
    suites = suites_in(args.repo)
    wrote = 0
    for s in suites:
        for pk in sorted((Path(args.repo) / "dists" / s / COMPONENT).glob("binary-*/Packages")):
            pk.with_name("Packages.gz").write_bytes(gzip_bytes(pk.read_bytes()))
        text = release_text(args.repo, s, args.date)
        if text is None:
            continue
        (Path(args.repo) / "dists" / s / "Release").write_text(text, encoding="utf-8")
        print(f"release: dists/{s}/Release")
        wrote += 1
    if not wrote:
        raise RepoError(f"{args.repo}: no dists/<suite>/main/binary-<arch>/Packages to describe")
    return 0


def parse_release(text):
    """{path: {'size': n, 'md5'|'sha1'|'sha256': hex}} and the plain fields."""
    files, fields, section = {}, {}, None
    for line in text.splitlines():
        if line[:1] in (" ", "\t"):
            if section:
                parts = line.split()
                if len(parts) != 3:
                    raise RepoError(f"Release: bad hash line {line!r}")
                h, size, path = parts
                e = files.setdefault(path, {})
                if e.get("size", int(size)) != int(size):
                    raise RepoError(f"Release: two sizes for {path}")
                e["size"] = int(size)
                e[section] = h
            continue
        name, _, value = line.partition(":")
        section = dict(HASHES).get(name)
        if not section:
            fields[name] = value.strip()
    return fields, files


# ---------------------------------------------------------------- keys

def dearmor(armored):
    """The binary packets of an ASCII-armored OpenPGP block (CRC-24 checked when present)."""
    lines = armored.replace("\r\n", "\n").split("\n")
    try:
        start = next(i for i, l in enumerate(lines) if l.startswith("-----BEGIN PGP "))
        end = next(i for i, l in enumerate(lines) if i > start and l.startswith("-----END PGP "))
    except StopIteration:
        raise RepoError("not an ASCII-armored OpenPGP block") from None
    body = lines[start + 1:end]
    if "" in body:                                   # armor headers end at the first empty line
        body = body[body.index("") + 1:]
    crc = None
    if body and body[-1].startswith("="):
        crc = body.pop()[1:]
    data = base64.b64decode("".join(l.strip() for l in body))
    if crc:
        c = 0xB704CE
        for b in data:
            c ^= b << 16
            for _ in range(8):
                c <<= 1
                if c & 0x1000000:
                    c ^= 0x1864CFB
        if base64.b64encode((c & 0xFFFFFF).to_bytes(3, "big")).decode() != crc:
            raise RepoError("the armored key fails its CRC-24 checksum")
    return data


def read_public_key(path):
    p = Path(path)
    if not p.is_file():
        raise RepoError(f"{path} is missing: commit the repository's public key there first (packaging/APT.md)")
    text = p.read_text(encoding="ascii")
    if "PRIVATE KEY" in text:
        raise RepoError(f"{path} holds a PRIVATE key: never commit that; export the public key with gpg --armor --export")
    if "BEGIN PGP PUBLIC KEY BLOCK" not in text:
        raise RepoError(f"{path} is not an ASCII-armored public key")
    return text, dearmor(text)


def cmd_key(args):
    text, binary = read_public_key(args.public_key)
    repo = Path(args.repo)
    repo.mkdir(parents=True, exist_ok=True)
    (repo / f"{PUBLIC_KEY_NAME}.gpg").write_bytes(binary)
    (repo / f"{PUBLIC_KEY_NAME}.asc").write_text(text, encoding="ascii")
    print(f"key: {PUBLIC_KEY_NAME}.gpg, {PUBLIC_KEY_NAME}.asc")
    return 0


# ---------------------------------------------------------------- gpg

def _need(tool):
    if not shutil.which(tool):
        raise RepoError(f"{tool} is needed (apt-get install gnupg gpgv)")


def _gnupghome(args):
    home = args.gnupghome or os.environ.get("GNUPGHOME")
    if not home:
        raise RepoError("no GNUPGHOME: pass --gnupghome or set GNUPGHOME to a temporary folder (mode 700)")
    h = Path(home)
    if not h.is_dir():
        raise RepoError(f"GNUPGHOME {home} does not exist")
    if os.name == "posix" and (h.stat().st_mode & 0o077):
        raise RepoError(f"GNUPGHOME {home} must have mode 700")
    return str(h)


def _gpg(home, *argv, input=None, passphrase=None):
    cmd = ["gpg", "--homedir", home, "--batch", "--no-tty", "--quiet"]
    fds = ()
    r = None
    if passphrase is not None:
        r, w = os.pipe()
        os.write(w, passphrase.encode("utf-8") + b"\n")
        os.close(w)
        cmd += ["--pinentry-mode", "loopback", "--passphrase-fd", str(r)]
        fds = (r,)
    try:
        return subprocess.run(cmd + list(argv), input=input, capture_output=True, pass_fds=fds)
    finally:
        if r is not None:
            os.close(r)


def public_fingerprints(home, public_asc):
    r = _gpg(home, "--with-colons", "--import-options", "show-only", "--import", str(public_asc))
    if r.returncode:
        raise RepoError(f"cannot read {public_asc}: {r.stderr.decode(errors='replace').strip()}")
    return {l.split(":")[9] for l in r.stdout.decode().splitlines() if l.startswith("fpr:")}


def signing_secret_keys(home):
    """[(fingerprint, created)] of the secret keys and subkeys that can sign and are usable here (no stub, not expired/revoked)."""
    r = _gpg(home, "--with-colons", "--fixed-list-mode", "--list-secret-keys")
    out, cur = [], None
    for l in r.stdout.decode().splitlines():
        f = l.split(":")
        if f[0] in ("sec", "ssb"):
            usable = "s" in f[11].lower() and f[1] not in ("e", "r", "i", "d") and (len(f) <= 14 or not f[14].startswith("#"))
            cur = (int(f[5] or 0),) if usable else None
        elif f[0] == "fpr" and cur is not None:
            out.append((f[9], cur[0]))
            cur = None
    return out


def gpgv_verify(keyring, *files):
    _need("gpgv")
    r = subprocess.run(["gpgv", "--keyring", str(keyring), *map(str, files)], capture_output=True, text=True)
    return r.returncode == 0, (r.stderr + r.stdout).strip()


def _keyring_from(public_asc, folder):
    _, binary = read_public_key(public_asc)
    k = Path(folder) / "keyring.gpg"
    k.write_bytes(binary)
    return k


def cmd_sign(args):
    _need("gpg")
    home = _gnupghome(args)
    repo = Path(args.repo)
    read_public_key(args.public_key)
    if args.import_env:
        secret = os.environ.get(args.import_env, "")
        if not secret.strip():
            raise RepoError(f"the environment variable {args.import_env} is empty: the signing key is not configured")
        r = _gpg(home, "--import", input=secret.encode("utf-8"))
        del secret
        if r.returncode:
            raise RepoError("gpg could not import the signing key: " + r.stderr.decode(errors="replace").strip()[-500:])
    wanted = public_fingerprints(home, args.public_key)
    have = signing_secret_keys(home)
    usable = sorted((c, f) for f, c in have if f in wanted)
    if not usable:
        raise RepoError("the signing key does not belong to " + str(args.public_key) + ": nothing signed"
                        + (f" (secret signing key(s) present: {', '.join(f for f, _ in have)})" if have else " (no secret signing key imported)"))
    fpr = usable[-1][1]
    print(f"sign: with key {fpr}")
    passphrase = os.environ.get(args.passphrase_env, "")
    suites = [s for s in suites_in(repo) if (repo / "dists" / s / "Release").is_file()]
    if not suites:
        raise RepoError(f"{repo}: no dists/<suite>/Release to sign (run the release subcommand first)")
    with tempfile.TemporaryDirectory() as tmp:
        keyring = _keyring_from(args.public_key, tmp)
        for s in suites:
            d = repo / "dists" / s
            for name, mode in (("InRelease", ["--clearsign"]), ("Release.gpg", ["--detach-sign", "--armor"])):
                (d / name).unlink(missing_ok=True)
                r = _gpg(home, "--local-user", fpr + "!", "--digest-algo", "SHA512", *mode, "--output", str(d / name), str(d / "Release"),
                         passphrase=passphrase)
                if r.returncode:
                    raise RepoError(f"gpg could not sign dists/{s}/{name}: " + r.stderr.decode(errors="replace").strip()[-500:])
            ok1, m1 = gpgv_verify(keyring, d / "InRelease")
            ok2, m2 = gpgv_verify(keyring, d / "Release.gpg", d / "Release")
            if not (ok1 and ok2):
                raise RepoError(f"dists/{s}: the new signature does not verify with {args.public_key}:\n{m1}\n{m2}")
            print(f"sign: dists/{s}/InRelease, dists/{s}/Release.gpg (verified with {Path(args.public_key).name})")
    return 0


# ---------------------------------------------------------------- check

def cmd_check(args):
    repo = Path(args.repo)
    suites = [s for s in suites_in(repo) if (repo / "dists" / s / "Release").is_file()]
    if not suites:
        raise RepoError(f"{repo}: no dists/<suite>/Release")
    problems = []
    with tempfile.TemporaryDirectory() as tmp:
        keyring = _keyring_from(args.public_key, tmp) if args.public_key else None
        for s in suites:
            d = repo / "dists" / s
            release = (d / "Release").read_bytes()
            if keyring:
                for name in ("InRelease", "Release.gpg"):
                    if not (d / name).is_file():
                        problems.append(f"dists/{s}/{name}: missing")
                if (d / "InRelease").is_file():
                    ok, msg = gpgv_verify(keyring, d / "InRelease")
                    if not ok:
                        problems.append(f"dists/{s}/InRelease: bad signature: {msg}")
                    else:
                        out = Path(tmp) / f"{s}.inrelease.txt"
                        subprocess.run(["gpgv", "--keyring", str(keyring), "--output", str(out), str(d / "InRelease")], capture_output=True)
                        if not out.is_file() or out.read_bytes().rstrip(b"\n") != release.rstrip(b"\n"):
                            problems.append(f"dists/{s}/InRelease: does not carry the same text as Release")
                if (d / "Release.gpg").is_file():
                    ok, msg = gpgv_verify(keyring, d / "Release.gpg", d / "Release")
                    if not ok:
                        problems.append(f"dists/{s}/Release.gpg: bad signature: {msg}")
            fields, files = parse_release(release.decode("utf-8"))
            for need in ("Origin", "Label", "Suite", "Codename", "Date", "Architectures", "Components"):
                if not fields.get(need):
                    problems.append(f"dists/{s}/Release: no {need} field")
            if not files:
                problems.append(f"dists/{s}/Release: lists no files")
            for path, want in sorted(files.items()):
                p = d / path
                if not p.is_file():
                    if not (args.allow_missing_gz and path.endswith(".gz")):
                        problems.append(f"dists/{s}/{path}: listed in Release but missing")
                    continue
                size, h = file_hashes(p)
                if size != want["size"]:
                    problems.append(f"dists/{s}/{path}: size {size}, Release says {want['size']}")
                for _, key in HASHES:
                    if key not in want:
                        problems.append(f"dists/{s}/{path}: no {key} in Release")
                    elif h[key] != want[key]:
                        problems.append(f"dists/{s}/{path}: {key} {h[key]}, Release says {want[key]}")
            for a in (fields.get("Architectures") or "").split():
                pk = d / COMPONENT / f"binary-{a}" / "Packages"
                if pk.is_file() and pk.with_name("Packages.gz").is_file():
                    if gzip.decompress(pk.with_name("Packages.gz").read_bytes()) != pk.read_bytes():
                        problems.append(f"dists/{s}/{COMPONENT}/binary-{a}/Packages.gz does not unpack to Packages")
            if not problems:
                print(f"check: dists/{s} OK ({len(files)} index file(s){', signatures verified' if keyring else ''})")
    if problems:
        raise RepoError("\n".join(problems))
    return 0


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description="Build and sign the cue-media-engine apt repository (packaging/APT.md).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="merge .deb files into the tree")
    a.add_argument("--repo", required=True)
    a.add_argument("--version")
    a.add_argument("debs", nargs="+")
    r = sub.add_parser("release", help="write dists/<suite>/Release")
    r.add_argument("--repo", required=True)
    r.add_argument("--date", type=int, help="seconds since the epoch (default: SOURCE_DATE_EPOCH, else now)")
    s = sub.add_parser("sign", help="write InRelease and Release.gpg")
    s.add_argument("--repo", required=True)
    s.add_argument("--public-key", required=True)
    s.add_argument("--gnupghome")
    s.add_argument("--import-env", help="environment variable holding the ASCII-armored secret signing subkey to import first")
    s.add_argument("--passphrase-env", default="APT_GPG_PASSPHRASE")
    k = sub.add_parser("key", help="write the public key files")
    k.add_argument("--repo", required=True)
    k.add_argument("--public-key", required=True)
    c = sub.add_parser("check", help="verify a tree")
    c.add_argument("--repo", required=True)
    c.add_argument("--public-key")
    c.add_argument("--allow-missing-gz", action="store_true")
    args = ap.parse_args(argv)
    try:
        return {"add": cmd_add, "release": cmd_release, "sign": cmd_sign, "key": cmd_key, "check": cmd_check}[args.cmd](args)
    except RepoError as e:
        print(f"apt-repo: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
