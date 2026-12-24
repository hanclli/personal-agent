# Personal Agent 系统架构设计

## 1. 项目目标分析

本项目旨在构建一个可独立部署、长期演进的 **Personal Agent Runtime**。与无状态的聊天机器人不同，该系统的核心价值在于：

1. **长期记忆持久化**：持续记录用户的经历（Episode）、偏好、目标与认知，不随会话结束或模型切换丢失。
2. **认知演进追踪**：识别并保留用户在不同时间点对同一主题的观点变化（Belief -> CognitiveEvolution），不直接覆盖历史。
3. **事实与推测分离**：严格区分用户明确陈述的事实、主观判断与 AI 推导的假设，防止将推测固化为事实。
4. **模型无关（Model-Agnostic）**：通过统一 Adapter 对接 OpenAI 兼容 API、Ollama、vLLM 等服务，支持配置化切换。
5. **轻量化可迁移部署**：普通无 GPU 的 CVM 通过 Docker Compose 即可运行核心 Agent；数据与应用完全解耦，支持加密备份与跨 CVM 一键恢复。
6. **运行与训练解耦**：核心运行时不依赖 GPU；批量分析与 LoRA 微调作为可选外部模块独立演进。

---

## 2. 核心架构原则

| 原则 | 约束与落地方式 |
|---|---|
| **Agent 与 LLM 解耦** | 业务层只依赖 `ChatModelProvider` / `EmbeddingProvider` 抽象接口；禁止在 `core/` 中引入任何厂商 SDK；模型名称、Base URL、API Key 全部外置。 |
| **记忆与模型参数解耦** | 所有对话、经历、记忆、观点、画像均持久化在 PostgreSQL 中；更换聊天模型或 Embedding 模型不丢失任何记忆数据。 |
| **运行环境与训练环境解耦** | `agent-api` 与 `agent-worker` 在普通 CPU CVM 运行；`trainer/` 独立目录与镜像，不作为主流程依赖。 |
| **数据与应用解耦** | 数据库数据、配置文件、备份文件全部挂载在宿主机持久化目录，镜像升级与容器重建零数据损失。 |
| **事实与推测分离** | 所有记忆强制携带 `source_type`、`confidence`、`status` 与来源引用；AI 推测必须标注 `inference` 并按规则待用户确认后才可升级。 |

---

## 3. 系统总体架构图

```text
                         +-----------------------------------+
                         |      Client (Web / CLI / API)     |
                         +-----------------+-----------------+
                                           | HTTPS / Bearer Token
                                           v
+---------------------------------------------------------------------------------+
|                         Personal Agent Runtime (CPU CVM)                        |
|                                                                                 |
|  +----------------------------------+     +----------------------------------+  |
|  |         apps/api (FastAPI)       |     |       apps/worker (Async)        |  |
|  |  - Auth / RateLimit / Audit      |     |  - 异步记忆提取 (Extraction)      |  |
|  |  - Chat / Memory / Profile API   |     |  - 向量生成与重建 (Embedding)     |  |
|  |  - Export / Backup Status API    |     |  - 定时记忆整理 (Consolidation)   |  |
|  +----------------+-----------------+     +----------------+-----------------+  |
|                   |                                        |                    |
|                   v                                        v                    |
|  +---------------------------------------------------------------------------+  |
|  |                        core/ (领域与编排核心层)                             |  |
|  |                                                                           |  |
|  |  +-------------+  +--------------+  +---------------+  +---------------+  |  |
|  |  | core/agent  |  | core/context |  | core/retrieval|  |  core/memory  |  |  |
|  |  | 意图/编排引擎 |->| 上下文组装    |<-| 混合检索与重排 |<-| 记忆生命周期   |  |  |
|  |  +------+------+  +--------------+  +---------------+  +-------+-------+  |  |
|  |         |                                                      |          |  |
|  |         |         +--------------+  +---------------+          |          |  |
|  |         +-------->| core/profile |  | core/evolution|<---------+          |  |
|  |                   | 用户画像维护  |  | 观点与认知演进 |                     |  |
|  |                   +--------------+  +---------------+                     |  |
|  +------------------------------------+--------------------------------------+  |
|                                       | 依赖倒置（仅依赖 Protocol / ABC）        |
|                                       v                                         |
|  +---------------------------------------------------------------------------+  |
|  |                        adapters/ (外部适配层)                              |  |
|  |  +----------------+  +------------------+  +-------------+  +----------+  |  |
|  |  | adapters/llm   |  | adapters/        |  | adapters/   |  | adapters/|  |  |
|  |  | OpenAI/Ollama/ |  | embedding        |  | storage     |  | tools    |  |  |
|  |  | vLLM Adapter   |  | API / Local BGE  |  | PG Repos    |  | 受控工具  |  |  |
|  |  +-------+--------+  +--------+---------+  +------+------+  +----------+  |  |
|  +----------|--------------------|-------------------|-----------------------+  |
|             |                    |                   |                          |
+-------------|--------------------|-------------------|--------------------------+
              |                    |                   |
              v                    v                   v
    +-------------------+  +---------------+  +--------------------------------+
    | External / Local  |  | Embedding Svc |  | PostgreSQL 16 + pgvector       |
    | LLM Service       |  | (OpenAI兼容 / |  | - 对话 / 经历 / 记忆 / 向量     |
    | (OpenAI/vLLM/     |  |  本地轻量BGE) |  | - 观点 / 认知演进 / 画像 / 审计 |
    |  Ollama)          |  +---------------+  | - 异步任务队列表 (SKIP LOCKED) |
    +-------------------+                     +--------------------------------+
                                                       ^
                                                       | 只读导出 / 离线同步
                                              +--------------------------------+
                                              | trainer/ (可选 GPU CVM 独立运行) |
                                              | 批量分析 / 数据集构建 / LoRA微调 |
                                              +--------------------------------+
```

