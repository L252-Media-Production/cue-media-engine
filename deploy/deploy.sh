#!/usr/bin/env bash
set -euo pipefail
# Usage: deploy/deploy.sh [ref] [install folder]
#   ref             tag or branch to deploy (default: main)
#   install folder  default: $CUEME_APP if set, otherwise /opt/media-player
#   The source checkout is the repository that holds this script ($CUEME_SRC overrides it).
SRC=${CUEME_SRC:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
REF=${1:-main}
APP=${2:-${CUEME_APP:-/opt/media-player}}
if [ ! -d "$APP" ]; then
  echo "The install folder $APP does not exist. Create it first, or pass the folder as the second argument (or set CUEME_APP)." >&2
  exit 1
fi
cd "$SRC"
git fetch -q --tags --prune origin
git checkout -q "$REF"
[ "$REF" = main ] && git pull -q --ff-only
install -m 644 player.py requirements.txt "$APP/"
rsync -a --delete --exclude __pycache__ static/ "$APP/static/"
[ -d cpl ] && rsync -a --delete --exclude __pycache__ cpl/ "$APP/cpl/"
git describe --tags --always > "$APP/VERSION"
echo "Deployed $(cat "$APP/VERSION"). Restart when ready: sudo systemctl restart companionplayer"