#!/usr/bin/env bash
set -euo pipefail

PI_HOST="${PI_HOST:-pi5}"
REMOTE_PROJECT_DIR="${REMOTE_PROJECT_DIR:-/mnt/storage/projects/vods}"
REMOTE_DATA_ROOT="${REMOTE_DATA_ROOT:-/mnt/storage/vods}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "==> Preparing directories on ${PI_HOST}..."
ssh "${PI_HOST}" "sudo mkdir -p '${REMOTE_PROJECT_DIR}' '${REMOTE_DATA_ROOT}/data' '${REMOTE_DATA_ROOT}/staging' '${REMOTE_DATA_ROOT}/secrets' '${REMOTE_DATA_ROOT}/thumbs' && sudo chown -R 1000:1000 '${REMOTE_PROJECT_DIR}' '${REMOTE_DATA_ROOT}'"

echo "==> Syncing vods/ to ${PI_HOST}:${REMOTE_PROJECT_DIR}..."
if command -v rsync >/dev/null 2>&1; then
  rsync -az --delete \
    --exclude '.env' \
    --exclude '.git' \
    --exclude '__pycache__' \
    --exclude '*.pyc' \
    --exclude '.pytest_cache' \
    --exclude '.venv' \
    --exclude 'data/' \
    --exclude 'staging/' \
    --exclude 'secrets/' \
    --exclude 'thumbs/' \
    --exclude '*.db' \
    --exclude '*.db-wal' \
    --exclude '*.db-shm' \
    --exclude 'client_secrets.json' \
    --exclude 'token.json' \
    "${SCRIPT_DIR}/" "${PI_HOST}:${REMOTE_PROJECT_DIR}/"
else
  tar -C "${SCRIPT_DIR}" \
    --exclude='.env' \
    --exclude='.git' \
    --exclude='__pycache__' \
    --exclude='*.pyc' \
    --exclude='.pytest_cache' \
    --exclude='.venv' \
    --exclude='data' \
    --exclude='staging' \
    --exclude='secrets' \
    --exclude='thumbs' \
    --exclude='*.db' \
    --exclude='*.db-wal' \
    --exclude='*.db-shm' \
    --exclude='client_secrets.json' \
    --exclude='token.json' \
    -czf - . | ssh "${PI_HOST}" "tar -xzf - -C '${REMOTE_PROJECT_DIR}'"
fi

echo "==> Ensuring .env exists on ${PI_HOST}..."
ssh "${PI_HOST}" "set -e
cd '${REMOTE_PROJECT_DIR}'
if [ ! -f .env ]; then
  cp .env.example .env
  TOKEN=\$(openssl rand -hex 32)
  sed -i \"s|^ADMIN_TOKEN=.*|ADMIN_TOKEN=\${TOKEN}|\" .env
  chmod 600 .env
  echo 'Created .env from .env.example with a generated ADMIN_TOKEN.'
fi"

echo "==> Building and starting Docker Compose stack on ${PI_HOST}..."
ssh "${PI_HOST}" "cd '${REMOTE_PROJECT_DIR}' && docker compose up -d --build"

echo "==> Waiting for http://127.0.0.1:8790/health..."
ssh "${PI_HOST}" "set -e
for i in \$(seq 1 20); do
  if curl -sf http://127.0.0.1:8790/health; then
    echo ''
    exit 0
  fi
  sleep 2
done
echo 'Health check failed after 40s' >&2
docker compose -f '${REMOTE_PROJECT_DIR}/compose.yml' logs --tail=50
exit 1"

echo "==> Deployment complete. Stack status:"
ssh "${PI_HOST}" "cd '${REMOTE_PROJECT_DIR}' && docker compose ps"
