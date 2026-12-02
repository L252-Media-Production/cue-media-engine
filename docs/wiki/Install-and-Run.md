# Install and run

Starting the player, the Linux service, Raspberry Pi, updating and how the folder is laid out.

## Run
First time only:
```
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```
Every time after that (from this folder):
```
.venv/bin/python player.py
```
Open http://localhost:8080. At startup the available audio output devices are printed.

## Raspberry Pi
```
sudo apt install python3-venv
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python player.py
```
Pick the output with the web page's Output dropdown (HDMI, 3.5 mm jack or a USB interface). If SDL can't find
sound on a headless Pi, try `SDL_AUDIODRIVER=alsa python player.py`. If Companion runs on the same Pi, leave
`companion_host` at 127.0.0.1. On a Pi with a small SD card, set `storage_limit` so the library can't fill it.

Run at boot: `/etc/systemd/system/cue-media-engine.service`
```
[Unit]
Description=Cue Media Engine
After=network-online.target sound.target

[Service]
User=cueme
WorkingDirectory=/opt/cue-media-engine
ExecStart=/opt/cue-media-engine/.venv/bin/python player.py
Restart=always

[Install]
WantedBy=multi-user.target
```
Then `sudo systemctl enable --now cue-media-engine`. Adjust `User` and paths to match your setup.

## Install from a .deb (Debian 12 and 13, Ubuntu 22.04 and 24.04)
One package per CPU, for **Debian 12 and 13 and Ubuntu 22.04 and 24.04**, on amd64 (a NUC or PC) and arm64 (a 64-bit
Raspberry Pi OS or Ubuntu). Other Debian or Ubuntu releases (for example Debian 11 or Ubuntu 20.04, 25.04) are not tested; they
may work, but nobody has tried. The package carries its own Python and every Python package it needs, so the machine needs
**no internet connection** to install it and does not depend on the system's Python (apt only needs `ffmpeg`, `alsa-utils` and
`adduser`, which are usually there or on the install medium).

1. Download the file for your architecture (`dpkg --print-architecture` prints `amd64` or `arm64`). The latest release is
   always at the same address, with no version in the file name:
   ```
   wget -O /tmp/cueme.deb https://dl.cuemestage.com/cue-media-engine/latest/cue-media-engine_<arch>.deb
   sudo apt install /tmp/cueme.deb
   ```
   Or let the machine pick the file itself:
   ```
   f=cue-media-engine_$(dpkg --print-architecture).deb
   wget -O /tmp/$f https://dl.cuemestage.com/cue-media-engine/latest/$f
   sudo apt install /tmp/$f
   ```
   Both install right away (the question in step 3 comes up). Next to the packages are `latest/SHA256SUMS` (with these same
   file names) and `latest/latest.json` (the version, the date and each file's address, SHA-256 and size). Older versions stay
   at `https://dl.cuemestage.com/cue-media-engine/releases/<version>/` with their original file names, and the project's
   **Releases** page on GitHub keeps the same files, for example `cue-media-engine_2.9.3_amd64.deb` and `SHA256SUMS`.
   (2.9.1 and 2.9.2 were published with a file per Debian version, `cue-media-engine_<version>_debian<12|13>_<arch>.deb`; those
   names stay under `releases/`.)
2. Check the download: `sha256sum -c SHA256SUMS --ignore-missing` must print `OK` for your file.
3. Install: `sudo apt install ./cue-media-engine_2.9.3_amd64.deb` (the `./` matters). A first install can ask one
   question, the share of the machine's RAM for the track cache (10 to 90 %, default 25; see the track cache notes below). Press
   Enter to keep 25. With no terminal (or `DEBIAN_FRONTEND=noninteractive`) the default 25 is used without asking. To give the
   answer in advance, before installing: `echo "cue-media-engine cue-media-engine/cache_ram_pct string 50" | sudo debconf-set-selections`. An answer other than 25
   is written to `/opt/cue-media-engine/config.json` as `"cache_ram_pct"`, only when that file does not exist yet.
4. Open `http://<host>:8080`. `systemctl status cue-media-engine` shows the service; `journalctl -u cue-media-engine -f` its log.

What is installed where:
- `/opt/cue-media-engine/`: the program (`player.py`, `cpl/`, `static/`, `VERSION`), the package's own Python (CPython 3.12,
  in `python/`) and the environment `.venv` made from it at install time from the wheels in
  `/usr/share/cue-media-engine/wheels/`. The system's Python is never used.
