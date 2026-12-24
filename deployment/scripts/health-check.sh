#!/usr/bin/env bash
# 完整性与健康检查脚本（Phase 5）
set -euo pipefail
cd "$(dirname "$0")/../.."
SUDO=""
if ! docker info >/dev/null 2>&1; then SUDO="sudo"; fi

echo "== containers =="
$SUDO docker compose ps
echo "== /health =="
curl -fsS http://127.0.0.1:8000/health; echo
echo "== /ready =="
curl -fsS http://127.0.0.1:8000/ready; echo
echo "== schema & core table counts =="
$SUDO docker compose exec -T agent-api alembic current
$SUDO docker compose exec -T postgres psql -U agent -d personal_agent -tAc "
SELECT 'conversations=' || (SELECT count(*) FROM conversations)
    || ' messages=' || (SELECT count(*) FROM messages)
    || ' memories=' || (SELECT count(*) FROM memories WHERE status <> 'deleted')
    || ' beliefs=' || (SELECT count(*) FROM beliefs)
    || ' evolutions=' || (SELECT count(*) FROM cognitive_evolutions);
"
echo "health-check OK"
