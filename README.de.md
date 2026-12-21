# Ophanim

[English](README.md) | **Deutsch**

Videoüberwachung für Firmen mit Reolink-Kameras (ausgelegt auf die E1 Outdoor Pro) und beliebigen RTSP-Kameras.
Alles läuft auf dem eigenen Server. Die Reolink-Cloud wird nicht benutzt.

**Sprache:** Die Oberfläche gibt es auf Englisch (Vorgabe) und Deutsch. Das Installationsskript fragt als Erstes nach der
Sprache und speichert sie als `OPHANIM_LANG` in `.env`. Jeder Benutzer stellt seine eigene Sprache unter **Konto** ein. Die
Sprache des Servers für E-Mails, Push und Systemmeldungen steht unter **Verwaltung → System**.

**Updates:** Administratoren aktualisieren Ophanim unter **Verwaltung → System → Updates**: Die Seite zeigt, was sich
geändert hat, ein Knopf startet das Update. Auf dem Server läuft dann `update.sh`, außerhalb des Containers: Es holt die
neue Version mit git, legt eine Sicherung an, baut, startet neu und prüft, ob die neue Version antwortet. Wenn nicht, geht
Ophanim zur vorherigen Version zurück. Die Installation einmal mit ihrem Repository verbinden (ein privates Repository
braucht einen Deploy-Key ohne Schreibrecht; der Befehl zeigt ihn an und sagt, wo er hingehört):

```bash
sudo /opt/ophanim/update.sh --connect https://github.com/BESITZER/NAME
sudo /opt/ophanim/update.sh
```

`sudo /opt/ophanim/update.sh` geht auch von Hand, `--check` sieht nur nach einer neuen Version.

**Unterschriebene Updates (wahlweise):** Liegt `/etc/ophanim/allowed_signers` oder `deploy/allowed_signers` da (gehört root, nur
für root schreibbar), nimmt `update.sh` eine neue Version nur, wenn ihr neuester Commit mit einem der dort eingetragenen SSH-Schlüssel
unterschrieben ist (`git verify-commit` mit `gpg.format=ssh`). Eine Zeile je Schlüssel wie bei `ssh-keygen -Y`:
`name@example.com ssh-ed25519 AAAA…`. Unterschreiben mit `git config gpg.format ssh`, `git config user.signingkey ~/.ssh/id_ed25519.pub`
und `git commit -S`. Ohne die Datei wird jede Version aus dem Repository genommen, das Update-Protokoll sagt das dazu.

## Installation auf Ubuntu oder Debian

Ubuntu 22.04 oder neuer, Debian 12 oder neuer, 64 Bit (x86 oder ARM). Auf Debian ohne sudo als root ausführen.

```bash
sudo ./install.sh
```

Das Skript installiert bei Bedarf Docker, fragt nach Name, Zertifikat und Ablage, baut die Container, startet sie als Dienst `ophanim`
und zeigt den Einrichtungscode. Danach `https://<name>` öffnen. Die Einrichtung führt in vier Schritten zum ersten Livebild:
Code eingeben, Administrator anlegen, zweiten Faktor einrichten, Kamera verbinden. Der Code gilt genau einmal.

Liegt der entpackte Ordner in einem Benutzerverzeichnis, kopiert sich das Skript nach `/opt/ophanim` und läuft von dort. Der Dienst
startet als root aus diesem Ordner, deshalb darf ihn kein normaler Benutzer ändern können. `install.sh --update` und der Knopf
Aktualisieren ziehen nie um: Sie brechen mit `unsafe_folder` ab, ein einmaliges `sudo ./install.sh` von Hand zieht um.

`DATA_PATH`, `MEDIA_PATH` und `BACKUP_PATH` sind echte Ordner (keine Links, kein `/` am Ende), keiner liegt in einem anderen oder im
Installationsordner (Aufnahmen und Sicherung im selben Ordner geht). Jeder Ordner darüber gehört root und nur root darf hineinschreiben.
Eine NAS-Freigabe darf dem Benutzer der App gehören (uid 10001, bei CIFS etwa `uid=10001,gid=10001`), darin legt das Skript Ordner
nur als dieser Benutzer an. Sonst bricht `install.sh` ab und nennt den Ordner, der zu ändern ist.

