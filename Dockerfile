# Basis-Abbilder per Name, nicht per Digest: Wie man sie festlegt, steht im README unter Sicherheit (Lieferkette).
# ---------- Oberfläche bauen
FROM node:24-slim AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
# Ohne Installationsskripte: Kein Paket führt beim Bauen eigenen Code aus.
RUN npm ci --no-audit --no-fund --ignore-scripts
COPY frontend/ ./
RUN npm run build

# ---------- Fremde Dateien laden und prüfen
FROM debian:trixie-slim AS fetch
ARG TARGETARCH
ARG GO2RTC_VERSION=1.9.15
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl && rm -rf /var/lib/apt/lists/*
RUN set -eu; \
    arch="${TARGETARCH:-$(dpkg --print-architecture)}"; \
    case "$arch" in \
      amd64) sum=20b46c6910734cb05ecefb234066f36868ff19b42ba1418a7a32e13a3e035712 ;; \
      arm64) sum=af416f22b21a24ab83b8d78642190b4932ae695b4e386853f11d1b0319781763 ;; \
      *) echo "Architektur $arch wird nicht unterstützt" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /go2rtc "https://github.com/AlexxIT/go2rtc/releases/download/v${GO2RTC_VERSION}/go2rtc_linux_${arch}"; \
    echo "$sum  /go2rtc" | sha256sum -c -; \
    chmod 755 /go2rtc
RUN curl -fsSL -o /yolox_tiny.onnx https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_tiny.onnx \
    && echo "427cc366d34e27ff7a03e2899b5e3671425c262ea2291f88bb942bc1cc70b0f7  /yolox_tiny.onnx" | sha256sum -c -
# Gesichtserkennung: YuNet (MIT) findet Gesichter, SFace (Apache 2.0) vergleicht sie. Beide aus dem OpenCV Model Zoo.
# Geladen wird nur mit Prüfsumme. Fehlt sie, bleibt die Gesichtserkennung aus und alles andere läuft wie gewohnt.
ARG FACE_DETECTOR_SHA256=8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4
ARG FACE_RECOGNIZER_SHA256=0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79
RUN set -eu; mkdir -p /models; zoo=https://github.com/opencv/opencv_zoo/raw/main/models; \
    get() { if [ -z "$2" ]; then echo "Keine Prüfsumme für $3, Gesichtserkennung bleibt aus." >&2; return 0; fi; \
            curl -fsSL -o "/models/$3" "$1"; echo "$2  /models/$3" | sha256sum -c -; }; \
    get "$zoo/face_detection_yunet/face_detection_yunet_2023mar.onnx" "$FACE_DETECTOR_SHA256" face_detection_yunet_2023mar.onnx; \
    get "$zoo/face_recognition_sface/face_recognition_sface_2021dec.onnx" "$FACE_RECOGNIZER_SHA256" face_recognition_sface_2021dec.onnx

# ---------- Laufzeit
FROM python:3.12-slim-trixie
# Ändert sich dieser Wert, holt die nächste Zeile frische Systempakete. install.sh setzt ihn auf die Kalenderwoche.
ARG APT_REFRESH=0
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends ffmpeg tini tzdata && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin ophanim \
    && mkdir -p /data /media /backup /run/ophanim && chown ophanim:ophanim /data /media /backup /run/ophanim
WORKDIR /app
COPY backend/requirements.txt backend/constraints.txt ./
# constraints.txt hält auch die mitgezogenen Pakete auf den getesteten Versionen fest.
RUN pip install --no-cache-dir -r requirements.txt -c constraints.txt
COPY --from=fetch /go2rtc /usr/local/bin/go2rtc
COPY --from=fetch /yolox_tiny.onnx /app/models/yolox_tiny.onnx
COPY --from=fetch /models/ /app/models/
COPY backend/ophanim ./ophanim
COPY --from=ui /ui/dist ./static
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    OPHANIM_HOST=0.0.0.0 OPHANIM_PORT=8080 \
    OPHANIM_DATA_DIR=/data OPHANIM_MEDIA_DIR=/media OPHANIM_RUN_DIR=/run/ophanim \
    OPHANIM_STATIC_DIR=/app/static OPHANIM_MODEL_PATH=/app/models/yolox_tiny.onnx \
    OPHANIM_FACE_DETECTOR_PATH=/app/models/face_detection_yunet_2023mar.onnx \
    OPHANIM_FACE_RECOGNIZER_PATH=/app/models/face_recognition_sface_2021dec.onnx \
    OPHANIM_GO2RTC_BIN=/usr/local/bin/go2rtc OPHANIM_FFMPEG_BIN=/usr/bin/ffmpeg
USER ophanim
EXPOSE 8080 8555/tcp 8555/udp
# Dreimal hintereinander keine Antwort: Docker meldet "unhealthy", der Wachhund aus install.sh startet die App dann neu.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/api/health', timeout=4)"
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "ophanim.main"]
