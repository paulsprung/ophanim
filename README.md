# Ophanim

**English** | [Deutsch](README.de.md)

Video surveillance for companies with Reolink cameras (designed for the E1 Outdoor Pro) and any RTSP camera.
Everything runs on your own server. The Reolink cloud is not used.

**Language:** The UI is available in English (default) and German. The installer asks for the language first and stores it
as `OPHANIM_LANG` in `.env`. Each user picks their own language under **Account**. The server language for emails, push and
system alerts is set under **Admin → System**.

**Updates:** Administrators update Ophanim under **Admin → System → Updates**: the page shows what changed and a button
starts the update. `update.sh` then runs on the server, outside the container: it fetches the new version with git, saves a
backup, builds, restarts and checks that the new version answers. If it does not, Ophanim goes back to the version that ran
before. Connect the installation to its repository once (a private repository needs a read-only deploy key; the command
prints it and the link where to add it):

```bash
sudo /opt/ophanim/update.sh --connect https://github.com/OWNER/NAME
sudo /opt/ophanim/update.sh
```

`sudo /opt/ophanim/update.sh` also works by hand, `--check` only looks for a new version.

**Signed updates (optional):** If `/etc/ophanim/allowed_signers` or `deploy/allowed_signers` exists (owned by root, writable
only by root), `update.sh` takes a new version only if its newest commit carries an SSH signature from a key listed there
(`git verify-commit` with `gpg.format=ssh`). One line per key, as for `ssh-keygen -Y`: `name@example.com ssh-ed25519 AAAA…`.
Sign the commits with `git config gpg.format ssh`, `git config user.signingkey ~/.ssh/id_ed25519.pub` and `git commit -S`.
Without the file every version from the repository is taken, and the update log says so.

## Installation on Ubuntu or Debian

Ubuntu 22.04 or newer, Debian 12 or newer, 64 bit (x86 or ARM). On Debian, run as root without sudo.

```bash
sudo ./install.sh
```

The script installs Docker if needed, asks for language, name, certificate and storage, builds the containers, starts them as
the `ophanim` service and shows the setup code. Then open `https://<name>`. Setup takes four steps to the first live view:
enter the code, create the administrator, set up the second factor, connect a camera. The code is valid exactly once.

If the unpacked folder is in a user's home directory, the script copies itself to `/opt/ophanim` and runs from there. The
service starts as root from this folder, so no normal user may be able to change it. `install.sh --update` and the Update
button never move the folder: they stop with `unsafe_folder`, and `sudo ./install.sh` run once by hand moves it.

`DATA_PATH`, `MEDIA_PATH` and `BACKUP_PATH` are real folders (no links, no `/` at the end), none inside another or inside the
install folder (recordings and backup in the same folder is allowed). Every folder above them belongs to root and only root
may write to it. A NAS share may belong to the app's user (uid 10001, e.g. `uid=10001,gid=10001` for CIFS); inside it the
script creates folders only as that user. Otherwise `install.sh` stops and says which folder to fix.

- **Name instead of IP:** Passkeys are bound to a domain name and need HTTPS. Add an entry in your router or DNS that points to the server. IPv4 only, no AAAA record, no rootless Docker: otherwise the server cannot see which address a request comes from.
- **Certificate:** Best is one from your company's certificate authority (two PEM files, the script asks for them).
  Without your own certificate authority, Caddy creates one (`TLS=internal`). Its root certificate must go onto every device
  (`docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt .`), otherwise the browser refuses passkeys and push.
  See the note under Security. Use Let's Encrypt (email address) only if the server must be reachable from the internet.
- **Talk:** Off by default. Turning it on (the script asks) also opens port 8555 in the LAN.
- **Server:** 4 cores and 4 GB RAM are enough for about 6 to 8 cameras. Recording does not re-encode.
- **Disk:** An E1 Outdoor Pro at 5 Mbit/s needs about 54 GB per day (HD) and just under 3 GB (SD).

## Preparing a camera

1. Set it up in the Reolink app, update the firmware, set a strong password and give it a fixed IP address in the router. The E1 Outdoor Pro also has a network port, and a cable is more reliable than Wi-Fi. Battery cameras do not work.
2. In Ophanim, go to **Cameras → Add camera** and enter IP and password. RTSP is turned on automatically if needed.
3. Under **Camera settings**, turn off "Push via Reolink cloud".
4. In the router, **block the camera's internet access** (outgoing). Also turn off UID/P2P in the Reolink app. Ophanim sets the camera clock itself every day.

