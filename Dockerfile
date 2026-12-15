FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1

ARG TWITCH_DOWNLOADER_VERSION=1.56.7

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg \
        ca-certificates \
        curl \
        tzdata \
        unzip \
    && arch="$(dpkg --print-architecture)" \
    && case "$arch" in \
         arm64) td_arch="LinuxArm64" ;; \
         amd64) td_arch="Linux-x64" ;; \
         armhf) td_arch="LinuxArm" ;; \
         *) echo "Unsupported architecture: $arch" >&2; exit 1 ;; \
       esac \
    && curl -fsSL -o /tmp/tdcli.zip "https://github.com/lay295/TwitchDownloader/releases/download/${TWITCH_DOWNLOADER_VERSION}/TwitchDownloaderCLI-${TWITCH_DOWNLOADER_VERSION}-${td_arch}.zip" \
    && unzip -q /tmp/tdcli.zip -d /tmp/tdcli \
    && mv /tmp/tdcli/TwitchDownloaderCLI /usr/local/bin/TwitchDownloaderCLI \
    && chmod +x /usr/local/bin/TwitchDownloaderCLI \
    && rm -rf /tmp/tdcli.zip /tmp/tdcli /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --upgrade pip \
    && pip install -r /app/requirements.txt \
    && python -m venv /opt/yt-dlp-venv \
    && /opt/yt-dlp-venv/bin/pip install --upgrade pip "yt-dlp[default]"

COPY vods_common /app/vods_common
COPY vods_pipeline /app/vods_pipeline
COPY vods_web /app/vods_web
COPY tests /app/tests

RUN groupadd -g 1000 pi5 \
    && useradd -u 1000 -g 1000 -m -s /bin/bash pi5 \
    && mkdir -p /home/pi5/.cache /data /data/thumbs /data/chats /staging /secrets \
    && chown -R 1000:1000 /app /home/pi5 /opt/yt-dlp-venv /data /staging /secrets

USER 1000:1000

EXPOSE 8080

CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "2", "--threads", "4", "--timeout", "120", "vods_web.server:app"]
