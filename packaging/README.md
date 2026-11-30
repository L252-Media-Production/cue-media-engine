# Debian package (.deb)

Builds `cue-media-engine_<version>_debian<12|13>_<amd64|arm64>.deb`, which installs Cue Media Engine as the systemd service
`cue-media-engine`. The CI workflow `.github/workflows/deb.yml` builds all four (see [CI](#ci)).
User guide: [Install from a .deb](../docs/wiki/Install-and-Run.md#install-from-a-deb-debian-12-and-13).

## Build

```
packaging/build-deb.sh [--debian 12|13] [--arch amd64|arm64] [--out dist/deb]     # needs docker; defaults: 12, host arch
LINT=1 packaging/build-deb.sh --debian 13                                          # also run lintian (report only)
DEB_VERSION=2.9.1-rc2 packaging/build-deb.sh                                       # version 2.9.1~rc2 instead of APP_VERSION
```

`build-deb.sh` runs `build-in-container.sh` in `debian:<codename>` for the target architecture, with the repository mounted
read-only. Output next to each `.deb`: `<name>.requirements.frozen.txt` and, with `LINT=1`, `<name>.lintian.txt`.
`STAGE_ONLY=1 STAGE_DIR=<empty dir> bash packaging/build-in-container.sh` only assembles the tree (no Docker, no pip; used by
`tests/test_deb_packaging.py`).

## CI

`.github/workflows/deb.yml` builds Debian 12 and 13 on amd64 and arm64 (four jobs, lintian on), version from
`packaging/ci-version.sh`:

| Started by | Package version | What it makes |
|---|---|---|
| a push to a `release/**` branch that changes `packaging/`, the workflow, `requirements.txt`, `player.py`, `cpl/` or `static/` | `<APP_VERSION>~ci.<7-char commit>`, e.g. `2.9.0~ci.b09456b` (sorts below `2.9.0`) | four run artifacts `deb-debian<12\|13>-<arch>` (`.deb`, frozen requirements, lintian report), nothing else |
| a manual run (`gh workflow run deb.yml`, only once the file is on `main`) | the same as a branch push | the same |
| a `vX.Y.Z-rcN` tag | `X.Y.Z~rcN` | the artifacts, then a **draft** pre-release with the `.deb` files, frozen requirements and `SHA256SUMS` |
| a `vX.Y.Z` tag | `X.Y.Z`; the job fails if that is not `APP_VERSION` in `cpl/config.py` | the artifacts, then a **draft** Release |

Only a tag build creates or changes a Release; any other `v*` tag fails the build. A newer push to the same branch cancels the
running branch build; tag builds are never cancelled. Download a run's files with `gh run download <run id> -D <dir>`.

## Downloads (dl.cuemestage.com)

When JC **publishes** the draft Release that a tag build made, `.github/workflows/publish-downloads.yml` copies its files to a
Cloudflare R2 bucket served at `https://dl.cuemestage.com`, so a machine can `wget` them
([user guide](../docs/wiki/Install-and-Run.md#install-from-a-deb-debian-12-and-13)). The manual publish is the gate: a draft never
triggers it. GitHub stays the source of truth: the job downloads the Release's `.deb` files, `SHA256SUMS` and frozen requirements
with `gh`, runs `sha256sum -c SHA256SUMS`, and `packaging/stage-download-tree.py` (standard library, no network) checks again
(exactly one `.deb` for each of `debian12_amd64`, `debian12_arm64`, `debian13_amd64`, `debian13_arm64`) and stages the tree. The
job then uploads that tree file by file with `aws s3 cp` (R2's S3 endpoint) and never deletes anything in the bucket. Last, it
checks every public URL for HTTP 200, that `latest/latest.json` has the tag's version, and the SHA-256 of the `debian13_arm64`
file.

Layout, all under `cue-media-engine/`:

| Path | When | Cache-Control |
|---|---|---|
| `releases/<version>/<original file names>`, `releases/<version>/SHA256SUMS` | every published Release (pre-releases too, e.g. `releases/2.9.2~rc1/`) | `public, max-age=31536000, immutable` |
| `latest/cue-media-engine_debian<12\|13>_<arch>.deb` (no version in the name), `latest/SHA256SUMS` (with those names), `latest/latest.json` | only a Release that is not a pre-release; `latest.json` is uploaded last | `public, max-age=300` |

`latest.json`: `{"version", "published", "release_url", "files": {"debian13_arm64": {"url", "sha256", "size"}, ...}}` with all
four platforms. If `releases/<version>/` is already in the bucket the job fails, unless a manual run sets `overwrite: true`.

| Started by | What it does |
|---|---|
| publishing a Release (`release: published`) | uses this workflow file **as it is at the tagged commit**, so a Release whose tag predates the file (v2.9.1) does not trigger it |
| `gh workflow run publish-downloads.yml -f tag=vX.Y.Z [-f overwrite=true]` | (re-)publishes an existing, published Release; works only once the file is on `main` |

Configuration (repository Settings > Secrets and variables > Actions; the job stops at the start and names any that is missing):

- secrets `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` (an R2 API token with Object Read & Write on that one
  bucket); they are given only to the upload step, as environment variables;
- variable `R2_BUCKET` (the bucket name) and, only if the domain differs, `DL_BASE_URL` (default `https://dl.cuemestage.com`).

Stage a tree by hand (to look at it): `packaging/stage-download-tree.py --assets <Release files> --out <empty dir> --version 2.9.1
--base-url https://dl.cuemestage.com --latest --release-url <url>`. Tested by `tests/test_download_tree.py`.

## What is in it

- `/opt/cue-media-engine/`: `player.py`, `requirements.txt`, `cpl/`, `static/` (tracked files only, from `git ls-files`) and
  `VERSION`. Root-owned; the folder itself is `cueme:cueme` so the player can write its data there.
- `/usr/share/cue-media-engine/wheels/` and `requirements.frozen.txt`: every Python package as a binary wheel for that Debian
  release and architecture. `postinst` builds `/opt/cue-media-engine/.venv` from them with `--no-index` (no internet needed).
- The unit `cue-media-engine.service` (`/lib/systemd/system` on 12, `/usr/lib/systemd/system` on 13) and the conffile
  `/etc/default/cue-media-engine`.
- `/usr/share/doc/cue-media-engine/`: `copyright` (the LICENSE), `NOTICE`, `README.md`, `changelog.gz`.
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
2. Python packages from a bundled wheelhouse, binary wheels only; the build fails if one is missing, or if a `.py` file does not
   compile with that release's Python. `postinst` fails loudly if the venv cannot be created.
3. `Depends: python3 (that release's version), python3-venv, ffmpeg, alsa-utils, adduser, debconf (>= 0.5) | debconf-2.0`. No Bluetooth or PulseAudio/PipeWire tool
   is called by the player; `nice` and `taskset` are Essential.
4. Service user `cueme` (system, member of `audio`, shell `nologin`), created idempotently and never removed.
5. No sandboxing, real-time scheduling or CPU limits in the unit: those need their own audio test first.
6. **Never restarts on upgrade** (a restart cuts the audio): fresh install `enable --now`; upgrade `daemon-reload` and a hint
   `sudo systemctl restart cue-media-engine`. Every `systemctl` call is skipped where systemd is not running.
7. Remove and purge never delete the data (`config.json`, `state.json`, `playlists.json`, `durations.json`, `resume.json`,
   `elevenlabs.key`, `media/`); purge removes only `.venv`, `__pycache__` and `VERSION`. An old `companionplayer` install is
   never touched; if it is running, the new service is enabled but not started (same ports).

Lintian: `dir-or-file-in-opt`, `maintainer-script-calls-systemctl` and `script-not-executable` are overridden on purpose
(`lintian-overrides`); there are no other errors or warnings.
