# Personal Agent 傻瓜式跨服务器迁移指南（0 数据丢失版）

> **适合人群**：不想折腾复杂运维、不想手动上传下载大文件、只想「复制 → 粘贴 → 回车」就把整套 Personal Agent（代码 + 技能 + 聊天记录 + 长期记忆 + 用户画像 + 代码审查记录）完整搬到新服务器的同学。
>
> **核心思路（全程不碰本地文件上传/下载）**：
> - **代码 + 技能 + 加密后的数据库备份** → 通过 **GitHub 私有仓库** 传递
> - **运行环境与基础镜像**（PostgreSQL / Nginx / Ollama / Python）→ 新机器直接从 **Docker Hub**（配合腾讯云镜像加速）自动拉取
> - **唯一不进 GitHub 的机密文件**：`config/.env`（存放你的 API Key 和数据库密码），只需要把文字复制粘贴到新机器一次即可，安全不泄露。

---

## 一、迁移前准备（30 秒确认）

在开始之前，只需要准备好下面 4 样东西：

1. **旧服务器**的 SSH 登录方式（例如 DevCloud：`ssh -p 36000 hanclli@xxx`）
2. **新服务器**的 SSH 登录方式（例如腾讯云广州 CVM：`ssh root@175.178.202.2`）
   - 推荐配置：**4 核 16G 内存、100G 系统盘、Ubuntu 22.04**
   - 腾讯云控制台 → 安全组 → 入站规则放行 TCP 端口：**`22`（SSH）、`8080`（Web HTTP）、`8443`（Web HTTPS）**
3. **私有 GitHub 仓库**地址（例如 `git@github.com:hanclli/personal-agent.git`）和对应的 SSH Key
4. **自己随便想一个备份加密密码**（比如 `MyBackupPass2026!`，记在备忘录里；旧机器加密用它，新机器解密也用它）

---

## 二、第一步：在【旧服务器】一键打包备份到 GitHub

登录**旧服务器**，进入项目目录，**把下面整段命令直接复制粘贴执行**（只需把第一行的 `你的加密密码` 改成你自己想的密码）：

```bash
# 1. 设置你的备份加密密码（一定要记住，新机器还原时要用同一个！）
export BACKUP_PASSPHRASE="你的加密密码"

# 2. 进入旧服务器项目目录（按你的实际路径修改）
cd /data/home/hanclli/project/personal-agent

# 3. 导出 PostgreSQL 全部数据 -> 压缩 -> AES-256 加密保存
mkdir -p backups
docker compose exec -T postgres pg_dump -U agent -d personal_agent --clean --if-exists --no-owner --no-privileges \
  | gzip -9 \
  | openssl enc -aes-256-cbc -pbkdf2 -iter 100000 -salt -pass env:BACKUP_PASSPHRASE \
  -out backups/migration-latest.sql.gz.enc

# 4. 查看旧服务器每张表有多少条数据（把输出截个图，待会儿在新机器核对，确保 0 丢失！）
docker compose exec -T postgres psql -U agent -d personal_agent -c "
SELECT 'conversations' AS tbl, count(*) FROM conversations
UNION ALL SELECT 'messages', count(*) FROM messages
UNION ALL SELECT 'memories', count(*) FROM memories
UNION ALL SELECT 'user_profile_items', count(*) FROM user_profile_items
UNION ALL SELECT 'code_reviews', count(*) FROM code_reviews;
"

# 5. 把最新代码、技能、加密备份一起推送到 GitHub
BRANCH="migration-$(date +%Y-%m-%d)"
git checkout -B "$BRANCH"
git add -A
git add -f backups/migration-latest.sql.gz.enc
git commit -m "chore: migration snapshot $(date +%Y-%m-%d)" || true
git push -u origin "$BRANCH"
```

### （可选）如果你想把应用镜像也备份到 Docker Hub

> 不做这一步也完全没关系！新机器执行 `docker compose up -d --build` 只需要 ~10 秒就能用腾讯云内网源自动构建好镜像。如果你就是想存一份到 Docker Hub，在旧服务器跑下面 3 行即可：

