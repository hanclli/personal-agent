# Personal Agent

模型无关、记忆持久化、认知可演进、支持 Docker 部署和跨 CVM 迁移的个人 AI Agent Runtime。

## 当前状态（Phase 1 ~ Phase 6 + Web UI + Nginx 反代全部完成）

| 阶段 / 模块 | 状态 | 核心实现 |
|---|---|---|
| Phase 7 代码自审 | ✅ | 每日自动代码审查 + 发现持久化 + 结合真实代码在线咨询
| Phase 1 项目骨架 | ✅ | FastAPI + PostgreSQL 16 (`pgvector` / `pg_trgm`) + Worker + Docker Compose + Bearer 鉴权 + 日志脱敏 |
| Phase 2 基础对话 | ✅ | 外置 `config/models.yaml` + OpenAI 兼容 Adapter（超时/指数退避重试/主备降级）+ 多轮对话持久化 |
| Phase 3 个人记忆系统 | ✅ | `Memory` / `Episode` / `UserProfile` + 异步提取 + `pgvector` 与全文混合检索 + 事实与推测分离 + 纠正/删除/导出 |
| Phase 4 认知演进 | ✅ | `Belief` 历史观点保留（不覆盖）+ `CognitiveEvolution` 演进追踪 + 用户确认/拒绝 + 幂等 Memory Consolidation |
| Phase 5 迁移与交付 | ✅ | AES-256 加密 `backup.sh` + `SHA256SUMS` 校验 `restore.sh` + `rebuild-embeddings.sh` + `health-check.sh` |
| Phase 6 高级能力 | ✅ | PostgreSQL 关系图谱（1~2 跳邻居查询）+ 受控工具白名单注册表 + 独立可选 `trainer/` 数据集导出与镜像 |
| Web UI & 反向代理 | ✅ | `apps/web/index.html` 单页工作台 + `nginx` 容器反代（HTTP `8080` / 自签名 HTTPS `8443`） |

设计文档位于 `docs/`：
- `docs/architecture.md` 系统架构与模块依赖
- `docs/domain-model.md` 核心领域模型（事实与推测分离）
- `docs/database-design.md` PostgreSQL + pgvector Schema 设计
- `docs/deployment.md` Docker 部署、模型切换与跨 CVM 迁移
- `docs/development-roadmap.md` 分阶段开发计划

---

## 容器与端口架构

`docker-compose.yml` 包含 4 个容器：

- `personal-agent-nginx`：对外暴露 `8080`（HTTP）与 `8443`（HTTPS），托管 Web UI 并将 `/api/*`、`/health`、`/ready`、`/docs` 反代至内网 `agent-api:8000`。
- `personal-agent-api`：FastAPI 核心服务，仅监听本机 `127.0.0.1:8000`。
- `personal-agent-worker`：消费 PostgreSQL `async_jobs` 表（`FOR UPDATE SKIP LOCKED`），异步执行记忆提取与向量化。
- `personal-agent-postgres`：`pgvector/pgvector:pg16`，仅 Docker 内网可见，不暴露公网端口；数据持久化在宿主机 `./data/postgres/`。

---

## 快速启动与访问

```bash
# 1. 准备密钥配置（权限必须为 600，不入 Git）
cp .env.example config/.env
chmod 600 config/.env
# 编辑 config/.env，填入 AGENT_API_TOKEN、POSTGRES_PASSWORD、DATABASE_URL、LLM_API_KEY、EMBEDDING_API_KEY、BACKUP_ENCRYPTION_PASSPHRASE

# 2. 启动全部容器并执行数据库迁移（当前最新 Schema 为 0004）
sudo docker compose up -d --build
sudo docker compose exec -T agent-api alembic upgrade head

# 3. 健康与完整性检查
./deployment/scripts/health-check.sh
```

### 访问 Web UI

- 直接访问（若安全组放通端口）：`http://<主机>:8080` 或 `https://<主机>:8443`
- 或通过 SSH 端口转发在本机打开 `http://127.0.0.1:8080`：
  ```bash
  ssh -L 8080:127.0.0.1:8080 -p 36000 hanclli@hanclli-any5.devcloud.woa.com
  ```
