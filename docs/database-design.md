# Personal Agent 数据库设计

## 1. 数据库选型与扩展

- **数据库引擎**：PostgreSQL 16（官方镜像 `pgvector/pgvector:pg16`）
- **核心扩展**：
  - `pgvector`：存储记忆与经历向量，支持余弦相似度检索。
  - `pg_trgm`：支持中文/专有名词的模糊与子串匹配（配合 `tsvector` 弥补纯分词对中文短词的不足）。
- **迁移工具**：Alembic（每次发布明确对应 Schema Version，应用启动前或迁移脚本显式执行升级）。
- **异步任务队列**：初期直接使用 PostgreSQL `async_jobs` 表 + `SELECT ... FOR UPDATE SKIP LOCKED` 实现可靠异步队列，避免初期强依赖 Redis；后续高并发再按需切换。

---

## 2. 核心表关系（ER 概览）

```text
users (1) ──< conversations (N) ──< messages (N)
  │                                     │
  ├──< episodes (N)                     │ (source_message_ids)
  ├──< memories (N) ──< memory_embeddings (N, 按 embedding_model 隔离)
  │       │
  │       ├──< memory_audit_logs (N)
  │       └──< memory_proposals (N)
  ├──< user_profile_items (N)
  ├──< beliefs (N) ──< cognitive_evolutions (N, previous_belief_id / current_belief_id)
  ├──< relationships (N)
  ├──< consolidation_runs (N)
  └──< async_jobs (N)
```

---

## 3. 核心表 Schema 设计（DDL 草案）

> 说明：所有时间戳统一使用 `TIMESTAMPTZ`（UTC 存储）；主键统一使用 `UUID`（便于跨环境迁移合并与防自增 ID 冲突）。

### 3.1 `users`（用户表）

初期以个人单用户为主，仍保留 `user_id` 实现干净的数据隔离。

