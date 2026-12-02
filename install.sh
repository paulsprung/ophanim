#!/usr/bin/env bash
# Richtet Ophanim auf Ubuntu (22.04 oder neuer) oder Debian (12 oder neuer) ein.
# Mehrfach ausführbar: Ein weiterer Lauf aktualisiert eine bestehende Installation.
#   sudo ./install.sh            einrichten oder aktualisieren, mit Dialogfenstern (whiptail), sonst mit Textfragen
#   sudo ./install.sh --update   nur neu bauen und starten, ohne Rückfragen (so läuft auch die monatliche Aktualisierung)
#   sudo ./install.sh --probe    Probelauf: alle Dialoge, aber nichts wird installiert oder geändert
#   sudo ./install.sh --check-folder   nur prüfen, ob dieser Ordner und die Ordner aus .env sicher sind (für update.sh), ändert nichts
#   OPHANIM_PLAIN=1              Textfragen statt Dialogfenstern
# Neue Versionen holt update.sh (Knopf unter System oder sudo ./update.sh), siehe README.
# Sprache: Der erste Dialog fragt Englisch oder Deutsch. Die Wahl landet als OPHANIM_LANG in .env.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
DIR=$PWD
ZIEL=/opt/ophanim
UPDATE=0 PROBE=0 PRUEFEN=0
[[ ${1:-} == --update ]] && UPDATE=1
[[ ${1:-} == --probe ]] && PROBE=1
[[ ${1:-} == --check-folder ]] && UPDATE=1 PRUEFEN=1
LOG=/var/log/ophanim-install.log
# Probelauf: eigene, neue Dateien in /tmp. Ein fester Name dort könnte schon ein Link eines anderen Benutzers sein.
[[ $PROBE == 1 ]] && LOG=$(mktemp /tmp/ophanim-probe.XXXXXX)

# ---------------------------------------------------------------- Sprache

# Erster Text Englisch, zweiter Deutsch.
L() { if [[ $LANG_UI == de ]]; then printf '%s\n' "$2"; else printf '%s\n' "$1"; fi; }
# Gespeicherte Sprache aus .env. OPHANIM_INSTALL_LANG setzt das Skript selbst, wenn es sich nach /opt/ophanim kopiert.
GESPEICHERT=""
[[ -r .env ]] && GESPEICHERT=$(grep -E '^OPHANIM_LANG=' .env | head -1 | cut -d= -f2- || true)
LANG_UI=${OPHANIM_INSTALL_LANG:-${GESPEICHERT:-${OPHANIM_LANG:-en}}}
[[ $LANG_UI == de ]] || LANG_UI=en

if [[ $EUID -ne 0 ]]; then
  L "Please run as root, for example: sudo ./install.sh" "Bitte als root ausführen, zum Beispiel: sudo ./install.sh" >&2
  exit 1
fi

# ---------------------------------------------------------------- Dialoge

TUI=0
if [[ $UPDATE == 0 && ${OPHANIM_PLAIN:-0} != 1 && -t 0 && -t 1 ]] && command -v whiptail >/dev/null; then
  TUI=1
fi
# Farben wie in der Oberfläche: dunkler Grund, Beryll für das, was gerade gewählt ist.
export NEWT_COLORS='
root=white,black
roottext=cyan,black
border=lightgray,black
window=white,black
shadow=black,black
title=brightcyan,black
button=black,lightgray
actbutton=black,cyan
compactbutton=white,black
checkbox=white,black
actcheckbox=black,cyan
entry=white,black
disentry=gray,black
label=white,black
listbox=white,black
actlistbox=black,cyan
sellistbox=white,black
actsellistbox=black,cyan
textbox=white,black
acttextbox=black,cyan
helpline=white,black
emptyscale=white,gray
fullscale=black,cyan
'
W=76

# Sprache fragen: im Dialog jedes Mal (vorgewählt ist die bisherige), im Probelauf nur, wenn .env noch keine kennt,
# mit --update nie.
if [[ $UPDATE == 0 && -z ${OPHANIM_INSTALL_LANG:-} ]] && [[ $PROBE == 0 || -z $GESPEICHERT ]]; then
  if [[ $TUI == 1 ]]; then
    LANG_UI=$(whiptail --backtitle "Ophanim" --title "Language / Sprache" --default-item "$LANG_UI" \
      --ok-button "OK" --cancel-button "Cancel / Abbrechen" --menu "Language of the installer and of Ophanim
Sprache des Installers und von Ophanim" 12 $W 2 en English de Deutsch 3>&1 1>&2 2>&3) || {
      clear
      echo "Cancelled. Nothing was changed. / Abgebrochen. Es wurde nichts geändert." >&2
      exit 1
    }
  else
    read -rp "Language / Sprache: en = English, de = Deutsch [$LANG_UI]: " SPRACHE </dev/tty
    case ${SPRACHE:-$LANG_UI} in de | DE | d | D | deutsch | Deutsch) LANG_UI=de ;; *) LANG_UI=en ;; esac
  fi
fi

TITEL=$(L "Set up Ophanim" "Ophanim einrichten")
BACK=$(L "Ophanim  –  video surveillance on your own server" "Ophanim  –  Videoüberwachung auf eigenem Server")
ABGEBROCHEN=$(L "Cancelled. Nothing was changed." "Abgebrochen. Es wurde nichts geändert.")
JA=$(L yes ja)
NEIN=$(L no nein)

# whiptail zeichnet auf das Terminal und gibt die Antwort auf stderr aus. Deshalb die vertauschten Kanäle.
wt() { whiptail --backtitle "$BACK" "$@" 3>&1 1>&2 2>&3; }

