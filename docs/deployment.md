# Deployment

## Purpose

本文档描述 class_booking_system 的部署架构，包括 Docker 容器化配置、开发/生产环境差异、Nginx 反向代理、GitHub Actions CI/CD 流程及生产 ECS 部署步骤。

## Current Implementation

### 环境划分

| 环境 | 配置文件 | 启动方式 |
|------|----------|----------|
| 本地开发 | `infra/docker/docker-compose.yml` | `docker compose up` |
| 生产 | `infra/docker/docker-compose.prod.yml` | CI/CD 自动部署到 ECS |

### 服务器拓扑

```mermaid
graph TD
    subgraph Client["客户端"]
        AdminWeb[admin-web<br/>Vue3 SPA]
        Miniapp[微信小程序]
    end

    subgraph ECS["阿里云 ECS 服务器"]
        subgraph Nginx["Nginx 反向代理"]
            NAdmin[admin.yourdomain.com<br/>admin-web 静态 + /api 反向代理]
            NApi[api.yourdomain.com<br/>纯 API 反代]
        end

        subgraph Containers["Docker 容器"]
            PG[PostgreSQL 15]
            Redis[Redis 7]
            API[FastAPI / Uvicorn]
        end

        subgraph Volumes["Docker Volumes"]
            VPG[(pgdata)]
            VRedis[(redisdata)]
        end
    end

    AdminWeb -- HTTPS --> NAdmin
    Miniapp -- HTTPS --> NApi
    NAdmin -- 静态文件 --> /var/www/admin
    NAdmin -- /api/* 反代 --> API
    NApi -- 全部反代 --> API
    API --> PG
    API --> Redis
    PG -- 数据持久化 --> VPG
    Redis -- 数据持久化 --> VRedis

    style Client fill:#e1f5fe
    style ECS fill:#fff9c4
    style Containers fill:#c8e6c9
```

### Docker Compose 服务对比

| 服务 | 开发环境 | 生产环境 |
|------|----------|----------|
| **PostgreSQL** | `postgres:15-alpine` | 同 |
| 端口暴露 | `5432:5432`（外部访问） | 无（仅容器内） |
| 用户名密码 | 硬编码 `dance/dance_dev_pass` | 从 `.env.prod` 读取 |
| Healthcheck | ✅ `pg_isready` | ✅ 同 |
| **Redis** | `redis:7-alpine` | 同 |
| 端口暴露 | `6379:6379`（外部访问） | 无（仅容器内） |
| Healthcheck | ✅ `redis-cli ping` | ✅ 同 |
| **API** | 无端口映射（dev 一般直接运行本地） | `127.0.0.1:8000:8000`（仅本机访问） |
| 依赖 | redis: healthy | postgres + redis 都需 healthy |
| 环境变量 | `DATABASE_URL`, `REDIS_URL` 硬编码 | `APP_ENV=production`, `JWT_SECRET`, `CORS_ORIGINS` 等 |

### Dockerfile 详细信息（E-2：多阶段 + 非 root + HEALTHCHECK）

| 层 | 操作 |
|------|------|
| 基础镜像 | `python:3.12-slim`（builder / runtime 同一基础镜像） |
| builder apt | build-essential（仅编译期，不进入运行镜像） |
| builder pip | 安装 `uv`（清华 pypi 源） |
| builder WORKDIR | `/app` |
| builder COPY | pyproject.toml + uv.lock → `uv sync --frozen --no-dev`，随后 COPY 源码 |
| runtime apt | curl、ffmpeg（运行期依赖） |
| runtime COPY | `--from=builder /app`（venv + 源码，一次拷贝） |
| 运行用户 | 非 root（`appuser`，uid 10001） |
| ENV | `PYTHONPATH=/app/src`, `PYTHONUNBUFFERED=1` |
| EXPOSE | 8000 |
| HEALTHCHECK | `curl -fsS http://127.0.0.1:8000/api/v1/common/health`（30s/5s/40s/3，含 DB+Redis） |
| CMD | `/app/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --log-config /app/logging.json` |

### Nginx 反向代理

| 域名 | 用途 | SSL | 反代目标 |
|------|------|-----|----------|
| `admin.yourdomain.com` | 管理后台（Vue3 SPA） | Let's Encrypt | 静态 `/var/www/admin` + `/api/*` → `127.0.0.1:8000` |
| `api.yourdomain.com` | 公开 API（小程序端） | Let's Encrypt | 全部 → `127.0.0.1:8000` |