Connections needed from the server to the camera: TCP 9000 (Baichuan), 554 (RTSP), 80 or 443 (API), and 1935 for HTTP-FLV. Keep the transport on RTSP, many models deliver no 4K over FLV.

## What the cloud does otherwise runs locally here

| Reolink cloud | Ophanim |
|---|---|
| Cloud recording | Recording on the server, continuous or events only, plus searching and importing from the SD card |
| Person, vehicle, animal detection | Camera AI via local push notifications **and** server AI (YOLOX) |
| Push with preview image | Web push, email with image, webhook |
| Event filter and timeline | Search with image crops and image area, time band, zones, dwell time, bookmarks, day wheel, site plan |
| Remote access | your own server over HTTPS or VPN |
| Sharing clips | Export with checksum, optionally only with approval from a second person |

Web push is always delivered through the browser vendor (Google, Mozilla, Apple). The content is end-to-end encrypted.
If you do not want that, use email or a webhook.

## Known people (face recognition)

Ophanim can recognise enrolled people by their face and report their name instead of "Person". Alarm rules can then fire only for
known or only for unknown people, for example "tell me about strangers in the yard at night, but not about the family".

**How it works:** When the camera AI or the server AI sees a person, Ophanim fetches a full-resolution frame (the sub stream is too
small for faces). YuNet looks for faces in it, first in the upper part of the person box. SFace turns each face into 128 numbers that
are compared with the enrolled ones (cosine similarity, threshold 0.42). Someone who looks at the camera later is still caught:
Ophanim tries up to five times within about ten seconds. Both run on the CPU, no graphics card needed. The result is stored with the
event, and search can filter by person.

**Privacy is built in:**

- **Consent only.** A person can only be added when an administrator confirms their explicit consent. Who confirmed it, when, and
  how the consent is on record is kept with the person and in the audit log.
- **Unknown people are not stored.** For every other face the feature vector exists only in memory, is compared and discarded
  right away. There is no database of strangers' faces.
- **Switched on twice.** Off until an administrator turns it on under Admin → Known people **and** on the individual camera. Other
  users cannot turn it on.
- **Traceable and revocable.** Every match is in the audit log. Deleting a person (withdrawal of consent) removes their photos and
  their name from every event. Recognised events are deleted after the same retention as all others.

**Legally**, facial features are biometric data (Art. 9 GDPR). Comparing unknown people is processing too. Use it at choke points on
your own ground (front door, gate), not where the pavement, street or neighbours are in view, and not to monitor employees.

**Photos for enrolling:** 3 to 5 photos from slightly different angles, face at least 64 pixels wide. Or straight from an event:
open the event, "Teach face".