- **Name statt IP:** Passkeys sind an einen Domainnamen gebunden und brauchen HTTPS. Lege im Router oder DNS einen Eintrag an, der auf den Server zeigt. Nur IPv4, kein AAAA-Eintrag, kein Docker ohne Root: Sonst sieht der Server nicht, von welcher Adresse eine Anfrage kommt.
- **Zertifikat:** Am besten eines aus der Zertifizierungsstelle der Firma (zwei PEM-Dateien, das Skript fragt danach).
  Ohne eigene Zertifizierungsstelle erzeugt Caddy eine (`TLS=internal`). Deren Stammzertifikat muss auf die Geräte
  (`docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt .`), sonst verweigert der Browser Passkeys und Push.
  Beachte dazu den Hinweis unter Sicherheit. Let's Encrypt (E-Mail-Adresse) nur, wenn der Server aus dem Internet erreichbar sein muss.
- **Durchsagen:** Standardmäßig aus. Wer sie einschaltet (das Skript fragt), öffnet zusätzlich Port 8555 im LAN.
- **Server:** 4 Kerne und 4 GB RAM reichen für etwa 6 bis 8 Kameras. Aufgenommen wird ohne Neukodierung.
- **Platte:** Eine E1 Outdoor Pro braucht bei 5 Mbit/s rund 54 GB am Tag (HD) und knapp 3 GB (SD).

## Kamera vorbereiten

1. In der Reolink-App einrichten, Firmware aktualisieren, ein starkes Passwort setzen und im Router eine feste IP-Adresse vergeben. Die E1 Outdoor Pro hat auch einen Netzwerkanschluss, Kabel ist zuverlässiger als WLAN. Batteriekameras funktionieren nicht.
2. In Ophanim unter **Kameras → Kamera hinzufügen** IP und Passwort eintragen. RTSP wird bei Bedarf automatisch eingeschaltet.
3. Unter **Kamera-Einstellungen** „Push über Reolink-Cloud“ ausschalten.
4. Im Router der Kamera den **Internetzugang sperren** (ausgehend). In der Reolink-App zusätzlich UID/P2P ausschalten. Die Uhrzeit stellt Ophanim täglich selbst.

Nötige Verbindungen vom Server zur Kamera: TCP 9000 (Baichuan), 554 (RTSP), 80 oder 443 (API), bei HTTP-FLV auch 1935. Lass die Übertragung auf RTSP, über FLV liefern viele Modelle kein 4K.

## Was sonst die Cloud macht, läuft hier lokal

| Reolink-Cloud | Ophanim |
|---|---|
| Cloud-Aufzeichnung | Aufnahme auf dem Server, durchgehend oder nur Ereignisse, plus SD-Karte durchsuchen und übernehmen |
| Personen-, Fahrzeug-, Tiererkennung | KI der Kamera über lokale Push-Meldungen **und** eigene KI auf dem Server (YOLOX) |
| Push mit Vorschaubild | Web-Push, E-Mail mit Bild, Webhook |
| Event-Filter und Zeitleiste | Suche mit Bildausschnitten und Bildbereich, Zeitband, Zonen, Verweildauer, Lesezeichen, Tagesrad, Lageplan |
| Fernzugriff | eigener Server über HTTPS oder VPN |
| Clips teilen | Export mit Prüfsumme, auf Wunsch nur mit Freigabe einer zweiten Person |

Der Transport von Web-Push läuft technisch immer über den Browser-Hersteller (Google, Mozilla, Apple). Der Inhalt ist Ende-zu-Ende verschlüsselt.
Wer das nicht will, nutzt E-Mail oder Webhook.

## Bekannte Personen (Gesichtserkennung)

Ophanim kann eingelernte Personen an ihrem Gesicht erkennen und statt „Person“ ihren Namen melden. Alarmregeln können dann nur bei
bekannten oder nur bei unbekannten Personen auslösen, etwa „Melde mir Fremde nachts im Hof, aber nicht die Familie“.

