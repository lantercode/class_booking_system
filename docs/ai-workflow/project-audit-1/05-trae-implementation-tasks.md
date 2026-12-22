# 05 · Trae 可执行开发任务清单

> 审计日期：2026-12-15 ｜ 每条任务包含：当前问题、改造目标、涉及文件、实施步骤、技术约束、前置依赖、测试方案、验收标准、回滚方案

---

## T01：OpenTelemetry SDK + trace_id middleware

**优先级**：P0 ｜ **人日**：3 ｜ **前置**：无

### 当前问题
无 trace_id/request_id。middleware 只有 error_handler + rate_limiter。日志 78 处无 trace_id 字段。

### 改造目标
每个请求生成 trace_id，贯穿 middleware → service → DB → Agent → 日志。

### 涉及文件

| 文件 | 动作 |
|------|------|
| `pyproject.toml` | 加 4 个 dep |
| `app/core/config.py` | 加 OTEL_EXPORTER_OTLP_ENDPOINT 等 env |
| `app/middleware/trace.py` | **新建** |
| `app/core/deps.py` | （可选）trace_id getter contextvar |
| `app/main.py` | lifespan 初始化 + middleware 注册 |

### 实施步骤

1. `pyproject.toml` `[project.dependencies]` 加：
   ```
   "opentelemetry-api>=1.24.0",
   "opentelemetry-sdk>=1.24.0",
   "opentelemetry-instrumentation-fastapi>=0.45b0",
   "opentelemetry-instrumentation-sqlalchemy>=0.45b0",
   "opentelemetry-instrumentation-redis>=0.45b0",
   ```

2. `core/config.py` Settings 加：
   ```python
   OTEL_ENABLED: bool = False
   OTEL_EXPORTER_OTLP_ENDPOINT: str = ""
   ```

3. **新建** `middleware/trace.py`（~50 行）：
   ```python
   """
   Trace ID middleware + contextvar getter.
   
   - 从请求头 X-Request-ID 读取，没有则生成 uuid4
   - 注入 contextvars.TraceID
   - response header 回传 X-Request-ID
   """
   import uuid
   from contextvars import ContextVar
   from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
   from starlette.requests import Request
   from starlette.responses import Response

   trace_id_var: ContextVar[str] = ContextVar("trace_id", default="")

   def current_trace_id() -> str:
       return trace_id_var.get()

   class TraceIDMiddleware(BaseHTTPMiddleware):
       async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
           tid = request.headers.get("X-Request-ID") or str(uuid.uuid4())
           trace_id_var.set(tid)
           response = await call_next(request)
           response.headers["X-Request-ID"] = tid
           return response
   ```

4. `main.py` lifespan 开头加 OTel 初始化（仅当 config.OTEL_ENABLED）：
   ```python
   if settings.OTEL_ENABLED:
       from opentelemetry import trace
       from opentelemetry.sdk.trace import TracerProvider
       from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter
       provider = TracerProvider()
       provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
       trace.set_tracer_provider(provider)
       # Instrument FastAPI + SQLAlchemy + Redis
       # opentelemetry.instrumentation.fastapi.FastAPIInstrumentor.instrument_app(app)
       # 生产用 OTLP exporter 替换 ConsoleSpanExporter
   ```

5. `main.py` middleware 列表加 `TraceIDMiddleware`（注意：在 CORSMiddleware 之后，error_handler 之前）

### 技术约束
- **不修改业务逻辑**，只加可观测性代码
- TraceIDMiddleware 必须放在 error_handler middleware 之前（错误响应也要带 trace_id）
- OTel SDK 用 lazy import（只有 OTEL_ENABLED 时才 import），避免生产不装也能启动
- 4 个 pip 包要加到 `requirements.in`（如果有）

### 前置依赖
无。可在 Week 1 立即启动。

### 测试方案

| 测试 | 命令 | 验证点 |
|------|------|--------|
| trace_id 注入 | `curl -v http://localhost:5173/api/v1/health` | 响应头有 `X-Request-ID`，格式为 UUID |
| 自定义 trace_id 传递 | `curl -v -H "X-Request-ID: test-123" http://localhost:5173/api/v1/health` | 响应头回传 `test-123` |
| 日志带 trace_id | `curl http://localhost:5173/api/v1/courses` + 看 api stdout | logger 输出里有 trace_id 字段 |
| OTel SDK 不装也能启动 | 删掉 opentelemetry 包后 `uvicorn app.main:app` | 正常启动，不 import OTel |

