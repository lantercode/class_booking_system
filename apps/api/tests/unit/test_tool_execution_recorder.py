"""Tool 执行记录器单元测试。

覆盖不依赖数据库的约束：
1. 状态映射正确；
2. 记录失败被吞掉，不影响业务；
3. 结果文本按上限截断；
4. 复用命中时不重复创建执行记录；
5. 审计开关关闭时完全 no-op。
"""

from types import SimpleNamespace
from uuid import uuid4

from app.ai.agent.runtime import AgentRuntime
from app.ai.harness.recorder import MAX_RESULT_CHARS, ToolExecutionRecorder
from app.ai.harness.repository import WRITE_TOOLS
from app.ai.mcp_server import TOOL_SPECS, ToolOutcome


class _FakeSession:
    def __init__(self) -> None:
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def commit(self) -> None:
        self.committed = True


class _FakeRepo:
    def __init__(self) -> None:
        self.created: dict | None = None
        self.finished: dict | None = None
        self.cached = None
        self.execution_id = uuid4()

    async def create_running(self, db, **kwargs):
        self.created = kwargs
        return SimpleNamespace(execution_id=self.execution_id)

    async def finish(self, db, **kwargs):
        self.finished = kwargs

    async def find_reusable(self, db, **kwargs):
        return self.cached


def test_write_tools_stays_in_sync_with_registry():
    """防止新增写 Tool 时忘记更新复用黑名单。"""
    registry_write_tools = {
        name for name, spec in TOOL_SPECS.items() if spec.is_write
    }
    assert WRITE_TOOLS == registry_write_tools


def test_tool_status_mapping():
    runtime = AgentRuntime(user_id=1, tenant_id=1)
    assert runtime._tool_status(None) == "system_error"
    assert runtime._tool_status(ToolOutcome("success", "ok")) == "success"
    assert (
        runtime._tool_status(ToolOutcome("business_error", "bad", error_type="X"))
        == "business_error"
    )
    assert (
        runtime._tool_status(ToolOutcome("system_error", "boom", error_type="Y"))
        == "system_error"
    )


async def test_start_returns_execution_id_and_persists_arguments():
    repo = _FakeRepo()
    recorder = ToolExecutionRecorder(
        session_factory=_FakeSession, repository=repo, enabled=True
    )

    execution_id = await recorder.start(
        tenant_id=1,
        user_id=2,
        session_id="s-1",
        tool_name="query_courses",
        arguments={"keyword": "瑜伽"},
    )

    assert execution_id == str(repo.execution_id)
    assert repo.created["tool_name"] == "query_courses"
    assert repo.created["arguments"] == {"keyword": "瑜伽"}


async def test_start_swallows_db_failure():
    def broken_factory():
        raise RuntimeError("db down")

    recorder = ToolExecutionRecorder(session_factory=broken_factory, enabled=True)

    execution_id = await recorder.start(
        tenant_id=1,
        user_id=2,
        session_id="s-1",
        tool_name="query_courses",
        arguments={},
    )

    assert execution_id is None


async def test_finish_truncates_result_and_passes_status():
    repo = _FakeRepo()
    recorder = ToolExecutionRecorder(
        session_factory=_FakeSession, repository=repo, enabled=True
    )

    await recorder.finish(
        tenant_id=1,
        execution_id=str(uuid4()),
        status="success",
        result_text="x" * (MAX_RESULT_CHARS + 10),
        result_data={"ok": True},
        error_type=None,
        latency_ms=12,
    )

    assert repo.finished["status"] == "success"
    assert len(repo.finished["result_text"]) == MAX_RESULT_CHARS
    assert repo.finished["result_data"] == {"ok": True}
    assert repo.finished["latency_ms"] == 12


async def test_finish_without_execution_id_is_noop():
    repo = _FakeRepo()
    recorder = ToolExecutionRecorder(
        session_factory=_FakeSession, repository=repo, enabled=True
    )

    await recorder.finish(
        tenant_id=1,
        execution_id=None,
        status="success",
        result_text="ok",
        result_data=None,
        error_type=None,
        latency_ms=1,
    )

    assert repo.finished is None


async def test_start_or_reuse_returns_cached_without_creating():
    repo = _FakeRepo()
    repo.cached = SimpleNamespace(result_text="cached", result_data={"x": 1})
    recorder = ToolExecutionRecorder(
        session_factory=_FakeSession, repository=repo, enabled=True
    )

    execution_id, cached = await recorder.start_or_reuse(
        tenant_id=1,
        user_id=2,
        session_id="s-1",
        tool_name="query_courses",
        arguments={"keyword": "瑜伽"},
    )

    assert execution_id is None
    assert cached is repo.cached
    assert repo.created is None


async def test_start_or_reuse_misses_then_creates_running():
    repo = _FakeRepo()
    recorder = ToolExecutionRecorder(
        session_factory=_FakeSession, repository=repo, enabled=True
    )

    execution_id, cached = await recorder.start_or_reuse(
        tenant_id=1,
        user_id=2,
        session_id="s-1",
        tool_name="query_courses",
        arguments={"keyword": "瑜伽"},
    )

    assert execution_id == str(repo.execution_id)
    assert cached is None
    assert repo.created is not None


async def test_disabled_recorder_is_noop():
    repo = _FakeRepo()
    recorder = ToolExecutionRecorder(
        session_factory=_FakeSession, repository=repo, enabled=False
    )

    assert (
        await recorder.start(
            tenant_id=1,
            user_id=2,
            session_id="s-1",
            tool_name="query_courses",
            arguments={},
        )
        is None
    )
    assert await recorder.start_or_reuse(
        tenant_id=1,
        user_id=2,
        session_id="s-1",
        tool_name="query_courses",
        arguments={},
    ) == (None, None)
    await recorder.finish(
        tenant_id=1,
        execution_id=str(uuid4()),
        status="success",
        result_text="ok",
        result_data=None,
        error_type=None,
        latency_ms=1,
    )
    assert repo.created is None
    assert repo.finished is None