**So funktioniert es:** Erkennt die Kamera- oder Server-KI eine Person, holt Ophanim ein Standbild in voller Auflösung (der Nebenstream
wäre für Gesichter zu klein). YuNet sucht darin Gesichter, zuerst im oberen Teil des Personenrahmens. SFace rechnet jedes Gesicht in
128 Zahlen um, die mit den eingelernten verglichen werden (Kosinus-Ähnlichkeit, Schwelle 0,42). Wer erst später zur Kamera schaut,
wird noch erfasst: Ophanim versucht es bis zu fünfmal in rund zehn Sekunden. Beides läuft auf der CPU, eine Grafikkarte ist nicht
nötig. Das Ergebnis steht am Ereignis, in der Suche lässt sich nach Personen filtern.

**Datenschutz ist eingebaut:**

- **Nur mit Einwilligung.** Eine Person lässt sich nur anlegen, wenn ein Administrator ihre ausdrückliche Einwilligung bestätigt.
  Wer bestätigt hat, wann und wie die Einwilligung vorliegt, steht an der Person und im Protokoll.
- **Unbekannte werden nicht gespeichert.** Von allen anderen Gesichtern entsteht der Merkmalsvektor nur im Arbeitsspeicher, wird
  verglichen und sofort verworfen. Es gibt keine Datenbank fremder Gesichter.
- **Zweimal eingeschaltet.** Aus, bis ein Administrator die Funktion unter Verwaltung → Bekannte Personen **und** an der einzelnen
  Kamera einschaltet. Andere Benutzer können sie nicht einschalten.
- **Nachvollziehbar und widerrufbar.** Jeder Treffer steht im Protokoll. Wird eine Person gelöscht (Widerruf), verschwinden ihre Fotos
  und ihr Name aus allen Ereignissen. Erkannte Ereignisse werden nach derselben Frist gelöscht wie alle anderen.

**Rechtlich** sind Gesichtsmerkmale biometrische Daten (Art. 9 DSGVO). Auch der Abgleich Unbekannter ist eine Verarbeitung. Am besten
nur an Engstellen auf eigenem Grund einsetzen (Haustür, Tor), nicht dort, wo Gehweg, Straße oder Nachbarn im Bild sind, und nicht zur
Kontrolle von Mitarbeitenden.

**Bilder zum Einlernen:** 3 bis 5 Fotos aus leicht verschiedenen Blickwinkeln, das Gesicht mindestens 64 Pixel breit. Oder direkt aus
einem Ereignis: Ereignis öffnen, „Gesicht einlernen“.