---

## 4. 目录结构与模块划分

采用**模块化单体优先**架构，初期不拆微服务，保持清晰边界：

```text
personal-agent/
├── apps/
│   ├── api/                 # FastAPI 入口、路由、鉴权中间件、Schema 校验
│   └── worker/              # 异步任务消费进程（记忆提取、向量化、定时整理）
├── core/
│   ├── domain/              # 纯领域模型与值对象（无框架/数据库依赖）
│   ├── ports/               # 抽象接口定义（LLM、Embedding、Repository）
│   ├── agent/               # 对话主流程编排（Intent -> Retrieval -> Context -> LLM）
│   ├── memory/              # 记忆提取、去重、冲突检测、更新提案与生命周期管理
│   ├── retrieval/           # 混合检索（全文 + pgvector + 时间/重要度/类型重排）
│   ├── profile/             # 用户画像生成、增量更新与来源追溯
│   ├── evolution/           # Belief 管理与 CognitiveEvolution 演进识别
│   └── context/             # Prompt 上下文组装（事实/推测标注、时间保留、Token 预算）
├── adapters/
│   ├── llm/                 # OpenAI 兼容、Ollama、vLLM 聊天适配器（含重试/降级）
│   ├── embedding/           # OpenAI 兼容 Embedding、本地 BGE 适配器
│   ├── storage/             # SQLAlchemy 异步仓储实现
│   └── tools/               # 外部工具受控适配（Phase 6 扩展）
├── infrastructure/
│   ├── config/              # 配置加载与校验（pydantic-settings + YAML）
│   ├── database/            # 连接池、Session 管理、pgvector 注册
│   ├── migrations/          # Alembic 数据库迁移脚本
│   └── observability/       # 结构化日志（脱敏）、健康检查、指标
├── trainer/                 # 可选训练模块（独立 Dockerfile，不参与主运行时构建）
├── config/                  # 外置配置模板（models.example.yaml, .env.example）
├── tests/
│   ├── unit/                # 模块单元测试
│   ├── integration/         # 数据库与 API 集成测试
│   └── regression/          # 固定历史对话回归测试集
├── deployment/
│   ├── docker/              # Dockerfile 与 compose 配置
│   └── scripts/             # backup.sh, restore.sh, health-check.sh, rebuild-embeddings.sh
├── docs/                    # 架构、领域、数据库、部署与路线图文档
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
└── README.md
```

---

## 5. 模块依赖关系

严格遵循**单向依赖与依赖倒置**原则：

