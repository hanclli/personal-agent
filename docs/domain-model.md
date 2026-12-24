# Personal Agent 核心领域模型设计

## 1. 核心业务原则：事实与推测分离

领域建模的第一原则是**严禁混淆事实与推测**。每一条进入长期记忆的信息都必须具备以下 6 项可追溯元信息：

1. **来源（Provenance）**：来自哪条对话消息（`source_message_ids`）或哪些已有记忆（`source_memory_ids`）。
2. **归属类型（`source_type`）**：
   - `user_fact`：用户明确陈述的客观事实（如“我 2024 年去了日本”）。
   - `user_subjective`：用户对自己的主观判断（如“我觉得自己最近容易焦虑”）。
   - `ai_inference`：AI 根据上下文推导出的假设（如“用户可能更偏好结构化书面沟通”）。
   - `user_confirmed`：经用户明确确认的长期认知。
3. **时间锚点**：事件发生时间（`event_time` / `valid_from`）与记录创建时间（`created_at`）严格区分。
4. **有效性窗口**：通过 `valid_from`、`valid_until` 与 `status` 表达信息是否仍有效，旧认知不物理覆盖。
5. **冲突与争议状态**：当新旧信息矛盾时，可标记为 `disputed` 或通过 `Belief` 演进记录历史变化。
6. **确认机制**：高风险/推断类更新默认进入 `pending_confirmation`，禁止仅凭单次对话将临时情绪写入长期画像。

---

## 2. 核心领域对象

### 2.1 UserProfile（用户长期画像）

用户长期画像不是一块不可追溯的大 JSON，而是由**结构化画像条目（`UserProfileItem`）聚合而成的视图**，每一项均可追溯到对应的 `memory_id`。

| 字段 | 类型 | 说明 |
|---|---|---|
| `profile_item_id` | UUID | 画像条目 ID |
| `user_id` | UUID | 所属用户 |
| `category` | Enum | `basic_info` / `preference` / `learning_style` / `thinking_habit` / `long_term_goal` / `current_focus` |
| `key` | str | 属性键（如 `communication_style`） |
| `value` | str / JSON | 属性值 |
| `source_type` | Enum | `user_fact` / `user_subjective` / `ai_inference` / `user_confirmed` |
| `source_memory_ids` | list[UUID] | 支撑该画像条目的记忆 ID 列表 |
| `confidence` | float (0~1) | 置信度 |
| `status` | Enum | `active` / `pending_confirmation` / `deprecated` / `deleted` |
| `updated_at` | datetime | 最近更新时间 |

### 2.2 Conversation & Message（对话记录）

保存完整的原始交流记录，作为所有记忆的事实底座（Source of Truth）。

**Conversation**
| 字段 | 类型 | 说明 |
|---|---|---|
| `conversation_id` | UUID | 会话 ID |
| `user_id` | UUID | 所属用户 |
| `title` | str | 会话标题（可自动生成） |
| `metadata` | JSON | 客户端来源、模型配置快照等 |
| `created_at` / `updated_at` | datetime | 创建与最后活跃时间 |

**Message**
| 字段 | 类型 | 说明 |
|---|---|---|
| `message_id` | UUID | 消息 ID |
| `conversation_id` | UUID | 所属会话 |
| `role` | Enum | `system` / `user` / `assistant` / `tool` |
| `content` | text | 原始消息文本 |
| `timestamp` | datetime | 消息时间（UTC） |
| `metadata` | JSON | 使用的模型名、Token 统计、检索命中的记忆 ID 列表 |

### 2.3 Episode（经历记忆）

记录用户发生过的具体事件（如旅行、工作变动、重要决定、关系冲突）。

| 字段 | 类型 | 说明 |
|---|---|---|
| `episode_id` | UUID | 经历 ID |
| `user_id` | UUID | 所属用户 |
| `title` | str | 事件简短标题 |
| `description` | text | 事件详细经过 |
| `event_time` | datetime / nullable | 事件实际发生时间（允许模糊时间通过 metadata 补充） |
| `topic` | str | 主题标签 |
| `participants` | list[str] | 涉及人物列表 |
| `source_message_ids` | list[UUID] | 来源对话消息 ID |
| `confidence` | float (0~1) | 置信度 |
| `status` | Enum | `active` / `pending_confirmation` / `archived` / `deleted` |
| `created_at` / `updated_at` | datetime | 创建与更新时间 |

### 2.4 Memory（通用记忆实体）

统一承载可检索的原子记忆单元。

| 字段 | 类型 | 说明 |
|---|---|---|
| `memory_id` | UUID | 记忆 ID |
| `user_id` | UUID | 所属用户 |
| `memory_type` | Enum | `episodic` / `semantic` / `preference` / `intent` / `observation` / `inference` / `procedural` |
| `topic` | str | 主题分类（用于检索过滤与聚合） |
| `content` | text | 记忆正文（简洁、自包含） |
| `source_type` | Enum | `user_fact` / `user_subjective` / `ai_inference` / `user_confirmed` |
| `source_reference` | JSON | 来源引用（`message_ids`, `episode_id`, `consolidation_run_id` 等） |
| `confidence` | float (0~1) | 置信度 |
| `importance` | float (0~1) | 重要程度（用于检索重排与遗忘衰减控制） |
| `valid_from` | datetime | 生效时间 |
| `valid_until` | datetime / nullable | 失效时间（`NULL` 表示当前仍有效） |
| `status` | Enum | `active` / `pending_confirmation` / `superseded` / `disputed` / `deleted` |
| `created_at` / `updated_at` | datetime | 创建与更新时间 |

> **约束**：`memory_type = inference` 时，`source_type` 必须为 `ai_inference`；当用户明确确认后，可转为对应类型（如 `semantic` / `preference`）且 `source_type = user_confirmed`，并记录审计日志。