- 在页面顶部输入 `config/.env` 中的 `AGENT_API_TOKEN` 即可连接使用。

---

## 核心 API 一览（均需 `Authorization: Bearer <AGENT_API_TOKEN>`）

- **健康探针（免鉴权）**：`GET /health`、`GET /ready`
- **模型与对话**：`GET /api/v1/models`、`POST /api/v1/chat`、`POST/GET /api/v1/conversations`、`GET /api/v1/conversations/{id}/messages`
- **个人记忆与画像**：`GET /api/v1/memories`、`GET /api/v1/memories/search?q=...`、`PATCH /api/v1/memories/{id}`、`DELETE /api/v1/memories/{id}`、`GET /api/v1/episodes`、`GET /api/v1/profile`、`GET /api/v1/export`
- **认知演进与整理**：`GET /api/v1/beliefs`、`POST /api/v1/beliefs/analyze`、`GET /api/v1/evolutions`、`POST /api/v1/evolutions/{id}/confirm`、`POST /api/v1/evolutions/{id}/reject`、`POST /api/v1/consolidate`
- **关系图谱与工具**：`POST /api/v1/graph/relationships`、`GET /api/v1/graph/neighbors?entity_id=...&depth=1`、`GET /api/v1/tools`

---

## 模型切换、备份与跨 CVM 迁移

```bash
# 切换聊天模型：修改 config/models.yaml 后重启 API 与 Worker
sudo docker compose restart agent-api agent-worker

# 切换 Embedding 模型：修改 config/models.yaml 后重建向量索引（不丢失原始记忆）
./deployment/scripts/rebuild-embeddings.sh

# 加密全量备份（输出 backups/personal-agent-backup-<timestamp>.tar.gz.enc）
./deployment/scripts/backup.sh

# 跨 CVM 恢复（自动校验 SHA256SUMS + pg_restore + alembic upgrade head + health-check）
./deployment/scripts/restore.sh backups/personal-agent-backup-<timestamp>.tar.gz.enc
```

---

## 代码自审与咨询（Phase 7）

- **定期自审**：Worker 每 24 小时（`SELF_REVIEW_INTERVAL_HOURS` 可调）自动分批审查真实代码（架构/安全/可维护性/性能/测试/部署），报告持久化到 `code_reviews` 表；也可在 Web UI「代码自审」页签一键手动触发。
- **在线咨询**：在「代码自审」页签直接提问（例如「自修改功能直接在 Worker 里跑 Git 和 pytest 是否合理」），Agent 会结合最新审查发现与相关代码原文回答。
- 接口：`POST /api/v1/selfreview/start`、`GET /api/v1/selfreview/reviews`、`GET /api/v1/selfreview/reviews/{review_id}`、`POST /api/v1/selfreview/consult`。

## 自我改造（Self-Edit，层次二）

在 Web UI「自我改造」页签用一句话提交需求（例如「把头像换成一只带呼吸动画的赛博猫头鹰」）后，`agent-worker` 会在 Git 新分支上生成补丁、运行 pytest 门禁，通过后才提交；失败自动回滚并删除分支。

- 仅允许修改白名单目录：`apps/`、`core/`、`adapters/`、`tests/`、`trainer/`；严禁修改 `config/`、密钥、部署脚本与迁移。
- 前端改动（`apps/web/`）提交后经 Nginx 立即生效；后端改动状态为 `ready_to_deploy`，在宿主机执行 `./deployment/scripts/selfedit-deploy.sh <branch>` 完成重建部署（健康检查失败自动回滚到上一分支）。
- 接口：`POST /api/v1/selfedit/propose`、`GET /api/v1/selfedit/jobs`、`GET /api/v1/selfedit/jobs/{job_id}`。
- 任务记录表为 Alembic 迁移 `0005` 创建的 `selfedit_jobs`。

## 运行自动化测试

```bash
sudo docker compose run --rm agent-api pytest -q
# 当前包含单元测试与回归测试（配置与鉴权、LLM 重试降级、多轮对话、记忆提取与去重、认知演进与幂等整理、受控工具、自修改门禁、代码自审）
```
