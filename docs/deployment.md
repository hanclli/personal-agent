# Personal Agent 部署、模型切换与跨 CVM 迁移方案

## 1. 目标主机现状与资源建议

### 1.1 当前目标 CVM 实测环境（`VM-48-74-tencentos`）

| 项目 | 实测值 | 备注 |
|---|---|---|
| 主机与端口 | `hanclli-any5.devcloud.woa.com:36000` | SSH 已打通 |
| 操作系统 | TencentOS Server 4.4 (`6.6.98-40.6.tl4.x86_64`) | x86_64 |
| CPU / 内存 | 8 vCPU / 15 GiB RAM（可用 13 GiB） | 无 GPU，远超最低要求 |
| 磁盘 | `/` 86 GiB 可用；`/data` 30 GiB 可用 | 项目代码建议放 `/data/home/hanclli/project/personal-agent` |
| Python / Git | Python 3.11.6 / Git 2.43.7 | 满足要求 |
| Docker | Docker 28.4.0（`sudo docker` 可用） | **待补齐**：安装 `docker-compose-plugin`，并将 `hanclli` 加入 `docker` 组 |

### 1.2 普通 CVM 运行资源建议

| 档位 | CPU | 内存 | 磁盘 | 适用场景 |
|---|---|---|---|---|
| **最低运行配置** | 2 vCPU | 4 GiB | 40 GiB SSD | 核心 Runtime（API + Worker + PostgreSQL/pgvector），LLM 与 Embedding 走外部 API |
| **推荐运行配置** | 4 vCPU | 8 GiB | 80 GiB SSD | 核心 Runtime + 本地轻量 CPU Embedding（如 BGE-small/base）+ 长期对话与备份留存 |
| **当前机器** | 8 vCPU | 15 GiB | 100+49 GiB | 非常充裕，可稳定运行全套核心服务与本地回归测试 |
| **可选训练环境** | 8+ vCPU + 1x GPU (24GB+) | 32+ GiB | 200+ GiB | 仅用于 `trainer/` 批量分析、LoRA 微调与评测，不参与线上推理依赖 |

---

## 2. Docker Compose 部署架构

初期采用 **3 容器极简架构**，无需部署独立向量库和消息中间件：

```text
+-------------------------------------------------------------------+
|                   Docker Bridge Network (internal)                |
|                                                                   |
|  +------------------+   +------------------+   +---------------+  |
|  |   agent-api      |   |   agent-worker   |   |   postgres    |  |
|  | FastAPI :8000    |   | Async Extractor  |   | pgvector:pg16 |  |
|  | (仅绑127.0.0.1)  |   | & Consolidator   |   | (仅内网可见)  |  |
|  +--------+---------+   +--------+---------+   +-------+-------+  |
|           |                      |                     |          |
+-----------|----------------------|---------------------|----------+
            |                      |                     |
            v                      v                     v
   /data/personal-agent/  /data/personal-agent/  /data/personal-agent/
        config/                 logs/                 pgdata/
```

### 2.1 容器职责与持久化挂载

| 容器 | 镜像 | 宿主机持久化挂载 | 端口暴露策略 |
|---|---|---|---|
| `postgres` | `pgvector/pgvector:pg16` | `/data/personal-agent/pgdata:/var/lib/postgresql/data` | **不映射公网端口**，仅 Docker 内网 `5432` |
| `agent-api` | `personal-agent:<tag>` | `/data/personal-agent/config:/app/config:ro`、`/data/personal-agent/logs:/app/logs` | 仅映射 `127.0.0.1:8000:8000`，外网通过反向代理 HTTPS 访问 |
| `agent-worker` | `personal-agent:<tag>` | 同 `agent-api` | 无端口暴露，通过心跳文件/DB 状态做健康检查 |

> **关键约束**：禁止将数据库文件、`.env` 密钥或用户记忆打包进 Docker 镜像。容器随时可以 `docker compose down && docker compose up -d` 重建而不丢数据。

---

