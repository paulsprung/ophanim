#!/usr/bin/env bash
# Startet die App neu, wenn Docker sie als ungesund meldet. Läuft alle zwei Minuten über ophanim-watchdog.timer.
# Docker selbst startet nur beendete Container neu, nicht hängende.
# Sprache der Meldung aus OPHANIM_LANG in .env (en oder de), sonst Englisch.
set -uo pipefail
cd "$(dirname "$(readlink -f "$0")")/.." || exit 0
id=$(docker compose ps -q app 2>/dev/null) || exit 0
[[ -n $id ]] || exit 0  # angehalten: absichtlich, nichts tun
state=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$id" 2>/dev/null) || exit 0
if [[ $state == unhealthy ]]; then
  lang=$(grep -E '^OPHANIM_LANG=' .env 2>/dev/null | head -1 | cut -d= -f2-)
  if [[ $lang == de ]]; then
    logger -t ophanim "Die App antwortet nicht mehr und wird neu gestartet."
  else
    logger -t ophanim "The app is not answering any more and is being restarted."
  fi
  docker compose restart app
fi