**Modelle:** YuNet und SFace aus dem [OpenCV Model Zoo](https://github.com/opencv/opencv_zoo) werden beim Bauen mit Prüfsumme geladen.
Ohne Prüfsumme bleibt die Gesichtserkennung aus, alles andere läuft wie gewohnt.

## KI-Zugang (MCP)

Eine lokale KI kann Ophanim über das Model Context Protocol abfragen, Adresse `https://<name>/mcp` (Streamable HTTP, Bearer-Schlüssel).
Standardmäßig aus. Einschalten und Schlüssel anlegen unter **Verwaltung → KI-Zugang**. Der KI-Zugang liest nur: Kein Werkzeug verändert etwas.

| Bereich | Werkzeuge |
|---|---|
| Lesen | `ophanim_get_overview`, `ophanim_list_cameras`, `ophanim_diagnose_camera`, `ophanim_search_events`, `ophanim_event_statistics`, `ophanim_recording_coverage`, `ophanim_storage_report`, `ophanim_security_check`, `ophanim_list_alarm_rules`, `ophanim_get_camera_settings` |
| Personenbezogen | `ophanim_list_users`, `ophanim_search_audit_log`, `ophanim_verify_audit_log`, Namen erkannter Personen in Ereignissen |
| Bilder | `ophanim_camera_snapshot`, `ophanim_event_image` |

Alle Werkzeugnamen beginnen mit `ophanim_`. Lange Listen (`ophanim_search_events`, `ophanim_search_audit_log`) kommen
seitenweise: Ist `has_more` wahr, gibt der nächste Aufruf `before_id` mit.

Mit dem eigenen Zertifikat von Ophanim (`TLS=internal`) muss der Rechner mit der KI dem Stammzertifikat vertrauen, das unter
`http://<name>/ophanim-root.crt` liegt. Entweder im System installieren oder der Anwendung die Datei nennen: Python-Clients
(auch das offizielle MCP-SDK) lesen `SSL_CERT_FILE=/pfad/zu/ophanim-root.crt`, Node.js liest `NODE_EXTRA_CA_CERTS`.
Ohne Zertifikat scheitert die Verbindung mit einem Zertifikatsfehler, nie stillschweigend unverschlüsselt.

Schlüssel gehören einem Administrator, laufen ab, lassen sich auf Netze beschränken und verlieren die Gültigkeit, wenn der Administrator gesperrt wird.
Jeder Aufruf steht im Protokoll. Ereignisse quittieren, scharf oder unscharf schalten, Kameras einstellen, schwenken oder neu starten,
Löschen, Exportieren und Benutzer verwalten kann die KI nicht; das macht ein Mensch in der Weboberfläche. Schlüssel aus älteren Versionen
mit dem früheren Bereich „Steuern“ behalten nur ihre Lesebereiche. Ist der KI-Zugang aus, antwortet `/mcp` mit 404 und schreibt nichts
ins Protokoll. Abgewiesene Schlüssel stehen höchstens einmal je Netz und Viertelstunde im Protokoll.

Texte, die die KI liest (Namen, Notizen, Protokoll), stammen von Benutzern. Der Server entfernt Steuerzeichen und kürzt sie, aber er kann
nicht verhindern, dass ein Text die KI zu überreden versucht. Weil die KI nur liest, kann ein solcher Text höchstens ihre Antwort verfälschen.

## Demo ohne Server

`ophanim-demo.html` im Browser öffnen: gleiche Oberfläche, gezeichnete Kameras, erfundene Daten. Oben wechselst du zwischen Einrichtung,
Anmeldung und Anwendung. Neu bauen: `cd frontend && VITE_DEMO=1 npx vite build && node demo-artifact.mjs`

## Rechte

Kameras werden zu **Gruppen** zusammengefasst. Benutzer bekommen je Gruppe einzelne Rechte (Live, Ton, Aufnahmen, Export, Freigabe, Schwenken,
Licht/Sirene, Scharfschalten, Durchsage, Quittieren, Einstellen) und optional eine Rückblick-Grenze in Stunden. Rollen: Administrator, Datenschutz/Revision (sieht nur
das Protokoll), Benutzer. Entzogene Rechte beenden auch laufende Livebilder innerhalb von rund 10 Sekunden.

Drei Dinge solltest du beim Vergeben wissen:

- **Einstellen** erlaubt Erkennung, Zonen, Positionen und Bildeinstellungen. Ein- und Ausschalten, Aufnahmeart, Zeitplan, Aufbewahrung, Ton
  und die Verbindung zur Kamera ändert nur ein Administrator, der sich gerade ausgewiesen hat.
- **Scharfschalten** gilt für die ganze Anlage, nicht nur für die Gruppe. Unscharf schalten verlangt eine frische Anmeldung.
- **Aufnahmen ansehen** heißt technisch immer auch, dass die Daten im Browser ankommen. Export und Vier-Augen-Freigabe regeln die bequeme,
  geprüfte Weitergabe mit Prüfsumme. Sie hindern niemanden mit Wiedergaberecht daran, den Bildschirm abzufilmen oder die Daten mitzuschneiden.
  Das Protokoll hält jedes Ansehen fest.

## Datenschutz in Deutschland

- Voreinstellung: 72 Stunden Aufbewahrung, **Ton aus** (§ 201 StGB).
- Hinweisschilder (Art. 13 DSGVO), Eintrag ins Verarbeitungsverzeichnis und oft Mitbestimmung des Betriebsrats (§ 87 Abs. 1 Nr. 6 BetrVG) sind nötig.
- Privatzonen in Ophanim (Kameraseite, Erkennung, Zonen) zeichnen Fenster und Ähnliches weich, bevor etwas aufgenommen, gezeigt oder
  als Bild gespeichert wird. Wer im Raum vor der Zone steht, wird scharf. Wer ganz in der Zone liegt, gilt als draußen (kein Ereignis,
  keine Gesichtserkennung). Die Regel: Wer im Raum steht, reicht unter den unteren Rand der Zone, wer draußen hinter der Scheibe ist,
  nicht. Das Original sieht nur die Server-KI, im Arbeitsspeicher. Die SD-Karte der Kamera nimmt ohne Weichzeichnen auf, deshalb zeigt
  und übernimmt Ophanim sie bei so einer Kamera nicht. Kostet etwa ein bis zwei CPU-Kerne je Kamera.
- Bei Kameras, die schwenken oder zoomen, bleibt die Privatzone während der Fahrt am Fenster: Ophanim folgt dem Bild Bild für Bild
  und findet die Zone nach einem Neustart über eine Karte mit Merkmalen des Raums wieder (gespeichert wird kein Bild). Verliert es
  die Zone, wird das ganze Bild weichgezeichnet, bis es sie wiederfindet.
- Alternativ schwärzt die Kamera Privatzonen selbst (immer schwarz, auch wenn jemand davor steht): Flächen in der Reolink-App zeichnen,
  in Ophanim ein- und ausschalten.
- Das Protokoll hält fest, wer wann welche Kamera angesehen oder exportiert hat. Jeder Eintrag trägt eine Prüfsumme über sich und seinen
  Vorgänger, berechnet mit einem Schlüssel aus `secret.key`. Geänderte, am Ende abgeschnittene oder neu berechnete Einträge fallen bei der
  Prüfung auf. Wer Root auf dem Server hat, hat auch den Schlüssel und kann das umgehen.

Das ersetzt keine Rechtsberatung.

## Betrieb

Ophanim ist für den Dauerbetrieb ohne Aufsicht gebaut. Von selbst passiert:

| Was | Wann |
|---|---|
| Sicherung der Datenbank und Lagepläne nach `BACKUP_PATH`, geprüft, die letzten 14 bleiben | jede Nacht gegen 3 Uhr, nachgeholt, wenn der Server da aus war |
| Systemmeldung per Push und E-Mail an alle Administratoren, und eine Entwarnung, wenn es wieder läuft | Kamera länger als 5 Minuten weg, Aufnahme steht 10 Minuten, Streaming 2 Minuten aus, Platte voll oder zu klein für die Fristen, Datenplatte über 92 %, Server-KI aus, Sicherung fehlgeschlagen oder älter als 3 Tage. Hält ein Problem an, einmal am Tag erneut |
| Aufbewahrung: alte Aufnahmen, Ereignisse, Exporte, Sitzungen und Protokolleinträge löschen | alle 2 Minuten |
| Datenbankpflege und Abgleich von Dateien und Datenbank | jede Nacht |
| Neustart, wenn der Server hängt (Wachhund im Prozess und `ophanim-watchdog.timer`) | nach 3 Minuten ohne Lebenszeichen |
| Neu bauen mit frischen Sicherheitsupdates (wenn bei der Installation gewählt) | erster Sonntag im Monat |
| Nach einem Stromausfall: Dienst startet von selbst, angefangene Aufnahmen werden übernommen | beim Hochfahren |

Systemmeldungen kommen nur an, wenn mindestens ein Administrator Push eingeschaltet hat oder Mailserver und Adresse eingetragen sind.
Die Systemseite zeigt, ob das der Fall ist.

Damit es so bleibt, brauchst du nach der Einrichtung genau zwei Handgriffe:

1. **`secret.key` einmal getrennt sichern** (aus `DATA_PATH`, etwa in den Passwortmanager oder auf einen USB-Stick im Tresor) und das unter
   Verwaltung → System bestätigen. Die nächtliche Sicherung enthält sie absichtlich nicht: Wer die Sicherungsplatte stiehlt, soll damit
   nichts anfangen können. Ohne `secret.key` ist jede Sicherung wertlos.
2. **Push auf dem eigenen Handy einschalten** (Konto → Alarme), damit Systemmeldungen ankommen.

```bash
cd /opt/ophanim
docker compose logs -f app         # Log
sudo ./restore.sh                  # Sicherungen anzeigen
sudo ./restore.sh 2026-11-26_031504   # Sicherung zurückspielen, die jetzige Datenbank bleibt daneben liegen
sudo ./restore.sh --force-unsigned 2026-11-26_031504   # Sicherung einer älteren Version ohne manifest.json
sudo ./install.sh                  # nach dem Einspielen einer neuen Version: neu bauen und starten
sudo ./install.sh --update         # nur neu bauen, ohne Rückfragen
docker compose exec app python -m ophanim.reset_admin <name>   # ausgesperrt? Neuer Passwort-Link, 2FA wird entfernt. Braucht Root auf dem Server.
```

**Server ersetzen:** Ophanim auf dem neuen Server installieren, Dienst anhalten (`systemctl stop ophanim`), `secret.key` in `DATA_PATH` legen,
die Sicherung nach `BACKUP_PATH` kopieren und mit `restore.sh` zurückspielen. Aufnahmen ziehen mit, wenn du `MEDIA_PATH` mitnimmst.

**Geprüfte Sicherungen:** Jede Sicherung trägt eine `manifest.json` mit Prüfsummen ihrer Dateien, beglaubigt mit `secret.key`.
`restore.sh` spielt nur zurück, was dazu passt: Wer nur auf die Sicherungsplatte schreiben kann (etwa ein NAS), schiebt so nichts unter.
Links in einer Sicherung werden immer abgelehnt. Sicherungen von Versionen vor dieser Prüfung haben keine manifest.json: Die nur mit
`--force-unsigned` zurückspielen, und nur, wenn du der Platte traust. Dazu gehört auch die Sicherung, die `update.sh` direkt vor dem
Update von so einer Version anlegt.

**Einrichtungscode:** `install.sh` zeigt ihn nur am Terminal, nie mit `--update` (diese Ausgabe landet im Update-Protokoll, das die App
lesen kann).

**Updates:** Jeder Lauf von `install.sh` holt frische Basis-Abbilder, einmal je Woche neue Systempakete (ffmpeg, OpenSSL) und das aktuelle
Caddy. ffmpeg verarbeitet Daten von Kameras, die du nicht kontrollierst. Halte es aktuell.

**Aufnahmen** liegen in `MEDIA_PATH` und sind **nicht** verschlüsselt. Lege den Ordner auf ein LUKS-Laufwerk und binde es mit
`noexec,nosuid,nodev` ein.

**Firewall:** Offen sind 80 und 443 (TCP) und 443 (UDP). Mit Durchsagen zusätzlich 8555 (TCP und UDP) an der LAN-Adresse. Docker umgeht
UFW-Regeln. Aus dem Internet nur über VPN.

**Nur IPv4:** Caddy hört nur auf IPv4 (`0.0.0.0:443` in `docker-compose.yml`). Über IPv6 reichte Docker jeden Besucher mit der Adresse
seines Gateways an die App weiter, und alle teilten sich dieselben Anmeldesperren. Geräte mit IPv6 nehmen von selbst IPv4; für den
Namen einen A-Eintrag anlegen, keinen AAAA-Eintrag.

**Uhrzeit:** Codes aus der Authenticator-App gelten nur, wenn die Uhr des Servers stimmt (`timedatectl set-ntp true`).

**Netz:** Stell Server und Kameras in ein eigenes VLAN. Erlaube vom Server zur Kamera nur 554, 9000 und 80 oder 443, und von der Kamera
nach außen nichts.

## Überwachung mit Grafana, Prometheus oder Zabbix

Unter Verwaltung → System → Überwachung einen Schlüssel erzeugen. Er wird einmal angezeigt, zusammen mit einem fertigen
Abschnitt für `prometheus.yml`. Gespeichert ist nur eine Prüfsumme. Ohne Schlüssel ist `/api/metrics` aus (404).
Prometheus braucht `ophanim-root.crt` als `ca_file`, die Datei liegt unter `http://<Server>/ophanim-root.crt`.

| Metrik | Bedeutung |
|---|---|
| `ophanim_camera_online{camera,id}` | 1, wenn Bild von der Kamera kommt |
| `ophanim_camera_control_online` | 1, wenn die Steuerung erreichbar ist (Schwenken, Kamera-KI) |
| `ophanim_camera_recording` / `_recording_error` | nimmt gerade auf / Aufnahme steht mit Fehler |
| `ophanim_camera_last_segment_timestamp_seconds` | Ende des letzten aufgenommenen Stücks |
| `ophanim_camera_events_24h`, `ophanim_camera_recordings_bytes` | Ereignisse und belegter Platz je Kamera |
| `ophanim_disk_used_ratio{volume}` | Belegung der Platten `media`, `data`, `backup` |
| `ophanim_backup_ok`, `ophanim_backup_last_success_timestamp_seconds` | Stand der nächtlichen Sicherung |
| `ophanim_streaming_up`, `ophanim_detector_up`, `ophanim_notices_open`, `ophanim_armed` | Dienste und offene Systemmeldungen |

Alarmregeln, die sich bewährt haben:

```promql
ophanim_camera_enabled == 1 and ophanim_camera_online == 0          # Kamera weg, "für" 5 Minuten
ophanim_camera_recording_error == 1                                  # Aufnahme steht
up{job="ophanim"} == 0                                               # Ophanim selbst nicht erreichbar
ophanim_disk_used_ratio{volume="data"} > 0.9                         # Datenbank-Platte fast voll
time() - ophanim_backup_last_success_timestamp_seconds > 2 * 86400   # keine Sicherung seit zwei Tagen
```

Zabbix liest dieselbe Adresse mit einem HTTP-Agenten (Header `Authorization: Bearer <Schlüssel>`) und dem
Vorverarbeitungsschritt „Prometheus pattern“.

## Sicherheit

Zwei unabhängige Prüfungen des Codes haben vor der Veröffentlichung Lücken gefunden. Alle bekannten sind behoben und durch Tests abgedeckt
(`backend/tests/test_security.py`, `test_hardening.py`). Ein Angriffstest von außen an einer echten Installation steht aus.

- **Anmeldung:** Argon2, zweiter Faktor für alle als Voreinstellung, Passkeys mit Benutzerprüfung, Wiederherstellungscodes mit
  Schlüssel-Prüfsumme. Fehlversuche zählen je Benutzer und Adresse (IPv6 je /64-Netz). Die Sperren liegen im Arbeitsspeicher und beginnen
  nach einem Neustart von vorn.
- **Sitzungen:** auf dem Server, Cookies HttpOnly, Secure, SameSite=Strict. Abmeldung nach 60 Minuten ohne Tätigkeit, spätestens nach
  12 Stunden. Ein offener Tab allein zählt nicht als Tätigkeit, ein laufendes Livebild schon. Abmelden leert den Zwischenspeicher des
  Browsers, Aufnahmen werden dort nie abgelegt.
- **Frische Anmeldung** (höchstens 15 Minuten alt) für: Benutzer, Gruppen, Alarmregeln, Systemeinstellungen, Verbindung und Aufnahme einer
  Kamera, Kamera-Einstellungen, Neustart, Unscharf schalten, Sicherung, KI-Schlüssel.
- **Kameras gelten als nicht vertrauenswürdig:** Stream-Pfade, Bilder und Bildgrößen werden geprüft und begrenzt. Ihr Passwort steht nie
  in einer Befehlszeile.
- **Streaming:** go2rtc lauscht nur lokal und verlangt Zugangsdaten, die bei jedem Start des Servers neu entstehen. Eine Version, die das
  nicht kann, wird beim Start beendet. Der interne RTSP-Port (nur 127.0.0.1 im Container) hat kein Passwort. Durchsagen laufen in einer
  eigenen Instanz. Hängt dort eine Verbindung, startet nur sie neu und die Aufnahme läuft weiter.
- **Browser:** strenge Inhaltsrichtlinie ohne eingebettete Skripte oder Stile, keine Einbettung in fremde Seiten, auch nicht von anderen
  Servern im selben Firmennetz.
- **Container:** Die App läuft ohne Root, schreibgeschützt, ohne Linux-Rechte, mit Speicher- und Prozessgrenze. Caddy läuft im Container
  als root, hat aber nur das Recht, die Ports 80 und 443 zu belegen. Die App glaubt nur Caddy, von welcher Adresse eine Anfrage kommt.
- **Bau:** go2rtc und das KI-Modell werden per Prüfsumme geprüft. Python-Pakete sind samt Abhängigkeiten auf feste Versionen gelegt
  (`backend/constraints.txt`), npm installiert ohne Installationsskripte.

### Was bleibt

- **Root auf dem Server kann alles:** Bilder sehen, Schlüssel lesen, das Protokoll fälschen.
- **Caddys eigene Zertifizierungsstelle** (`TLS=internal`) darf Zertifikate für beliebige Namen ausstellen, und ihr Schlüssel liegt auf
  diesem Server. Wer den Server übernimmt, kann damit den Verkehr aller Geräte mitlesen, die dem Stammzertifikat vertrauen. Nimm ein
  Zertifikat aus der Zertifizierungsstelle der Firma, wenn es eine gibt.
- **ffmpeg und go2rtc** verarbeiten Kameradaten unter demselben Benutzer, der `secret.key` lesen kann. Eine schwere Lücke dort träfe also
  auch die Schlüssel. Deshalb: Kameras ins eigene Netz, regelmäßig neu bauen.
- **Lieferkette:** Basis-Abbilder sind über Namen eingebunden, nicht über Prüfsummen. Python-Pakete haben feste Versionen, aber keine
  Prüfsummen. Festlegen geht so: den Digest jedes Abbilds einmal nachsehen (`docker buildx imagetools inspect python:3.12-slim-trixie`)
  und hinter den Namen schreiben (`FROM python:3.12-slim-trixie@sha256:…`, ebenso `node`, `debian` und `caddy` in `docker-compose.yml`);
  `backend/requirements.lock` mit `pip-compile --generate-hashes` erzeugen und mit `pip install --require-hashes -r requirements.lock`
  installieren. Festgelegte Abbilder bekommen von selbst keine Sicherheitsupdates mehr: Die Digests bei jedem Update erneuern.
- **Web-Push** endet nicht mit dem Entzug von Rechten am Gerät, sondern mit Abmelden, Sperren oder Zurücksetzen des Kontos.
- **Nicht getestet:** der Bau mit Docker, `install.sh`, `restore.sh`, der Wachhund-Timer und Caddy auf einem echten Linux-Server, eine echte
  Reolink-Kamera, Durchsagen mit Ton. Die Programmteile dahinter sind getestet, die Skripte nur auf Syntax.

## Grenzen

- Durchsagen brauchen eine Kamera, deren RTSP-Dienst einen Rückkanal anbietet. Das ist bei Reolink je nach Modell und Firmware verschieden.
- H.265 spielt nicht jeder Browser ab. Live wird dann auf dem Server umgerechnet (kostet CPU), in der Wiedergabe nimmst du SD.
- Überwachen- und Ignorieren-Zonen sind Bildkoordinaten. Bei schwenkbaren Kameras passen sie nur in der Grundposition. Privatzonen wandern mit.
- Eine Privatzone lässt nur Personen durch, die die Server-KI erkennt. Ohne sie, oder solange sie jemanden übersieht, bleibt die Zone unscharf.

## Entwicklung

```bash
cd frontend && npm ci && npm run build
cd ../backend && pip install -r requirements.txt pytest && python -m pytest tests
python -m ophanim.main           # http://localhost:8080
```

Verwendet: [go2rtc](https://github.com/AlexxIT/go2rtc) (MIT), [reolink_aio](https://github.com/starkillerOG/reolink_aio) (MIT),
[YOLOX](https://github.com/Megvii-BaseDetection/YOLOX) (Apache 2.0), [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) (MIT),
[SFace](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface) (Apache 2.0), FFmpeg, FastAPI, React, hls.js.
