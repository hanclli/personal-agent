#!/usr/bin/env bash
# 加密备份恢复脚本（Phase 5）：
# 1) 解密并解压；2) 强制校验 SHA256SUMS（损坏立即中止）；
# 3) pg_restore 恢复数据库；4) alembic upgrade head；5) 健康检查。
set -euo pipefail
cd "$(dirname "$0")/../.."

if [ $# -lt 1 ]; then
  echo "Usage: $0 <backup.tar.gz.enc>" >&2
  exit 1
fi
BACKUP_FILE="$1"
if [ ! -f "$BACKUP_FILE" ]; then
  echo "ERROR: backup file not found: $BACKUP_FILE" >&2
  exit 1
fi

SUDO=""
if ! docker info >/dev/null 2>&1; then SUDO="sudo"; fi

if [ -f config/.env ]; then
  set -a
  source config/.env
  set +a
fi

if [ -z "${BACKUP_ENCRYPTION_PASSPHRASE:-}" ]; then
  echo "ERROR: BACKUP_ENCRYPTION_PASSPHRASE must be set in env or config/.env" >&2
  exit 1
fi

WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT

echo "[1/5] Decrypting and extracting backup..."
if ! openssl enc -d -aes-256-cbc -pbkdf2 -pass env:BACKUP_ENCRYPTION_PASSPHRASE -in "$BACKUP_FILE" | tar -xzf - -C "$WORKDIR"; then
  echo "ERROR: Backup decryption or extraction failed (corrupted file or wrong passphrase)" >&2
  exit 2
fi

echo "[2/5] Verifying SHA256SUMS integrity..."
if [ ! -f "$WORKDIR/SHA256SUMS" ] || ! (cd "$WORKDIR" && sha256sum -c SHA256SUMS >/dev/null); then
  echo "ERROR: SHA256 integrity check failed!" >&2
  exit 3
fi

echo "[3/5] Restoring config..."
mkdir -p config
cp "$WORKDIR/config/models.yaml" config/models.yaml
if [ ! -f config/.env ]; then
  cp "$WORKDIR/config/.env" config/.env
  chmod 600 config/.env
fi
set -a
source config/.env
set +a

echo "[4/5] Restoring PostgreSQL database..."
$SUDO docker compose up -d postgres
sleep 3
$SUDO docker compose exec -T postgres pg_restore -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" --clean --if-exists --no-owner < "$WORKDIR/db.dump"

echo "[5/5] Starting services, running migrations & health-check..."
$SUDO docker compose up -d agent-api agent-worker
sleep 4
$SUDO docker compose exec -T agent-api alembic upgrade head
./deployment/scripts/health-check.sh
echo "RESTORE_OK"