```bash
docker login -u <你的DockerHub用户名>
docker tag personal-agent:v0.1.0 <你的DockerHub用户名>/personal-agent:v0.1.0
docker push <你的DockerHub用户名>/personal-agent:v0.1.0
```

### 最后把旧服务器的 `config/.env` 内容复制出来备用

在旧服务器执行下面这行，把打印出来的全部文本复制保存到剪贴板/备忘录（**不要发给别人，也不要提交到 GitHub**）：

```bash
cat config/.env
```

---

## 三、第二步：在【新服务器】一键还原并启动

登录**新服务器**（`ssh root@<新服务器IP>`），按顺序复制粘贴下面 7 小步即可。

### 3.1 安装 Docker、Git、OpenSSL（一条命令）

```bash
apt-get update -y && apt-get install -y ca-certificates curl git openssl
curl -fsSL https://get.docker.com | sh
systemctl enable --now docker
docker --version && docker compose version
```

### 3.2 配置腾讯云 Docker 镜像加速（国内服务器必做，否则拉镜像会超时）

```bash
mkdir -p /etc/docker
cat > /etc/docker/daemon.json << 'EOF'
{
  "registry-mirrors": [
    "https://mirror.ccs.tencentyun.com"
  ]
}
EOF
systemctl daemon-reload && systemctl restart docker
```

### 3.3 配置 GitHub SSH Key 并拉取代码

把你的 GitHub 部署私钥放到 `/root/.ssh/personal_agent_deploy`（权限设为 `600`），然后拉取刚刚推上去的分支：

```bash
mkdir -p /root/.ssh && chmod 700 /root/.ssh
# 如果还没放私钥，用 vim /root/.ssh/personal_agent_deploy 粘进去后保存
chmod 600 /root/.ssh/personal_agent_deploy

cat >> /root/.ssh/config << 'EOF'
Host github.com
  HostName github.com
  User git
  IdentityFile /root/.ssh/personal_agent_deploy
  StrictHostKeyChecking no
EOF
chmod 600 /root/.ssh/config

# 拉取代码（把 BRANCH 改成你在旧服务器推上去的分支名，如 migration-2026-12-25）
git clone -b migration-2026-12-25 git@github.com:hanclli/personal-agent.git /opt/personal-agent
cd /opt/personal-agent
```

### 3.4 放入 `config/.env`

执行下面命令，把旧服务器复制出来的 `config/.env` 全文粘贴进去，按 `Ctrl+D` 保存：

```bash
cat > /opt/personal-agent/config/.env
# （粘贴旧服务器的 .env 内容后，回车，再按 Ctrl+D）
chmod 600 /opt/personal-agent/config/.env
```

### 3.5 生成 Nginx 自签名 HTTPS 证书（直接复制执行）

```bash
mkdir -p /opt/personal-agent/deployment/nginx/certs
openssl req -x509 -nodes -days 3650 -newkey rsa:2048 \
  -keyout /opt/personal-agent/deployment/nginx/certs/privkey.pem \
  -out /opt/personal-agent/deployment/nginx/certs/fullchain.pem \
  -subj "/CN=personal-agent"
```

### 3.6 先启动数据库，一键解密恢复全部数据并核对行数

把下面第一行的 `你的加密密码` 改成旧服务器用的同一个密码，复制粘贴执行：

```bash
export BACKUP_PASSPHRASE="你的加密密码"
cd /opt/personal-agent

# 1. 只启动 postgres 并等它就绪
docker compose up -d postgres
until docker compose exec -T postgres pg_isready -U agent -d personal_agent; do sleep 2; done

# 2. 解密 -> 解压 -> 恢复到数据库
openssl enc -d -aes-256-cbc -pbkdf2 -iter 100000 \
  -in backups/migration-latest.sql.gz.enc \
  -pass env:BACKUP_PASSPHRASE \
  | gunzip \
  | docker compose exec -T postgres psql -U agent -d personal_agent -v ON_ERROR_STOP=1

# 3. 核对数据行数（必须和旧服务器截图一模一样！）
docker compose exec -T postgres psql -U agent -d personal_agent -c "
SELECT 'conversations' AS tbl, count(*) FROM conversations
UNION ALL SELECT 'messages', count(*) FROM messages
UNION ALL SELECT 'memories', count(*) FROM memories
UNION ALL SELECT 'user_profile_items', count(*) FROM user_profile_items
UNION ALL SELECT 'code_reviews', count(*) FROM code_reviews;
"
```

