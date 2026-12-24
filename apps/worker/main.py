"""异步 Worker 入口：消费 async_jobs 执行记忆提取、自修改等异步任务。"""
import asyncio
import logging
import os
import signal
from uuid import UUID

from adapters.llm.factory import build_chat_provider, build_embedding_provider
from adapters.storage.memory_repo import PostgresAsyncJobQueue, SQLAlchemyMemoryRepo
from adapters.storage.selfedit_repo import SQLAlchemySelfEditRepo
from core.memory.extractor import MemoryExtractor
from core.selfedit.editor import SelfEditService
from infrastructure.config.models_config import load_models_config
from infrastructure.config.settings import get_settings
from infrastructure.database.session import async_session_factory
from infrastructure.observability.logging import configure_logging

logger = logging.getLogger(__name__)
_shutdown = asyncio.Event()


async def process_one_job() -> bool:
    async with async_session_factory() as session:
        queue = PostgresAsyncJobQueue(session)
        job = await queue.claim_next()
        if job is None:
            return False

        job_id = job["job_id"]
        job_type = job["job_type"]
        payload = job["payload"]
        try:
            if job_type == "extract_memory":
                settings = get_settings()
                models_cfg = load_models_config()
                llm = build_chat_provider(models_cfg, api_key=settings.llm_api_key)
                emb = build_embedding_provider(
                    models_cfg,
                    api_key=settings.embedding_api_key or settings.llm_api_key,
                )
                repo = SQLAlchemyMemoryRepo(session)
                extractor = MemoryExtractor(llm=llm, repo=repo, embedding_provider=emb)
                res = await extractor.extract_from_turn(
                    user_id=UUID(payload["user_id"]),
                    conversation_id=UUID(payload["conversation_id"]),
                    user_message_id=UUID(payload["user_message_id"]),
                    user_content=payload["user_content"],
                    assistant_content=payload.get("assistant_content", ""),
                )
                logger.info(
                    "job=%s extract_memory done memories=%d episodes=%d profiles=%d dup=%d",
                    job_id,
                    len(res.created_memories),
                    len(res.created_episodes),
                    len(res.updated_profiles),
                    res.skipped_duplicates,
                )
            elif job_type == "selfedit_propose":
                settings = get_settings()
                models_cfg = load_models_config()
                llm = build_chat_provider(models_cfg, api_key=settings.llm_api_key)
                workspace = os.getenv("SELFEDIT_WORKSPACE", "/workspace")
                service = SelfEditService(llm=llm, workspace_root=workspace)
                outcome = await service.propose(payload["request"])
                await SQLAlchemySelfEditRepo(session).update_job(
                    UUID(payload["selfedit_job_id"]),
                    status=outcome.status,
                    branch=outcome.branch,
                    summary=outcome.summary,
                    changed_files=outcome.changed_files,
                    test_log=outcome.test_log,
                    error=outcome.error,
                )
                logger.info(
                    "job=%s selfedit done status=%s branch=%s",
                    job_id,
                    outcome.status,
                    outcome.branch,
                )
            await queue.complete(job_id)
        except Exception as exc:
            logger.error("job=%s type=%s failed err=%s", job_id, job_type, type(exc).__name__)
            await queue.fail(job_id, f"{type(exc).__name__}: {exc}")
        return True


async def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    logger.info("worker started service=%s env=%s", settings.app_name, settings.environment)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _shutdown.set)
        except NotImplementedError:
            pass

    while not _shutdown.is_set():
        try:
            handled = await process_one_job()
        except Exception as exc:
            logger.warning("worker poll error type=%s", type(exc).__name__)
            handled = False
        if not handled:
            try:
                await asyncio.wait_for(_shutdown.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass
    logger.info("worker stopped cleanly")


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
