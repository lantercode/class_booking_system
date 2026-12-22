# syntax=docker/dockerfile:1
# E-2：多阶段构建
#   builder：装编译链 + 用 uv 同步出 /app/.venv（含非 dev 依赖）
#   runtime：只带 venv + 源码，无 build-essential，非 root 运行，镜像级 HEALTHCHECK
# 两阶段使用同一基础镜像与同一 /app 路径，venv 内的解释器软链与脚本 shebang 可直接复用。

# ---------- builder ----------
FROM python:3.12-slim AS builder

# 使用清华 Debian 镜像源（加速 apt-get）
RUN sed -i 's@deb.debian.org@mirrors.tuna.tsinghua.edu.cn@g' /etc/apt/sources.list.d/debian.sources 2>/dev/null || \
    sed -i 's@deb.debian.org@mirrors.tuna.tsinghua.edu.cn@g' /etc/apt/sources.list 2>/dev/null || true

# build-essential 只用于编译需要本地构建的轮子，不进入运行镜像
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

# 使用清华 pip 镜像源
RUN pip install --no-cache-dir -i https://pypi.tuna.tsinghua.edu.cn/simple uv

WORKDIR /app

COPY pyproject.toml uv.lock ./

# uv 依赖源改用阿里云 PyPI 镜像：服务器本身在阿里云，比清华源更快更稳
# （清华源在本次部署中多次出现下载超时）；超时与重试保留兜底。
# 缓存挂载：重建镜像时复用已下载的 wheel，避免每次部署重新拉取全部依赖。
ENV UV_INDEX_URL=https://mirrors.aliyun.com/pypi/simple \
    UV_HTTP_TIMEOUT=120 \
    UV_HTTP_RETRIES=3
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

COPY . .

# ---------- runtime ----------
FROM python:3.12-slim AS runtime

# 使用清华 Debian 镜像源（加速 apt-get）
RUN sed -i 's@deb.debian.org@mirrors.tuna.tsinghua.edu.cn@g' /etc/apt/sources.list.d/debian.sources 2>/dev/null || \
    sed -i 's@deb.debian.org@mirrors.tuna.tsinghua.edu.cn@g' /etc/apt/sources.list 2>/dev/null || true

# 运行期只需要 curl（healthcheck / 排障）与 ffmpeg（语音处理）；编译工具留在 builder
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# 非 root 运行：appuser 只拥有 /app（venv + 源码只读需求由属主权限满足）
RUN groupadd --system --gid 10001 appuser \
    && useradd --system --uid 10001 --gid appuser --home-dir /app --shell /usr/sbin/nologin appuser

WORKDIR /app

# 一次拷贝 builder 的 /app：包含 .venv 与源码，避免运行镜像重复装依赖
COPY --from=builder --chown=appuser:appuser /app /app

ENV PYTHONPATH=/app/src
ENV PYTHONUNBUFFERED=1

EXPOSE 8000

USER appuser

# 镜像级健康探针：与应用自身 /health（O-2：覆盖 DB + Redis）一致，
# 非 200（含 503）即判定 unhealthy，部署脚本 / 编排可据此回滚。
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/v1/common/health || exit 1

# 直接使用已同步的虚拟环境启动：避免 `uv run` 在启动时再次同步依赖
# （生产镜像由 `uv sync --no-dev` 构建，不需要 dev 依赖，也不应在启动时访问网络）
# --log-config：O-1 结构化 JSON 日志，uvicorn 自身日志与应用日志格式统一（含 request_id）
CMD ["/app/.venv/bin/uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--log-config", "/app/logging.json"]
