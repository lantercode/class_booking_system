#!/usr/bin/env bash
# D-1 PostgreSQL 每日逻辑备份
#
# 用法（在服务器 /opt/dance-saas 下）：
#   bash infra/docker/backup.sh
#
# 建议 crontab（每日 02:30，日志留存）：
#   30 2 * * * cd /opt/dance-saas && bash infra/docker/backup.sh >> /var/log/dance-backup.log 2>&1
#
# 环境变量（均可不填）：
#   ENV_FILE        默认 <repo>/.env.prod
#   COMPOSE_FILE    默认 infra/docker/docker-compose.prod.yml
#   BACKUP_DIR      默认 <repo>/backups
#   RETENTION_DAYS  默认 14（按天清理）
#
# 产出：<BACKUP_DIR>/<db>_<YYYYmmdd_HHMMSS>.dump（pg_dump 自定义格式，可 pg_restore 选择性恢复）
# 校验：备份文件非空 + 容器内 pg_restore -l 能读出目录（证明文件完整可还原）

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

ENV_FILE="${ENV_FILE:-$REPO_ROOT/.env.prod}"
COMPOSE_FILE="${COMPOSE_FILE:-$SCRIPT_DIR/docker-compose.prod.yml}"
BACKUP_DIR="${BACKUP_DIR:-$REPO_ROOT/backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"

log() { printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }

die() { log "❌ $*"; exit 1; }

[ -f "$ENV_FILE" ] || die "未找到环境文件: $ENV_FILE"
[ -f "$COMPOSE_FILE" ] || die "未找到 compose 文件: $COMPOSE_FILE"

read_env() {
  # 读取 .env.prod 中最后一个同名 key，去掉包裹引号与回车
  grep -E "^$1=" "$ENV_FILE" | tail -1 | cut -d'=' -f2- | tr -d '\r' | sed -e 's/^"//' -e 's/"$//'
}

POSTGRES_USER="$(read_env POSTGRES_USER)"
POSTGRES_DB="$(read_env POSTGRES_DB)"
[ -n "$POSTGRES_USER" ] || die ".env.prod 缺少 POSTGRES_USER"
[ -n "$POSTGRES_DB" ] || die ".env.prod 缺少 POSTGRES_DB"

mkdir -p "$BACKUP_DIR"

STAMP="$(date '+%Y%m%d_%H%M%S')"
TARGET="$BACKUP_DIR/${POSTGRES_DB}_${STAMP}.dump"
TMP_TARGET="${TARGET}.partial"

compose() {
  docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" "$@"
}

log "开始备份: db=$POSTGRES_DB user=$POSTGRES_USER -> $TARGET"

# 1) 生成自定义格式 dump（--no-owner/--no-privileges 便于恢复到任意环境）
if ! compose exec -T postgres \
  pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
  --no-owner --no-privileges --format=custom \
  > "$TMP_TARGET"; then
  rm -f "$TMP_TARGET"
  die "pg_dump 失败（检查 postgres 容器状态与 .env.prod 凭据）"
fi

[ -s "$TMP_TARGET" ] || { rm -f "$TMP_TARGET"; die "备份文件为空"; }

# 2) 完整性校验：让容器里的 pg_restore 读取目录（损坏的 dump 会直接报错）
if ! compose exec -T postgres pg_restore -l < "$TMP_TARGET" > /dev/null; then
  rm -f "$TMP_TARGET"
  die "备份文件校验失败（pg_restore -l 无法解析）"
fi

mv "$TMP_TARGET" "$TARGET"
SIZE="$(du -h "$TARGET" | cut -f1)"
log "✅ 备份完成: $TARGET ($SIZE)"

# 3) 清理过期备份（只删本脚本产出的命名模式）
DELETED="$(find "$BACKUP_DIR" -maxdepth 1 -name "${POSTGRES_DB}_*.dump" -type f -mtime "+${RETENTION_DAYS}" -print -delete | wc -l | tr -d ' ')"
log "🧹 已清理 ${DELETED} 个超过 ${RETENTION_DAYS} 天的备份"

# 4) 剩余备份清单（便于人工核对容量）
log "当前备份:"
find "$BACKUP_DIR" -maxdepth 1 -name "${POSTGRES_DB}_*.dump" -type f -printf '  %f  %s bytes\n' 2>/dev/null \
  | sort | tail -5 || true
