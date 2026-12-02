#!/usr/bin/env bash
# Updates Ophanim in place: fetches the new version with git, saves a backup, builds, restarts and checks it.
# If the new version does not answer, Ophanim goes back to the version that ran before.
#
#   sudo ./update.sh                  update now
#   sudo ./update.sh --check          only look for a new version
#   sudo ./update.sh --connect URL    connect this folder to its GitHub repository, once
#                                     (for a private repository with a read-only deploy key)
#
# The Update button under System writes DATA_PATH/ops/update.request. The systemd unit ophanim-upgrade.path
# sees the file and starts this script with --agent. {"action": "check"} only looks for a new version.
# Progress, log and result go to ./ops, which the app sees read-only as /ops.
#
# Settings, users and recordings stay. The backup made before the update is the newest one in BACKUP_PATH;
# sudo ./restore.sh puts it back if ever needed.
# With /etc/ophanim/allowed_signers or deploy/allowed_signers (owned by root) only SSH-signed versions are taken.
set -uo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
DIR=$PWD

wert() { grep -E "^$1=" .env 2>/dev/null | head -1 | cut -d= -f2-; }
LANG_UI=$(wert OPHANIM_LANG)
[[ $LANG_UI == de ]] || LANG_UI=en
# First text English, second German.
L() { if [[ $LANG_UI == de ]]; then printf '%s\n' "$2"; else printf '%s\n' "$1"; fi; }

if [[ $EUID -ne 0 ]]; then
  L "Please run as root, for example: sudo ./update.sh" "Bitte als root ausführen, zum Beispiel: sudo ./update.sh" >&2
  exit 1
fi

OPS=$DIR/ops
mkdir -p "$OPS" && chown root:root "$OPS" && chmod 755 "$OPS"
DATA_PATH=$(wert DATA_PATH)
INBOX=""
# The real path without links: DATA_PATH itself lies in a folder of root, everything below it belongs to the container.
[[ $DATA_PATH == /* ]] && INBOX=$(realpath -e -- "$DATA_PATH" 2>/dev/null)/ops
[[ $INBOX == /*/ops ]] || INBOX=""
APP_UID=10001
# What lies in the container's folder is read and removed by the app's user, not by root.
als_app() { setpriv --reuid=$APP_UID --regid=$APP_UID --clear-groups -- "$@"; }
# Who may release updates: if one of these files exists (owned by root, writable only by root), every new version
# must be signed with one of its keys. Format as for ssh-keygen -Y (allowed_signers), see README.
SIGNERS=""
for f in /etc/ophanim/allowed_signers "$DIR/deploy/allowed_signers"; do
  [[ -e $f || -L $f ]] && { SIGNERS=$f; break; }
done
KEY=/root/.ssh/ophanim_deploy
KNOWN=/root/.ssh/ophanim_known_hosts
# GitHub's published host key (api.github.com/meta), pinned so the first connection cannot be intercepted.
GITHUB_KEY="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"

ACTION=update FROM_AGENT=0 CONNECT=""
while (($#)); do
  case $1 in
    --check) ACTION=check ;;
    --agent) FROM_AGENT=1 ;;
    --connect) ACTION=connect CONNECT=${2:-}; shift ;;
    *) L "Unknown option: $1" "Unbekannte Option: $1" >&2; exit 2 ;;
  esac
  shift
done