## 3. 配置外置与模型切换方案

### 3.1 外置配置结构

- `.env`（宿主机 `/data/personal-agent/config/.env`，权限 `600`，不入 Git）：
  - `AGENT_API_TOKEN`（接口访问鉴权 Token）
  - `POSTGRES_PASSWORD`
  - `LLM_API_KEY`、`EMBEDDING_API_KEY`
  - `BACKUP_ENCRYPTION_PASSPHRASE`（备份加密口令）
- `models.yaml`（宿主机 `/data/personal-agent/config/models.yaml`）：
  - 声明 `chat.primary`、`chat.fallback`、`embedding.active` 的 provider 类型（`openai_compatible` / `ollama` / `vllm` / `local_bge`）、`base_url`、`model_name`、`timeout`、`max_retries`。

### 3.2 聊天模型切换

1. 修改 `models.yaml` 中 `chat.primary`（例如从 OpenAI 兼容云 API 切换到本地 Ollama/vLLM 或其他厂商）。
2. 执行 `docker compose restart agent-api agent-worker`（或后续支持配置热加载接口）。
3. **验证**：历史对话、记忆、观点、画像 100% 保留，新对话立即由新模型驱动。

### 3.3 Embedding 模型切换与向量重建

1. 修改 `models.yaml` 中 `embedding.active` 为新的模型名与维度。
2. 执行重建命令：
   ```bash
   ./deployment/scripts/rebuild-embeddings.sh --model <new_model_name>
   ```
3. Worker 分批读取 `memories`（`status != deleted`），生成新向量写入 `memory_embeddings`（与旧模型向量隔离），完成后自动创建新维度 HNSW 索引并切换检索默认模型。整个过程不中断服务、不丢失任何原始记忆。

---

## 4. 跨 CVM 迁移与版本化交付（Agent Package）

### 4.1 Agent Package 发布清单（`manifest.json`）

每次发布生成一份 `manifest.json` 随版本归档：

```json
{
  "agent_version": "v0.1.0",
  "docker_image_tag": "personal-agent:v0.1.0",
  "schema_version": "20261224_0001",
  "memory_format_version": "1",
  "config_schema_version": "1",
  "embedding_model": "bge-m3",
  "created_at": "2026-12-24T06:00:00Z"
}
```

### 4.2 迁移脚本设计

| 脚本 | 职责 |
|---|---|
| `./deployment/scripts/backup.sh` | 1) 执行 `pg_dump -Fc` 导出完整数据库；2) 打包 `config/`（不含明文临时文件或整体加密）与 `manifest.json`；3) 生成 `SHA256SUMS` 校验文件；4) 使用 `openssl enc -aes-256-cbc -pbkdf2` 加密输出 `.tar.gz.enc`；5) 校验归档非空与可读。 |
| `./deployment/scripts/restore.sh <backup.tar.gz.enc>` | 1) 解密并校验 `SHA256SUMS`（备份损坏立即中止报错）；2) 恢复配置到 `/data/personal-agent/config/`；3) 启动 `postgres` 并 `pg_restore` 恢复数据库；4) 检查并执行 Alembic Schema Migration；5) 启动 `agent-api` 与 `agent-worker`。 |
| `./deployment/scripts/health-check.sh` | 1) 检查 3 个容器健康状态；2) 检查 `/health` 与 `/ready`（含 DB 连接、`pgvector` 扩展、表行数与 Schema 版本）；3) 验证核心表记录完整性。 |

### 4.3 全新 CVM 迁移流程

1. 旧 CVM 执行 `./deployment/scripts/backup.sh`，将加密备份包与发布产物（代码/镜像）传输至新 CVM。
2. 新 CVM 安装 Docker + Docker Compose 插件，拉取或加载 `personal-agent:<tag>` 镜像。
3. 执行 `./deployment/scripts/restore.sh /path/to/backup.tar.gz.enc`。
4. 执行 `./deployment/scripts/health-check.sh`，全部通过即完成迁移。