### 验收标准
1. ✅ 每个 HTTP 响应头有 `X-Request-ID: <uuid>`
2. ✅ 每个 logger 输出有 trace_id 字段
3. ✅ OTel SDK 未安装时应用正常启动（lazy import）
4. ✅ OTEL_ENABLED=True 时 Span 能输出到 Console

### 回滚方案
1. 注释掉 middleware 注册行
2. 去掉 pyproject.toml 新增的 dep
3. 移除 middleware/trace.py 文件

---

## T02：日志 JSON Formatter + 结构化

**优先级**：P0 ｜ **人日**：2 ｜ **前置**：T01

### 当前问题
标准 logging 格式，无 JSON，采集困难。

### 改造目标
生产 JSON formatter，开发 Console formatter。每条日志自动带 trace_id。

### 涉及文件
| 文件 | 动作 |
|------|------|
| `pyproject.toml` | 加 `python-json-logger>=2.0.7` |
| `core/logging_setup.py` | **新建**（lifespan 或 main.py 开头调用） |
| `app/main.py` | import + 调用 |

### 实施步骤

1. `pyproject.toml` 加 `"python-json-logger>=2.0.7"`

2. **新建** `core/logging_setup.py`（~60 行）：
   ```python
   """
   日志初始化：根据 config.DEBUG 选择 formatter。
   
   - DEBUG=True → ConsoleFormatter（人类可读）
   - DEBUG=False → JsonFormatter（机器可采集）
   - 全局 log filter 自动注入 trace_id / tenant_id / user_id
   """
   import logging
   from pythonjsonlogger import jsonlogger
   
   class ContextFilter(logging.Filter):
       """从 contextvars 注入 trace_id / tenant_id / user_id"""
       def filter(self, record):
           from app.middleware.trace import current_trace_id
           try:
               record.trace_id = current_trace_id() or "-"
           except Exception:
               record.trace_id = "-"
           # tenant_id / user_id 可选，从 contextvars 读
           return True

   def setup_logging(debug: bool = False) -> None:
       root = logging.getLogger()
       root.handlers.clear()
       
       handler = logging.StreamHandler()
       handler.addFilter(ContextFilter())
       
       if debug:
           handler.setFormatter(logging.Formatter(
               "%(asctime)s [%(levelname)s] %(name)s trace=%(trace_id)s %(message)s"
           ))
       else:
           handler.setFormatter(jsonlogger.JsonFormatter(
               "%(asctime)s %(levelname)s %(name)s %(trace_id)s %(message)s"
           ))
       
       root.addHandler(handler)
       root.setLevel(logging.DEBUG if debug else logging.INFO)
   ```

3. `main.py` import + lifespan 开头调用 `setup_logging(debug=settings.DEBUG)`

### 技术约束
- ContextFilter 要 try/except（trace_id contextvar 可能未注入）
- main.py 里已经有 logging 配置要替换，不能重复 init

### 前置依赖
T01 的 middleware/trace.py 已存在

### 测试方案
1. `docker-compose up` 开发环境（DEBUG=True）→ 日志可读
2. `DEBUG=false python -m uvicorn app.main:app` → 日志 JSON 格式
3. curl 一个请求 → 日志里 trace_id 非空

### 验收标准
1. ✅ DEBUG=True 日志人类可读
2. ✅ DEBUG=False 日志 JSON 格式，可被 Filebeat/Loki 采集
3. ✅ 每条日志有 trace_id 字段

### 回滚方案
注释掉 `setup_logging()` 调用 + 移除 python-json-logger 依赖

---

## T03：安全中间件补全

**优先级**：P1 ｜ **人日**：1 ｜ **前置**：无

### 当前问题
main.py:318 硬编码 CORS，无 TrustedHost/SecurityHeaders/GZIP。

### 改造目标
安全中间件配置化 + 补齐 OWASP 清单。

### 涉及文件
| 文件 | 动作 |
|------|------|
| `core/config.py` | 加 TRUSTED_HOSTS / SECURITY_HEADERS_CSP env |
| `app/main.py` | CORSMiddleware 改 config 化 + 加 3 个 middleware |

### 实施步骤

