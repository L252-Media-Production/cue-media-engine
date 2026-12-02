# The apt repository (dl.cuemestage.com/apt)

A signed apt repository next to the plain downloads, so a machine adds the repository once and then uses
`sudo apt install cue-media-engine` and `sudo apt upgrade`. It carries the same `.deb` files as the GitHub Release and the plain
downloads (`packaging/README.md`, "Downloads"); nothing is rebuilt. The user side is in `docs/wiki/Install-and-Run.md`,
"Install from the apt repository".

- Tool: `packaging/apt-repo.py` (standard library, Python 3.11, no network; subcommands `add`, `release`, `sign`, `key`,
  `check`; see its docstring).
- Workflow: `.github/workflows/publish-apt.yml`.
- Tests: `tests/test_apt_repo.py` (run by `tests/run.py`; no network, throw-away key only).

## How a release reaches the repository

1. `deb.yml` builds the four packages on the `v*` tag and makes a draft Release; JC publishes it.
2. **Release published** triggers `publish-apt.yml` (and `publish-downloads.yml`). A **pre-release is skipped**: the job does not
   even start, so rc versions never enter the apt repository. By hand: Actions > Publish apt repository > Run workflow, with a
   final tag (`vX.Y.Z`; works once the workflow is on `main`).
3. The job runs in the GitHub Environment **`apt-signing`**, which has a required reviewer: it waits until JC approves the run,
   and only then are the signing secrets released to it.
4. It downloads the four `.deb` files and `SHA256SUMS` from the Release and checks them, then downloads **only the existing
   `Packages` files** (and `Release`, to see they belong together) from the public URL; a 404 is an empty repository (the first
   run). No old package is downloaded.
5. `apt-repo.py add` copies the new files into `pool/` and merges their stanzas (a stanza with the same `Package` and `Version`
   is replaced; old versions stay, so `apt install cue-media-engine=<version>` keeps working); `release` writes the `Release`
   files; `sign` imports the signing subkey from the secret (on stdin, never into a file), checks that its fingerprint belongs to
   `packaging/apt-public-key.asc`, signs, and verifies the signatures with that public key. The temporary `GNUPGHOME` (mode 700)
   is deleted when the step ends, even on failure (a second `if: always()` step removes it again).
6. Upload to R2, in this order: (1) the new `.deb` files into `pool/` (immutable; an existing identical file is skipped, an
   existing different file fails the job); (2) `Packages` and `Packages.gz`; (3) `Release`, `Release.gpg` and `InRelease`
   **last**, so a client never sees a `Release` whose indexes are not there yet; (4) the key files. Nothing is ever deleted.
7. Verify through the public URL: `InRelease`, `Release`, `Release.gpg` and the indexes are downloaded; the signatures are checked
   with the committed public key and every hash in `Release` against the downloaded indexes; each new pool file must answer
   200 with the right SHA-256; then `apt-get update` and `apt-cache policy cue-media-engine` run in clean `debian:12` and
   `debian:13` containers, with no warning allowed, and the candidate must be the tag's version. Any mismatch fails the job and
   names the URL or step.

The `concurrency` group `apt-publish` (no cancelling) makes two runs wait for each other, so neither loses the other's stanzas.

## Layout (bucket prefix `apt/`, URL `https://dl.cuemestage.com/apt`)

```
apt/
  cue-media-engine.gpg                                  public key, binary (for Signed-By)          max-age=300
  cue-media-engine.asc                                  the same key, ASCII-armored                 max-age=300
  pool/main/c/cue-media-engine/<original file name>.deb the Release's files, never overwritten      max-age=31536000, immutable
  dists/bookworm/Release, Release.gpg, InRelease        Debian 12                                   max-age=60
  dists/bookworm/main/binary-amd64/Packages, Packages.gz                                            max-age=60
  dists/bookworm/main/binary-arm64/Packages, Packages.gz
  dists/trixie/...                                      Debian 13, the same files
  dists/jammy/...                                       Ubuntu 22.04, the same files
  dists/noble/...                                       Ubuntu 24.04, the same files
```