- **Your data lives in the same folder**: `config.json`, `state.json`, `playlists.json`, `durations.json`, `resume.json`,
  `elevenlabs.key` and `media/library/`. The folder belongs to the user `cueme`; the program files belong to root.
- The service `cue-media-engine` runs as the system user `cueme` (member of `audio`), starts at boot and restarts 2 seconds
  after a crash. On a fresh install it is enabled and started.
- `/etc/default/cue-media-engine`: environment for the service, all commented out. For example, uncomment
  `SDL_AUDIODRIVER=alsa` if SDL finds no sound on a headless machine, then `sudo systemctl restart cue-media-engine`.
  Your edits survive updates.

**Updating:** install the new `.deb` the same way. Your data is kept, and **the player is not restarted**, so an update never
cuts the audio. It keeps running the old code until you run `sudo systemctl restart cue-media-engine`. Restart soon (between
shows): helper processes that the player starts (decoding, import, download) already run from the new files.

**Moving from an old `companionplayer` install** (`/opt/media-player`): the package never touches it. If `companionplayer` is
running when you install, the new service is enabled but not started, because both use ports 8080 and 9000. To move over,
between shows:
```
sudo systemctl disable --now companionplayer
cd /opt/media-player
sudo cp -a config.json state.json playlists.json durations.json resume.json elevenlabs.key media /opt/cue-media-engine/
sudo chown -R cueme:cueme /opt/cue-media-engine/config.json /opt/cue-media-engine/state.json \
  /opt/cue-media-engine/playlists.json /opt/cue-media-engine/durations.json /opt/cue-media-engine/resume.json \
  /opt/cue-media-engine/elevenlabs.key /opt/cue-media-engine/media
sudo systemctl start cue-media-engine
```
(`cp` reports any of those files that you do not have; that is fine.) Companion buttons that run `systemctl` as a shell
command must then use the unit name `cue-media-engine` instead of `companionplayer`. Keep `/opt/media-player` until the new
install has proven itself, then delete it by hand.

**Remove:** `sudo apt remove cue-media-engine` stops and disables the service and removes the program; the data and `.venv`
stay. `sudo apt purge cue-media-engine` also removes `.venv`, the compiled `__pycache__` folders, `VERSION` and
`/etc/default/cue-media-engine`. **Neither ever deletes your data** (`config.json`, `state.json`, `playlists.json`,
`durations.json`, `resume.json`, `elevenlabs.key`, `media/`), and the user `cueme` is kept. Delete
`/opt/cue-media-engine` by hand if you no longer need it.