关键配置：
- `client_max_body_size 20M`（API 上传图片）
- SPA `try_files $uri $uri/ /index.html`（admin）
- `proxy_read_timeout 60s`
- HTTPS 自动跳 301（HTTP → HTTPS）

### GitHub Actions CI 流程

| Job | 触发 | runs-on | services | 步骤 |
|-----|------|---------|----------|------|
| backend | push to main | ubuntu-latest | PostgreSQL 15 + Redis 7 | Ruff Lint → Mypy Type Check → Alembic Upgrade → Pytest |
| frontend | push to main | ubuntu-latest | - | ESLint Lint → pnpm build all apps |

CI 使用 `astral-sh/setup-uv@v4` 安装 uv。

### GitHub Actions CD 流程

| 项目 | 值 |
|------|------|
| 触发 | `main` 分支 CI（Lint & Test）成功后自动触发；紧急情况可 `workflow_dispatch` 手动触发 |
| runners | ubuntu-latest |
| 部署方式 | `appleboy/ssh-action@v1` SSH 连接 ECS |
| 执行时长 | 30 分钟 timeout |
| 服务器路径 | `/opt/dance-saas` |

> U-7：部署不再由 `push` 直接触发，必须等 CI 通过（`workflow_run.conclusion == 'success'`）。
> 部署脚本固定 `git pull origin main`，因此门控分支只监听 `main`。

部署步骤：

```mermaid
flowchart TD
    Start["main CI 成功<br/>（或手动 workflow_dispatch）"] --> SSH["SSH 到 ECS"]
    SSH --> Pull["git checkout + git pull origin main"]
    Pull --> CheckEnv{.env.prod 存在?}
    CheckEnv -- 否 --> CreateEnv["从 .env.example 创建"]
    CheckEnv -- 是 --> BuildFE
    CreateEnv --> BuildFE
    BuildFE["corepack 固定 pnpm 版本<br/>pnpm install --frozen-lockfile<br/>pnpm build admin-web<br/>cp dist → /var/www/admin"]
    BuildFE --> Nginx["cp nginx.conf → /etc/nginx<br/>sed 替换域名占位符<br/>nginx -t && reload"]
    Nginx --> BuildImage["docker compose build api（新镜像就绪）"]
    BuildImage --> StopOld["docker compose stop api（停止对外服务）"]
    StopOld --> Alembic["docker compose run --rm --no-deps api<br/>/app/.venv/bin/alembic upgrade head"]
    Alembic --> Up["docker compose up -d api（启动新代码）"]
    Up --> WaitContainer["等待容器 running (最多 30s)"]
    WaitContainer --> Health["容器 healthcheck + curl /api/v1/common/health"]
    Health --> Tag["docker tag commit_sha"]
    Tag --> Prune["docker image prune -f"]
    Prune --> Done["部署完成 ✅"]
```

## Architecture

### 一键开发环境启动

```bash
cd infra/docker
docker compose up -d
# PostgreSQL 5432, Redis 6379 已暴露
# 然后在 apps/api 目录运行:
uv sync
uv run uvicorn app.main:app --reload --port 8000
```

> 开发环境 docker-compose.yml 不启动 API 服务，因为一般本地直接用 `uv run uvicorn` 跑带 hot-reload 的开发服务器。

### 生产部署容器启动顺序（E-1：迁移先于新代码对外服务）

```mermaid
flowchart LR
    PG[PostgreSQL<br/>healthcheck OK] --> Build
    Redis[Redis<br/>healthcheck OK] --> Build
    Build[docker compose build api<br/>新镜像就绪] --> StopOld["docker compose stop api"]
    StopOld --> Alembic["docker compose run --rm --no-deps api<br/>alembic upgrade head"]
    Alembic -- 失败 --> Fail["❌ 退出（api 保持停止）"]
    Alembic -- 成功 --> Up["docker compose up -d api"]
    Up --> WaitHealth{容器 running?}
    WaitHealth -- 否 --> Fail2["❌ 退出"]
    WaitHealth -- 是 --> HealthCheck["容器 healthcheck + curl health endpoint"]
    HealthCheck -- 200 OK --> Tag["docker tag commit-sha"]
    HealthCheck -- 失败 --> Fail3["❌ 退出并输出 logs"]
```