### 3.7 启动全部服务（API + Worker + Nginx + Ollama）

```bash
cd /opt/personal-agent
docker compose up -d --build
docker compose ps
```

> 看到 5 个容器（`postgres`、`agent-api`、`agent-worker`、`nginx`、`ollama`）全是 `Up` 或 `Up (healthy)`，说明服务已经全部跑起来了！

### 3.8 拉取 3 个本地 Ollama 模型（含自动防卡死重试）

用于本地兜底对话（`qwen2.5:1.5b`）、本地 1024 维记忆向量（`bge-m3`）、本地截图识图（`qwen2.5vl:3b`）：

```bash
cd /opt/personal-agent
for m in qwen2.5:1.5b bge-m3 qwen2.5vl:3b; do
  echo ">>> 正在拉取模型: $m"
  until docker compose exec -T ollama ollama pull "$m"; do
    echo ">>> $m 中断，5 秒后自动断点续传..."
    sleep 5
  done
done
docker compose exec -T ollama ollama list
```

> **小贴士**：国内拉取 Ollama 模型有时会在 90% 左右降速到几十 KB/s，这是海外 CDN 限速。直接按 `Ctrl+C` 再重新执行 `docker compose exec -T ollama ollama pull <模型名>`，它会自动从 90% **断点续传**并立刻恢复满速！

---

## 四、第三步：5 分钟验收清单（全部打勾 = 迁移圆满成功）

在**新服务器**或你自己的电脑上检查以下 5 项：

- [ ] **接口健康检查**：打开浏览器访问 `http://<新服务器公网IP>:8080/health`，看到 `{"status":"ok","service":"personal-agent"}`
- [ ] **网页正常打开**：浏览器访问 `http://<新服务器公网IP>:8080`，右上角填入 `config/.env` 里的 `AGENT_API_TOKEN`
- [ ] **历史数据 0 丢失**：左侧历史对话都在，点进去聊天记录完整，记忆/画像/代码审查页数据都在
- [ ] **技能正常加载**：输入框敲 `/` 能弹出 `price-history`（历史价格查询助手）等已安装技能
- [ ] **单元测试全绿**：在新服务器跑下面这行，看到 `58 passed`（或全部 passed）：

```bash
cd /opt/personal-agent && docker compose run --rm agent-api pytest -q
```

---

## 五、常见报错 & 傻瓜自救手册

| 现象 / 报错 | 原因 | 一键解决方法 |
|---|---|---|
| `docker compose up` 拉镜像超时 | 国内直连 Docker Hub 被墙/太慢 | 检查 3.2 步的 `/etc/docker/daemon.json` 是否配了 `https://mirror.ccs.tencentyun.com`，然后 `systemctl restart docker` |
| 构建镜像时 `pip install` 卡 10 分钟 | 连海外 `pypi.org` 太慢 | 本仓库 `Dockerfile` 已默认使用腾讯云内网源 `mirrors.cloud.tencent.com/pypi/simple`（~3 秒装完） |
| 浏览器打开报 `502 Bad Gateway` | `agent-api` 刚重启还没完全就绪，或 Nginx 缓存了旧容器 IP | 等 10 秒刷新；若还不行执行 `docker compose restart nginx` |
| 页面提示 `401 Unauthorized` / Token 错误 | 浏览器里填的 Token 和 `.env` 不一致 | 执行 `grep AGENT_API_TOKEN config/.env`，把等号后面的值填到网页右上角 |
| 公网打不开 `http://IP:8080` | 腾讯云安全组没放行端口 | 腾讯云控制台 → CVM → 安全组 → 入站规则放行 TCP `8080` 和 `8443` |
| `ollama pull` 卡在 90%+ 速度几十 KB/s | Ollama 海外 CDN 单连接限速 | 按 `Ctrl+C` 停掉，再重新执行同一条 `ollama pull` 命令即可断点续传满速跑完 |
| 解密备份报 `bad decrypt` | 加密密码输错了 | 确认 `BACKUP_PASSPHRASE` 和旧服务器打包时一字不差 |