**Models:** YuNet and SFace from the [OpenCV Model Zoo](https://github.com/opencv/opencv_zoo) are downloaded with a checksum at build
time. Without a checksum face recognition stays off and everything else works as usual.

## AI access (MCP)

A local AI can query Ophanim over the Model Context Protocol at `https://<name>/mcp` (Streamable HTTP, bearer key).
Off by default. Turn it on and create keys under **Admin → AI access**. AI access is read-only: no tool changes anything.

| Area | Tools |
|---|---|
| Read | `ophanim_get_overview`, `ophanim_list_cameras`, `ophanim_diagnose_camera`, `ophanim_search_events`, `ophanim_event_statistics`, `ophanim_recording_coverage`, `ophanim_storage_report`, `ophanim_security_check`, `ophanim_list_alarm_rules`, `ophanim_get_camera_settings` |
| Personal data | `ophanim_list_users`, `ophanim_search_audit_log`, `ophanim_verify_audit_log`, names of recognized people in events |
| Images | `ophanim_camera_snapshot`, `ophanim_event_image` |

All tool names start with `ophanim_`. Long lists (`ophanim_search_events`, `ophanim_search_audit_log`) come in pages: when
`has_more` is true, the next call passes `before_id`.

With Ophanim's own certificate (`TLS=internal`), the computer running the AI must trust the root certificate, which you get at
`http://<name>/ophanim-root.crt`. Install it in the system store, or point the application at the file: Python clients
(including the official MCP SDK) read `SSL_CERT_FILE=/path/to/ophanim-root.crt`, Node.js reads `NODE_EXTRA_CA_CERTS`.
Without it the connection fails with a certificate error, never silently without encryption.

Keys belong to an administrator, expire, can be limited to networks and stop working when the administrator is locked.
Every call is in the audit log. The AI cannot acknowledge events, arm or disarm, change camera settings, move or restart
cameras, delete, export or manage users; a human does that in the web interface. Keys from older versions with the former
"Control" area keep only their reading areas. When AI access is off, `/mcp` answers 404 and writes nothing to the audit log.
Rejected keys are logged at most once per network every 15 minutes.

Texts the AI reads (names, notes, audit log) come from users. The server strips control characters and shortens them, but it
cannot stop a text from trying to talk the AI into something. Since the AI can only read, such a text can at most mislead its answer.

## Demo without a server

Open `ophanim-demo.html` in a browser: the same UI, drawn cameras, made-up data. At the top you switch between setup, sign-in
and the app. To rebuild: `cd frontend && VITE_DEMO=1 npx vite build && node demo-artifact.mjs`

## Permissions

Cameras are combined into **groups**. Users get individual permissions per group (Live, Audio, Recordings, Export, Access,
Pan, Light/siren, Arm, Talk, Acknowledge, Configure) and optionally a look-back limit in hours. Roles: Administrator,
Privacy / audit (sees only the audit log), User. Revoked permissions also end running live views within about 10 seconds.

Three things to know when granting permissions:

- **Configure** allows detection, zones, positions and image settings. Only an administrator who has just confirmed their
  identity can turn a camera on or off or change recording mode, schedule, retention, audio and the camera connection.
- **Arm** applies to the whole system, not only to the group. Disarming requires a fresh sign-in.
- **Viewing recordings** always means the data reaches the browser. Export and two-person approval control convenient,
  checked sharing with a checksum. They do not stop anyone with playback permission from filming the screen or capturing the
  data. The audit log records every view.

## Data protection in Germany

- Defaults: 72 hours retention, **audio off** (§ 201 StGB).
- Signs (Art. 13 GDPR), an entry in the record of processing activities and often co-determination by the works council (§ 87 (1) no. 6 BetrVG) are required.
- Privacy zones in Ophanim (camera page, Detection, Zones) blur windows and similar areas before anything is recorded, shown
  or saved as an image. A person in the room in front of the zone becomes sharp; whoever lies entirely inside the zone counts
  as outside (no event, no face recognition). The rule: someone in the room reaches below the lower edge of the zone, someone
  outside behind the glass does not. Only the server AI sees the original, in memory. The camera's SD card records without
  the blur, so Ophanim neither shows nor imports it for such a camera. Costs about one to two CPU cores per camera.
- With a privacy zone the video is re-encoded: at most 15 images per second and 2560×1440, up to about 7 Mbit/s (80 GB per day).
  The switch "Privacy zone in full resolution" keeps for example 4K, up to 10 Mbit/s and about twice the CPU time.
- On cameras that pan or zoom, the privacy zone stays on the window while the camera moves: Ophanim follows the image frame by
  frame and finds the zone again after a restart from a map of features of the room (no image is stored). If it loses the
  zone, the whole image is blurred until it finds it again.
- Alternatively the camera itself blacks out privacy zones (always black, also when someone stands in front): draw the areas
  in the Reolink app, turn them on and off in Ophanim.
- The audit log records who viewed or exported which camera and when. Each entry carries a checksum over itself and its
  predecessor, computed with a key from `secret.key`. Changed, truncated or recomputed entries show up in the check. Anyone
  with root on the server also has the key and can get around this.

This is not legal advice.

## Operation

Ophanim is built to run unattended. These things happen on their own:

| What | When |
|---|---|
| Backup of the database and site plans to `BACKUP_PATH`, verified, the last 14 are kept | every night around 3 a.m., caught up if the server was off at that time |
| System alert by push and email to all administrators, and an all-clear when it works again | camera gone for more than 5 minutes, recording stuck for 10 minutes, streaming off for 2 minutes, disk full or too small for the retention periods, data disk over 92 %, server AI off, backup failed or older than 3 days. If a problem persists, again once a day |
| Retention: delete old recordings, events, exports, sessions and audit log entries | every 2 minutes |
| Database maintenance and reconciling files with the database | every night |
| Restart when the server hangs (in-process watchdog and `ophanim-watchdog.timer`) | after 3 minutes without a sign of life |
| Rebuild with fresh security updates (if chosen during installation) | first Sunday of the month |
| After a power cut: the service starts on its own, interrupted recordings are picked up | at boot |

System alerts only arrive if at least one administrator has turned on push or a mail server and address are set.
The System page shows whether that is the case.

To keep it that way, you need exactly two steps after setup:

1. **Back up `secret.key` separately, once** (from `DATA_PATH`, for example into a password manager or onto a USB stick in a
   safe) and confirm it under Admin → System. The nightly backup leaves it out on purpose: whoever steals the backup disk
   should not be able to do anything with it. Without `secret.key`, every backup is worthless.
2. **Turn on push on your own phone** (Account → Alerts) so system alerts reach you.

```bash
cd /opt/ophanim
docker compose logs -f app         # log
sudo ./restore.sh                  # list backups
sudo ./restore.sh 2026-11-26_031504   # restore a backup, the current database stays next to it
sudo ./restore.sh --force-unsigned 2026-11-26_031504   # backup from an older version without manifest.json
sudo ./install.sh                  # after copying in a new version: rebuild and start
sudo ./install.sh --update         # rebuild only, no questions
docker compose exec app python -m ophanim.reset_admin <name>   # locked out? New password link, 2FA is removed. Needs root on the server.
```

**Replacing the server:** Install Ophanim on the new server, stop the service (`systemctl stop ophanim`), put `secret.key` into
`DATA_PATH`, copy the backup to `BACKUP_PATH` and restore it with `restore.sh`. Recordings move along if you take `MEDIA_PATH`
with you.

**Checked backups:** Every backup carries a `manifest.json` with checksums of its files, keyed with `secret.key`. `restore.sh`
only restores a backup that matches it, so whoever can only write to the backup disk (a NAS, for example) cannot slip anything
in. Links in a backup are always refused. Backups made by versions before this check have no manifest: restore them with
`--force-unsigned` only if you trust the disk. The backup that `update.sh` makes right before updating from such a version is
one of them.

**Setup code:** `install.sh` shows it only when run at the terminal, never with `--update` (that output lands in the update log,
which the app can read).

**Updates:** Every run of `install.sh` fetches fresh base images, new system packages once a week (ffmpeg, OpenSSL) and the
current Caddy. ffmpeg processes data from cameras you do not control. Keep it up to date.

**Recordings** are stored in `MEDIA_PATH` and are **not** encrypted. Put the folder on a LUKS volume and mount it with
`noexec,nosuid,nodev`.

**Firewall:** Open are 80 and 443 (TCP) and 443 (UDP). With talk also 8555 (TCP and UDP) on the LAN address. Docker bypasses
UFW rules. From the internet only via VPN.

**IPv4 only:** Caddy listens on IPv4 only (`0.0.0.0:443` in `docker-compose.yml`). Over IPv6, Docker would hand every visitor
to the app with the address of its gateway, and all of them would share one set of sign-in lockouts. Devices with IPv6 use
IPv4 on their own; give the name an A record, no AAAA record.

**Time:** Codes from the authenticator app only work if the server clock is right (`timedatectl set-ntp true`).

**Network:** Put the server and cameras into their own VLAN. From the server to the camera allow only 554, 9000 and 80 or 443,
and from the camera to the outside nothing.

## Monitoring with Grafana, Prometheus or Zabbix

Create a key under Admin → System → Monitoring. It is shown once, together with a ready-made section for `prometheus.yml`.
Only a checksum is stored. Without a key, `/api/metrics` is off (404).
Prometheus needs `ophanim-root.crt` as `ca_file`, the file is available at `http://<server>/ophanim-root.crt`.

| Metric | Meaning |
|---|---|
| `ophanim_camera_online{camera,id}` | 1 if the camera delivers an image |
| `ophanim_camera_control_online` | 1 if the control connection is reachable (pan, camera AI) |
| `ophanim_camera_recording` / `_recording_error` | currently recording / recording stuck with an error |
| `ophanim_camera_last_segment_timestamp_seconds` | end of the last recorded segment |
| `ophanim_camera_events_24h`, `ophanim_camera_recordings_bytes` | events and used space per camera |
| `ophanim_disk_used_ratio{volume}` | usage of the disks `media`, `data`, `backup` |
| `ophanim_backup_ok`, `ophanim_backup_last_success_timestamp_seconds` | state of the nightly backup |
| `ophanim_streaming_up`, `ophanim_detector_up`, `ophanim_notices_open`, `ophanim_armed` | services and open system alerts |

Alarm rules that have proven useful:

```promql
ophanim_camera_enabled == 1 and ophanim_camera_online == 0          # camera gone, "for" 5 minutes
ophanim_camera_recording_error == 1                                  # recording stuck
up{job="ophanim"} == 0                                               # Ophanim itself unreachable
ophanim_disk_used_ratio{volume="data"} > 0.9                         # database disk almost full
time() - ophanim_backup_last_success_timestamp_seconds > 2 * 86400   # no backup for two days
```

Zabbix reads the same address with an HTTP agent (header `Authorization: Bearer <key>`) and the preprocessing step
"Prometheus pattern".

## Security

Two independent code reviews found vulnerabilities before release. All known ones are fixed and covered by tests
(`backend/tests/test_security.py`, `test_hardening.py`). An external penetration test of a real installation is still pending.

- **Sign-in:** Argon2, second factor for everyone by default, passkeys with user verification, recovery codes with a keyed
  checksum. Failed attempts are counted per user and address (IPv6 per /64 network). The lockouts are kept in memory and start
  over after a restart.
- **Sessions:** on the server, cookies HttpOnly, Secure, SameSite=Strict. Signed out after 60 minutes without activity, at
  the latest after 12 hours. An open tab alone does not count as activity, a running live view does. Signing out clears the
  browser cache, and recordings are never stored there.
- **Fresh sign-in** (at most 15 minutes old) for: users, groups, alarm rules, system settings, a camera's connection and
  recording, camera settings, restart, disarming, backup, AI keys.
- **Cameras are treated as untrusted:** stream paths, images and image sizes are checked and limited. Their password never
  appears on a command line.
- **Streaming:** go2rtc listens only locally and requires credentials that are created anew on every server start. A version
  that cannot do this is stopped at startup. The internal RTSP port (only 127.0.0.1 inside the container) has no password.
  Talk runs in a separate instance. If a connection hangs there, only that instance restarts and recording continues.
- **Browser:** strict content security policy without inline scripts or styles, no embedding in other sites, not even from
  other servers in the same company network.
- **Containers:** The app runs without root, read-only, without Linux capabilities, with memory and process limits. Caddy runs
  as root inside its container, but may only bind ports 80 and 443. The app trusts only Caddy about which address a request
  comes from.
- **Build:** go2rtc and the AI model are verified by checksum. Python packages including dependencies are pinned to fixed
  versions (`backend/constraints.txt`), npm installs without install scripts.

### What remains

- **Root on the server can do everything:** see images, read keys, forge the audit log.
- **Caddy's own certificate authority** (`TLS=internal`) may issue certificates for any name, and its key is on this server.
  Whoever takes over the server can use it to read the traffic of every device that trusts the root certificate. Use a
  certificate from your company's certificate authority if there is one.
- **ffmpeg and go2rtc** process camera data under the same user that can read `secret.key`. A serious vulnerability there
  would therefore also hit the keys. So: cameras in their own network, rebuild regularly.
- **Supply chain:** Base images are referenced by name, not by checksum. Python packages have fixed versions, but no
  checksums. To pin them: look up the digest of each image once (`docker buildx imagetools inspect python:3.12-slim-trixie`)
  and write it after the name (`FROM python:3.12-slim-trixie@sha256:…`, likewise `node`, `debian` and `caddy` in
  `docker-compose.yml`); create `backend/requirements.lock` with `pip-compile --generate-hashes` and install it with
  `pip install --require-hashes -r requirements.lock`. Pinned images get no security updates by themselves: renew the
  digests on every update.
- **Web push** does not end when permissions on the device are revoked, but when the account is signed out, locked or reset.
- **Not tested:** the Docker build, `install.sh`, `restore.sh`, the watchdog timer and Caddy on a real Linux server, a real
  Reolink camera, talk with audio. The code behind them is tested, the scripts only for syntax.

## Limits

- Talk needs a camera whose RTSP service offers a back channel. With Reolink this depends on model and firmware.
- Not every browser plays H.265. Live view is then transcoded on the server (costs CPU), for playback use SD.
- Watch and ignore zones are image coordinates. On pan-tilt cameras they only fit in the home position. Privacy zones move along.
- A privacy zone only lets people through who the server AI recognises. Without it, or while it misses someone, the zone stays blurred.

## Development

```bash
cd frontend && npm ci && npm run build
cd ../backend && pip install -r requirements.txt pytest && python -m pytest tests
python -m ophanim.main           # http://localhost:8080
```

Uses: [go2rtc](https://github.com/AlexxIT/go2rtc) (MIT), [reolink_aio](https://github.com/starkillerOG/reolink_aio) (MIT),
[YOLOX](https://github.com/Megvii-BaseDetection/YOLOX) (Apache 2.0), [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) (MIT),
[SFace](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface) (Apache 2.0), FFmpeg, FastAPI, React, hls.js.