回滚口径：迁移必须向后兼容（expand → migrate → contract）；回滚方式是用上一版镜像重新 `up -d api`，
不在生产执行 `alembic downgrade`（可能丢数据）。详见 `.github/workflows/deploy.yml` 第 7 步注释。

## Important Rules

### 生产环境必须的环境变量

| 变量 | docker-compose.prod.yml 引用 | 说明 |
|------|-------------------------------|------|
| POSTGRES_USER | ✅ | 数据库用户 |
| POSTGRES_PASSWORD | ✅ | 数据库密码 |
| POSTGRES_DB | ✅ | 数据库名 |
| JWT_SECRET | ✅ | JWT 签名密钥 |
| CORS_ORIGINS | ✅ | 允许的跨域来源（逗号分隔） |
| WECHAT_APP_ID | ✅ | 微信 AppID |
| WECHAT_SECRET | ✅ | 微信 AppSecret |
| REDIS_URL | docker-compose 内部生成 | 不需要外部配置 |
| DATABASE_URL | docker-compose 内部生成 | 不需要外部配置 |

### GitHub Secrets

| Secret | 用途 |
|--------|------|
| ECS_HOST | ECS 服务器 IP |
| ECS_USER | SSH 用户名 |
| ECS_SSH_KEY | SSH 私钥内容 |

### 安全要点

1. 生产 API 端口绑定 `127.0.0.1:8000`（仅本机可访问），外部通过 Nginx 反代
2. PostgreSQL 和 Redis 端口不在生产环境暴露到主机
3. Nginx 自动 HTTPS 跳转（301）
4. SSL 使用 Let's Encrypt，admin 域名证书同时覆盖 api 域名（SAN）
5. Docker 镜像使用清华源加速（apt + pip），降低构建时间
6. 密码和密钥只在 `.env.prod` 和 GitHub Secrets 中存在

## Dependencies

### 开发依赖（Docker）

| 依赖 | 版本 |
|------|------|
| PostgreSQL | 15-alpine |
| Redis | 7-alpine |
| Python | 3.12-slim |
| uv | latest（通过 pip 安装） |

### CI/CD 依赖

| 工具 | 版本 | 用途 |
|------|------|------|
| astral-sh/setup-uv | v4 | CI 安装 uv |
| pnpm/action-setup | v4 | CI 安装 pnpm |
| actions/setup-node | v4 | CI Node 22 |
| appleboy/ssh-action | v1 | CD SSH 部署 |
| actions/checkout | v4 | Checkout 代码 |

### 服务器依赖

| 软件 | 版本 | 用途 |
|------|------|------|
| Docker | ≥ 24 | 容器运行 |
| Docker Compose | ≥ 2.20 | 容器编排 |
| Nginx | ≥ 1.24 | 反向代理 |
| certbot | - | Let's Encrypt 证书 |
| git | - | pull 代码 |

## Common Failure Points

1. **CI 数据库 URL 硬编码**：ci.yml 中 `DATABASE_URL: postgresql+asyncpg://test:test@localhost:5432/test`，如果 CI services 配置变动（密码不匹配）会导致 Alembic 迁移和 Pytest 失败
2. **Docker build 上下文路径**：`docker build -f ../../apps/api/Dockerfile` 上下文是 `infra/docker`，但 Dockerfile 中 `COPY pyproject.toml uv.lock ./` 需要从 build context 可见——需确认路径正确
3. **deploy.yml 中 Alembic 迁移先于新代码对外服务**（E-1）：停旧 api → `compose run --rm --no-deps api alembic upgrade head` → `up -d api`；迁移失败时 api 保持停止，需人工修复后重试
4. **admin-web 部署路径硬编码 `/var/www/admin`**：deploy.yml 每次都 `rm -rf /var/www/admin/*` + `cp -r dist/*`，如果用户有自定义文件会被清除
5. **Git pull 使用 HTTPS**：`git remote set-url origin https://github.com/...`，GitHub Actions runner 需要有服务器上的 git credentials（可能通过 `.netrc`）
6. **Nginx SSL 证书需要提前手动申请**：deploy.yml 只配置 nginx.conf，不自动申请 certbot 证书
7. **`uv sync --frozen --no-dev`**：生产镜像不安装 dev 依赖，如果 Alembic 在 dev 依赖里，会导致 `docker exec alembic` 找不到命令
8. **deploy.yml 曾在迁移步骤中残留注释掉的占位行**（`# Replace lines 103-119 with:`），E-1 改造时已清除；部署顺序以「新镜像就绪 → 停旧 api → 迁移 → 启新 api」为准