1. `config.py` Settings 加：
   ```python
   TRUSTED_HOSTS: str = "localhost,127.0.0.1"
   SECURITY_HEADERS_CSP: str = (
       "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data:; font-src 'self'; connect-src 'self' ws: wss:"
   )
   ```

2. `main.py` CORSMiddleware 改：
   ```python
   CORSMiddleware(
       allow_origins=settings.CORS_ORIGINS.split(","),  # 改 config 化
       allow_credentials=True,
       allow_methods=["*"],
       allow_headers=["*"],
   ),
   TrustedHostMiddleware(allowed_hosts=settings.TRUSTED_HOSTS.split(",")),
   SecurityHeadersMiddleware(
       content_security_policy=settings.SECURITY_HEADERS_CSP,
       frame_options="DENY",
       referrer_policy="same-origin",
   ),
   GZIPMiddleware(minimum_size=1024),
   ```

### 技术约束
- SecurityHeadersMiddleware 和 TrustedHostMiddleware 在 fastapi.security 下有现成实现
- CSP 不能过严导致前端报错（先用保守值，观察后收紧）
- CORS_ORIGINS 之前 config 里已有，main.py 硬编码了 localhost 要去掉

### 前置依赖
无

### 测试方案
1. 部署后 curl 响应头检查
2. 用不在 TRUSTED_HOSTS 里的 host header 请求 → 400
3. 浏览器控制台看 CSP 不报错

### 验收标准
1. ✅ CORS origins 从 env 读
2. ✅ TrustedHost / SecurityHeaders 响应头存在
3. ✅ 三端前端不受影响（启动后功能正常）

### 回滚方案
注释掉 3 个 middleware，CORSMiddleware 回写硬编码

---

## T04：Redis 故障显式告知用户

**优先级**：P1 ｜ **人日**：0.5 ｜ **前置**：无

### 当前问题
SessionManager Redis 故障静默返回空列表。Runtime 当作新对话。

### 改造目标
Redis 不可用时 AI Chat Panel 显示友好提示。

### 涉及文件
| 文件 | 动作 |
|------|------|
| `ai/agent/session.py` | 暴露 redis_available 属性 |
| `ai/agent/runtime.py` | chat() 里检查 + 追加提示 |

### 实施步骤

1. `session.py` SessionManager 加属性：
   ```python
   @property
   def redis_available(self) -> bool:
       return self._redis is not None
   ```

2. `runtime.py` chat() 方法末尾加：
   ```python
   # Redis 不可用时追加友好提示
   if not self._session_manager.redis_available:
       result.assistant_reply = (
           result.assistant_reply + "\n\n⚠️ 当前连接不稳定，我暂时看不到之前的对话记录，"
           "请重新描述你的需求。"
       )
   ```

### 技术约束
- 检测要轻量（不能每次 chat 都调 redis PING）
- lifespan 里 Redis 不可达会阻止启动 ✅（已有）
- 运行时 Redis 断连后恢复，redis_available 属性自动变化 ✅（已经是动态检查）

### 测试方案
1. `docker stop redis` → curl /ai/chat → 响应里有友好提示
2. `docker start redis` → curl /ai/chat → 提示消失

### 验收标准
1. ✅ Redis 挂掉后 AI 回复带友好提示
2. ✅ Redis 恢复后提示自动消失

### 回滚方案
移除 runtime.py 里追加提示的代码

---

## T05：SQLAlchemy 慢查询 listener

**优先级**：P1 ｜ **人日**：1 ｜ **前置**：T01

### 当前问题
SQLAlchemy 未开慢查询监听，无法发现 >1s 的查询。

### 改造目标
查询 > 1s → warning log + trace_id 关联。

### 涉及文件
| 文件 | 动作 |
|------|------|
| `core/db.py` | 加 event listener |
| `core/config.py` | 加 SLOW_QUERY_THRESHOLD_MS env |

### 实施步骤

1. `config.py` Settings 加：
   ```python
   SLOW_QUERY_THRESHOLD_MS: int = 1000
   ```

