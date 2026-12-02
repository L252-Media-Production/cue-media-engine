#!/usr/bin/env python3
"""Stage the download tree for dl.cuemestage.com (Cloudflare R2) from the files of a GitHub Release (packaging/README.md,
"Downloads"). Used by .github/workflows/publish-downloads.yml, which then only uploads what this script staged. Standard
library only; runs on Python 3.11. No network.

    packaging/stage-download-tree.py --assets DIR --out DIR --version X --base-url URL [--latest]
                                     [--release-url URL] [--published ISO-UTC]

  --assets       the Release files: the two cue-media-engine_<version>_<amd64|arm64>.deb (one package per CPU, own Python),
                 SHA256SUMS and (optional) the <name>.requirements.frozen.txt files. The old four-package names
                 cue-media-engine_<version>_debian<12|13>_<amd64|arm64>.deb (2.9.1, 2.9.2) are still accepted, for the
                 back-fill; a Release is all new names or all old names, never mixed
  --out          an empty or missing folder; gets cue-media-engine/... and cache-control.json
  --version      the package version, as in the .deb file names (2.9.1, 2.9.2~rc1); every .deb must carry it
  --base-url     the public URL of the bucket (https://dl.cuemestage.com); used for the URLs in latest.json
  --latest       also stage latest/ (only for a Release that is not a pre-release; the version must then be X.Y.Z)
  --release-url  the GitHub Release page, for latest.json (required with --latest)
  --published    the publish time for latest.json (default: now, UTC)

What it checks (any failure exits 1 with a message and stages nothing usable):
  * every file named in SHA256SUMS exists in --assets and has that SHA-256; every .deb in --assets is named in SHA256SUMS;
  * exactly one .deb for each of amd64, arm64 (new names) or for each of debian12_amd64, debian12_arm64, debian13_amd64,
    debian13_arm64 (old names), each with --version; new and old names in one Release are refused.

The tree (under the prefix cue-media-engine/):
  releases/<version>/<original file names>, releases/<version>/SHA256SUMS      Cache-Control: public, max-age=31536000, immutable
  latest/cue-media-engine_<arch>.deb (no version in the name; old names: cue-media-engine_debian<12|13>_<arch>.deb),
  latest/SHA256SUMS (with those names), latest/latest.json                       Cache-Control: public, max-age=300
cache-control.json maps each staged path (relative to --out, = the bucket key) to {"cache_control", "content_type"}, in upload
order: releases/ first, then latest/, and latest/latest.json last (nobody sees a version whose files are not there yet).
"""
import argparse, datetime, hashlib, json, re, shutil, sys
from pathlib import Path

PREFIX = "cue-media-engine"
PLATFORMS = ("amd64", "arm64")
OLD_PLATFORMS = ("debian12_amd64", "debian12_arm64", "debian13_amd64", "debian13_arm64")   # 2.9.1 and 2.9.2, back-fill only
DEB_RE = re.compile(r"^cue-media-engine_(?P<version>[^_/]+)_(?P<platform>(debian\d+_)?[a-z0-9]+)\.deb$")
VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(~rc[0-9]+)?$")
FINAL_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
CC_IMMUTABLE = "public, max-age=31536000, immutable"
CC_LATEST = "public, max-age=300"
CONTENT_TYPES = {".deb": "application/vnd.debian.binary-package", ".json": "application/json", ".txt": "text/plain"}


class StageError(Exception):
    pass


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def content_type(name):
    if name == "SHA256SUMS":
        return "text/plain"
    for ext, ct in CONTENT_TYPES.items():
        if name.endswith(ext):
            return ct
    raise StageError(f"no content type for {name}")


def read_sums(path):
    """{file name: sha256} from a sha256sum file ("<hash>  <name>" or "<hash> *<name>")."""
    sums = {}
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        m = re.match(r"^([0-9a-fA-F]{64}) [ *](.+)$", line)
        if not m:
            raise StageError(f"SHA256SUMS line {n} is not '<sha256>  <file>': {line!r}")
        name = m.group(2)
        if "/" in name or name in (".", ".."):
            raise StageError(f"SHA256SUMS line {n} names a path, not a file: {name!r}")
        if name in sums:
            raise StageError(f"SHA256SUMS names {name} twice")
        sums[name] = m.group(1).lower()
    if not sums:
        raise StageError("SHA256SUMS is empty")
    return sums