The file name decides the suites. The one package per CPU, `cue-media-engine_<version>_<arch>.deb` (own Python, since 2.9.3), goes
into **all four suites** `bookworm` (Debian 12), `trixie` (Debian 13), `jammy` (Ubuntu 22.04) and `noble` (Ubuntu 24.04): one file
in `pool/`, four indexes that name it, so the version order is the same everywhere and 2.9.3 sorts above 2.9.2 (an installed
2.9.2 upgrades with `apt upgrade`). The old `..._debian12_<arch>.deb` goes to `bookworm` only and `..._debian13_<arch>.deb` to
`trixie` only (2.9.1 and 2.9.2, accepted for the back-fill; their stanzas stay in the indexes). The sources line stays
`Suites: $VERSION_CODENAME`, so it works on Ubuntu unchanged. Component `main`, architectures `amd64` and `arm64`. `Release`: Origin `L252 Media Production`, Label `Cue Media Engine`, Suite and Codename,
Date (UTC), Architectures, Components, and MD5Sum/SHA1/SHA256 of every index. `InRelease` is clear-signed and `Release.gpg` an
armored detached signature, both SHA512 (proved against apt on Debian 12 and 13 and Ubuntu 22.04 and 24.04; see "Testing locally"). The `apt/` prefix lives
next to `cue-media-engine/` (the plain downloads) and never touches it.

## Configuration

| Name | Kind | Where |
|---|---|---|
| `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` | repository secrets | as for `publish-downloads.yml` |
| `R2_BUCKET` | repository variable | as for `publish-downloads.yml` |
| `APT_GPG_PRIVATE_KEY` | **environment secret** of `apt-signing` | the ASCII-armored **signing subkey only** (`--export-secret-subkeys`) |
| `APT_GPG_PASSPHRASE` | **environment secret** of `apt-signing` | the passphrase of that subkey |
| `packaging/apt-public-key.asc` | committed file | the public key (primary + subkeys) |

The Environment `apt-signing` (Settings > Environments) needs a **required reviewer** (JC). The workflow stops with a clear
message when a secret or the variable is missing, when `packaging/apt-public-key.asc` is missing, or when the imported signing
key does not belong to that public key. The signing secrets are given to the signing step only, the R2 secrets to the upload
step only; nothing echoes them and there is no `set -x`.

The repository key (created 2026-11-30, user ID `Cue Media Engine apt repository`):

| Key | Fingerprint | Unspaced | Use, expiry |
|---|---|---|---|
| primary | `23AC B2D7 FD7D 2194 DD9E  0447 1608 3676 9D66 0E14` | `23ACB2D7FD7D2194DD9E0447160836769D660E14` | ed25519, certify only, no expiry |
| signing subkey | `D1D6 70F1 D503 EF67 5253  BDFD 246B 1C75 20E0 3B7D` | `D1D670F1D503EF675253BDFD246B1C7520E03B7D` | ed25519, signing, expires **2028-11-29** |

The public key file is `packaging/apt-public-key.asc`; the workflow refuses a signing key that does not belong to it.

## The signing key

Run these on an **offline machine** (or a live USB system with no network); the primary key never leaves it, or keep it on a
hardware key. Each command says what it does.

```
# A keyring of its own, on the offline machine (or an encrypted USB stick).
export GNUPGHOME="$HOME/cueme-apt-key"
install -d -m 700 "$GNUPGHOME"

# The primary key: ed25519, certify only (it signs nothing but its own subkeys), no expiry. gpg asks for a passphrase.
gpg --quick-gen-key 'Cue Media Engine apt repository' ed25519 cert never

# Its fingerprint, for the commands below.
FPR=$(gpg --with-colons --list-keys | awk -F: '/^fpr:/ {print $10; exit}')
echo "$FPR"

# The signing subkey: ed25519, signing only, expires in two years.
gpg --quick-add-key "$FPR" ed25519 sign 2y

# A revocation certificate for the primary key. Store it offline (paper or a second USB stick), apart from the key:
# whoever has it can revoke the key, and it is the way out if the primary key is lost or stolen.
gpg --output cueme-apt-revoke.asc --gen-revoke "$FPR"

# The public key (primary + subkeys). This file is committed as packaging/apt-public-key.asc.
gpg --armor --export "$FPR" > apt-public-key.asc

# The secret signing SUBKEY only (the primary key's secret part is not in it). This goes into the GitHub secret.
gpg --armor --export-secret-subkeys "$FPR" > apt-signing-subkey.asc

# Check the export: in a throw-away keyring it must show "sec#" (primary absent) and "ssb" with usage [S].
T=$(mktemp -d) && gpg --homedir "$T" --batch --import apt-signing-subkey.asc && gpg --homedir "$T" -K; gpgconf --homedir "$T" --kill all; rm -rf "$T"

# The full fingerprints (primary and subkey), for the fingerprint line in packaging/APT.md.
gpg --fingerprint --with-subkey-fingerprints "$FPR"
```

Then, on a machine with `gh` logged in (the subkey file is moved there on the USB stick):