2. `core/db.py` 加 listener：
   ```python
   from sqlalchemy import event
   
   @event.listens_for(Engine, "before_cursor_execute")
   def _before_cursor_execute(conn, cursor, statement, params, context, executemany):
       conn.info.setdefault("query_start_time", []).append(time.time())
   
   @event.listens_for(Engine, "after_cursor_execute")
   def _after_cursor_execute(conn, cursor, statement, params, context, executemany):
       start = conn.info["query_start_time"].pop()
       duration_ms = int((time.time() - start) * 1000)
       if duration_ms > settings.SLOW_QUERY_THRESHOLD_MS:
           logger.warning("Slow query detected", extra={
               "trace_id": current_trace_id(),
               "duration_ms": duration_ms,
               "sql": statement[:200],
           })
   ```

3. main.py lifespan 开头（db engine 初始化之后）注册 listener：
   ```python
   from app.core.db import engine
   # listener 在 event.listens_for 装饰器里自动注册，不需要手动调
   ```

### 技术约束
- listener 要 try/except（防止 sqlalchemy 版本差异）
- SQL 记录要截断（200 chars max，防止泄露敏感数据）
- 和 trace_id 关联

### 前置依赖
T01 的 current_trace_id() 可用

### 测试方案
1. `docker exec postgres psql -c "SET statement_timeout = '2s'; SELECT pg_sleep(3);"` → 应该触发 warning
2. 正常查询 → 不触发

### 验收标准
1. ✅ 查询 > 1s → warning log 带 trace_id 和 SQL 摘要
2. ✅ 正常查询不产生额外日志

### 回滚方案
注释掉 listener 装饰器 + 移除 config 新增 env

---

## T06：健康检查扩展

**优先级**：P1 ｜ **人日**：0.5 ｜ **前置**：T01

### 当前问题
`/health` 只返回 `{"status":"ok"}`，不知道 DB/Redis 状态。

### 改造目标
健康检查扩展 DB + Redis 状态，任一 down → 503。

### 涉及文件
| 文件 | 动作 |
|------|------|
| `modules/common/router.py` | health endpoint 扩展 |

### 实施步骤

```python
@router.get("/health")
async def health(
    db: AsyncSession = Depends(get_db),
    redis_client: redis.Redis | None = Depends(get_redis_client),
):
    result = {"status": "ok", "db": "up", "redis": "up"}
    status_code = 200
    
    # DB 检查
    try:
        await db.execute(text("SELECT 1"))
    except Exception as e:
        result["db"] = "down"
        result["db_error"] = str(e)[:100]
        status_code = 503
    
    # Redis 检查
    if redis_client:
        try:
            await redis_client.ping()
        except Exception as e:
            result["redis"] = "down"
            result["redis_error"] = str(e)[:100]
            status_code = 503
    
    return JSONResponse(result, status_code=status_code)
```

### 技术约束
- 健康检查的 DB/Redis 超时要短（< 1s）
- Redis 检查是可选（如果没配置 Redis，result["redis"] 直接 "up"，不 ping）

### 前置依赖
无（可以 Week 1 和 T05 一起做）

### 测试方案
1. 正常 → 200 + db:up + redis:up
2. `docker stop postgres` → 503 + db:down
3. `docker stop redis` → 503 + redis:down

### 验收标准
1. ✅ 健康检查能反映 DB/Redis 真实状态
2. ✅ 任一组件 down → HTTP 503

### 回滚方案
回写原 `{"status":"ok"}` 单字段响应

---

## T07：Worker 失败任务指数退避

**优先级**：P1 ｜ **人日**：1 ｜ **前置**：无

### 当前问题
mark_failed 后 attempts+1 + status=FAILED，但不改 run_at。下一 tick 所有 Worker 立即 claim 惊群。

### 改造目标
mark_failed 时 run_at 按指数退避更新，claim SQL 加 run_at <= now() 过滤。

### 涉及文件
| 文件 | 动作 |
|------|------|
| `modules/task/repository.py` | mark_failed 加 run_at 更新 |
| `modules/task/repository.py` | claim SQL 加 run_at <= now() |
| `modules/task/models.py` | run_at 字段已存在（检查类型支持 + update） |

### 实施步骤

