# Personal Agent 分阶段开发计划

遵循**小步迭代、最小可运行优先、每阶段先设计后实现、每模块必有单测**的推进原则，共分为 6 个阶段。

---

## Phase 1：项目骨架与基础设施

- **目标**：搭建可运行的模块化单体骨架，跑通 FastAPI + PostgreSQL (`pgvector`) + Docker Compose。
- **前置环境准备（远端 CVM）**：
  - 安装 `docker-compose-plugin`（使 `docker compose` 可用）。
  - 将 `hanclli` 加入 `docker` 用户组（或明确使用 `sudo docker compose`）。
- **主要交付物**：
  - `pyproject.toml`（Python 3.11、FastAPI、SQLAlchemy 2.x async、Alembic、pgvector、pydantic-settings、pytest）。
  - `infrastructure/config/`、`infrastructure/database/`、`infrastructure/migrations/`、`infrastructure/observability/`。
  - `apps/api/main.py`（含 `/health`、`/ready`、Bearer Token 鉴权中间件、日志脱敏）。
  - `apps/worker/main.py`（基础异步任务轮询骨架）。
  - `Dockerfile`、`docker-compose.yml`、`.env.example`、`config/models.example.yaml`。
  - 单元测试：配置加载、鉴权中间件、健康检查接口。
- **验收标准**：`docker compose up -d` 启动全部 3 个容器，`/health` 与 `/ready` 返回正常，`pytest` 全部通过。

---

## Phase 2：基础对话能力与模型适配层

- **目标**：实现模型无关的对话能力与完整聊天记录持久化。
- **主要交付物**：
  - `core/ports/llm.py`（`ChatModelProvider`、`EmbeddingProvider` 抽象）。
  - `adapters/llm/`（OpenAI 兼容适配器，覆盖 OpenAI / Ollama / vLLM；含超时、重试、降级封装）。
  - `adapters/storage/`（`Conversation`、`Message` 仓储与 Alembic 迁移）。
  - `core/agent/`（基础多轮对话编排）。
  - `apps/api/routes/chat.py`（创建会话、发送消息、查询历史对话）。
  - 单元测试：Mock Provider 测试超时/重试/降级、配置切换测试、对话持久化集成测试。
- **验收标准**：通过 API 完成多轮对话，聊天记录完整落库；切换 `models.yaml` 中的模型配置后无需改代码即可正常对话且历史记录不丢失。

---

## Phase 3：个人记忆系统（核心阶段）

- **目标**：落地核心记忆模型、异步提取、混合检索、事实与推测分离、用户纠正与删除。
- **主要交付物**：
  - `core/domain/`：`Memory`、`Episode`、`UserProfileItem`、`MemoryProposal`。
  - `adapters/embedding/`：OpenAI 兼容 Embedding 与可选本地轻量 BGE 适配器。
  - `core/memory/`：异步记忆提取器、去重/更新策略、提案落库与审计日志。
  - `core/retrieval/`：PostgreSQL 全文/`pg_trgm` + `pgvector` 混合检索与多维重排。
  - `core/profile/`：用户画像聚合与来源追溯。
  - `core/context/`：上下文组装器（按优先级裁剪、显式区分事实/历史观点/AI 推测）。
  - `apps/api/routes/memory.py` & `profile.py`：记忆查询、确认、修改、删除、导出接口。
  - 单元测试 + **固定历史对话回归测试集 v1**。
- **验收标准**：多轮对话后能异步提取并记住用户经历与偏好；后续提问能准确召回历史经历并在回答中明确区分事实与推测；支持用户纠正与删除记忆（联动删向量）。

---

## Phase 4：认知演进与记忆整理

- **目标**：追踪用户跨时间的观点变化，实现幂等定时记忆整理与冲突确认闭环。
- **主要交付物**：
  - `core/domain/`：`Belief`、`CognitiveEvolution`、`Relationship`。
  - `core/evolution/`：观点提取、冲突检测、旧观点 `superseded`（保留 `valid_from`/`valid_until`）、演进记录生成。
  - `core/memory/consolidator.py`：幂等 Memory Consolidation（汇总近期对话、更新画像、检测冲突、记录 `consolidation_runs`）。
  - 用户确认工作流 API（查看待确认提案、批准/拒绝/修正）。
  - 单元测试 + **认知演进回归测试集 v2**（验证：旧观点不被覆盖、短期情绪不误入长期画像、重复整理幂等）。
- **验收标准**：针对同一主题在不同时间表达相反或更深入的观点时，系统能保留历史观点、生成 `CognitiveEvolution` 并在回答中准确引用时间线变化。

---

## Phase 5：迁移、版本化交付与运维加固

- **目标**：实现生产级可备份、可校验、可跨 CVM 恢复的交付闭环。
- **主要交付物**：
  - `deployment/scripts/backup.sh`（加密备份 + `SHA256SUMS` + `manifest.json`）。
  - `deployment/scripts/restore.sh`（解密 + 完整性校验 + `pg_restore` + Alembic 迁移）。
  - `deployment/scripts/health-check.sh`、`deployment/scripts/rebuild-embeddings.sh`。
  - 部署与运维演练文档更新（`README.md`、`docs/deployment.md`）。
  - 迁移验证测试：容器重建数据保留测试、损坏备份识别测试、Embedding 模型更换重建索引测试、跨环境模拟恢复测试。
- **验收标准**：在全新目录/环境（或新 CVM）仅凭发布产物与加密备份文件执行 `restore.sh` + `health-check.sh` 即可完整恢复所有对话、记忆、观点与画像。

---

## Phase 6：高级能力（不阻塞前五阶段交付）

- 认知关系图谱可视化与多跳检索。
- 主动发现长期认知/行为模式并生成阶段复盘。
- 受控外部工具系统（`adapters/tools/`，带权限与审计）。
- 独立 `trainer/` 模块与 GPU Docker 镜像（历史对话批量分析、记忆质量评估、高质量 SFT/DPO 数据集生成、LoRA 微调与多模型评测）。

---

## 测试体系总览

| 测试维度 | 覆盖重点 | 引入阶段 |
|---|---|---|
| **记忆准确性** | 历史经历召回、时间观点区分、重复识别、事实与推测分离、防编造 | Phase 3 |
| **记忆演进** | 新旧观点演进与历史保留、认知变化识别、临时情绪防污染画像、整理幂等 | Phase 4 |
| **模型兼容** | 切换 Chat 模型正常运行与记忆无损、切换 Embedding 模型重建索引 | Phase 2 & 3 |
| **部署迁移** | 容器重建留存、新 CVM 恢复、Schema Migration、损坏备份识别 | Phase 1 & 5 |
| **回归测试** | `tests/regression/` 固定历史对话集，每次修改提取/检索/上下文必跑 | Phase 3 起持续扩充 |