## 数据库备份与恢复（D-1）

### 每日自动备份

脚本：`infra/docker/backup.sh`（pg_dump 自定义格式 + 完整性校验 + 按天清理）。

```bash
# 手工执行
cd /opt/dance-saas && bash infra/docker/backup.sh

# 建议 crontab（每日 02:30）
30 2 * * * cd /opt/dance-saas && bash infra/docker/backup.sh >> /var/log/dance-backup.log 2>&1
```

| 环境变量 | 默认值 | 说明 |
|---------|--------|------|
| `ENV_FILE` | `<repo>/.env.prod` | 读取 `POSTGRES_USER` / `POSTGRES_DB` |
| `COMPOSE_FILE` | `infra/docker/docker-compose.prod.yml` | 用于 `docker compose exec postgres` |
| `BACKUP_DIR` | `<repo>/backups` | 备份输出目录（需与数据盘同盘或另外挂载） |
| `RETENTION_DAYS` | `14` | 保留天数，超期自动删除 |

产出：`backups/<db>_<YYYYmmdd_HHMMSS>.dump`。脚本退出码非 0 表示失败（cron 可据此告警）。

### 恢复演练（每季度至少一次，记录见下表）

```bash
# 1. 准备隔离库（不要覆盖生产库）
docker compose -f infra/docker/docker-compose.prod.yml --env-file .env.prod \
  exec -T postgres createdb -U "$POSTGRES_USER" dance_restore_drill

# 2. 恢复备份到隔离库
docker compose -f infra/docker/docker-compose.prod.yml --env-file .env.prod \
  exec -T postgres pg_restore -U "$POSTGRES_USER" -d dance_restore_drill \
  --no-owner --no-privileges < backups/<db>_<stamp>.dump

# 3. 校验关键表行数与时间范围（与生产对比同一天的统计口径）
docker compose ... exec -T postgres psql -U "$POSTGRES_USER" -d dance_restore_drill \
  -c "SELECT (SELECT count(*) FROM users) users, (SELECT count(*) FROM bookings) bookings, (SELECT max(created_at) FROM bookings) last_booking;"

# 4. 清理演练库
docker compose ... exec -T postgres dropdb -U "$POSTGRES_USER" dance_restore_drill
```

**演练目标**：备份文件可被 `pg_restore` 完整还原；关键表行数/最新时间与备份时点一致（允许秒级误差）。

### 演练记录

| 日期 | 备份文件 | 备份大小 | 恢复耗时 | 关键表校验 | 执行人 | 结论 |
|------|---------|---------|---------|-----------|--------|------|
| 待首次演练 | — | — | — | — | — | — |

### 恢复真实故障的最小步骤

1. 停止写入：`docker compose ... stop api`（避免恢复期间继续写库）。
2. 备份当前库（即使已损坏，留证）：`bash infra/docker/backup.sh`。
3. 恢复：`pg_restore --clean --if-exists` 到 `dance_saas`，或新建库后切换 `POSTGRES_DB` 并重启 api。
4. 校验 `/api/v1/common/health` 返回 `healthy`，抽查登录与预约列表。
5. 记录事故时间线、丢失窗口（RPO）与恢复用时（RTO）。

## TODO / Known Issues

- [ ] docker-compose.prod.yml 的 api 端口绑定 `127.0.0.1:8000:8000`，但 nginx.conf 反代目标是 `127.0.0.1:8000`——确认一致
- [ ] admin-web 构建后没有 sha256 校验/hash 文件名，浏览器可能拿到缓存旧版本（`cp -r dist/* /var/www/admin/`）
- [ ] 没有看到 `docker-compose.prod.yml` 中 Redis 的持久化策略（是否需要 AOF 或 RDB 配置）
- [ ] 日志未配置集中化（ELK / Loki），当前直接 `docker logs`（应用侧已输出结构化 JSON）
- [ ] 没有看到监控告警配置（Prometheus / Grafana）
- [ ] 迁移失败时 api 处于停止状态，需人工介入（暂无自动回滚脚本）