1. mark_failed 改：
   ```python
   async def mark_failed(self, job_id: int, error: str | None, worker_id: str | None = None) -> int:
       # 现有逻辑：查当前状态 → 终态检查 → locked_by 检查
       # 新增：计算退避时间
       import random
       base = 5  # 5s
       cap = 300  # 5 分钟
       # 读当前 attempts
       job = await self.get_by_id(job_id)
       new_attempts = (job.attempts or 0) + 1
       delay = min(cap, base * (2 ** new_attempts)) + random.uniform(0, base)
       next_run_at = datetime.utcnow() + timedelta(seconds=delay)
       
       result = await session.execute(
           update(JobQueue)
           .where(JobQueue.id == job_id)
           # 保留终态检查 + locked_by 检查
           .values(
               status=JobQueueStatus.FAILED,
               error_message=error,
               attempts=new_attempts,
               run_at=next_run_at,  # 新增
               finished_at=datetime.utcnow(),
               locked_by=None,
               locked_at=None,
           )
       )
   ```

2. claim SQL 加：
   ```sql
   -- 原来的 OR 分支
   OR (status = 'failed')
   -- 改成
   OR (status = 'failed' AND run_at <= now())
   ```

### 技术约束
- run_at 字段在 JobQueue models 里已存在（检查）
- 退避公式：`min(cap, base * 2^attempt) + random(0, base)`
- 不修改 task_state.py 的状态机逻辑
- `reliability/retry_policy.py` 里已有 next_delay() 可以复用，但那是原型文件，生产要用就 import 进来

### 前置依赖
无

### 测试方案
1. 故意让 Worker 执行抛异常 → mark_failed 后 run_at 应该在 5-10s 后
2. 10 个失败任务，观察 run_at 分布 → 标准差 > 5s
3. 等待 run_at 到期后 → claim 能成功

### 验收标准
1. ✅ mark_failed 后 run_at 按指数退避 + 抖动更新
2. ✅ claim 时 run_at 未到期的任务跳过
3. ✅ 不影响 PENDING 新任务和 RUNNING 租约接管

### 回滚方案
- mark_failed 去掉 run_at 更新
- claim SQL 去掉 `AND run_at <= now()` 过滤（FAILED 任务立即可认领）

---

## T08：JobQueue claim SQL 加 run_at <= now()

**优先级**：P1 ｜ **人日**：0.5 ｜ **前置**：T07

> 和 T07 是同一个改动的两部分，T07 里已经包含了。

### 实施步骤

和 T07 合并实施。

### 验收标准

1. ✅ claim SQL 对 FAILED 任务加 run_at 过滤
2. ✅ run_at 是 None 的 FAILED 任务不被 claim（可能数据异常，标记需修复）

---

## T09：Outbox Dispatcher 投递失败退避

**优先级**：P1 ｜ **人日**：0.5 ｜ **前置**：无（reliability/outbox.py 是原型）

### 当前问题
reliability/outbox.py 的 dispatch_once 里 attempts+1 保持 pending，但无退避。

### 改造目标
原型里 dispatch_once 失败后 run_at 按指数退避更新。

### 涉及文件
| 文件 | 动作 |
|------|------|
| `ai/reliability/outbox.py` | dispatch_once 失败加 run_at 更新 |

### 实施步骤

dispatch_once 方法里：
```python
# 失败时
if attempts >= 5:
    outbox.status = "dead"
else:
    outbox.attempts += 1
    base, cap = 10, 600
    delay = min(cap, base * (2 ** outbox.attempts)) + random.uniform(0, base)
    outbox.run_at = datetime.utcnow() + timedelta(seconds=delay)
    outbox.status = "pending"
```

### 技术约束
- reliability/ 目录是 Day08-12 训练原型，不是生产代码。
- 如果生产还没注册 Dispatcher，可以先不改，等 Dispatcher 注册时一起做。
- **建议**：这次改，原型代码质量也应该达标。

### 前置依赖
无

### 验收标准
1. ✅ dispatch_once 失败后 run_at 退避更新
2. ✅ attempts ≥ 5 转 dead

### 回滚方案
原型文件，直接 git checkout 恢复

---

## T10：Worker Heartbeat 续租

**优先级**：P2 ｜ **人日**：1 ｜ **前置**：无

### 当前问题
Worker 租约 30s，执行超过 30s 会被误接管。

### 改造目标
每 5s 续租一次，执行期间租约不过期。

### 涉及文件
| 文件 | 动作 |
|------|------|
| `modules/task/repository.py` | 加 renew_lease 方法 |
| `modules/task/worker.py` | Worker 主循环加心跳协程 |

### 实施步骤

