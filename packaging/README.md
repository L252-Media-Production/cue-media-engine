# Debian package (.deb)

Builds `cue-media-engine_<version>_<amd64|arm64>.deb`, which installs Cue Media Engine as the systemd service `cue-media-engine`.
The package carries its own Python, so ONE file per CPU installs on Debian 12 and 13 and Ubuntu 22.04 and 24.04 (since 2.9.3;
2.9.2 and earlier were built per Debian release as `..._debian<12|13>_<arch>.deb` and depended on that release's `python3`).
The CI workflow `.github/workflows/deb.yml` builds both (see [CI](#ci)).
User guide: [Install from a .deb](../docs/wiki/Install-and-Run.md#install-from-a-deb-debian-12-and-13-ubuntu-2204-and-2404).

## Build

```
packaging/build-deb.sh [--arch amd64|arm64] [--out dist/deb]     # needs docker; default: the host's architecture
LINT=1 packaging/build-deb.sh --arch arm64                       # also run lintian (report only); arm64 needs QEMU/binfmt on x86
DEB_VERSION=2.9.1-rc2 packaging/build-deb.sh                     # version 2.9.1~rc2 instead of APP_VERSION
```

`build-deb.sh` runs `build-in-container.sh` in `ubuntu:22.04` for the target architecture, with the repository mounted
read-only. Ubuntu 22.04 has the oldest glibc (2.35) of the four targets, so the bundled Python and the manylinux wheels built
there run on all of them. Output next to each `.deb`: `<name>.requirements.frozen.txt` and, with `LINT=1`, `<name>.lintian.txt`.
`STAGE_ONLY=1 STAGE_DIR=<empty dir> bash packaging/build-in-container.sh` only assembles the tree (no Docker, no pip, no network;
used by `tests/test_deb_packaging.py`); with `PYTHON_TARBALL=<file>` it also unpacks and trims the Python from that file (the
SHA-256 is checked against the pin). A real build may also take `PYTHON_TARBALL` (a cached copy) instead of downloading.

## The bundled Python

`packaging/python-standalone.json` pins a [python-build-standalone](https://github.com/astral-sh/python-build-standalone) release:
the release tag, the CPython version (3.12.x) and, per architecture, the `install_only_stripped` file name (`x86_64` for amd64,
`aarch64` for arm64) and its SHA-256. The build downloads that file from the release, refuses on a hash mismatch, and unpacks it
to `/opt/cue-media-engine/python/` (root-owned, part of the package). The pin is also shipped as
`/usr/share/doc/cue-media-engine/python-standalone.json`. To move to a newer Python build: change the release, the version and both
names and hashes (take the hashes from the release's `SHA256SUMS`), check the wheels as below, build, and run the golden audio test
under it (packaging must never change the sound).

Before choosing a minor version, every package in `requirements.txt` must have a binary wheel for it on both CPUs, e.g. for 3.12:
`pip download --only-binary=:all: --python-version 3.12 --implementation cp --abi cp312 --platform manylinux_2_35_x86_64
--platform manylinux_2_34_x86_64 ... --platform manylinux2014_x86_64 -r requirements.txt` (list every `manylinux_2_N` from 35
down: with `--platform` pip does not fill in the older tags itself, and the `deno` wheel is `manylinux_2_27` only), and the same
for `aarch64`.

Removed from the unpacked Python (none of it is used by the player or by `venv`): `idlelib`, `tkinter`, `turtledemo`,
`_tkinter` and the Tcl/Tk libraries and data, `pip` in the base interpreter (each venv gets its own pip from `ensurepip`), the `2to3`/`pydoc3` launchers,
`include/`, `lib/pkgconfig`, `libpython3*.so` and `python3*-config` (the interpreter is statically linked), every `test`/`tests`
folder and the shipped `__pycache__`. The stdlib is then compiled again with hash-based `.pyc` files (`unchecked-hash`), so the
read-only interpreter never needs to write bytecode and the build stays repeatable.

## CI

`.github/workflows/deb.yml` builds amd64 (runner `ubuntu-24.04`) and arm64 (runner `ubuntu-24.04-arm`), each in `ubuntu:22.04`
(two jobs, lintian on), version from `packaging/ci-version.sh`:

| Started by | Package version | What it makes |
|---|---|---|
| a push to a `release/**` branch that changes `packaging/`, the workflow, `requirements.txt`, `player.py`, `cpl/` or `static/` | `<APP_VERSION>~ci.<7-char commit>`, e.g. `2.9.0~ci.b09456b` (sorts below `2.9.0`) | two run artifacts `deb-<arch>` (`.deb`, frozen requirements, lintian report), nothing else |
| a manual run (`gh workflow run deb.yml`, only once the file is on `main`) | the same as a branch push | the same |
| a `vX.Y.Z-rcN` tag | `X.Y.Z~rcN` | the artifacts, then a **draft** pre-release with the `.deb` files, frozen requirements and `SHA256SUMS` |
| a `vX.Y.Z` tag | `X.Y.Z`; the job fails if that is not `APP_VERSION` in `cpl/config.py` | the artifacts, then a **draft** Release |

Only a tag build creates or changes a Release; any other `v*` tag fails the build. A newer push to the same branch cancels the
running branch build; tag builds are never cancelled. Download a run's files with `gh run download <run id> -D <dir>`.

## Downloads (dl.cuemestage.com)

When JC **publishes** the draft Release that a tag build made, `.github/workflows/publish-downloads.yml` copies its files to a
Cloudflare R2 bucket served at `https://dl.cuemestage.com`, so a machine can `wget` them
([user guide](../docs/wiki/Install-and-Run.md#install-from-a-deb-debian-12-and-13-ubuntu-2204-and-2404)). The manual publish is the gate: a draft never
triggers it. GitHub stays the source of truth: the job downloads the Release's `.deb` files, `SHA256SUMS` and frozen requirements
with `gh`, runs `sha256sum -c SHA256SUMS`, and `packaging/stage-download-tree.py` (standard library, no network) checks again
(exactly one `.deb` for each of `amd64` and `arm64`; the old four `debian12_`/`debian13_` names of 2.9.1 and 2.9.2 are still accepted, for the back-fill, but never mixed with the new ones) and stages the tree. The
job then uploads that tree file by file with `aws s3 cp` (R2's S3 endpoint) and never deletes anything in the bucket. Last, it
checks every public URL for HTTP 200, that `latest/latest.json` has the tag's version, and the SHA-256 of the `arm64`
file.

Layout, all under `cue-media-engine/`:

| Path | When | Cache-Control |
|---|---|---|
| `releases/<version>/<original file names>`, `releases/<version>/SHA256SUMS` | every published Release (pre-releases too, e.g. `releases/2.9.2~rc1/`) | `public, max-age=31536000, immutable` |
| `latest/cue-media-engine_<arch>.deb` (no version in the name; a back-fill with the old names writes `cue-media-engine_debian<12\|13>_<arch>.deb`), `latest/SHA256SUMS` (with those names), `latest/latest.json` | only a Release that is not a pre-release; `latest.json` is uploaded last | `public, max-age=300` |

`latest.json`: `{"version", "published", "release_url", "files": {"arm64": {"url", "sha256", "size"}, "amd64": ...}}` with both
architectures (the old four keys `debian<12|13>_<arch>` for a back-fill). If `releases/<version>/` is already in the bucket the job fails, unless a manual run sets `overwrite: true`.

| Started by | What it does |
|---|---|
| publishing a Release (`release: published`) | uses this workflow file **as it is at the tagged commit**, so a Release whose tag predates the file (v2.9.1) does not trigger it |
| `gh workflow run publish-downloads.yml -f tag=vX.Y.Z [-f overwrite=true]` | (re-)publishes an existing, published Release; works only once the file is on `main` |

Configuration (repository Settings > Secrets and variables > Actions; the job stops at the start and names any that is missing):

- secrets `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` (an R2 API token with Object Read & Write on that one
  bucket); they are given only to the upload step, as environment variables;
- variable `R2_BUCKET` (the bucket name) and, only if the domain differs, `DL_BASE_URL` (default `https://dl.cuemestage.com`).

The signed apt repository (`publish-apt.yml`, [APT.md](APT.md)) carries the same package in four suites: `bookworm`, `trixie`,
`jammy` and `noble`.

Stage a tree by hand (to look at it): `packaging/stage-download-tree.py --assets <Release files> --out <empty dir> --version 2.9.3
--base-url https://dl.cuemestage.com --latest --release-url <url>`. Tested by `tests/test_download_tree.py`.

## What is in it

- `/opt/cue-media-engine/`: `player.py`, `requirements.txt`, `cpl/`, `static/` (tracked files only, from `git ls-files`) and
  `VERSION`. Root-owned; the folder itself is `cueme:cueme` so the player can write its data there.
- `/opt/cue-media-engine/python/`: the bundled CPython 3.12 ([above](#the-bundled-python)), root-owned and read-only.
- `/usr/share/cue-media-engine/wheels/` and `requirements.frozen.txt`: every Python package as a binary wheel for CPython 3.12
  and that architecture. `postinst` builds `/opt/cue-media-engine/.venv` with `/opt/cue-media-engine/python/bin/python3 -m venv`
  and installs from the wheels with `--no-index` (no internet needed). The stamp `.venv/requirements.installed` holds the
  bundled interpreter's version and the frozen requirements; a venv whose interpreter is not the bundled one (a venv made with
  the system `python3` by 2.9.2 or earlier) is created again.
- The unit `cue-media-engine.service` in `/lib/systemd/system` (systemd reads it there on all four systems) and the conffile
  `/etc/default/cue-media-engine`.
- `/usr/share/doc/cue-media-engine/`: `copyright` (the LICENSE), `NOTICE`, `README.md`, `changelog.gz`,
  `python-standalone.json`.
- `DEBIAN/templates` and `DEBIAN/config` (from `packaging/templates` and `packaging/config`): the one install question, below.

## The install question (debconf)

A first install asks one question, `cue-media-engine/cache_ram_pct` (debconf, priority **high**, default 25):

```
Share of this machine's RAM for the track cache, in percent (10 to 90):
```

It takes a whole number from 10 to 90 (digits only: no sign, no decimals); an empty answer is 25. Anything else shows
"Not a whole number from 10 to 90" and asks again, at most three times in all, then 25 is used. When the answer is not 25 and
`/opt/cue-media-engine` has no `config.json`, `postinst` writes `config.json` with just `{"cache_ram_pct": <answer>}` (owner
`cueme`, mode 0644); the player merges it with its defaults. An existing `config.json` is never touched, and an upgrade,
`dpkg-reconfigure` or an install folder that already has a `config.json` asks nothing and writes nothing. To change the share later,
edit `cache_ram_pct` in `config.json` and restart `cue-media-engine`.

- **Priority high:** debconf's usual threshold, so a plain `sudo apt install ./<file>.deb` in a terminal shows the question. To
  skip it and take 25: `sudo DEBIAN_PRIORITY=critical apt install ./<file>.deb`.
- **Non-interactive** (`DEBIAN_FRONTEND=noninteractive`, no terminal, CI): never waits; the default 25, nothing written.
- **Preseed** before installing (works interactive or not):

  ```
  echo "cue-media-engine cue-media-engine/cache_ram_pct string 50" | sudo debconf-set-selections
  ```

- Purge forgets the answer (`db_purge`); the data in `/opt/cue-media-engine`, `config.json` included, is still kept.

## Decisions

1. Install root `/opt/cue-media-engine`, because the player keeps its data next to `player.py` (`cpl/config.py` `BASE`).
2. Its own Python (pinned python-build-standalone CPython 3.12) and the Python packages from a bundled wheelhouse, binary
   wheels only; the build fails if one is missing, if the Python tarball's SHA-256 differs from the pin, or if a `.py` file does
   not compile with the bundled Python. `postinst` fails loudly if the venv cannot be created.
3. `Depends: ffmpeg, alsa-utils, adduser, debconf (>= 0.5) | debconf-2.0` (nothing about Python). No Bluetooth or
   PulseAudio/PipeWire tool is called by the player; `nice` and `taskset` are Essential. Compressed with xz (`dpkg-deb -Zxz`), which
   every target's dpkg reads.
4. Service user `cueme` (system, member of `audio`, shell `nologin`), created idempotently and never removed.
5. No sandboxing, real-time scheduling or CPU limits in the unit: those need their own audio test first.
6. **Never restarts on upgrade** (a restart cuts the audio): fresh install `enable --now`; upgrade `daemon-reload` and a hint
   `sudo systemctl restart cue-media-engine`. Every `systemctl` call is skipped where systemd is not running.
7. Remove and purge never delete the data (`config.json`, `state.json`, `playlists.json`, `durations.json`, `resume.json`,
   `elevenlabs.key`, `media/`); purge removes only `.venv`, `__pycache__` and `VERSION`. An old `companionplayer` install is
   never touched; if it is running, the new service is enabled but not started (same ports).

Lintian (2.114, in the `ubuntu:22.04` build image): `dir-or-file-in-opt`, `maintainer-script-calls-systemctl` and
`script-not-executable` are overridden on purpose, and so are the tags that come from the bundled Python (`embedded-library`,
`unstripped-binary-or-object`, `hardening-no-pie`, `missing-dependency-on-libc`, `package-installs-python-pycache-dir`,
`shell-script-fails-syntax-check`, `unusual-interpreter`; reasons in `lintian-overrides`); there are no other errors or warnings.
A newer lintian (Debian 13's 2.122) also reports `aliased-location` for `/lib/systemd/system/cue-media-engine.service`: the unit
stays there on purpose (one path that systemd reads on all four systems, and the path the 2.9.2 Debian 12 package used), and the
override cannot be added because lintian 2.114 rejects an unknown tag.