def check_assets(assets, version):
    """Verify checksums and the package rule. Returns (sums, {platform: deb file name}); the platforms are the new
    (amd64, arm64) or the old (debian12_amd64 ...) keys, never both."""
    sums_file = assets / "SHA256SUMS"
    if not sums_file.is_file():
        raise StageError(f"{sums_file} not found")
    sums = read_sums(sums_file)
    bad = []
    for name, want in sorted(sums.items()):
        f = assets / name
        if not f.is_file():
            bad.append(f"{name}: named in SHA256SUMS but missing")
        elif sha256(f) != want:
            bad.append(f"{name}: checksum does not match SHA256SUMS")
    debs = sorted(p.name for p in assets.iterdir() if p.is_file() and p.name.endswith(".deb"))
    bad += [f"{d}: not named in SHA256SUMS" for d in debs if d not in sums]
    if bad:
        raise StageError("checksum check failed:\n  " + "\n  ".join(bad))

    by_platform = {}
    for d in debs:
        m = DEB_RE.match(d)
        if not m:
            raise StageError(f"{d}: not cue-media-engine_<version>_<amd64|arm64>.deb")
        if m.group("platform") not in PLATFORMS + OLD_PLATFORMS:
            raise StageError(f"{d}: unknown platform {m.group('platform')} (expected one of {', '.join(PLATFORMS)})")
        by_platform.setdefault(m.group("platform"), []).append(d)
    old = [p for p in by_platform if p in OLD_PLATFORMS]
    if old and len(old) != len(by_platform):
        raise StageError("new (<amd64|arm64>) and old (debian<12|13>_<arch>) .deb names in one Release: " + ", ".join(debs))
    want = OLD_PLATFORMS if old else PLATFORMS
    missing = [p for p in want if p not in by_platform]
    dupes = {p: v for p, v in by_platform.items() if len(v) > 1}
    if missing or dupes:
        msg = []
        if missing:
            msg.append("missing platform(s): " + ", ".join(missing))
        for p, v in sorted(dupes.items()):
            msg.append(f"more than one .deb for {p}: " + ", ".join(v))
        raise StageError("need exactly one .deb for each of " + ", ".join(want) + ":\n  " + "\n  ".join(msg))
    for d in debs:
        v = DEB_RE.match(d).group("version")
        if v != version:
            raise StageError(f"{d}: version {v}, expected {version}")
    return sums, {p: by_platform[p][0] for p in want}


def stage(assets, out, version, base_url, latest=False, release_url=None, published=None):
    assets, out = Path(assets), Path(out)
    if not VERSION_RE.match(version):
        raise StageError(f"version {version!r} is not X.Y.Z or X.Y.Z~rcN")
    if latest and not FINAL_RE.match(version):
        raise StageError(f"--latest with version {version}: latest/ is only for a final X.Y.Z release, never a pre-release")
    if latest and not release_url:
        raise StageError("--latest needs --release-url (for latest.json)")
    if not re.match(r"^https?://[^/\s]+(/[^\s]*)?$", base_url):
        raise StageError(f"--base-url {base_url!r} is not an http(s) URL")
    base_url = base_url.rstrip("/")
    if not assets.is_dir():
        raise StageError(f"--assets {assets} is not a folder")
    if out.exists() and any(out.iterdir()):
        raise StageError(f"--out {out} is not empty")

    sums, debs = check_assets(assets, version)
    plan = {}                                   # bucket key -> headers, in upload order

    rel = f"{PREFIX}/releases/{version}"
    (out / rel).mkdir(parents=True, exist_ok=True)
    for name in sorted(sums):
        shutil.copyfile(assets / name, out / rel / name)
        plan[f"{rel}/{name}"] = {"cache_control": CC_IMMUTABLE, "content_type": content_type(name)}
    shutil.copyfile(assets / "SHA256SUMS", out / rel / "SHA256SUMS")
    plan[f"{rel}/SHA256SUMS"] = {"cache_control": CC_IMMUTABLE, "content_type": "text/plain"}

    if latest:
        lat = f"{PREFIX}/latest"
        (out / lat).mkdir(parents=True, exist_ok=True)
        files, lines = {}, []
        for p in debs:                           # the keys of this Release: amd64/arm64, or the old debianNN_ ones
            fixed = f"cue-media-engine_{p}.deb"
            shutil.copyfile(assets / debs[p], out / lat / fixed)
            plan[f"{lat}/{fixed}"] = {"cache_control": CC_LATEST, "content_type": content_type(fixed)}
            files[p] = {"url": f"{base_url}/{lat}/{fixed}", "sha256": sums[debs[p]], "size": (assets / debs[p]).stat().st_size}
            lines.append(f"{sums[debs[p]]}  {fixed}\n")
        (out / lat / "SHA256SUMS").write_text("".join(lines), encoding="utf-8")
        plan[f"{lat}/SHA256SUMS"] = {"cache_control": CC_LATEST, "content_type": "text/plain"}
        if published is None:
            published = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        doc = {"version": version, "published": published, "release_url": release_url, "files": files}
        (out / lat / "latest.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        plan[f"{lat}/latest.json"] = {"cache_control": CC_LATEST, "content_type": "application/json"}   # last: written after its files

    (out / "cache-control.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    return plan


def main(argv=None):
    ap = argparse.ArgumentParser(description="Stage the dl.cuemestage.com download tree from a Release's files.")
    ap.add_argument("--assets", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--version", required=True)
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--latest", action="store_true")
    ap.add_argument("--release-url")
    ap.add_argument("--published")
    a = ap.parse_args(argv)
    try:
        plan = stage(a.assets, a.out, a.version, a.base_url, a.latest, a.release_url, a.published)
    except StageError as e:
        print(f"stage-download-tree: {e}", file=sys.stderr)
        return 1
    for key in plan:
        print(key)
    return 0


if __name__ == "__main__":
    sys.exit(main())
