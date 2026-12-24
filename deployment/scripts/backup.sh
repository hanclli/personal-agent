#!/usr/bin/env bash
# 加密全量备份脚本（Phase 5）：
# 1) pg_dump -Fc 导出数据库；2) 收集配置与 manifest.json；
# 3) 生成 SHA256SUMS；4) AES-256-CBC + PBKDF2 加密输出 .tar.gz.enc。
set -euo pipefail
cd "$(dirname "$0")/../.."

SUDO=""
if ! docker info >/dev/null 2>&1; then SUDO="sudo"; fi

if [ ! -f config/.env ]; then
  echo "ERROR: config/.env not found" >&2
  exit 1
fi

set -a
source config/.env
set +a

if [ -z "${BACKUP_ENCRYPTION_PASSPHRASE:-}" ]; then
  echo "ERROR: BACKUP_ENCRYPTION_PASSPHRASE is empty in config/.env" >&2
  exit 1
fi

TS="$(date -u +%Y%m%dT%H%M%SZ)"
WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT

echo "[1/4] Dumping PostgreSQL database..."
$SUDO docker compose exec -T postgres pg_dump -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" -Fc > "$WORKDIR/db.dump"

echo "[2/4] Collecting config and generating manifest.json..."
mkdir -p "$WORKDIR/config"
cp config/models.yaml "$WORKDIR/config/models.yaml"
cp config/.env "$WORKDIR/config/.env"

SCHEMA_VER="$($SUDO docker compose exec -T agent-api alembic current 2>/dev/null | grep -Eo '^[0-9a-z_]+' | head -n 1 || echo unknown)"
cat > "$WORKDIR/manifest.json" <<JSON
{
  "agent_version": "v0.5.0",
  "docker_image_tag": "personal-agent:v0.1.0",
  "schema_version": "${SCHEMA_VER}",
  "memory_format_version": "1",
  "config_schema_version": "1",
  "created_at": "${TS}"
}
JSON

echo "[3/4] Generating SHA256SUMS..."
(cd "$WORKDIR" && sha256sum db.dump manifest.json config/models.yaml config/.env > SHA256SUMS)

mkdir -p backups
OUT="backups/personal-agent-backup-${TS}.tar.gz.enc"
echo "[4/4] Archiving and encrypting -> ${OUT}"
tar -czf - -C "$WORKDIR" . | openssl enc -aes-256-cbc -pbkdf2 -salt -pass env:BACKUP_ENCRYPTION_PASSPHRASE -out "$OUT"
chmod 600 "$OUT"
echo "BACKUP_OK:${OUT}"