# The request comes from the container. Only one word is read from it, and a link is never followed.
# The folder must be exactly DATA_PATH/ops, a real folder of the app's user; root works inside it and nowhere else.
# Reading and removing run as the app's user, so a link or a folder named update.request leads nowhere.
if [[ $FROM_AGENT == 1 ]]; then
  if [[ -z $INBOX ]] || ! cd -P -- "$INBOX" 2>/dev/null || [[ $(pwd -P) != "$INBOX" || $(stat -c %u .) != "$APP_UID" ]]; then
    # Nothing is touched outside the checked folder. ophanim-upgrade.path stops after too many requests.
    echo "update.sh: ${INBOX:-DATA_PATH/ops} is not a folder of the app, request ignored." >&2
    exit 0
  fi
  body=""
  [[ -f update.request && ! -L update.request ]] && body=$(als_app head -c 512 -- update.request 2>/dev/null | tr -cd '[:alnum:] {}":,_.-')
  als_app rm -rf -- update.request 2>/dev/null
  cd "$DIR" || exit 1
  [[ -n $body ]] || exit 0
  [[ $body =~ \"action\":\ *\"check\" ]] && ACTION=check
fi

# At most one update every ten minutes and one check every 20 seconds, however often the container asks.
# Counted only once the lock is held and the run starts. The stamp lies in ./ops, which belongs to root.
too_soon() { # action: true if the container asked again too soon, otherwise the run starts now
  local stamp=$OPS/.agent-$1 pause=600
  [[ $FROM_AGENT == 1 ]] || return 1
  [[ $1 == check ]] && pause=20
  if [[ -f $stamp ]] && (($(date +%s) - $(stat -c %Y "$stamp") < pause)); then
    echo "update.sh: last $1 started less than $pause seconds ago, request ignored." >&2
    return 0
  fi
  touch "$stamp"
  return 1
}

json_escape() { printf '%s' "$1" | tr -d '\000-\037' | sed 's/\\/\\\\/g; s/"/\\"/g'; }

write_ops() { # name, json. Via a new file, so the app never reads half of one.
  local tmp
  tmp=$(mktemp "$OPS/.ops.XXXXXX") || return 1
  printf '%s\n' "$2" >"$tmp" && chmod 644 "$tmp" && mv -f "$tmp" "$OPS/$1"
}

git_here() { git -c safe.directory="$DIR" -C "$DIR" "$@"; }
# true if the commit carries a valid SSH signature from SIGNERS. A signers file others could change checks nothing: refused.
signed() {
  if ! [[ -f $SIGNERS && ! -L $SIGNERS && $(stat -c %u "$SIGNERS") == 0 ]] || (( 8#$(stat -c %a "$SIGNERS") & 8#022 )); then
    echo "$SIGNERS must be a file of root that only root can change." >&2
    return 1
  fi
  git_here -c gpg.format=ssh -c gpg.ssh.allowedSignersFile="$SIGNERS" verify-commit "$1"
}
head_commit() { git_here rev-parse --short HEAD 2>/dev/null || echo ""; }
version_of() { sed -n 's/^__version__ = "\([0-9A-Za-z.+-]*\)".*/\1/p' | head -1; }
version_here() { version_of <backend/ophanim/__init__.py; }
version_at() { git_here show "$1:backend/ophanim/__init__.py" 2>/dev/null | version_of; }

repo_web() { # https address of the repository for the page, or nothing
  local url path
  url=$(git_here remote get-url origin 2>/dev/null) || return 0
  path=${url#https://github.com/}
  path=${path#git@github.com:}
  path=${path#ssh://git@ssh.github.com:443/}
  path=${path%/}
  path=${path%.git}
  [[ $path != "$url" && $path =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] && echo "https://github.com/$path"
}

# ---------------------------------------------------------------- connect

connect() {
  local url=$1 path remote
  path=${url#https://github.com/}
  path=${path#git@github.com:}
  path=${path%/}
  path=${path%.git}
  if [[ $path == "$url" || ! $path =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
    L "Please give the repository like this: sudo ./update.sh --connect https://github.com/OWNER/NAME" \
      "Bitte das Repository so angeben: sudo ./update.sh --connect https://github.com/BESITZER/NAME"
    return 2
  fi
  command -v git >/dev/null || apt-get install -y -q git >/dev/null || { L "git is missing and could not be installed." "git fehlt und ließ sich nicht installieren."; return 1; }
  install -d -m 700 /root/.ssh
  [[ -f $KEY ]] || ssh-keygen -q -t ed25519 -N "" -C "ophanim@$(hostname)" -f "$KEY" || return 1
  printf 'github.com %s\n[ssh.github.com]:443 %s\n' "$GITHUB_KEY" "$GITHUB_KEY" >"$KNOWN"
  chmod 600 "$KNOWN"
  [[ -d .git ]] || git -c safe.directory="$DIR" init -q "$DIR" || return 1
  git_here config core.sshCommand "ssh -i $KEY -o IdentitiesOnly=yes -o UserKnownHostsFile=$KNOWN -o StrictHostKeyChecking=yes -o ConnectTimeout=15"
  # install.sh sets the execute bits itself. Without this, git would count that as a local change and refuse to update.
  git_here config core.fileMode false
  git_here remote remove origin 2>/dev/null
  remote="git@github.com:$path.git"
  git_here remote add origin "$remote"
  if ! git_here ls-remote origin HEAD >/dev/null 2>&1; then
    # Some networks block port 22. GitHub also answers on 443.
    git_here remote set-url origin "ssh://git@ssh.github.com:443/$path.git"
    if ! git_here ls-remote origin HEAD >/dev/null 2>&1; then
      git_here remote set-url origin "$remote"
      echo
      L "GitHub does not let this server in yet. Add this key to the repository once, as a deploy key without write access:" \
        "GitHub lässt diesen Server noch nicht hinein. Diesen Schlüssel einmal im Repository als Deploy-Key ohne Schreibrecht eintragen:"
      echo
      echo "  $(cat "$KEY.pub")"
      echo
      L "  https://github.com/$path/settings/keys/new" "  https://github.com/$path/settings/keys/new"
      echo
      L "Then run the same command again. A public repository needs no key; then check the address." \
        "Danach denselben Befehl noch einmal. Ein öffentliches Repository braucht keinen Schlüssel, dann die Adresse prüfen."
      return 3
    fi
  fi
  local branch
  branch=$(git_here ls-remote --symref origin HEAD 2>/dev/null | sed -n 's|^ref: refs/heads/\([^[:space:]]*\)[[:space:]]*HEAD$|\1|p')
  branch=${branch:-main}
  git_here fetch -q origin "$branch" || return 1
  if [[ -n $SIGNERS ]] && ! signed "origin/$branch"; then
    L "The newest version on GitHub is not signed by a key from $SIGNERS. Nothing was changed." \
      "Die neueste Version auf GitHub ist mit keinem Schlüssel aus $SIGNERS unterschrieben. Es wurde nichts geändert."
    return 1
  fi
  # Files of the running version are replaced by the ones from GitHub. .env, certificates and data are not in git and stay.
  git_here checkout -q -f -B "$branch" "origin/$branch" || return 1
  git_here branch -q -u "origin/$branch" "$branch" || return 1
  chown -R root:root "$DIR"
  chmod -R go-w "$DIR"
  chmod 755 install.sh update.sh restore.sh deploy/watchdog.sh 2>/dev/null
  check_updates >/dev/null 2>&1
  L "Connected to github.com/$path ($branch, version $(version_here), $(head_commit))." \
    "Mit github.com/$path verbunden ($branch, Version $(version_here), $(head_commit))."
  L "Now build this version once: sudo ./update.sh   After that, the Update button under System works." \
    "Jetzt diese Version einmal bauen: sudo ./update.sh   Danach funktioniert der Knopf Aktualisieren unter System."
}

# ---------------------------------------------------------------- check

check_updates() { # writes ops/update.available: how many changes are waiting and what they are
  local out err="" detail="" behind=0 items="" sha ts subj latest=""
  if [[ ! -d .git ]]; then
    err=not_connected
  elif ! out=$(timeout 60 git -c safe.directory="$DIR" -C "$DIR" fetch --quiet 2>&1); then
    err=unreachable
    detail=$(printf '%s\n' "$out" | grep -v '^[[:space:]]*$' | tail -1)
  elif ! git_here rev-parse -q --verify '@{u}' >/dev/null 2>&1; then
    err=no_upstream
  else
    behind=$(git_here rev-list --count 'HEAD..@{u}' 2>/dev/null || echo 0)
    latest=$(version_at '@{u}')
    while IFS=$'\t' read -r sha ts subj; do
      [[ -n $sha ]] || continue
      items="${items:+$items, }{\"commit\": \"$sha\", \"committed_at\": ${ts:-0}, \"subject\": \"$(json_escape "$subj")\"}"
    done < <(git_here log --no-merges --format='%h%x09%ct%x09%s' -n 20 'HEAD..@{u}' 2>/dev/null)
  fi
  # When the version that runs was committed, for "build abc1234 · 27 Nov" on the page
  local built
  built=$(git_here log -1 --format=%ct 2>/dev/null)
  [[ $built =~ ^[0-9]+$ ]] || built=0
  write_ops update.available "{\"checked_at\": $(date +%s), \"current\": \"$(head_commit)\", \"current_at\": $built, \"current_version\": \"$(json_escape "$(version_here)")\", \"latest_version\": \"$(json_escape "$latest")\", \"behind\": ${behind:-0}, \"commits\": [${items}], \"repo\": \"$(json_escape "$(repo_web)")\", \"error\": \"$err\", \"detail\": \"$(json_escape "$detail")\"}"
  [[ -z $err ]]
}

# One update or check at a time, also when someone runs the script by hand.
exec 9>"$OPS/.lock" || exit 1

case $ACTION in
  connect)
    flock -n 9 || { L "An update is running. Wait until it has finished." "Ein Update läuft. Warte, bis es fertig ist."; exit 1; }
    connect "$CONNECT"
    exit $? ;;
  check)
    flock -n 9 || exit 0
    too_soon check && exit 0
    if check_updates; then L "Checked for a new version." "Nach einer neuen Version gesehen."; else L "Could not check for a new version." "Konnte nicht nach einer neuen Version sehen."; exit 1; fi
    exit 0 ;;
esac

# ---------------------------------------------------------------- update

FROM=$(head_commit)
FROM_VERSION=$(version_here)
STARTED=$(date +%s)
STAGE=""
BACKUP_NAME=""
LOG=$(mktemp "$OPS/.update-log.XXXXXX") && chmod 644 "$LOG"

stage() { # download, backup, build, restart, verify, rollback: tells the page how far the update is
  STAGE=$1
  write_ops update.running "{\"started_at\": $STARTED, \"stage\": \"$1\", \"stage_at\": $(date +%s), \"log\": \"$(basename "$LOG")\", \"from_version\": \"$(json_escape "$FROM_VERSION")\", \"from_commit\": \"$FROM\"}"
}

finish() { # status, reason, rolled back (0/1)
  write_ops update.result "{\"finished_at\": $(date +%s), \"started_at\": $STARTED, \"status\": \"$1\", \"reason\": \"$2\", \"stage\": \"$STAGE\", \"rolled_back\": ${3:-0}, \"from_version\": \"$(json_escape "$FROM_VERSION")\", \"from_commit\": \"$FROM\", \"version\": \"$(json_escape "$(version_here)")\", \"commit\": \"$(head_commit)\", \"backup\": \"$(json_escape "$BACKUP_NAME")\"}"
  sleep 1
  mv -f "$LOG" "$OPS/update.log"
  rm -f "$OPS/update.running"
  check_updates >/dev/null 2>&1 || true
}

refuse() { # reason, text: ends before anything changed
  echo "    ! $2"
  finish error "$1"
  exit 1
}

flock -n 9 || { echo "    ! $(L "Another update is running. Wait until it has finished." "Ein anderes Update läuft. Warte, bis es fertig ist.")"; rm -f "$LOG"; exit 1; }
if too_soon update; then
  # The page shows why nothing happened. The log of the last run stays.
  rm -f "$LOG"
  write_ops update.result "{\"finished_at\": $(date +%s), \"started_at\": $STARTED, \"status\": \"error\", \"reason\": \"rate_limited\", \"stage\": \"\", \"rolled_back\": 0, \"from_version\": \"$(json_escape "$FROM_VERSION")\", \"from_commit\": \"$FROM\", \"version\": \"$(json_escape "$FROM_VERSION")\", \"commit\": \"$FROM\", \"backup\": \"\"}"
  exit 0
fi
stage download
exec > >(tee -a "$LOG") 2>&1

L "==> Updating Ophanim $FROM_VERSION" "==> Ophanim $FROM_VERSION wird aktualisiert"
[[ -d .git ]] || refuse not_connected "$(L "This folder is not connected to its repository yet. Run once: sudo $DIR/update.sh --connect https://github.com/OWNER/NAME" \
  "Dieser Ordner ist noch nicht mit seinem Repository verbunden. Einmal ausführen: sudo $DIR/update.sh --connect https://github.com/BESITZER/NAME")"
[[ -f .env ]] || refuse no_env "$(L "There is no .env here. Install Ophanim with install.sh first." "Hier liegt keine .env. Zuerst Ophanim mit install.sh einrichten.")"
# install.sh never moves the folder in the middle of an update, and never hands over a data folder it cannot trust.
# If either would stop it, stop here, before anything changes.
if ! out=$(bash ./install.sh --check-folder 2>&1); then
  printf '%s\n' "$out" | grep -v '^[[:space:]]*$' | sed 's/^/      /'
  refuse unsafe_folder "$(L "This folder or one of the folders in .env is not safe for automatic updates (see above). Nothing was changed. Run this once on the server: sudo $DIR/install.sh" \
    "Dieser Ordner oder einer der Ordner aus .env ist für automatische Updates nicht sicher (siehe oben). Es wurde nichts geändert. Führe auf dem Server einmal aus: sudo $DIR/install.sh")"
fi
command -v docker >/dev/null && docker compose version >/dev/null 2>&1 || refuse no_docker "$(L "Docker Compose is missing." "Docker Compose fehlt.")"

app_running() { [[ -n $(docker compose ps -q --status running app 2>/dev/null) ]]; }
app_python() { # python in the app image: in the running app, or in a one-off container when it is stopped
  if app_running; then docker compose exec -T app python "$@"; else docker compose run --rm --no-deps -T --entrypoint python app "$@"; fi
}

L "    Downloading the new version …" "    Die neue Version wird geholt …"
# Fetch, check the signature of exactly this commit, then move to it. Nothing of the new version runs before the check.
if ! out=$(git_here fetch --quiet 2>&1) || ! NEW=$(git_here rev-parse -q --verify '@{u}^{commit}' 2>&1); then
  printf '%s\n' "$out" "${NEW:-}" | grep -v '^[[:space:]]*$' | sed 's/^/      /'
  refuse download "$(L "Could not download the new version. Nothing was changed." "Die neue Version ließ sich nicht holen. Es wurde nichts geändert.")"
fi
if [[ -n $SIGNERS ]]; then
  # The version that runs now needs no new check; a rebuild of it also works when it predates the signing.
  if [[ $NEW != "$(git_here rev-parse HEAD 2>/dev/null)" ]]; then
    if ! out=$(signed "$NEW" 2>&1); then
      printf '%s\n' "$out" | sed 's/^/      /'
      refuse download "$(L "The new version ($NEW) is not signed by a key from $SIGNERS. Nothing was changed." \
        "Die neue Version ($NEW) ist mit keinem Schlüssel aus $SIGNERS unterschrieben. Es wurde nichts geändert.")"
    fi
    L "    ✓ Signature checked ($SIGNERS)." "    ✓ Unterschrift geprüft ($SIGNERS)."
  fi
else
  L "    Note: new versions are not checked for a signature (no deploy/allowed_signers, see README)." \
    "    Hinweis: Neue Versionen werden nicht auf eine Unterschrift geprüft (keine deploy/allowed_signers, siehe README)."
fi
if ! out=$(git_here merge --ff-only -q "$NEW" 2>&1); then
  printf '%s\n' "$out" | sed 's/^/      /'
  refuse download "$(L "Could not download the new version. Nothing was changed." "Die neue Version ließ sich nicht holen. Es wurde nichts geändert.")"
fi
if [[ $(head_commit) == "$FROM" ]]; then
  L "    ✓ Already the newest version ($FROM_VERSION). It is built again, which also fetches security updates." \
    "    ✓ Schon die neueste Version ($FROM_VERSION). Sie wird neu gebaut, das holt auch Sicherheitsupdates."
else
  n=$(git_here rev-list --count "$FROM..HEAD" 2>/dev/null || echo 0)
  L "    ✓ $n changes fetched ($FROM_VERSION → $(version_here), $FROM → $(head_commit))." \
    "    ✓ $n Änderungen geholt ($FROM_VERSION → $(version_here), $FROM → $(head_commit))."
fi
chmod 755 install.sh update.sh restore.sh deploy/watchdog.sh 2>/dev/null

back_to_old_code() {
  [[ $(head_commit) == "$FROM" ]] || git_here reset -q --keep "$FROM" || git_here reset -q --hard "$FROM"
  chmod 755 install.sh update.sh restore.sh deploy/watchdog.sh 2>/dev/null
}

stage build
L "    Building the new version. This takes a few minutes; Ophanim keeps running meanwhile …" \
  "    Die neue Version wird gebaut. Das dauert einige Minuten, Ophanim läuft solange weiter …"
# Keep the image that runs now under a second name, so going back needs no new build.
HELD=0
docker image inspect ophanim:latest >/dev/null 2>&1 && docker image tag ophanim:latest ophanim:before-update && HELD=1
release_held() { [[ $HELD == 1 ]] && docker image rm ophanim:before-update >/dev/null 2>&1; HELD=0; return 0; }
# Points ophanim:latest back at the image that runs now, so a restart (or a reboot) does not start the new one with old files.
old_image_back() { [[ $HELD == 1 ]] && docker image tag ophanim:before-update ophanim:latest; release_held; }
# Same as install.sh: a new calendar week fetches fresh system packages (ffmpeg, OpenSSL).
export APT_REFRESH
APT_REFRESH=$(date +%G-%V)
if ! docker compose --progress plain build --pull app; then
  old_image_back
  back_to_old_code
  refuse build "$(L "Building the new version failed (see the lines above). Ophanim keeps running the old version." \
    "Der Bau der neuen Version ist fehlgeschlagen (siehe oben). Ophanim läuft mit der alten Version weiter.")"
fi
L "    ✓ The new version is built." "    ✓ Die neue Version ist gebaut."

stage backup
# Right before the restart, so the backup holds everything up to the update.
L "    Saving a backup of the database …" "    Die Datenbank wird gesichert …"
# Runs in the app that is running now, i.e. the old version. Older versions have no ophanim.i18n yet.
BACKUP_PY='
import sys
from ophanim.services import ops
try:
    from ophanim.i18n import _
except ImportError:
    def _(text, **kw):
        return text
st = ops.backup_now(_("before an update"))
print(st.get("name", "") if st.get("ok") else "ERROR " + str(st.get("error", "")))
sys.exit(0 if st.get("ok") else 1)
'
if out=$(app_python -c "$BACKUP_PY" 2>&1); then
  BACKUP_NAME=$(printf '%s\n' "$out" | tail -1)
  L "    ✓ Backup $BACKUP_NAME saved in $(wert BACKUP_PATH)." "    ✓ Sicherung $BACKUP_NAME liegt in $(wert BACKUP_PATH)."
else
  printf '%s\n' "$out" | tail -5 | sed 's/^/      /'
  old_image_back
  back_to_old_code
  refuse backup "$(L "The backup failed, so nothing was changed. Ophanim keeps running the old version." \
    "Die Sicherung ist fehlgeschlagen, deshalb wurde nichts geändert. Ophanim läuft mit der alten Version weiter.")"
fi


VERIFY_PY='
import json, sys, urllib.request
import ophanim
r = json.load(urllib.request.urlopen("http://127.0.0.1:8080/api/health", timeout=4))
print(ophanim.__version__ if r.get("ok") else "unhealthy")
'
healthy() { # seconds: true once the app answers with the version of these files and Caddy runs
  local end=$(($(date +%s) + $1)) v want
  want=$(version_here)
  while (($(date +%s) < end)); do
    v=$(docker compose exec -T app python -c "$VERIFY_PY" 2>/dev/null | tail -1)
    [[ $v == "$want" && -n $(docker compose ps -q --status running caddy 2>/dev/null) ]] && return 0
    sleep 3
  done
  return 1
}

roll_back() { # reason
  local ok=0
  stage rollback
  L "    Going back to version $FROM_VERSION …" "    Zurück zu Version $FROM_VERSION …"
  back_to_old_code
  if [[ $HELD == 1 ]] && docker image tag ophanim:before-update ophanim:latest \
     && docker compose up -d --no-build --force-recreate --remove-orphans && healthy 180; then
    ok=1
  else
    L "    Building version $FROM_VERSION again …" "    Version $FROM_VERSION wird neu gebaut …"
    bash ./install.sh --update && healthy 180 && ok=1
  fi
  release_held
  if [[ $ok == 1 ]]; then
    L "    ! The update did not work. Ophanim runs version $FROM_VERSION again, as before." \
      "    ! Das Update hat nicht geklappt. Ophanim läuft wieder mit Version $FROM_VERSION, wie vorher."
    finish error "$1" 1
  else
    L "    ! The update did not work and version $FROM_VERSION did not start either. See: cd $DIR && docker compose logs --tail 80 app" \
      "    ! Das Update hat nicht geklappt und Version $FROM_VERSION startet auch nicht. Siehe: cd $DIR && docker compose logs --tail 80 app"
    finish error "$1" 2
  fi
  exit 1
}

stage restart
L "    Restarting Ophanim with the new version …" "    Ophanim startet mit der neuen Version neu …"
# install.sh --update starts the new image, sets up the services again and waits for the app.
bash ./install.sh --update || roll_back restart

stage verify
L "    Checking the new version …" "    Die neue Version wird geprüft …"
if ! healthy 120; then
  L "    Last lines of the app log:" "    Letzte Zeilen aus dem Log der App:"
  docker compose logs --tail 30 app 2>&1 | sed 's/^/      /'
  roll_back verify
fi
release_held
docker image prune -f >/dev/null 2>&1 || true
L "    ✓ Ophanim runs version $(version_here) ($(head_commit))." "    ✓ Ophanim läuft mit Version $(version_here) ($(head_commit))."
finish ok "" 0
