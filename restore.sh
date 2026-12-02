#!/usr/bin/env bash
# Spielt eine nächtliche Sicherung zurück.
#   sudo ./restore.sh                     zeigt die vorhandenen Sicherungen
#   sudo ./restore.sh 2026-11-26_031500   spielt diese Sicherung zurück
#   sudo ./restore.sh --force-unsigned 2026-11-26_031500
#                                         auch ohne gültige manifest.json (Sicherungen älterer Versionen)
# Sprache aus OPHANIM_LANG in .env (en oder de), sonst Englisch.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
LANG_UI=en
[[ -r .env ]] && LANG_UI=$(grep -E '^OPHANIM_LANG=' .env | head -1 | cut -d= -f2- || true)
[[ $LANG_UI == de ]] || LANG_UI=en
# Erster Text Englisch, zweiter Deutsch.
L() { if [[ $LANG_UI == de ]]; then printf '%s\n' "$2"; else printf '%s\n' "$1"; fi; }
abbruch() { echo "$*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || abbruch "$(L "Please run as root, for example: sudo ./restore.sh" "Bitte als root ausführen, zum Beispiel: sudo ./restore.sh")"
[[ -f .env ]] || abbruch "$(L "There is no .env here. Run the script in the installation folder (usually /opt/ophanim)." "Hier liegt keine .env. Starte das Skript im Installationsordner (meist /opt/ophanim).")"
wert() { grep -E "^$1=" .env | head -1 | cut -d= -f2-; }
BACKUP_PATH=$(wert BACKUP_PATH)
# Ohne Prüfung der Prüfsummen nur auf ausdrücklichen Wunsch. Links in der Sicherung lehnt restore.py immer ab.
FORCE=()
[[ ${1:-} == --force-unsigned ]] && FORCE=(--force-unsigned) && shift
[[ -n $BACKUP_PATH && -d $BACKUP_PATH ]] || abbruch "$(L "The backup folder from .env (BACKUP_PATH) is missing." "Der Sicherungsordner aus .env (BACKUP_PATH) fehlt.")"

if [[ $# -eq 0 ]]; then
  L "Backups in $BACKUP_PATH:" "Vorhandene Sicherungen in $BACKUP_PATH:"
  ls -1 "$BACKUP_PATH" | grep -E '^[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{6}$' || L "  none" "  keine"
  L "To restore: sudo ./restore.sh <name>" "Zurückspielen: sudo ./restore.sh <Name>"
  exit 0
fi
NAME=$(basename "$1")
[[ $NAME =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{6}$ && -f $BACKUP_PATH/$NAME/ophanim.db ]] || abbruch "$(L "This backup does not exist: $NAME" "Diese Sicherung gibt es nicht: $NAME")"

L "The database is reset to the state of $NAME. Everything set up after that is lost." \
  "Die Datenbank wird auf den Stand von $NAME zurückgesetzt. Alles, was danach eingestellt wurde, ist dann weg."
L "Recordings are kept. The current database stays as a copy in the data folder." \
  "Aufnahmen bleiben erhalten. Die jetzige Datenbank bleibt als Kopie im Datenordner liegen."
BESTAETIGUNG=$(L yes ja)
read -rp "$(L "Continue? Type yes: " "Fortfahren? Tippe ja: ")" ok </dev/tty
[[ $ok == "$BESTAETIGUNG" ]] || abbruch "$(L "Cancelled." "Abgebrochen.")"

docker compose stop app
[[ ${#FORCE[@]} -gt 0 ]] && L "Without checking: the backup may have been changed on the backup disk." \
  "Ohne Prüfung: Die Sicherung könnte auf der Sicherungsplatte verändert worden sein."
if docker compose run --rm --no-deps app python -m ophanim.restore "${FORCE[@]}" "/backup/$NAME"; then
  docker compose up -d
  L "Done. Ophanim is running again with the state of $NAME." "Fertig. Ophanim läuft wieder mit dem Stand von $NAME."
else
  docker compose up -d
  abbruch "$(L "Restoring failed. Ophanim keeps running with the previous database." "Das Zurückspielen ist fehlgeschlagen. Ophanim läuft mit der bisherigen Datenbank weiter.")"
fi