```
# The two environment secrets (gh reads the key from the file and asks for the passphrase; nothing lands in the shell history).
gh secret set APT_GPG_PRIVATE_KEY --env apt-signing < apt-signing-subkey.asc
gh secret set APT_GPG_PASSPHRASE --env apt-signing

# The exported subkey is no longer needed outside the offline keyring.
shred -u apt-signing-subkey.asc

# The public key, committed on the release branch (the next published Release uploads it as apt/cue-media-engine.gpg).
cp apt-public-key.asc packaging/apt-public-key.asc
git add packaging/apt-public-key.asc && git commit -m "Package: apt repository public key"
```

Then record the primary and subkey fingerprints (`gpg --fingerprint --with-subkey-fingerprints "$FPR"`) and the subkey expiry
in the key table under "Configuration" above.

### Rotating the key

The subkey expires after two years; after that apt rejects its signatures. Rotate a month or more before, or at once if the
subkey may be compromised.

```
# On the offline machine: a new signing subkey (the old one stays in the key and stays valid until it expires).
export GNUPGHOME="$HOME/cueme-apt-key"
FPR=<primary fingerprint>
gpg --quick-add-key "$FPR" ed25519 sign 2y
NEW=$(gpg --with-colons --list-keys "$FPR" | awk -F: '/^fpr:/ {f=$10} END {print f}')   # the newest subkey's fingerprint

# The public key now holds both subkeys: commit it as packaging/apt-public-key.asc.
gpg --armor --export "$FPR" > apt-public-key.asc
```

1. Commit the new `packaging/apt-public-key.asc` and publish a Release: the job uploads it as
   `https://dl.cuemestage.com/apt/cue-media-engine.gpg` while it still signs with the **old** subkey (the secret is unchanged).
2. Every machine re-downloads the key (the same command as at install):
   `sudo wget -O /etc/apt/keyrings/cue-media-engine.gpg https://dl.cuemestage.com/apt/cue-media-engine.gpg`.
   Keep the old subkey trusted (in the public key) until the last machine has the new file.
3. Only then switch the secret to the new subkey alone (the `!` exports exactly that subkey):
   `gpg --armor --export-secret-subkeys "$NEW!" > apt-signing-subkey.asc`, then `gh secret set APT_GPG_PRIVATE_KEY --env apt-signing < apt-signing-subkey.asc`
   (and the passphrase secret if it changed), then `shred -u apt-signing-subkey.asc`.
4. Update the key table under "Configuration" above (the new subkey fingerprint and expiry).

To extend the old subkey instead (`gpg --quick-set-expire "$FPR" 2y <subkey fingerprint>`), publish the new public key the same
way: a machine still holding the old key file sees the old expiry date and fails after it.

If the subkey is compromised: revoke it on the offline machine (`gpg --edit-key "$FPR"`, `key N`, `revkey`, `save`), publish the
new public key and rotate at once. If the primary key is compromised or lost: import the revocation certificate
(`gpg --import cueme-apt-revoke.asc`), create a new key from the top, and every machine must replace its key file.

## Honest limits

- **System upgrades.** The package carries its own Python, so it no longer breaks when Debian 12 becomes 13 (or Ubuntu 22.04
  becomes 24.04). Change the suite in the sources entry to the new release's codename afterwards; some upgrade tools disable
  third-party entries, which you then switch back on.
- **No restart.** `apt upgrade` and `unattended-upgrades` install the new files but never restart the service (as the package
  always does), so the running player keeps the old code until `sudo systemctl restart cue-media-engine`.
- **Same files.** The repository and the plain downloads carry the same files; the plain downloads stay.
- **Ubuntu.** Only 22.04 (`jammy`) and 24.04 (`noble`) have a suite. Other Ubuntu releases (and their interim releases) and
  Debian 11 have none and are not tested.
- Not covered: armhf, source packages, delta indexes (`pdiff`), `by-hash`.

## Testing locally

`tests/test_apt_repo.py` needs no network (it skips with a reason where `dpkg-deb`, `gpg` or PyYAML is missing). The 2.9.2 run
also proved the tree against real apt: a repository built with `apt-repo.py` from real packages, signed with a throw-away key in
a temporary `GNUPGHOME`, mounted read-only into clean `debian:12` and `debian:13` containers with a deb822 `.sources` file
(`URIs: file:/repo`, `Signed-By:` the throw-away public key). `apt-get update` passed with no warning, `apt-cache policy` showed
the right candidate, `apt-get install -y cue-media-engine` worked; a wrong key and a tampered `Packages` file were both rejected.