1. repository 加：
   ```python
   async def renew_lease(self, job_id: int, worker_id: str) -> int:
       """续租：更新 locked_at=now()，仅当 locked_by 匹配时成功"""
       result = await session.execute(
           update(JobQueue)
           .where(JobQueue.id == job_id, JobQueue.locked_by == worker_id)
           .values(locked_at=datetime.utcnow())
       )
       return result.rowcount  # 0 = 租约已被新 Worker 覆盖
   ```

2. worker 主循环改造：
   ```python
   # 原来的：claim → execute → mark_done/mark_failed 同步执行
   # 改成：claim → 启动 heartbeat asyncio.Task → execute → cancel heartbeat → mark_done/mark_failed
   
   async def _heartbeat(self, job_id: int):
       while True:
           await asyncio.sleep(5)
           affected = await self.repo.renew_lease(job_id, self._worker_id)
           if affected == 0:
               # 租约已被新 Worker 覆盖 → 停止执行
               logger.warning("Lease lost during heartbeat", job_id=job_id)
               return
   
   async def _execute_job(self, job):
       heartbeat_task = asyncio.create_task(self._heartbeat(job.id))
       try:
           await self._run_handler(job)
       finally:
           heartbeat_task.cancel()
   ```

### 技术约束
- 心跳失败 → Worker 应该终止执行，不应该继续 mark_done
- Worker 执行的 handler 也要能感知租约丢失（可通过 heartbeat cancel 通知）
- Worker 主循环的 asyncio.Task 管理要小心

### 前置依赖
无

### 测试方案
1. Worker 执行 sleep 60s 的任务 → 执行期间心跳正常
2. 另一个 Worker 尝试 claim → 租约未过期，跳过
3. Worker 心跳停了（模拟崩溃）→ 另一个 Worker 能接管

### 验收标准
1. ✅ Worker 长任务（60s）不会被误接管
2. ✅ Worker 心跳失败（租约被覆盖）→ 执行终止，不 mark_done

### 回滚方案
移除 renew_lease + 取消 heartbeat_task

---

## T11：Outbox Consumer 消费重试退避

**优先级**：P2 ｜ **人日**：0.5 ｜ **前置**：无

> 和 T09 类似，原型文件 reliability/outbox.py 的 consume_once。

### 实施步骤

consume_once 里业务副作用失败后：
```python
# 保持 pending + run_at 退避
outbox.run_at = datetime.utcnow() + timedelta(seconds=min(600, 10 * 2 ** outbox.attempts))
```

### 验收标准
1. ✅ Consumer 业务副作用失败后 run_at 退避
2. ✅ processed_events 写入失败 → 整个事务回滚 + Dispatcher 重投

---

## T12：双 Worker + 退避分散 并发测试

**优先级**：P1 ｜ **人日**：1 ｜ **前置**：T07/T08

### 改造目标
验证退避后多 Worker 不会同时 claim 同一批失败任务。

### 涉及文件
| 文件 | 动作 |
|------|------|
| `tests/integration/test_worker_claim_and_stale_write.py` | 加新用例 |

### 实施步骤

```python
async def test_failed_tasks_backoff_spreads_across_workers(db, client):
    """10 个失败任务 → mark_failed 后退避 → Worker 不会同时 claim"""
    # 1. 创建 10 个 jobs，状态 failed，attempts=1
    job_ids = [await _create_failed_job(db, attempts=1) for _ in range(10)]
    # 2. Worker A claim 所有到期的 → 应该一个都没到 run_at
    # 3. 等 10s（超过最小退避时间）
    await asyncio.sleep(10)
    # 4. Worker A + B 同时 claim → 应该各自 claim 到分散的任务
    claimed_a = await _claim_all(db, worker="A")
    claimed_b = await _claim_all(db, worker="B")
    # 5. 两个集合不应有重叠
    assert set(claimed_a) & set(claimed_b) == set()
```

### 验收标准
1. ✅ 退避生效时失败任务不会被同时 claim
2. ✅ 退避到期后每个任务只被 claim 一次

---

## T13-T16：第三阶段（Agent 评测 + trace 返回）

| ID | 任务 | 优先级 | 人日 | 前置 |
|----|------|:------:|:----:|------|
| T13 | 编写 20-50 条黄金用例 | P2 | 2 | 无 |
| T14 | LLM-as-Judge 评测框架 | P2 | 2 | T13 |
| T15 | retry_policy 接入 AgentLoop | P2 | 1 | 无 |
| T16 | AgentLoop 执行 trace 返回给前端 | P2 | 2 | T01 |