```text
apps/api, apps/worker
        │
        ▼
core/agent, core/memory, core/retrieval, core/profile, core/evolution, core/context
        │
        ▼
core/domain, core/ports   ◄─────────── adapters/llm, adapters/embedding, adapters/storage
                                                   │
                                                   ▼
                                         infrastructure/*
```

依赖规则：
1. `core/domain` 与 `core/ports` 零外部框架依赖（仅标准库 / Pydantic 基础类型）。
2. `core/*` 业务编排层只依赖 `core/domain` 与 `core/ports`，**严禁**直接 import `adapters/*` 或 `sqlalchemy` / `openai`。
3. `adapters/*` 实现 `core/ports` 定义的接口，负责与 PostgreSQL、LLM API、Embedding 服务交互。
4. `apps/api` 与 `apps/worker` 作为组合根（Composition Root），负责装配配置、数据库连接与具体 Adapter，注入给 `core/*`。

---

## 6. 核心执行链路

### 6.1 在线对话执行链路（低延迟）

1. **鉴权与会话定位**：`apps/api` 校验 Bearer Token / API Key，定位或创建 `conversation_id`。
2. **保存用户输入**：立即持久化原始 `user` 消息到 `messages` 表，保证零丢失。
3. **意图分析（Intent Analysis）**：识别本次问题类型（事实回忆、观点探讨、情绪倾诉、偏好询问、记忆纠正/删除）。
4. **混合记忆检索（Memory Retrieval）**：并行执行 PostgreSQL 全文检索 + `pgvector` 向量检索，按语义、时间衰减、重要度、类型、主题综合排序。
5. **上下文组装（User Context Builder）**：
   - 优先级：当前会话最近消息 > 直接相关历史经历（Episode） > 当前有效观点（Belief）与历史观点（附时间） > 长期画像偏好（UserProfile）。
   - 显式分区标注：`[已确认事实]`、`[历史观点 - YYYY-MM]`、`[AI 推测 - 待验证]`。
   - 严格控制 Token 预算，绝不无差别注入全部记忆。
6. **模型推理（Model Adapter）**：调用 `ChatModelProvider.chat()`，带超时、重试与备用模型降级。
7. **响应返回与持久化**：持久化 `assistant` 消息并返回给用户。
8. **投递异步任务**：向数据库任务队列表写入一条 `extract_memory` 任务，不阻塞当前响应。

### 6.2 异步记忆提取与整理链路

1. **即时异步提取（Worker 消费 `extract_memory`）**：
   - 过滤无信息量寒暄，提取候选 `Memory` / `Episode` / `Belief`。
   - 检索相似历史记忆，判断：新增 / 合并重复 / 修正 / 标记过时 / 标记争议 / 识别认知演进。
   - 高置信度且为用户明确陈述的事实自动落库并记录审计；低置信度、涉及人格特征推断或与现有记忆冲突的条目生成 `MemoryProposal`，等待用户确认。
2. **定时记忆整理（Worker 定时任务 Consolidation）**：
   - 按时间窗口幂等汇总近期对话，提炼跨轮次的 `Episode` 与阶段性 `UserProfile` 更新，检查未解决的记忆冲突。

---

## 7. 安全与隐私设计

1. **访问控制**：所有 API（除 `/health`）强制校验认证凭证；凭证与 LLM API Key 仅通过环境变量注入，不入库、不进 Git。
2. **网络隔离**：PostgreSQL 仅在 Docker 内网通信，不映射公网端口；生产环境前置 Nginx/Caddy 启用 HTTPS。
3. **日志脱敏**：默认不打印用户消息原文与完整记忆内容，仅记录 `request_id`、`conversation_id`、耗时与状态码。
4. **防指令注入**：记忆提取结果视为纯数据（Untrusted Data），在组装 Prompt 时通过明确分隔符隔离，禁止直接作为系统指令或工具调用执行。
5. **数据主权**：提供 API 支持用户导出全部个人记忆、删除指定记忆（联动删除向量与画像引用）以及加密备份恢复。
6. **外部模型边界**：当使用外部 LLM API 时，在配置和日志中明确标识外发字段，支持未来通过切换本地 Ollama/vLLM 实现完全离线运行。