hinweis() { # Titel, Text
  if [[ $TUI == 1 ]]; then wt --title "$1" --msgbox "$2" 0 $W; else printf '\n== %s\n%s\n' "$1" "$2"; fi
}
abbruch() {
  if [[ $TUI == 1 ]]; then wt --title "$(L "Cancelled" "Abgebrochen")" --msgbox "$*" 0 $W || true; clear; fi
  echo "$*" >&2
  exit 1
}
fragen() { # Text, Vorgabe → Antwort auf stdout
  local antwort
  if [[ $TUI == 1 ]]; then
    antwort=$(wt --title "$TITEL" --inputbox "$1" 0 $W "$2") || abbruch "$ABGEBROCHEN"
  else
    read -rp "$1 [$2]: " antwort </dev/tty
  fi
  echo "${antwort:-$2}"
}
ja() { # Text, Vorgabe j oder n
  if [[ $TUI == 1 ]]; then
    local extra=()
    [[ $2 == n ]] && extra=(--defaultno)
    wt --title "$TITEL" --yes-button "$(L "Yes" "Ja")" --no-button "$(L "No" "Nein")" "${extra[@]}" --yesno "$1" 0 $W
  else
    local antwort zeige=$2
    [[ $LANG_UI == de ]] || zeige=${zeige/j/y}
    read -rp "$1 ($(L "y/n" "j/n")) [$zeige]: " antwort </dev/tty
    [[ ${antwort:-$2} == [jJyY]* ]]
  fi
}
wahl() { # Text, Vorgabe, dann Paare aus Kennung und Beschreibung → Kennung auf stdout
  local text=$1 vorgabe=$2
  shift 2
  if [[ $TUI == 1 ]]; then
    # Höhe selbst rechnen: Bei automatischer Höhe kürzt whiptail die Liste, wenn der Text lang ist.
    local zeilen
    zeilen=$(printf '%s\n' "$text" | fold -s -w $((W - 6)) | wc -l)
    wt --title "$TITEL" --default-item "$vorgabe" --ok-button "$(L "Continue" "Weiter")" --cancel-button "$(L "Cancel" "Abbrechen")" \
      --menu "$text" $((zeilen + $# / 2 + 8)) $W $(($# / 2)) "$@" \
      || abbruch "$ABGEBROCHEN"
  else
    printf '%s\n' "$text" >&2
    while (($#)); do printf '  %s  %s\n' "$1" "$2" >&2; shift 2; done
    local antwort
    read -rp "$(L "Choice" "Auswahl") [$vorgabe]: " antwort </dev/tty
    echo "${antwort:-$vorgabe}"
  fi
}
# Freier Platz dort, wo der Ordner landen wird (auch wenn es ihn noch nicht gibt).
frei() {
  local d=$1
  while [[ ! -d $d ]]; do d=$(dirname "$d"); done
  df -h --output=avail "$d" 2>/dev/null | tail -1 | tr -d ' '
}
# Wahr, wenn keiner der beiden Ordner im anderen liegt (und sie nicht gleich sind).
getrennt() { [[ $1 != "$2" && $1 != "$2"/* && $2 != "$1"/* ]]; }
# Absoluter Pfad ohne Leer- und Sonderzeichen, ohne . und .. und ohne / am Ende
PFAD='^(/[A-Za-z0-9_][A-Za-z0-9._-]*)+$'
# Fragt so lange, bis die Antwort zum Muster passt. Text, Vorgabe, Muster, Fehlermeldung
fragen_bis() {
  local antwort
  while true; do
    antwort=$(fragen "$1" "$2")
    [[ $antwort =~ $3 ]] && { echo "$antwort"; return; }
    if [[ $TUI == 1 ]]; then wt --title "$(L "Please check" "Bitte prüfen")" --msgbox "$4" 0 $W; else echo "$4" >&2; fi
  done
}

# Fortschritt. Im Dialog als Balken, sonst als Überschriften. Alles Ausführliche landet im Protokoll.
FORTSCHRITT=/dev/null
balken() { # Prozent, Text
  if [[ $TUI == 1 ]]; then printf 'XXX\n%s\n%s\nXXX\n' "$1" "$2" >"$FORTSCHRITT"; else printf '\n== %s\n' "$2"; fi
}
tun() { # Befehl, Ausgabe ins Protokoll (und ohne Dialog auch aufs Terminal)
  if [[ $PROBE == 1 ]]; then echo "PROBE: $*" >>"$LOG"; sleep 0.3; return 0; fi
  if [[ $TUI == 1 ]]; then "$@" >>"$LOG" 2>&1; else "$@" 2>&1 | tee -a "$LOG"; fi
}

# ---------------------------------------------------------------- Ordner prüfen

# Der Dienst startet später als root aus diesem Ordner. Kann ihn ein normaler Benutzer ändern, wird er damit root.
# Das gilt auch für jeden Ordner darüber (wer den ändern darf, tauscht den ganzen Ordner aus) und für Links nach draußen.
# Deshalb muss alles davon root gehören und für niemanden sonst schreibbar sein, sonst zieht die Installation nach /opt/ophanim um.
ordner_sicher() { # Ordner (ohne Links im Pfad) → wahr, wenn nur root ihn ändern kann
  local d=$1 l ziel
  local aus=(-path "$1/frontend/node_modules" -o -path "$1/data" -o -path "$1/media" -o -path "$1/backup")
  while true; do
    [[ -d $d && ! -L $d && $(stat -c %u "$d") == 0 ]] || return 1
    (( 8#$(stat -c %a "$d") & 8#022 )) && return 1
    [[ $d == / ]] && break
    d=$(dirname "$d")
  done
  [[ -z $(find "$1" \( "${aus[@]}" \) -prune -o \( ! -user root -o ! -type l -perm /022 \) -print -quit) ]] || return 1
  while IFS= read -r -d '' l; do
    ziel=$(realpath -m -- "$l")
    [[ $ziel == "$1" || $ziel == "$1"/* ]] || return 1
  done < <(find "$1" \( "${aus[@]}" \) -prune -o -type l -print0)
  return 0
}
if [[ $PROBE == 0 ]] && ! ordner_sicher "$DIR"; then
  [[ $DIR == "$ZIEL" ]] && abbruch "$(L "$ZIEL, a folder above it or a file in it is not owned by root, is writable by others, or a link in it points outside. Please check: chown -R root:root $ZIEL && chmod -R go-w $ZIEL" \
    "$ZIEL, ein Ordner darüber oder eine Datei darin gehört nicht root, ist für andere schreibbar, oder ein Link darin zeigt nach draußen. Bitte prüfen: chown -R root:root $ZIEL && chmod -R go-w $ZIEL")"
  # Mit --update nie umziehen: update.sh läuft gerade aus diesem Ordner, und sein Fortschritt in ./ops bliebe hier liegen.
  [[ $UPDATE == 1 ]] && abbruch "$(L "$DIR (or a folder above it, or a file in it) can be changed by users other than root, so it is not safe for automatic updates. Nothing was changed. Run this once on the server: sudo $DIR/install.sh   It moves Ophanim to $ZIEL." \
    "$DIR (oder ein Ordner darüber oder eine Datei darin) lässt sich auch von anderen als root ändern und ist deshalb für automatische Updates nicht sicher. Es wurde nichts geändert. Führe auf dem Server einmal aus: sudo $DIR/install.sh   Es zieht Ophanim nach $ZIEL um.")"
  L "== This folder (or one above it) can be changed by users other than root. Ophanim is copied to $ZIEL and runs from there." \
    "== Diesen Ordner (oder einen darüber) können auch andere als root ändern. Ophanim wird nach $ZIEL kopiert und läuft von dort."
  mkdir -p "$ZIEL"
  tar -C "$DIR" --exclude=./frontend/node_modules --exclude=./frontend/dist --exclude=./data --exclude=./media --exclude=./.env -cf - . | tar -C "$ZIEL" -xf -
  [[ -f $DIR/.env && ! -f $ZIEL/.env ]] && cp "$DIR/.env" "$ZIEL/.env"
  # Links nach draußen kommen nicht mit: Ihr Ziel könnte ein anderer Benutzer ändern.
  while IFS= read -r -d '' l; do
    ziel=$(realpath -m -- "$l")
    [[ $ziel == "$ZIEL" || $ziel == "$ZIEL"/* ]] || rm -f -- "$l"
  done < <(find "$ZIEL" -type l -print0)
  chown -R root:root "$ZIEL"
  chmod -R go-w "$ZIEL"
  # Die gewählte Sprache mitgeben, damit die Kopie nicht noch einmal fragt.
  export OPHANIM_INSTALL_LANG=$LANG_UI
  exec "$ZIEL/install.sh" "$@"
fi

if [[ $PRUEFEN == 0 ]]; then
  : >>"$LOG"
  chmod 600 "$LOG"
  echo "---- $(date '+%F %T') install.sh ${1:-}" >>"$LOG"
fi

IP=$(hostname -I | awk '{print $1}')
ENV=.env
[[ $PROBE == 1 ]] && ENV=$(mktemp -d /tmp/ophanim-probe.XXXXXX)/.env
ERSTLAUF=0
[[ -f $ENV ]] || ERSTLAUF=1
[[ $ERSTLAUF == 1 && $UPDATE == 1 ]] && abbruch "$(L "There is no .env yet. Run the script without --update first." "Es gibt noch keine .env. Starte zuerst ohne --update.")"

# ---------------------------------------------------------------- Fragen beim ersten Mal

MONATLICH=0 AUTOUPDATE=0
if [[ $ERSTLAUF == 1 ]]; then
  . /etc/os-release
  RAM=$(awk '/MemTotal/ {printf "%.0f", $2/1024/1024}' /proc/meminfo)
  hinweis "$(L "Welcome" "Willkommen")" "$(L "Ophanim will be set up on $(hostname).
$PRETTY_NAME, $(nproc) cores, $RAM GB RAM

You will see a summary before anything is installed. The first run takes about ten minutes.

Arrow keys move, space ticks a box, Enter confirms." "Ophanim wird auf $(hostname) eingerichtet.
$PRETTY_NAME, $(nproc) Kerne, $RAM GB Arbeitsspeicher

Vor der Installation kommt eine Zusammenfassung. Dauer beim ersten Mal: etwa zehn Minuten.

Pfeiltasten wählen, Leertaste hakt an, Enter bestätigt.")"

  ART=$(wahl "$(L "Address in the browser" "Adresse im Browser")" ip \
    ip "https://$IP  $(L "(no passkeys)" "(ohne Passkeys)")" \
    name "$(L "Own name  (needs a DNS entry, with passkeys)" "Eigener Name  (DNS-Eintrag nötig, mit Passkeys)")")
  if [[ $ART == name ]]; then
    DOMAIN=$(fragen_bis "$(L "Name that points to $IP in DNS" "Name, der im DNS auf $IP zeigt")" \
      "$(L cameras kameras).$(hostname -d 2>/dev/null | grep . || echo lan)" \
      '^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+$' \
      "$(L "Not a valid name. Example: cameras.company.lan" "Kein gültiger Name. Beispiel: kameras.firma.lan")")
    ZERT=$(wahl "$(L "Certificate" "Zertifikat")" intern \
      intern "$(L "Own  (install once on every device)" "Eigenes  (einmal auf jedem Gerät installieren)")" \
      firma "$(L "From your company  (two PEM files)" "Von der Firma  (zwei PEM-Dateien)")" \
      le "$(L "Let's Encrypt  (server reachable from the internet)" "Let's Encrypt  (Server aus dem Internet erreichbar)")")
  else
    DOMAIN=$IP
    ZERT=intern
  fi
  case $ZERT in
    firma)
      while true; do
        CRT=$(fragen "$(L "Certificate with chain (PEM)" "Zertifikat mit Kette (PEM)")" "/root/ophanim.crt")
        KEY=$(fragen "$(L "Private key (PEM)" "Privater Schlüssel (PEM)")" "/root/ophanim.key")
        [[ -r $CRT && -r $KEY ]] && break
        hinweis "$(L "Please check" "Bitte prüfen")" "$(L "Not readable: $CRT or $KEY" "Nicht lesbar: $CRT oder $KEY")"
      done
      TLS="/certs/fullchain.pem /certs/key.pem" ;;
    le) TLS=$(fragen_bis "$(L "Email address for Let's Encrypt" "E-Mail-Adresse für Let's Encrypt")" "" '^[^[:space:]@#$]+@[^[:space:]@#$]+\.[^[:space:]@#$]+$' \
      "$(L "Not a valid email address." "Keine gültige E-Mail-Adresse.")") ;;
    *) TLS=internal ;;
  esac

  while true; do
    MEDIA=$(fragen_bis "$(L "Folder for recordings (about 55 GB per camera and day)" "Ordner für Aufnahmen (rund 55 GB je Kamera und Tag)")" "/var/lib/ophanim/media" "$PFAD" \
      "$(L "Absolute path without spaces or special characters, such as /var/lib/ophanim/media" "Absoluter Pfad ohne Leer- und Sonderzeichen, etwa /var/lib/ophanim/media")")
    # Der Ordner bekommt gleich einen neuen Besitzer. Ein fremder, schon benutzter Ordner wäre danach für alles andere gesperrt.
    if [[ -d $MEDIA && -n $(ls -A "$MEDIA" 2>/dev/null | grep -vx "lost+found") && $(stat -c %u "$MEDIA") != 10001 ]]; then
      hinweis "$(L "Please check" "Bitte prüfen")" "$(L "$MEDIA contains other data. Use a subfolder, such as $MEDIA/ophanim." "$MEDIA enthält fremde Daten. Nimm einen Unterordner, etwa $MEDIA/ophanim.")"
      continue
    fi
    if ! getrennt "$MEDIA" /var/lib/ophanim/data || ! getrennt "$MEDIA" "$DIR"; then
      hinweis "$(L "Please check" "Bitte prüfen")" "$(L "Recordings need their own folder, not inside /var/lib/ophanim/data or $DIR and not above them." \
        "Aufnahmen brauchen einen eigenen Ordner, nicht in /var/lib/ophanim/data oder $DIR und nicht darüber.")"
      continue
    fi
    break
  done
  while true; do
    BACKUP=$(fragen_bis "$(L "Folder for the nightly backup (ideally another disk or a NAS)" "Ordner für die nächtliche Sicherung (am besten andere Platte oder NAS)")" \
      "/var/lib/ophanim/backup" "$PFAD" "$(L "Absolute path without spaces or special characters" "Absoluter Pfad ohne Leer- und Sonderzeichen")")
    getrennt "$BACKUP" /var/lib/ophanim/data && getrennt "$BACKUP" "$DIR" && { [[ $BACKUP == "$MEDIA" ]] || getrennt "$BACKUP" "$MEDIA"; } && break
    hinweis "$(L "Please check" "Bitte prüfen")" "$(L "The backup needs its own folder, not inside the data, recordings or install folder and not above them." \
      "Die Sicherung braucht einen eigenen Ordner, nicht im Daten-, Aufnahme- oder Installationsordner und nicht darüber.")"
  done
  [[ $BACKUP == "$MEDIA" ]] && hinweis "$(L "Note" "Hinweis")" "$(L "Backup and recordings in the same folder: one broken disk takes both." "Sicherung und Aufnahmen im selben Ordner: Eine defekte Platte nimmt beides mit.")"
  TZ_NAME=$(fragen_bis "$(L "Time zone" "Zeitzone")" "$(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null || echo Europe/Berlin)" \
    '^[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*$' "$(L "Time zone such as Europe/Vienna or Europe/Berlin" "Zeitzone wie Europe/Vienna oder Europe/Berlin")")
  [[ -e /usr/share/zoneinfo/$TZ_NAME ]] || abbruch "$(L "This time zone does not exist: $TZ_NAME" "Diese Zeitzone gibt es nicht: $TZ_NAME")"

  # Wartung und Zusatzfunktionen auf einen Blick, damit nichts übersehen wird.
  OS_AUTO=0
  [[ $(apt-config dump 2>/dev/null | grep -c 'APT::Periodic::Unattended-Upgrade "1"') -gt 0 ]] && dpkg -s unattended-upgrades >/dev/null 2>&1 && OS_AUTO=1
  if [[ $TUI == 1 ]]; then
    AUSWAHL=$(wt --title "$TITEL" --ok-button "$(L "Continue" "Weiter")" --cancel-button "$(L "Cancel" "Abbrechen")" --separate-output --checklist \
      "$(L "Maintenance" "Wartung")" 12 $W 3 \
      monatlich "$(L "Rebuild monthly  (security updates in the container)" "Monatlich neu bauen  (Sicherheitsupdates im Container)")" ON \
      system "$(L "Security updates for the operating system" "Sicherheitsupdates fürs Betriebssystem")$([[ $OS_AUTO == 1 ]] && L '  (already active)' '  (schon aktiv)')" ON \
      durchsage "$(L "Talk through the camera  (opens port 8555)" "Durchsagen über die Kamera  (öffnet Port 8555)")" OFF) || abbruch "$ABGEBROCHEN"
  else
    AUSWAHL=""
    ja "$(L "Rebuild automatically once a month? This fetches security updates for ffmpeg, Python and Caddy." "Einmal im Monat automatisch neu bauen? Das holt Sicherheitsupdates für ffmpeg, Python und Caddy.")" j && AUSWAHL+=" monatlich"
    if [[ $OS_AUTO == 1 ]]; then AUSWAHL+=" system"; else ja "$(L "Turn on automatic security updates for the operating system?" "Automatische Sicherheitsupdates für das Betriebssystem einschalten?")" j && AUSWAHL+=" system"; fi
    ja "$(L "Allow talk through the camera speaker? This also opens port 8555 in the LAN." "Durchsagen über den Lautsprecher der Kamera erlauben? Das öffnet zusätzlich Port 8555 im LAN.")" n && AUSWAHL+=" durchsage"
  fi
  [[ $AUSWAHL == *monatlich* ]] && MONATLICH=1
  [[ $AUSWAHL == *system* ]] && AUTOUPDATE=1
  TALK=0 BIND=127.0.0.1 CAND=
  [[ $AUSWAHL == *durchsage* ]] && TALK=1 BIND=$IP CAND=$IP:8555

  ZERT_TEXT=$([[ $TLS == internal ]] && L "Ophanim's own" "eigenes von Ophanim" || { [[ $TLS == /certs/* ]] && L "from your company" "von der Firma"; } || echo "Let's Encrypt ($TLS)")
  OHNE_PK=$([[ $DOMAIN == "$IP" ]] && L '  (no passkeys)' '  (ohne Passkeys)' || true)
  FREI=$(frei "$MEDIA")
  MON_TEXT=$([[ $MONATLICH == 1 ]] && echo "$JA" || echo "$NEIN")
  OS_TEXT=$([[ $AUTOUPDATE == 1 ]] && echo "$JA" || echo "$NEIN")
  TALK_TEXT=$([[ $TALK == 1 ]] && L "yes, port 8555" "ja, Port 8555" || echo "$NEIN")
  ja "$(L "Summary

  Address        https://$DOMAIN$OHNE_PK
  Certificate    $ZERT_TEXT
  Recordings     $MEDIA   ($FREI free)
  Backup         $BACKUP, every night, the last 14
  Time zone      $TZ_NAME
  Monthly build  $MON_TEXT
  OS updates     $OS_TEXT
  Talk           $TALK_TEXT

Install now?" "Zusammenfassung

  Adresse        https://$DOMAIN$OHNE_PK
  Zertifikat     $ZERT_TEXT
  Aufnahmen      $MEDIA   ($FREI frei)
  Sicherung      $BACKUP, jede Nacht, die letzten 14
  Zeitzone       $TZ_NAME
  Monatlich neu  $MON_TEXT
  OS-Updates     $OS_TEXT
  Durchsagen     $TALK_TEXT

Jetzt installieren?")" j || abbruch "$ABGEBROCHEN"

  if [[ $ZERT == firma && $PROBE == 0 ]]; then
    install -d -m 0750 deploy/certs
    install -m 0640 "$CRT" deploy/certs/fullchain.pem
    install -m 0640 "$KEY" deploy/certs/key.pem
  fi
  CORES=$(nproc)
  umask 077
  cat >"$ENV" <<EOF
DOMAIN=$DOMAIN
HOST_IP=$IP
REDIRECT_HOST=$([[ $DOMAIN =~ ^[0-9.]+$ ]] && echo localhost || echo "$IP")
TLS=$TLS
TIMEZONE=$TZ_NAME
OPHANIM_LANG=$LANG_UI
SETUP_TOKEN=$(head -c 8 /dev/urandom | od -An -tx1 | tr -d ' \n')
DATA_PATH=/var/lib/ophanim/data
MEDIA_PATH=$MEDIA
BACKUP_PATH=$BACKUP
TALK=$TALK
WEBRTC_BIND=$BIND
WEBRTC_CANDIDATES=$CAND
DETECTOR_THREADS=$(( CORES > 4 ? 4 : (CORES > 1 ? CORES / 2 : 1) ))
EOF
  umask 022
elif [[ $UPDATE == 0 && $TUI == 1 ]]; then
  ja "$(L "Ophanim is already set up ($(grep -E '^DOMAIN=' "$ENV" | cut -d= -f2)).

Rebuild and start? Settings, users and recordings stay." "Ophanim ist schon eingerichtet ($(grep -E '^DOMAIN=' "$ENV" | cut -d= -f2)).

Neu bauen und starten? Einstellungen, Benutzer und Aufnahmen bleiben.")" j \
    || abbruch "$ABGEBROCHEN"
fi

wert() { grep -E "^$1=" "$ENV" | head -1 | cut -d= -f2-; }
# Ältere Installationen kennen manche Einstellungen noch nicht.
if [[ $PROBE == 0 && $PRUEFEN == 0 ]]; then
  chown root:root .env
  chmod 600 .env
  grep -q '^BACKUP_PATH=' .env || echo "BACKUP_PATH=/var/lib/ophanim/backup" >>.env
  grep -q '^HOST_IP=' .env || echo "HOST_IP=$IP" >>.env
  # Läuft Ophanim unter der IP selbst, gibt es nichts umzuleiten.
  grep -q '^REDIRECT_HOST=' .env || { [[ $(wert DOMAIN) =~ ^[0-9.]+$ ]] && echo "REDIRECT_HOST=localhost" || echo "REDIRECT_HOST=$(wert HOST_IP)"; } >>.env
  # Sprache: die gewählte festhalten. Mit --update ohne Eintrag bleibt .env, wie sie ist (der Server nimmt dann Englisch).
  if grep -q '^OPHANIM_LANG=' .env; then
    sed -i "s/^OPHANIM_LANG=.*/OPHANIM_LANG=$LANG_UI/" .env
  elif [[ $UPDATE == 0 ]]; then
    echo "OPHANIM_LANG=$LANG_UI" >>.env
  fi
  mkdir -p deploy/certs
fi
DATA_PATH=$(wert DATA_PATH)
MEDIA_PATH=$(wert MEDIA_PATH)
BACKUP_PATH=$(wert BACKUP_PATH)
[[ -n $BACKUP_PATH ]] || BACKUP_PATH=/var/lib/ophanim/backup # nur mit --check-folder: Sonst steht es oben schon in .env
[[ $DATA_PATH == /* && $MEDIA_PATH == /* && $BACKUP_PATH == /* ]] || abbruch "$(L "DATA_PATH, MEDIA_PATH and BACKUP_PATH in .env must be absolute paths." "DATA_PATH, MEDIA_PATH und BACKUP_PATH in .env müssen absolute Pfade sein.")"

# ---------------------------------------------------------------- Installieren

# DATA_PATH gehört dem Container. Was root dort liest oder anlegt, läuft als Benutzer der App (10001):
# Ein Link, den der Container dort hinlegt, führt dann nirgendwohin, wo die App nicht ohnehin schon hinkommt.
als_app() { setpriv --reuid=10001 --regid=10001 --clear-groups -- "$@"; }

# DATA_PATH, MEDIA_PATH und BACKUP_PATH bekommt der Benutzer der App. Dabei folgt root keinem Link: Sonst gehörte etwa
# /etc danach dem Container, wenn jemand auf der NAS den Sicherungsordner gegen einen Link auf /etc tauscht.
# Deshalb: kein Link im Pfad, und jeder Ordner darüber gehört root und ist nur für root schreibbar. Ausnahme NAS:
# Die Freigabe (und was darin liegt) darf dem Benutzer der App gehören. Darin legt nur noch dieser Benutzer an,
# root ändert dort höchstens den Besitzer des Ordners direkt in der Freigabe, und das ohne einem Link zu folgen.
APP_AB=""
pfad_pruefen() { # Pfad → wahr, wenn sicher, sonst der Grund auf stdout. APP_AB: oberster Ordner der App darüber, oder leer
  local p=$1 a=/ u i teile
  APP_AB=""
  if [[ $p != /?* || -L $p || $(realpath -m -- "$p") != "$p" ]]; then
    L "$p is a link, lies behind a link, or is not a plain path. Put the real folder into .env, without a / at the end." \
      "$p ist ein Link, liegt hinter einem Link oder ist kein einfacher Pfad. Trage den echten Ordner in .env ein, ohne / am Ende."
    return 1
  fi
  IFS=/ read -ra teile <<<"${p#/}"
  for ((i = 0; i < ${#teile[@]}; i++)); do
    [[ -e $a || -L $a ]] || break # Was es noch nicht gibt, wird angelegt.
    u=$(stat -c %u -- "$a")
    if [[ -d $a && ! -L $a && -z $APP_AB && $u == 0 ]] && ! (( 8#$(stat -c %a -- "$a") & 8#022 )); then
      :
    elif [[ -d $a && ! -L $a && $u == 10001 ]]; then
      [[ -n $APP_AB ]] || APP_AB=$a
    else
      L "The folder $a above $p is not owned by root or can be changed by others than root. Ophanim does not hand over $p from there." \
        "Der Ordner $a über $p gehört nicht root oder lässt sich auch von anderen als root ändern. Von dort übergibt Ophanim $p nicht."
      return 1
    fi
    a=${a%/}/${teile[i]}
  done
}
pfade_pruefen() { # alle drei, dazu: keiner liegt in einem anderen oder im Installationsordner
  local p q
  for p in DATA_PATH MEDIA_PATH BACKUP_PATH; do
    pfad_pruefen "${!p}" || return 1
    for q in DATA_PATH MEDIA_PATH BACKUP_PATH DIR; do
      [[ $p == "$q" ]] && continue
      getrennt "${!p}" "${!q}" && continue
      # Aufnahmen und Sicherung im selben Ordner lässt die Einrichtung mit einem Hinweis zu.
      [[ $p != DATA_PATH && $q != DATA_PATH && $q != DIR && ${!p} == "${!q}" ]] && continue
      L "${!p} and ${!q} lie inside one another. Data, recordings, backup and the install folder must be separate folders (.env)." \
        "${!p} und ${!q} liegen ineinander. Daten, Aufnahmen, Sicherung und der Installationsordner müssen getrennte Ordner sein (.env)."
      return 1
    done
  done
}
ordner_anlegen() { # Pfad: anlegen oder übernehmen, für den Benutzer der App, nur für ihn lesbar
  local p=$1
  pfad_pruefen "$p" || return 1
  if [[ -z $APP_AB ]]; then
    # Alles darüber kann nur root ändern: Hier tauscht niemand etwas unter der Hand.
    mkdir -p -- "$p" || return 1
    [[ $(stat -c %u -- "$p") == 10001 ]] || chown -h 10001:10001 -- "$p" || return 1
    # Erst als Benutzer der App: Wäre der Ordner gerade gegen einen Link getauscht, käme chmod nur dorthin, wo die App
    # ohnehin hinkommt. Als root nur, wenn die App nicht hinkommt, und nur auf einen echten Ordner.
    als_app chmod 700 -- "$p" 2>/dev/null || { [[ -d $p && ! -L $p ]] && chmod 700 -- "$p"; } || return 1
  else
    # In der Freigabe legt der Benutzer der App selbst an. Folgt er einem Link, kommt er nur hin, wo er ohnehin hinkommt.
    [[ -e $p || -L $p ]] || als_app mkdir -p -- "$p" || return 1
    if [[ $(stat -c %u -- "$p") != 10001 ]]; then
      # Nur direkt in der Freigabe: Den Ordner darüber kann dann niemand tauschen, und chown -h folgt keinem Link.
      [[ $(dirname "$p") == "$APP_AB" ]] || {
        L "$p does not belong to the app's user (10001), and Ophanim does not change that inside $APP_AB. Please: chown 10001:10001 $p" \
          "$p gehört nicht dem Benutzer der App (10001), und innerhalb von $APP_AB ändert Ophanim das nicht. Bitte: chown 10001:10001 $p"
        return 1
      }
      chown -h 10001:10001 -- "$p" || return 1
    fi
    als_app chmod 700 -- "$p" || return 1
  fi
  # Zum Schluss noch einmal: genau hier ein echter Ordner des Benutzers der App.
  if ! [[ -d $p && ! -L $p && $(stat -c %u -- "$p") == 10001 && $(realpath -e -- "$p") == "$p" ]]; then
    L "$p changed while it was being set up. Nothing more was changed. Please check the folder." \
      "$p hat sich beim Einrichten verändert. Weiter wurde nichts geändert. Bitte den Ordner prüfen."
    return 1
  fi
}
if [[ $PROBE == 0 ]]; then
  GRUND=$(pfade_pruefen) || abbruch "$GRUND"
fi
# --check-folder: Installationsordner und die drei Ordner aus .env sind geprüft, geändert wurde nichts.
[[ $PRUEFEN == 1 ]] && exit 0

docker_installieren() {
  . /etc/os-release
  apt-get update -q
  if apt-cache show docker-compose-v2 >/dev/null 2>&1; then
    # Ubuntu
    apt-get install -y -q docker.io docker-compose-v2 docker-buildx
  elif [[ ${ID:-} == debian && ${VERSION_ID:-0} -ge 13 ]]; then
    # Ab Debian 13 ist docker-compose die Version 2
    apt-get install -y -q docker.io docker-compose docker-buildx
  elif [[ ${ID:-} == debian && ${VERSION_ID:-0} -eq 12 ]]; then
    # Debian 12 hat nur das alte docker-compose 1, deshalb die offizielle Paketquelle von Docker
    apt-get install -y -q ca-certificates curl gnupg
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
    # Der Schlüssel entscheidet, wessen Pakete als root installiert werden. Sein Fingerabdruck steht in Dockers Anleitung.
    if ! gpg --show-keys --with-colons /etc/apt/keyrings/docker.asc 2>/dev/null | grep -q '^fpr:.*:9DC858229FC7DD38854AE2D88D81803C0EBFCD88:$'; then
      rm -f /etc/apt/keyrings/docker.asc
      L "Docker's package key does not have the expected fingerprint. Stopping. Install Docker by hand." \
        "Der Paketschlüssel von Docker hat nicht den erwarteten Fingerabdruck. Abbruch. Installiere Docker von Hand."
      return 1
    fi
    chmod a+r /etc/apt/keyrings/docker.asc
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $VERSION_CODENAME stable" >/etc/apt/sources.list.d/docker.list
    apt-get update -q
    apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
  else
    L "This system is not supported (${PRETTY_NAME:-unknown}). Install Docker with Compose 2 by hand and run the script again." \
      "Dieses System kenne ich nicht (${PRETTY_NAME:-unbekannt}). Installiere Docker mit Compose 2 von Hand und starte das Skript neu."
    return 1
  fi
  systemctl enable --now docker
}

# Baut und zeigt dabei, wie weit der Bau ist. Die Zahl der Bauschritte ist ungefähr bekannt.
bauen() {
  if [[ $PROBE == 1 ]]; then
    for p in 45 55 65 75 82; do balken $p "$(L "Building Ophanim (dry run)" "Ophanim wird gebaut (Probelauf)")"; sleep 0.3; done
    return 0
  fi
  local n=0 zeile text
  text=$(L "Building Ophanim. The first run takes a few minutes." "Ophanim wird gebaut. Beim ersten Mal dauert das einige Minuten.")
  docker compose --progress plain build --pull 2>&1 | while IFS= read -r zeile; do
    echo "$zeile" >>"$LOG"
    [[ $TUI == 0 ]] && echo "$zeile"
    if [[ $zeile =~ ^#[0-9]+\ \[ ]]; then
      n=$((n + 1))
      p=$((40 + n * 45 / 34))
      ((p > 85)) && p=85
      [[ $TUI == 1 ]] && balken $p "$text"
    fi
  done
  return "${PIPESTATUS[0]}"
}

dienste_einrichten() {
  cat >/etc/systemd/system/ophanim.service <<EOF
[Unit]
Description=$(L "Ophanim video surveillance" "Ophanim Videoüberwachung")
Requires=docker.service
After=docker.service network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=$DIR
ExecStart=/usr/bin/docker compose up -d
ExecStop=/usr/bin/docker compose stop
TimeoutStartSec=300

[Install]
WantedBy=multi-user.target
EOF
  # Wachhund: Meldet Docker die App als ungesund (drei Prüfungen ohne Antwort), wird sie neu gestartet.
  # Angehaltene Container bleiben angehalten, etwa während restore.sh läuft.
  cat >/etc/systemd/system/ophanim-watchdog.service <<EOF
[Unit]
Description=$(L "Restart Ophanim when it hangs" "Ophanim neu starten, wenn sie hängt")
After=docker.service

[Service]
Type=oneshot
ExecStart=$DIR/deploy/watchdog.sh
EOF
  cat >/etc/systemd/system/ophanim-watchdog.timer <<EOF
[Unit]
Description=$(L "Check Ophanim every two minutes" "Ophanim alle zwei Minuten prüfen")

[Timer]
OnBootSec=5min
OnUnitActiveSec=2min

[Install]
WantedBy=timers.target
EOF
  if [[ $MONATLICH == 1 ]]; then
    cat >/etc/systemd/system/ophanim-update.service <<EOF
[Unit]
Description=$(L "Rebuild Ophanim (security updates)" "Ophanim neu bauen (Sicherheitsupdates)")
After=docker.service network-online.target

[Service]
Type=oneshot
ExecStart=$DIR/install.sh --update
EOF
    cat >/etc/systemd/system/ophanim-update.timer <<EOF
[Unit]
Description=$(L "Rebuild Ophanim monthly" "Ophanim monatlich neu bauen")

[Timer]
OnCalendar=Sun *-*-1..7 04:30:00
RandomizedDelaySec=30m
Persistent=true

[Install]
WantedBy=timers.target
EOF
  fi
  # Update-Knopf unter System: Die App legt DATA_PATH/ops/update.request an, systemd startet dann update.sh.
  # Fortschritt und Ergebnis schreibt update.sh nach ./ops, das die App nur lesen kann.
  # Die Grenze fängt eine Anfrage ab, die sich nicht wegräumen lässt: Sonst startete systemd update.sh ohne Pause.
  cat >/etc/systemd/system/ophanim-upgrade.path <<EOF
[Unit]
Description=$(L "Wait for update requests from Ophanim" "Auf Update-Anfragen von Ophanim warten")

[Path]
PathExists=$DATA_PATH/ops/update.request
Unit=ophanim-upgrade.service
TriggerLimitIntervalSec=10min
TriggerLimitBurst=60

[Install]
WantedBy=multi-user.target
EOF
  cat >/etc/systemd/system/ophanim-upgrade.service <<EOF
[Unit]
Description=$(L "Update Ophanim when an administrator asks for it" "Ophanim aktualisieren, wenn ein Administrator es anstößt")
After=docker.service network-online.target

[Service]
Type=oneshot
ExecStart=/usr/bin/env bash $DIR/update.sh --agent
TimeoutStartSec=45min
EOF
  install -d -m 755 -o root -g root "$DIR/ops"
  printf '{"installed_at": %s}\n' "$(date +%s)" >"$DIR/ops/agent.ready"
  chmod 644 "$DIR/ops/agent.ready"
  chmod 755 deploy/watchdog.sh restore.sh install.sh update.sh
  systemctl daemon-reload
  systemctl enable --now ophanim.service
  systemctl enable --now ophanim-watchdog.timer
  systemctl enable --now ophanim-upgrade.path
  [[ $MONATLICH == 1 ]] && systemctl enable --now ophanim-update.timer
  if [[ $AUTOUPDATE == 1 ]]; then
    dpkg -s unattended-upgrades >/dev/null 2>&1 || apt-get install -y -q unattended-upgrades
    printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n' >/etc/apt/apt.conf.d/20auto-upgrades
  fi
  return 0
}

# Wartet, bis die App antwortet. Ist die Einrichtung schon erledigt, hat der Code in .env ausgedient.
OFFEN=1
warten() {
  [[ $PROBE == 1 ]] && return 0
  local state
  for _ in $(seq 1 60); do
    if state=$(docker compose exec -T app python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8080/api/auth/state', timeout=4).read().decode())" 2>/dev/null); then
      [[ $state == *'"setup_required":false'* ]] && OFFEN=0
      echo "$OFFEN" >/run/ophanim-offen
      return 0
    fi
    sleep 3
  done
  L "Ophanim is still not answering after three minutes. Check the log: docker compose logs app" \
    "Ophanim antwortet nach drei Minuten noch nicht. Sieh im Log nach: docker compose logs app"
  return 1
}

installieren() {
  set -e
  if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1; then
    balken 5 "$(L "Installing Docker" "Docker wird installiert")"
    tun docker_installieren
  fi
  [[ $PROBE == 1 ]] || docker compose version >/dev/null 2>&1 || { L "Docker Compose 2 is still missing." "Docker Compose 2 fehlt weiterhin."; return 1; }
  balken 25 "$(L "Preparing folders" "Ordner werden vorbereitet")"
  if [[ $PROBE == 0 ]]; then
    tun pfade_pruefen || return 1
    for p in "$DATA_PATH" "$MEDIA_PATH" "$BACKUP_PATH"; do tun ordner_anlegen "$p" || return 1; done
    # Hier legt die App Update-Anfragen ab. Den Ordner legt der Benutzer der App selbst an: Tauscht der Container ihn
    # zwischendurch gegen einen Link, folgt dem dann niemand mit den Rechten von root.
    als_app sh -c '[ -L "$1" ] && rm -f -- "$1"; mkdir -p -- "$1" && chmod 700 -- "$1"' sh "$DATA_PATH/ops"
    install -d -m 755 -o root -g root "$DIR/ops"
  fi
  # Frische Grundlagen bei jedem Lauf: neue Basis-Abbilder, einmal je Woche neue Systempakete, aktuelles Caddy.
  export APT_REFRESH
  APT_REFRESH=$(date +%G-%V)
  balken 32 "$(L "Fetching the web server (Caddy)" "Webserver (Caddy) wird geholt")"
  tun docker compose pull -q caddy
  balken 40 "$(L "Building Ophanim. The first run takes a few minutes." "Ophanim wird gebaut. Beim ersten Mal dauert das einige Minuten.")"
  bauen
  balken 87 "$(L "Starting Ophanim" "Ophanim wird gestartet")"
  tun docker compose up -d --remove-orphans
  tun docker image prune -f
  balken 92 "$(L "Setting up services, watchdog and updates" "Dienste, Wachhund und Updates werden eingerichtet")"
  tun dienste_einrichten
  balken 96 "$(L "Waiting for Ophanim to answer" "Warten, bis Ophanim antwortet")"
  warten >>"$LOG" 2>&1
  balken 100 "$(L "Done" "Fertig")"
  sleep 0.5
}

if [[ $TUI == 1 ]]; then
  # Der Balken liest aus einer Röhre. Solange sie offen ist, bleibt er stehen.
  # In einem eigenen, neuen Ordner (0700): Einen festen oder erratenen Namen in /tmp könnte ein anderer Benutzer belegen.
  FIFODIR=$(mktemp -d)
  FIFO=$FIFODIR/fortschritt
  mkfifo -m 600 "$FIFO"
  whiptail --backtitle "$BACK" --title "$(L "Installing Ophanim" "Ophanim wird installiert")" --gauge "$(L "Preparing" "Vorbereiten")" 8 $W 0 <"$FIFO" &
  GAUGE=$!
  exec 4>"$FIFO"
  FORTSCHRITT=/dev/fd/4
  set +e
  (installieren)
  STATUS=$?
  set -e
  exec 4>&-
  wait $GAUGE 2>/dev/null || true
  rm -rf -- "$FIFODIR"
  if [[ $STATUS != 0 ]]; then
    ENDE=$(tail -25 "$LOG")
    wt --title "$(L "Installation failed" "Installation fehlgeschlagen")" --scrolltext --msgbox "$(L "End of $LOG:

$ENDE

Fix the problem and run the script again. Finished steps are skipped." "Ende von $LOG:

$ENDE

Nach dem Beheben das Skript neu starten. Erledigtes wird übersprungen.")" 0 $W
    clear
    exit 1
  fi
else
  installieren
fi
[[ -f /run/ophanim-offen ]] && OFFEN=$(cat /run/ophanim-offen) && rm -f /run/ophanim-offen
[[ $OFFEN == 0 && $PROBE == 0 && -n $(wert SETUP_TOKEN) ]] && sed -i 's/^SETUP_TOKEN=.*/SETUP_TOKEN=/' .env

# ---------------------------------------------------------------- Abschluss

DOMAIN=$(wert DOMAIN)
# Den Einrichtungscode nur zeigen, wenn jemand am Terminal sitzt: Mit --update landet die Ausgabe im Protokoll, das die
# App lesen kann. setup-token liegt im Ordner des Containers: als dessen Benutzer lesen, und nur ein Code wie von der App gilt.
CODE=""
if [[ $UPDATE == 0 ]]; then
  CODE=$(wert SETUP_TOKEN)
  if [[ $PROBE == 0 && -f $DATA_PATH/setup-token ]]; then
    CODE=$(als_app head -c 64 -- "$DATA_PATH/setup-token" 2>/dev/null | tr -d '[:space:]') || CODE=""
  fi
  [[ $CODE =~ ^[0-9a-f]{16}$ ]] || CODE=""
fi
FINGER=""
if [[ $(wert TLS) == internal && $PROBE == 0 ]]; then
  # Das Stammzertifikat liegt danach auch hier, damit man es per scp holen kann. Zum Herunterladen im Browser: http://<Adresse>/ophanim-root.crt
  for _ in 1 2 3 4 5; do
    docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt "$DIR/ophanim-root.crt" >/dev/null 2>&1 && break
    sleep 2
  done
  [[ -f $DIR/ophanim-root.crt ]] && FINGER=$(openssl x509 -in "$DIR/ophanim-root.crt" -noout -fingerprint -sha256 2>/dev/null | cut -d= -f2)
fi

TEXT=$(L "Ophanim is running.

  Address         https://$DOMAIN" "Ophanim läuft.

  Adresse         https://$DOMAIN")
[[ $OFFEN == 1 && -n $CODE ]] && TEXT+="
$(L "  Setup code      $CODE   (valid once)" "  Einrichtungscode $CODE   (gilt einmal)")"
[[ $OFFEN == 1 && $UPDATE == 1 ]] && TEXT+="
$(L "  Setup           not finished yet, the code shows with: sudo $DIR/install.sh" "  Einrichtung     noch offen, den Code zeigt: sudo $DIR/install.sh")"
TEXT+="
$(L "  Backup          every night to $BACKUP_PATH
  Restore         sudo $DIR/restore.sh
  Log             $LOG" "  Sicherung       jede Nacht nach $BACKUP_PATH
  Zurückspielen   sudo $DIR/restore.sh
  Protokoll       $LOG")"
if [[ $(wert TLS) == internal ]]; then
  TEXT+="

$(L "Certificate for every device: http://$DOMAIN/ophanim-root.crt
  Windows: open it, Install Certificate, Local Machine,
  Trusted Root Certification Authorities." "Zertifikat für jedes Gerät: http://$DOMAIN/ophanim-root.crt
  Windows: öffnen, Zertifikat installieren, Lokaler Computer,
  Vertrauenswürdige Stammzertifizierungsstellen.")"
  [[ -n $FINGER ]] && TEXT+="
  SHA-256: $FINGER"
fi
[[ $DOMAIN =~ ^[0-9.]+$ ]] || TEXT+="

$(L "$DOMAIN must point to $IP in DNS." "$DOMAIN muss im DNS auf $IP zeigen.")"
TEXT+="

$(L "Back up $DATA_PATH/secret.key separately, once. Without it every backup is worthless." "$DATA_PATH/secret.key einmal getrennt sichern. Ohne sie ist jede Sicherung wertlos.")"
[[ $(timedatectl show -p NTPSynchronized --value 2>/dev/null) != yes ]] && TEXT+="

$(L "The clock is not being set, so codes from the authenticator app will fail: timedatectl set-ntp true" "Die Uhr wird nicht gestellt, Codes aus der App scheitern dann: timedatectl set-ntp true")"
[[ $PROBE == 1 ]] && TEXT="$(L "DRY RUN, nothing was installed." "PROBELAUF, es wurde nichts installiert.")

$TEXT"

if [[ $TUI == 1 ]]; then
  wt --title "$(L "Done" "Fertig")" --scrolltext --msgbox "$TEXT" 0 $W
  clear
fi
echo
echo "$TEXT"
