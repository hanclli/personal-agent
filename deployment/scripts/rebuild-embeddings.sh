#!/usr/bin/env bash
# 更换 Embedding 模型后，为所有非 deleted 记忆重建向量索引。
set -euo pipefail
cd "$(dirname "$0")/../.."
SUDO=""
if ! docker info >/dev/null 2>&1; then SUDO="sudo"; fi

$SUDO docker compose exec -T agent-api python - << 'PYEOF'
import asyncio
from sqlalchemy import text
from adapters.llm.factory import build_embedding_provider
from adapters.storage.memory_repo import SQLAlchemyMemoryRepo
from infrastructure.config.models_config import load_models_config
from infrastructure.config.settings import get_settings
from infrastructure.database.session import async_session_factory

async def main():
    cfg = load_models_config()
    settings = get_settings()
    emb = build_embedding_provider(cfg, api_key=settings.embedding_api_key or settings.llm_api_key)
    if emb is None:
        raise RuntimeError("No active embedding model configured in config/models.yaml")
    async with async_session_factory() as session:
        repo = SQLAlchemyMemoryRepo(session)
        rows = (await session.execute(text("SELECT memory_id, user_id, content FROM memories WHERE status <> 'deleted'"))).fetchall()
        for r in rows:
            vecs = await emb.embed([r.content])
            if vecs:
                await repo.save_embedding(r.memory_id, r.user_id, emb.model_name, vecs[0])
        print(f"REBUILD_EMBEDDINGS_OK model={emb.model_name} count={len(rows)}")

asyncio.run(main())
PYEOF