### 2.5 Belief（认知与观点实体）

记录用户在特定时间段对某个主题持有的明确观点。**观点变更时不可覆盖原记录**，而是将旧 `Belief` 的 `valid_until` 置为变更时间、`status` 置为 `superseded`，并新建一条 `Belief`。

| 字段 | 类型 | 说明 |
|---|---|---|
| `belief_id` | UUID | 观点 ID |
| `user_id` | UUID | 所属用户 |
| `topic` | str | 观点主题 |
| `statement` | text | 观点陈述 |
| `source_type` | Enum | `user_subjective` / `user_confirmed` / `ai_inference` |
| `source_memory_ids` | list[UUID] | 支撑该观点的记忆 ID |
| `confidence` | float (0~1) | 置信度 |
| `valid_from` | datetime | 观点开始持有的时间 |
| `valid_until` | datetime / nullable | 观点被替代的时间 |
| `status` | Enum | `active` / `pending_confirmation` / `superseded` / `disputed` / `deleted` |

### 2.6 CognitiveEvolution（认知演进记录）

显式连接“旧观点”与“新观点”，记录认知跃迁的原因与证据。

| 字段 | 类型 | 说明 |
|---|---|---|
| `evolution_id` | UUID | 演进记录 ID |
| `user_id` | UUID | 所属用户 |
| `topic` | str | 主题 |
| `previous_belief_id` | UUID | 旧观点 ID |
| `current_belief_id` | UUID | 新观点 ID |
| `change_reason` | text | 导致观点变化的事件或反思原因 |
| `source_memory_ids` | list[UUID] | 触发本次演进的证据记忆 ID |
| `confidence` | float (0~1) | 演进判断置信度 |
| `status` | Enum | `active` / `pending_confirmation` / `rejected` |
| `occurred_at` | datetime | 认知变化发生时间 |

### 2.7 Relationship（关系实体）

初期通过 PostgreSQL 关系表维护“用户 — 人物 / 事件 / 概念”之间的关联，无需引入图数据库。

| 字段 | 类型 | 说明 |
|---|---|---|
| `relationship_id` | UUID | 关系 ID |
| `user_id` | UUID | 所属用户 |
| `subject_type` / `subject_id` | str | 主体类型与标识（如 `user`, `person:张三`, `episode:<id>`） |
| `predicate` | str | 关系谓词（如 `colleague_of`, `participated_in`, `triggered_by`） |
| `object_type` / `object_id` | str | 客体类型与标识 |
| `attributes` | JSON | 关系补充属性（亲密度、时间段等） |
| `source_memory_ids` | list[UUID] | 证据来源 |
| `status` | Enum | `active` / `deprecated` / `deleted` |

---

## 3. 记忆系统运行机制

### 3.1 记忆更新策略与提案（MemoryProposal）

异步提取器产出结构化提案，包含以下操作类型：
- `create`：新增记忆
- `merge`：与已有记忆语义高度重复时合并来源与置信度，不产生冗余条目
- `revise`：修正细节（保留旧版本审计）
- `supersede`：标记旧记忆/旧观点过时并关联新条目
- `mark_disputed`：新旧信息存在冲突且无法自动裁决时标记争议
- `confirm` / `delete`：用户主动确认或删除

**自动落库 vs 等待用户确认规则**：
- 用户明确表达的客观事实/具体经历（高置信度、无冲突） -> 自动写入 `active`。
- AI 推测（`inference`）、长期性格/习惯归因、与现有 `active` 记忆冲突、或涉及 `CognitiveEvolution` -> 写入 `pending_confirmation`，通过 API 或后续对话自然向用户确认。

### 3.2 混合检索与重排（Hybrid Retrieval）

综合以下 5 维信号打分：
1. **语义相似度**：`pgvector` 余弦相似度。
2. **关键词匹配**：PostgreSQL `tsvector` 全文检索 / `pg_trgm` 相似度（保障专有名词、人名、日期精确命中）。
3. **时间相关性**：按 `valid_from` / `event_time` 计算时间衰减；若问题包含时间限定词（如“去年”“之前”），优先匹配对应时间窗口而非盲目偏好最新。
4. **重要度与可信度**：`importance` × `confidence`，`user_confirmed` / `user_fact` 权重高于 `ai_inference`。
5. **状态过滤**：默认排除 `deleted`；`superseded` 观点仅在涉及“观点变化/历史回忆”意图时召回，并强制附加时间范围。

### 3.3 幂等记忆整理（Memory Consolidation）

- 每次整理创建一条 `consolidation_runs` 记录，绑定处理的时间窗口 `(window_start, window_end)` 与输入消息指纹。
- 相同窗口重复触发时通过唯一键跳过或做增量幂等合并，确保重复执行不会产生重复记忆或重复演进记录。

---

## 4. 模型适配层抽象（Ports）

将聊天模型与向量模型拆分为独立接口，避免职责耦合：

```python
class ChatModelProvider(Protocol):
    async def chat(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        response_format: dict | None = None,
        timeout: float | None = None,
    ) -> ChatResponse: ...

class EmbeddingProvider(Protocol):
    @property
    def model_name(self) -> str: ...

    @property
    def dimensions(self) -> int: ...

    async def embed(self, texts: list[str]) -> list[list[float]]: ...
```

统一能力要求：
- 超时控制、指数退避重试与备用 Provider 降级由装饰器/封装层统一实现。
- 切换 `ChatModelProvider` 只需修改外置配置并重启/热重载。
- 切换 `EmbeddingProvider` 时，向量存储表按 `(model_name, dimensions)` 隔离，支持平滑重建索引而不影响原始记忆表。