### T13 具体实施

1. 产品/运营配合编写 20-50 条用例，JSON 格式：
   ```json
   [
     {"input": "我想约周六上午的瑜伽课", "expected_intent": "book_course", "expected_answer_brief": "查询周六瑜伽排期"},
     {"input": "帮我取消明天的舞蹈", "expected_intent": "cancel_booking", "expected_answer_brief": "确认明天课程，取消后课时退回"},
     ...
   ]
   ```
2. 存在 `tests/eval/golden_cases.json`
3. 编写 pytest runner：
   ```python
   @pytest.mark.eval
   async def test_intent_accuracy(runtime):
       cases = json.load(open("golden_cases.json"))
       passed = 0
       for input_text, expected_intent, expected_brief in cases:
           result = await runtime.chat(input_text)
           intent_match = result.intent == expected_intent
           answer_score = llm_judge(result.reply, expected_brief)
           if intent_match and answer_score >= 0.7:
               passed += 1
       assert passed / len(cases) >= 0.8
   ```
4. pytest.ini 里 `addopts = -m "not eval"`（默认跳过 eval），`pytest -m eval` 手动跑
5. LLM-as-Judge 用同一个 `get_llm_provider()`，prompt 让模型判断两个文本相似度

### 回滚方案
原型测试，可以直接删

---

## T18-T22：第四阶段（安全加固）

| ID | 任务 | 优先级 | 人日 | 前置 |
|----|------|:------:|:----:|------|
| ~~T18~~ | ~~SKIP_TENANT_PATHS 移除 courses~~（勘误：不成立，作废） | — | 0 | — |
| ~~T19~~ | ~~管理端 courses 跨租户查询改造~~（随 T18 作废，如产品确有需求另行评估） | — | — | — |
| T21 | 登录失败锁定 | P2 | 1.5 | 无 |
| T22 | Upload 文件类型白名单 + MIME | P2 | 1 | 无 |

### ~~T18 具体实施~~（勘误：任务作废）

**复核结论**：`SKIP_TENANT_PATHS` 硬编码在 `tenant_middleware.py:24-37`，不含 `/api/v1/courses`；`config.py` 无此配置项。原文的「从 config 默认值移除 courses」无对象可改，T18/T19 取消。

**替代任务**：租户过滤 fail-open 收敛与跨租户回归测试，见 `project-audit/05` 的 TASK-P0-01（refresh token 类型校验）与 T-1。

### T21 具体实施

`auth/service.py` 加：
```python
async def check_login_attempts(self, ip: str) -> bool:
    key = f"login_attempts:{ip}"
    count = await self.redis.incr(key)
    if count == 1:
        await self.redis.expire(key, 600)  # 10 分钟窗口
    if count >= 5:
        raise BusinessException("登录尝试次数过多，请 15 分钟后重试")
    return True
```

---

## 任务优先级总览

| 阶段 | 任务 | 优先级 | 周次 | 人日 |
|------|------|:------:|:----:|:----:|
| **1** | T01 trace_id middleware | P0 | W1 | 3 |
| **1** | T02 日志 JSON formatter | P0 | W1 | 2 |
| **1** | T03 安全中间件补全 | P1 | W1 | 1 |
| **1** | T04 Redis 故障告知 | P1 | W1 | 0.5 |
| **1** | T05 慢查询 listener | P1 | W2 | 1 |
| **1** | T06 健康检查扩展 | P1 | W2 | 0.5 |
| **2** | T07 Worker 退避 | P1 | W3 | 1 |
| **2** | T08 claim run_at 过滤 | P1 | W3 | 0.5 |
| **2** | T09 Outbox 退避 | P1 | W3 | 0.5 |
| **2** | T10 Heartbeat 续租 | P2 | W3 | 1 |
| **2** | T11 Consumer 退避 | P2 | W3 | 0.5 |
| **2** | T12 并发测试 | P1 | W3 | 1 |
| **3** | T13-T16 Agent 评测（按需） | P2 | W4-6 | 7 |
| **4** | T21/T22 安全加固（可选） | P2 | W6-7 | 3 |
| | **总计** | | | **~26 人日** |