### Install from the apt repository
The same packages are in a signed apt repository at `https://dl.cuemestage.com/apt`. Add it once; after that the machine
installs and updates the player with `apt` like any other package. This needs an internet connection at install and update
time (the plain download above does not). Run these five lines once (`sudo apt install wget` first if `wget` is missing):
```
sudo install -d -m 0755 /etc/apt/keyrings
sudo wget -O /etc/apt/keyrings/cue-media-engine.gpg https://dl.cuemestage.com/apt/cue-media-engine.gpg
. /etc/os-release
printf 'Types: deb\nURIs: https://dl.cuemestage.com/apt\nSuites: %s\nComponents: main\nSigned-By: /etc/apt/keyrings/cue-media-engine.gpg\n' "$VERSION_CODENAME" | sudo tee /etc/apt/sources.list.d/cue-media-engine.sources
sudo apt update && sudo apt install cue-media-engine
```
The first line makes the folder for the key, the second downloads the repository's public key, the third and fourth write the
sources entry for your system (`bookworm` = Debian 12, `trixie` = Debian 13, `jammy` = Ubuntu 22.04, `noble` = Ubuntu 24.04, from `VERSION_CODENAME`, so the same lines work on all four; the machine's architecture is picked by apt), and the
last one installs. The install asks the same track cache question as above and starts the service.

- **Updating:** `sudo apt update && sudo apt upgrade` installs a new version when there is one. As with the plain `.deb`, the
  player is **not restarted**: run `sudo systemctl restart cue-media-engine` when it suits you (between shows).
- **A specific version:** `apt list -a cue-media-engine` shows the versions in the repository;
  `sudo apt install cue-media-engine=<version>` installs one of them (also to go back to an older one).
- **Holding it:** `sudo apt-mark hold cue-media-engine` keeps the installed version through `apt upgrade` (for example for the
  length of a tour); `sudo apt-mark unhold cue-media-engine` lets it update again.
- **Removing the repository:** `sudo rm /etc/apt/sources.list.d/cue-media-engine.sources /etc/apt/keyrings/cue-media-engine.gpg`
  and `sudo apt update`. The installed player stays; remove it as above if you want.

Three things to know:
1. **Upgrading Debian or Ubuntu to the next release:** the package brings its own Python, so the installed player keeps
   working across a system upgrade. Afterwards change the suite in `/etc/apt/sources.list.d/cue-media-engine.sources` to the new
   release's name (`bookworm`, `trixie`, `jammy` or `noble`); the upgrade tools of some systems disable third-party entries, which
   you then switch back on. A release that is not one of these four has no suite here.
2. **No automatic restart:** `apt upgrade` and `unattended-upgrades` install the new files but never restart the service, so
   the running player keeps the old code until `sudo systemctl restart cue-media-engine`.
3. **Same files:** the repository, the plain downloads above and the GitHub Releases carry the same files. The plain downloads
   stay; use whichever suits the machine.

**Building the package yourself** (needs Docker): `packaging/build-deb.sh --arch amd64` in a clone of the
repository writes the `.deb` to `dist/deb/`. See `packaging/README.md`.

## Folder layout
```
cue-media-engine/
├── player.py           the launcher (starts cpl/)
├── cpl/                the program (Python modules); copy it together with player.py
├── static/             the web page files (index.html, style.css, app.js ...) and help/stage/variables pages (deploy together with player.py)
├── run-player.bat      Windows launcher (run-player.command on a Mac)
├── config.json         optional settings
├── playlists.json      playlists and their order (created automatically)
├── state.json          remembered output device
└── media/library/      all audio files
```
**Updating the player:** copy `player.py`, `cpl/` and `static/` together (replace the old ones completely; the player refuses to start if `cpl/` or `static/` is missing or incomplete). On Windows also copy the new `run-player.bat`. Your playlists, library and settings are picked up on the next
start. To move the player to another machine, copy the whole folder.

**Upgrading from the one-folder-per-playlist layout:** the first start moves every file into `media/library/`
(identical files are merged into one), rewrites the playlists to reference the library, and keeps a safety copy of
the old data as `playlists.pre-library.json`.

## Deploy from a clone (deploy scripts)
The scripts in `deploy/` copy `player.py`, `requirements.txt`, `cpl/` and `static/` (and `run-player.bat` on Windows) from a
clone of this repository into the folder the player runs from (the *install folder*), and write the deployed tag or commit to
`VERSION` there. Your `config.json`, `state.json`, `playlists.json`, `media/` and `elevenlabs.key` in the install folder are never
touched. The script checks out the tag or branch you name in the clone (a branch is reset to `origin` first), so keep no
uncommitted work in that clone. On Windows, stop the player first.

Before anything else the script prints three lines, so you can see what it is about to do:
```
Source folder:  C:\src\cue-media-engine
Source origin:  https://github.com/L252-Media-Production/cue-media-engine.git
Install folder: C:\Apps\CueME (default)
```
The last line says which rule chose the install folder: `set by -App`, `set by CUEME_APP` or `default`.

- **Source folder:** the clone that holds the script. Set `CUEME_SRC` to deploy from another clone.
- **Install folder:** on Windows the `-App` parameter, else the environment variable `CUEME_APP`, else `C:\Apps\CueME`.
  On macOS and Linux `CUEME_APP`, else `/opt/media-player`.
- A folder named by `-App` or `CUEME_APP` must exist: if it does not (a typo), the script stops and changes nothing. Only the
  Windows default `C:\Apps\CueME` is created by the script, on the first deploy. On macOS and Linux the script never creates
  the install folder.

**Windows** (PowerShell):
```
git clone https://github.com/L252-Media-Production/cue-media-engine.git C:\src\cue-media-engine
powershell -ExecutionPolicy Bypass -File C:\src\cue-media-engine\deploy\deploy.ps1 -Ref v2.9.1
C:\Apps\CueME\run-player.bat
```
Another install folder, once: add `-App D:\Show\CueME`. To make it permanent, set it once and open a new PowerShell window:
```
setx CUEME_APP D:\Show\CueME
```
(and, if you keep the clone somewhere else than where you run the script from, `setx CUEME_SRC <clone folder>`).
`run-player.bat` creates the `.venv` on its first start. To create it yourself instead (the script prints these two commands
when the install folder has no `.venv`):
```
py -3 -m venv "C:\Apps\CueME\.venv"
"C:\Apps\CueME\.venv\Scripts\python.exe" -m pip install -r "C:\Apps\CueME\requirements.txt"
```

**macOS and Linux:**
```
git clone https://github.com/L252-Media-Production/cue-media-engine.git ~/cueme-src
mkdir -p ~/cueme
CUEME_APP=~/cueme bash ~/cueme-src/deploy/deploy.sh v2.9.1
cd ~/cueme && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python player.py
```
Without `CUEME_APP` the install folder is `/opt/media-player` (it must exist). On a Linux service, restart the service after
the deploy; run `pip install -r requirements.txt` again only when `requirements.txt` changed.

## Notes
- **No glitches when a track loads.** A track is decoded into RAM before it plays. Decoding MP3, OGG or FLAC
  inside the player freezes its audio for seconds, so that work is done by a helper process instead and the
  music that is playing is never interrupted. The tracks from the focused one onward in its playlist are decoded
  ahead of time (in the background, at low priority), so normally every cue starts instantly.
- If you trigger a track that isn't ready yet (for example straight after starting the player, or one in a
  playlist you haven't focused), whatever is playing carries on, the page shows "Preparing …" and `mp_loading`
  holds the track name, and the new track cuts or crossfades in as soon as it is ready (a few seconds for a long
  MP3 or FLAC). Pressing Stop or Fade out cancels it, and triggering another track replaces it.
- The RAM used for decoded tracks (least recently used first out) is a share of the machine's RAM: `cache_ram_pct` in
  `config.json`, a whole percent from 10 to 90, default 25. The limit is that share or the RAM minus a reserve for the
  system, whichever is smaller; the reserve is 1 GB, or 2 GB when the share is above 25. Decoded audio is about 11 MB per
  minute (stereo, whatever the file type), so 1 GB holds about an hour and a half.

  | RAM | 25 % (default) | 50 % |
  |---|---|---|
  | 4 GB (Raspberry Pi) | 1 GB | 2 GB |
  | 16 GB | 4 GB | 8 GB |
  | 31 GB (NUC) | 7.75 GB | 15.5 GB |

  The default is safe on any machine; a machine that does nothing but play can use more, for example 50. There is no
  control on the page: edit `config.json` and restart the player. Values outside 10 to 90 are taken as 10 or 90. The
  older `cache_mb` setting is replaced: a `config.json` that still has it keeps it as an extra cap (logged once at start)
  until you remove it. Where the RAM cannot be read (Windows) the limit is 768 MB. The track that is playing, the one
  after it and the cue are never dropped; a track that is not in RAM is decoded from its file when it is played.
  `tests/tools/ram_breakdown.py <install folder>` prints what a library needs. Plain WAV files load fastest.
- Formats: wav, mp3, ogg, flac.
- Crossfades use equal-power curves so loudness stays steady.
