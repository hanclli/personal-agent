#!/usr/bin/env bash
# 部署自修改分支：检出分支 -> 重建 api/worker -> 健康检查；失败自动回滚到上一分支。
# 用法: ./deployment/scripts/selfedit-deploy.sh <branch>
set -euo pipefail
cd "$(dirname "$0")/../.."

BRANCH="${1:-}"
if ! echo "$BRANCH" | grep -Eq "^selfedit/[0-9]{14}-[a-z0-9-]+$"; then
  echo "ERROR: invalid branch name: $BRANCH" >&2
  exit 1
fi

SUDO=""
if ! docker info >/dev/null 2>&1; then SUDO="sudo"; fi

PREV_BRANCH="$(git branch --show-current)"
echo "Deploying branch $BRANCH (previous: $PREV_BRANCH)"
git checkout "$BRANCH"

rollback() {
  echo "DEPLOY FAILED, rolling back to $PREV_BRANCH" >&2
  git checkout "$PREV_BRANCH" || true
  $SUDO docker compose up -d --build agent-api agent-worker || true
}

if ! $SUDO docker compose up -d --build agent-api agent-worker; then
  rollback; exit 2
fi
sleep 6
if ! curl -fsS http://127.0.0.1:8000/health >/dev/null || ! curl -fsS http://127.0.0.1:8000/ready >/dev/null; then
  rollback; exit 3
fi
echo "DEPLOY_OK branch=$BRANCH"
echo "Hint: if satisfied, merge with: git checkout main && git merge $BRANCH"