```sql
CREATE TABLE users (
    user_id      UUID PRIMARY KEY,
    username     VARCHAR(64) NOT NULL UNIQUE,
    display_name VARCHAR(128) NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

### 3.2 `conversations` & `messages`（原始对话表）

```sql
CREATE TABLE conversations (
    conversation_id UUID PRIMARY KEY,
    user_id         UUID NOT NULL REFERENCES users(user_id),
    title           VARCHAR(256) NOT NULL DEFAULT '',
    metadata        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_conversations_user_updated ON conversations(user_id, updated_at DESC);

CREATE TABLE messages (
    message_id      UUID PRIMARY KEY,
    conversation_id UUID NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
    user_id         UUID NOT NULL REFERENCES users(user_id),
    role            VARCHAR(16) NOT NULL CHECK (role IN ('system', 'user', 'assistant', 'tool')),
    content         TEXT NOT NULL,
    metadata        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_messages_conv_time ON messages(conversation_id, created_at ASC);
CREATE INDEX idx_messages_user_time ON messages(user_id, created_at DESC);
```

### 3.3 `episodes`（经历记忆表）

```sql
CREATE TABLE episodes (
    episode_id         UUID PRIMARY KEY,
    user_id            UUID NOT NULL REFERENCES users(user_id),
    title              VARCHAR(256) NOT NULL,
    description        TEXT NOT NULL,
    event_time         TIMESTAMPTZ NULL,
    event_time_text    VARCHAR(64) NOT NULL DEFAULT '', -- 如 "2024年夏天" 保留模糊时间表达
    topic              VARCHAR(128) NOT NULL DEFAULT '',
    participants       JSONB NOT NULL DEFAULT '[]'::jsonb,
    source_message_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    confidence         REAL NOT NULL DEFAULT 0.8 CHECK (confidence >= 0 AND confidence <= 1),
    status             VARCHAR(32) NOT NULL DEFAULT 'active'
                       CHECK (status IN ('active', 'pending_confirmation', 'archived', 'deleted')),
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_episodes_user_event_time ON episodes(user_id, event_time DESC NULLS LAST);
CREATE INDEX idx_episodes_user_topic ON episodes(user_id, topic);
```

### 3.4 `memories`（通用记忆表）

```sql
CREATE TABLE memories (
    memory_id        UUID PRIMARY KEY,
    user_id          UUID NOT NULL REFERENCES users(user_id),
    memory_type      VARCHAR(32) NOT NULL
                     CHECK (memory_type IN (
                         'episodic', 'semantic', 'preference',
                         'intent', 'observation', 'inference', 'procedural'
                     )),
    topic            VARCHAR(128) NOT NULL DEFAULT '',
    content          TEXT NOT NULL,
    source_type      VARCHAR(32) NOT NULL
                     CHECK (source_type IN (
                         'user_fact', 'user_subjective', 'ai_inference', 'user_confirmed'
                     )),
    source_reference JSONB NOT NULL DEFAULT '{}'::jsonb,
    confidence       REAL NOT NULL DEFAULT 0.8 CHECK (confidence >= 0 AND confidence <= 1),
    importance       REAL NOT NULL DEFAULT 0.5 CHECK (importance >= 0 AND importance <= 1),
    valid_from       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    valid_until      TIMESTAMPTZ NULL,
    status           VARCHAR(32) NOT NULL DEFAULT 'active'
                     CHECK (status IN (
                         'active', 'pending_confirmation', 'superseded', 'disputed', 'deleted'
                     )),
    superseded_by    UUID NULL REFERENCES memories(memory_id),
    content_tsv      TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', coalesce(topic, '') || ' ' || content)) STORED,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_inference_source CHECK (
        memory_type <> 'inference' OR source_type = 'ai_inference'
    )
);
CREATE INDEX idx_memories_user_status_type ON memories(user_id, status, memory_type);
CREATE INDEX idx_memories_user_valid_from ON memories(user_id, valid_from DESC);
CREATE INDEX idx_memories_tsv ON memories USING GIN(content_tsv);
CREATE INDEX idx_memories_content_trgm ON memories USING GIN(content gin_trgm_ops);
```

### 3.5 `memory_embeddings`（独立向量索引表）

将向量从 `memories` 表剥离的核心原因：**支持随时更换 Embedding 模型（甚至不同维度）并平滑重建向量索引，而无需锁表或改动原始记忆**。

```sql
CREATE TABLE memory_embeddings (
    embedding_id    UUID PRIMARY KEY,
    memory_id       UUID NOT NULL REFERENCES memories(memory_id) ON DELETE CASCADE,
    user_id         UUID NOT NULL REFERENCES users(user_id),
    embedding_model VARCHAR(128) NOT NULL,
    dimensions      INT NOT NULL,
    embedding       VECTOR NOT NULL, -- 不写死维度，查询时按当前 active model 过滤并可建按维度部分索引
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (memory_id, embedding_model)
);
CREATE INDEX idx_memory_embeddings_user_model ON memory_embeddings(user_id, embedding_model);
```

> **索引策略**：当确定当前启用的 Embedding 模型与维度（如 `bge-m3` 1024 维或 `text-embedding-3-small` 1536 维）时，脚本自动为该 `embedding_model` 创建对应维度的表达式 HNSW 索引：
> `CREATE INDEX idx_mem_emb_hnsw_<hash> ON memory_embeddings USING hnsw ((embedding::vector(1024)) vector_cosine_ops) WHERE embedding_model = 'bge-m3';`

### 3.6 `beliefs` & `cognitive_evolutions`（观点与认知演进表）

```sql
CREATE TABLE beliefs (
    belief_id         UUID PRIMARY KEY,
    user_id           UUID NOT NULL REFERENCES users(user_id),
    topic             VARCHAR(128) NOT NULL,
    statement         TEXT NOT NULL,
    source_type       VARCHAR(32) NOT NULL
                      CHECK (source_type IN ('user_subjective', 'user_confirmed', 'ai_inference')),
    source_memory_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    confidence        REAL NOT NULL DEFAULT 0.7 CHECK (confidence >= 0 AND confidence <= 1),
    valid_from        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    valid_until       TIMESTAMPTZ NULL,
    status            VARCHAR(32) NOT NULL DEFAULT 'active'
                      CHECK (status IN (
                          'active', 'pending_confirmation', 'superseded', 'disputed', 'deleted'
                      )),
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_beliefs_user_topic_time ON beliefs(user_id, topic, valid_from DESC);

CREATE TABLE cognitive_evolutions (
    evolution_id       UUID PRIMARY KEY,
    user_id            UUID NOT NULL REFERENCES users(user_id),
    topic              VARCHAR(128) NOT NULL,
    previous_belief_id UUID NOT NULL REFERENCES beliefs(belief_id),
    current_belief_id  UUID NOT NULL REFERENCES beliefs(belief_id),
    change_reason      TEXT NOT NULL,
    source_memory_ids  JSONB NOT NULL DEFAULT '[]'::jsonb,
    confidence         REAL NOT NULL DEFAULT 0.7 CHECK (confidence >= 0 AND confidence <= 1),
    status             VARCHAR(32) NOT NULL DEFAULT 'pending_confirmation'
                       CHECK (status IN ('active', 'pending_confirmation', 'rejected')),
    occurred_at        TIMESTAMPTZ NOT NULL,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_evolutions_user_topic ON cognitive_evolutions(user_id, topic, occurred_at DESC);
```

### 3.7 `user_profile_items`、`relationships`、`memory_proposals`、`memory_audit_logs`

```sql
CREATE TABLE user_profile_items (
    profile_item_id   UUID PRIMARY KEY,
    user_id           UUID NOT NULL REFERENCES users(user_id),
    category          VARCHAR(32) NOT NULL
                      CHECK (category IN (
                          'basic_info', 'preference', 'learning_style',
                          'thinking_habit', 'long_term_goal', 'current_focus'
                      )),
    item_key          VARCHAR(128) NOT NULL,
    item_value        JSONB NOT NULL,
    source_type       VARCHAR(32) NOT NULL,
    source_memory_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    confidence        REAL NOT NULL DEFAULT 0.8,
    status            VARCHAR(32) NOT NULL DEFAULT 'active',
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_profile_user_cat ON user_profile_items(user_id, category, status);

CREATE TABLE relationships (
    relationship_id   UUID PRIMARY KEY,
    user_id           UUID NOT NULL REFERENCES users(user_id),
    subject_type      VARCHAR(32) NOT NULL,
    subject_id        VARCHAR(128) NOT NULL,
    predicate         VARCHAR(64) NOT NULL,
    object_type       VARCHAR(32) NOT NULL,
    object_id         VARCHAR(128) NOT NULL,
    attributes        JSONB NOT NULL DEFAULT '{}'::jsonb,
    source_memory_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    status            VARCHAR(32) NOT NULL DEFAULT 'active',
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_relationships_user_subj ON relationships(user_id, subject_type, subject_id);
CREATE INDEX idx_relationships_user_obj  ON relationships(user_id, object_type, object_id);

CREATE TABLE memory_proposals (
    proposal_id       UUID PRIMARY KEY,
    user_id           UUID NOT NULL REFERENCES users(user_id),
    action_type       VARCHAR(32) NOT NULL
                      CHECK (action_type IN ('create', 'merge', 'revise', 'supersede', 'mark_disputed')),
    target_entity     VARCHAR(32) NOT NULL, -- memory / episode / belief / profile / evolution
    target_id         UUID NULL,
    proposed_payload  JSONB NOT NULL,
    reason            TEXT NOT NULL DEFAULT '',
    confidence        REAL NOT NULL DEFAULT 0.7,
    status            VARCHAR(32) NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'approved', 'rejected', 'auto_applied')),
    source_message_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at       TIMESTAMPTZ NULL
);
CREATE INDEX idx_proposals_user_status ON memory_proposals(user_id, status, created_at DESC);

CREATE TABLE memory_audit_logs (
    audit_id          UUID PRIMARY KEY,
    user_id           UUID NOT NULL REFERENCES users(user_id),
    entity_type       VARCHAR(32) NOT NULL,
    entity_id         UUID NOT NULL,
    operation         VARCHAR(32) NOT NULL, -- create / merge / revise / supersede / confirm / delete
    actor             VARCHAR(32) NOT NULL, -- user / worker_extractor / worker_consolidator
    before_snapshot   JSONB NULL,
    after_snapshot    JSONB NULL,
    reason            TEXT NOT NULL DEFAULT '',
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_audit_entity ON memory_audit_logs(entity_type, entity_id, created_at DESC);
```

### 3.8 `consolidation_runs` & `async_jobs`（幂等整理与异步队列）

```sql
CREATE TABLE consolidation_runs (
    run_id        UUID PRIMARY KEY,
    user_id       UUID NOT NULL REFERENCES users(user_id),
    window_start  TIMESTAMPTZ NOT NULL,
    window_end    TIMESTAMPTZ NOT NULL,
    input_hash    VARCHAR(64) NOT NULL,
    status        VARCHAR(32) NOT NULL DEFAULT 'running',
    summary       JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at   TIMESTAMPTZ NULL,
    UNIQUE (user_id, window_start, window_end, input_hash)
);

CREATE TABLE async_jobs (
    job_id        UUID PRIMARY KEY,
    job_type      VARCHAR(64) NOT NULL, -- extract_memory / generate_embedding / consolidate / rebuild_embeddings
    payload       JSONB NOT NULL,
    status        VARCHAR(32) NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'running', 'completed', 'failed')),
    attempts      INT NOT NULL DEFAULT 0,
    max_attempts  INT NOT NULL DEFAULT 3,
    run_after     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_error    TEXT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_async_jobs_poll ON async_jobs(status, run_after ASC);
```

---

## 4. 删除与数据一致性

- **记忆删除**：用户请求删除指定 `memory_id` 时：
  1. 将 `memories.status` 标记为 `deleted`（或按硬删除选项彻底清除内容）。
  2. 物理删除 `memory_embeddings` 中对应的向量行，确保不再被召回。
  3. 清理或重算仅依赖该 `memory_id` 的 `user_profile_items`。
  4. 写入 `memory_audit_logs` 记录操作与时间。
- **数据导出**：支持按 `user_id` 导出所有表为结构化 JSON 包，与数据库 `pg_dump` 物理备份互补。
