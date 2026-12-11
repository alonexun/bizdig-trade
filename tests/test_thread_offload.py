"""工具与自助申请移到工作线程后的行为测试
====================================================
MCP SDK 对同步工具函数不做线程调度，直接在事件循环里调用。现在工具在注册时被包装成
"在工作线程里执行"的异步函数（server/tools_register._run_in_thread），/signup 的签发
同样放进线程池（server/main.py 的 signup_endpoint）。工具并发执行后，拉取闸门、
每日调用上限、自助申请防刷各由一把进程内锁保护。

覆盖:
  1. 慢工具执行期间事件循环保持响应，工具确实在工作线程里执行
  2. /signup 签发期间事件循环保持响应
  3. 工具定义（名称、说明、参数 schema、输出 schema）与按原函数直接生成的完全一致
  4. 调用归因：中间件设置的 API Key 在工作线程里可读，call_log 的 api_key 不是 anonymous
  5. 并发：同一工具、同一编码、同一国家只扣 1 次拉取额度、只发起 1 次拉取
  6. 并发：每日上限只剩 1 次时，同一密钥的并发调用只有 1 次被放行
  7. 并发：同一 IP 并发申请而当日只剩 1 次机会时，只有 1 个成功，其余返回 429

全部不联网：UN Comtrade 拉取、签发均替换为假函数，工具参数全部走不依赖数据字典的
路径；计量库使用 conftest 提供的临时库。
"""
import inspect
import json
import threading
import time
import typing
from concurrent.futures import ThreadPoolExecutor

import anyio
import httpx
import pytest
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import ToolAnnotations
from starlette.testclient import TestClient

from metering import instrument, signup, store
from server import tools_register as reg
from server.main import BizdigMCP, mcp
from tools import comtrade_client
from tools.comtrade_client import ComtradeFetcher

API_KEY = "bt_thread_offload_key_0000000000000000000000aa"
_MCP_HEADERS = {"Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-06-18"}
_MAX_LOOP_GAP_SEC = 0.2


@pytest.fixture(autouse=True)
def _reset_api_key_ctx(monkeypatch):
    """每个测试显式决定是否带密钥；结束后清空，防止泄漏到其他测试。"""
    monkeypatch.delenv("BIZDIG_API_KEYS", raising=False)
    yield
    instrument.set_api_key("")


# ── 辅助 ──

async def _with_loop_gap(work):
    """执行协程 work 的同时，每 10 毫秒在事件循环上记录一次时间。

    返回 (work 的结果, 相邻两次记录的最大间隔)。work 期间事件循环被阻塞时，
    记录会停住，最大间隔约等于阻塞时长。
    """
    stamps: list[float] = []

    async def ticker():
        while True:
            await anyio.sleep(0.01)
            stamps.append(time.perf_counter())

    async with anyio.create_task_group() as tg:
        tg.start_soon(ticker)
        result = await work()
        tg.cancel_scope.cancel()
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    assert len(stamps) >= 10, "慢调用期间事件循环几乎没有被调度"
    return result, max(gaps)


def _call_tool_concurrently(name: str, args: dict, n: int, api_key: str = "") -> list[dict]:
    """在同一事件循环里并发调用同一工具 n 次（in-memory 传输），返回 JSON 结果列表。"""
    async def _run():
        instrument.set_api_key(api_key)
        async with create_connected_server_and_client_session(mcp) as session:
            await session.initialize()
            results: list[dict] = []

            async def one():
                result = await session.call_tool(name, args)
                assert result.isError is False, (
                    f"工具 {name} 返回错误: "
                    f"{result.content[0].text if result.content else result}")
                results.append(json.loads(result.content[0].text))

            async with anyio.create_task_group() as tg:
                for _ in range(n):
                    tg.start_soon(one)
            return results

    return anyio.run(_run)


def _http_call_tool(client: TestClient, name: str, args: dict, api_key: str) -> dict:
    """经 TestClient 走完整的 Streamable HTTP 链路（有状态会话）调用一个工具。"""
    headers = {**_MCP_HEADERS, "X-API-Key": api_key}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "test", "version": "1.0"}}}
    r = client.post("/mcp", json=init, headers=headers)
    assert r.status_code == 200, r.text
    headers["mcp-session-id"] = r.headers["mcp-session-id"]
    client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                headers=headers)
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": name, "arguments": args}}
    r = client.post("/mcp", json=call, headers=headers)
    assert r.status_code == 200, r.text
    for line in r.text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:])
    raise AssertionError(f"响应中没有 SSE data 行: {r.text[:300]}")


def _use_fetcher_key(monkeypatch) -> None:
    monkeypatch.setattr(comtrade_client.get_fetcher(), "api_key", "test-key")


# ── 1. 慢工具不阻塞事件循环 ──

def test_slow_tool_runs_in_worker_thread_and_loop_stays_responsive(monkeypatch):
    """工具耗时 1 秒：期间事件循环持续被调度（最大间隔不超过 0.2 秒），且工具在工作线程执行。"""
    seen: dict[str, int] = {}

    def slow_match(keyword):
        seen["tool_thread"] = threading.get_ident()
        time.sleep(1.0)
        return []                      # 不依赖数据字典：无匹配时工具返回空列表与建议

    monkeypatch.setattr(reg, "match_hs_code", slow_match)

    async def work():
        seen["loop_thread"] = threading.get_ident()
        async with create_connected_server_and_client_session(mcp) as session:
            await session.initialize()
            result = await session.call_tool("bt_hs_match", {"keyword": "锂电池"})
            assert result.isError is False
            return json.loads(result.content[0].text)

    payload, max_gap = anyio.run(lambda: _with_loop_gap(work))

    assert payload["匹配数量"] == 0 and len(payload["建议"]) >= 3
    assert max_gap < _MAX_LOOP_GAP_SEC, f"事件循环最大调度间隔 {max_gap:.3f} 秒，工具阻塞了事件循环"
    assert seen["tool_thread"] != seen["loop_thread"]


# ── 2. /signup 签发不阻塞事件循环 ──

def test_signup_issue_runs_off_event_loop(monkeypatch):
    """签发耗时 0.5 秒：/signup 处理期间事件循环保持响应，签发在工作线程执行且结果原样返回。"""
    seen: dict[str, int] = {}

    def slow_issue(body, headers, peer=None):
        seen["issue_thread"] = threading.get_ident()
        time.sleep(0.5)
        return 200, {"api_key": "bt_slow_issue", "daily_limit": 20}

    monkeypatch.setattr(signup, "issue", slow_issue)
    app = mcp.streamable_http_app()

    async def work():
        seen["loop_thread"] = threading.get_ident()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.post("/signup", json={"contact": "a@example.com"})

    resp, max_gap = anyio.run(lambda: _with_loop_gap(work))

    assert resp.status_code == 200 and resp.json() == {"api_key": "bt_slow_issue", "daily_limit": 20}
    assert max_gap < _MAX_LOOP_GAP_SEC, f"事件循环最大调度间隔 {max_gap:.3f} 秒，签发阻塞了事件循环"
    assert seen["issue_thread"] != seen["loop_thread"]


# ── 3. 工具定义与包装前一致 ──

def _direct_definition(fn) -> dict:
    """把原函数直接注册到一个独立的 FastMCP 实例，得到 SDK 据其生成的工具定义。

    与正式注册一致声明 readOnlyHint 注解，使对比聚焦于名称、说明、参数 schema 等字段。
    """
    reference = FastMCP("reference")
    reference.tool(annotations=ToolAnnotations(readOnlyHint=True))(fn)
    return anyio.run(reference.list_tools)[0].model_dump(mode="json")


def test_tool_definitions_match_original_functions():
    """已注册的 9 个工具与"直接注册原函数"的定义逐字段相同：名称、说明、参数 schema、只读注解。"""
    registered = {t.name: t.model_dump(mode="json") for t in anyio.run(mcp.list_tools)}

    assert set(registered) == {fn.__name__ for fn in reg._BT_TOOLS}
    for fn in reg._BT_TOOLS:
        assert registered[fn.__name__] == _direct_definition(fn), fn.__name__
        assert registered[fn.__name__]["annotations"]["readOnlyHint"] is True


def _sample_tool(keyword: str, top_n: int | None = None, region: str = "东南亚",
                 metrics: dict | None = None) -> dict:
    """示例工具：覆盖必填、可选、带默认值与联合类型的参数。"""
    return {"keyword": keyword, "thread": threading.get_ident()}


def test_run_in_thread_preserves_function_metadata():
    """工作线程包装保留函数名、文档、签名与类型注解，包装后的函数在工作线程里执行。"""
    wrapped = reg._run_in_thread(_sample_tool)

    assert inspect.iscoroutinefunction(wrapped)
    assert wrapped.__name__ == _sample_tool.__name__
    assert wrapped.__doc__ == _sample_tool.__doc__
    assert inspect.signature(wrapped) == inspect.signature(_sample_tool)
    assert typing.get_type_hints(wrapped) == typing.get_type_hints(_sample_tool)

    async def work():
        loop_thread = threading.get_ident()
        payload = await wrapped("锂电池", top_n=3)
        return payload["thread"] != loop_thread

    assert anyio.run(work) is True, "包装后的函数没有在工作线程里执行"


# ── 4. 调用归因 ──

def _probe_server(monkeypatch) -> BizdigMCP:
    """独立的 FastMCP 实例，只注册一个报告"执行线程 + 读到的密钥"的探针工具（走正式包装链）。"""

    def bt_probe() -> dict:
        """归因探针：返回执行线程与工具里读到的 API Key。"""
        return {"thread": threading.get_ident(), "api_key": instrument.get_api_key()}

    monkeypatch.setattr(reg, "_BT_TOOLS", (bt_probe,))
    server = BizdigMCP(name="thread-offload-test", host="0.0.0.0")   # 与正式服务相同的监听配置
    reg.register_all_tools(server)
    return server


def test_api_key_attribution_survives_worker_thread_over_http(monkeypatch):
    """经真实 HTTP 中间件（X-API-Key 请求头）调用工具：工作线程里读到的仍是该密钥，
    metering.call_log 的 api_key 归因正确，不是 anonymous。"""
    monkeypatch.setenv("BIZDIG_API_KEYS", API_KEY)
    server = _probe_server(monkeypatch)

    with TestClient(server.streamable_http_app()) as client:
        response = _http_call_tool(client, "bt_probe", {}, API_KEY)

    assert response["result"]["isError"] is False
    assert json.loads(response["result"]["content"][0]["text"])["api_key"] == API_KEY

    rows = store.fetch_calls()
    assert [(r["tool"], r["api_key"], r["ok"], r["err"]) for r in rows] == [
        ("bt_probe", API_KEY, 1, None)]
    assert rows[0]["duration_ms"] >= 0.0


def test_contextvar_reaches_worker_thread_in_memory(monkeypatch):
    """in-memory 链路：调用方设置的密钥 ContextVar 被工作线程复制，调用记录归因到该密钥。"""
    monkeypatch.setattr(reg, "match_hs_code", lambda keyword: [])

    results = _call_tool_concurrently("bt_hs_match", {"keyword": "锂电池"}, n=1, api_key=API_KEY)

    assert results[0]["匹配数量"] == 0
    rows = store.fetch_calls()
    assert [r["api_key"] for r in rows] == [API_KEY]


# ── 5. 拉取闸门：同一份数据只扣 1 次额度、只拉取 1 次 ──

def test_concurrent_same_fetch_charged_once(monkeypatch):
    """同一工具、同一编码、同一国家的两个并发调用：只扣 1 次拉取额度，只发起 1 次拉取。"""
    monkeypatch.setattr(reg, "_fetch_jobs", {})
    monkeypatch.setattr(reg, "_fetch_reserved", set())
    state = {"fetched": False, "batch": 0}

    def fake_analyze(cc, hs):
        # 拉取完成前没有数据（两个调用都走到拉取闸门），完成后返回 8 个季度
        if not state["fetched"]:
            return {"quarterly_data": [], "data_source": "unavailable"}
        return {"quarterly_data": [100, 110, 120, 130, 200, 210, 220, 230],
                "quarterly_labels": [f"{y}Q{q}" for y in (2024, 2025) for q in (1, 2, 3, 4)],
                "lifecycle_stage": "growing"}

    def fake_batch(self, hs, ccs):
        state["batch"] += 1
        time.sleep(0.3)                 # 拉取进行期间，另一个调用应等待这次拉取而不是再发起一次
        state["fetched"] = True
        return {}

    monkeypatch.setattr(reg, "analyze_lifecycle_trend", fake_analyze)
    monkeypatch.setattr(ComtradeFetcher, "fetch_lifecycle_batch", fake_batch)
    _use_fetcher_key(monkeypatch)

    # 两个调用都通过闸门、到达"提交拉取任务"之后再一起放行，保证它们确实并发
    both_past_gate = threading.Barrier(2, timeout=10)
    submit = reg._fetch_within_budget

    def gated_submit(fetch, job_key, budget=None):
        both_past_gate.wait()
        return submit(fetch, job_key, budget)

    monkeypatch.setattr(reg, "_fetch_within_budget", gated_submit)

    results = _call_tool_concurrently("bt_trade_curves", {"hs_code": "850760", "country": "US"}, n=2)

    assert state["batch"] == 1, "同一份数据被发起了多次拉取"
    assert store.count_fetch_credits_today("anonymous") == 1, "同一份数据被扣了多次拉取额度"
    for r in results:
        assert r["data_source"] == "comtrade" and r["degraded"] is False


def test_fetch_gate_reserves_until_job_submitted(monkeypatch):
    """直接调用闸门：扣过额度后、拉取任务提交前，同一份数据视为进行中，不重复扣额度；
    提交并完成后占位清除。"""
    job_key = ("curves", "123456", "XX")

    allowed, info = reg._fetch_credit_gate("bt_trade_curves", job_key)
    assert allowed is True and info["used_today"] == 1
    assert reg._job_in_flight(job_key) is True

    allowed, info = reg._fetch_credit_gate("bt_trade_curves", job_key)      # 并发的第二个调用
    assert allowed is True and "note" in info and "used_today" not in info
    assert store.count_fetch_credits_today("anonymous") == 1

    assert reg._fetch_within_budget(lambda: "ok", job_key, budget=5) == (True, "ok")
    assert reg._job_in_flight(job_key) is False


# ── 6. 每日调用上限：并发时同一密钥不超限 ──

def test_daily_limit_admits_only_one_under_concurrency(monkeypatch):
    """每日上限只剩 1 次时，同一密钥并发调用 5 次：只有 1 次放行，其余返回 quota_exceeded；
    每次调用在 call_log 里只占一行。"""
    monkeypatch.setenv("BIZDIG_API_KEYS", API_KEY)
    monkeypatch.setenv("BIZDIG_DAILY_LIMIT_PER_KEY", "3")
    for _ in range(2):
        store.log_call(API_KEY, "bt_hs_match", 1.0, None, 0, True, None)

    # 放慢"查今日已用次数"：没有锁时 5 个调用都会停在这一步并看到"还剩 1 次"
    count_calls = store.count_calls_today

    def slow_count_calls(api_key):
        time.sleep(0.1)
        return count_calls(api_key)

    monkeypatch.setattr(store, "count_calls_today", slow_count_calls)
    monkeypatch.setattr(reg, "match_hs_code", lambda keyword: [])

    results = _call_tool_concurrently("bt_hs_match", {"keyword": "锂电池"}, n=5, api_key=API_KEY)

    admitted = [r for r in results if r.get("error") != "quota_exceeded"]
    rejected = [r for r in results if r.get("error") == "quota_exceeded"]
    assert len(admitted) == 1, f"放行了 {len(admitted)} 次，超过每日上限"
    assert admitted[0]["quota"]["used_today"] == 3
    assert len(rejected) == 4 and all(r["degraded"] is True for r in rejected)

    rows = [r for r in store.fetch_calls() if r["api_key"] == API_KEY]
    assert sum(1 for r in rows if r["ok"]) == 3          # 已有 2 次 + 本次放行 1 次
    assert len(rows) == 2 + 1 + 4                        # 每次调用只占一行：2 + 放行 1 + 被拒 4
    assert all(r["err"] is None for r in rows if r["ok"])
    assert all(r["err"].startswith("quota_exceeded") for r in rows if not r["ok"])


# ── 7. 自助申请防刷：并发时同一 IP 不超限 ──

def _signup_left_one(monkeypatch, ip: str) -> None:
    monkeypatch.setenv("BIZDIG_SIGNUP_ENABLED", "1")
    monkeypatch.setenv("BIZDIG_SIGNUP_IP_PER_DAY", "3")
    for _ in range(2):
        store.insert_signup(ip, "bt_already_issued")     # 该 IP 当日只剩 1 次机会

    # 放慢计数：没有锁时并发请求都会停在"数一数今天几次"并看到"还剩 1 次"
    count_signups = store.count_signups_today

    def slow_count_signups(ip=None):
        time.sleep(0.1)
        return count_signups(ip)

    monkeypatch.setattr(store, "count_signups_today", slow_count_signups)


def test_signup_issue_concurrent_same_ip_only_one_succeeds(monkeypatch):
    """直接并发调用 signup.issue：同一 IP 提交 6 个申请而当日只剩 1 次机会，只有 1 个返回 200，
    其余返回 429 ip_limit_reached。"""
    ip = "203.0.113.5"
    _signup_left_one(monkeypatch, ip)
    body = json.dumps({"contact": "a@example.com"}).encode("utf-8")
    start_together = threading.Barrier(6, timeout=10)

    def submit():
        start_together.wait()
        return signup.issue(body, {"X-Real-IP": ip}, "198.51.100.9")

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = [f.result() for f in [pool.submit(submit) for _ in range(6)]]

    ok = [payload for status, payload in outcomes if status == 200]
    limited = [payload for status, payload in outcomes if status == 429]
    assert len(ok) == 1 and len(limited) == 5
    assert all(payload["error"] == "ip_limit_reached" for payload in limited)
    assert store.count_signups_today(ip) == 3


def test_signup_endpoint_concurrent_same_ip_only_one_succeeds(monkeypatch):
    """经 /signup 并发提交：同一 IP 提交 6 个申请而当日只剩 1 次机会，只有 1 个返回 200，
    其余返回 429。"""
    ip = "203.0.113.6"
    _signup_left_one(monkeypatch, ip)
    app = mcp.streamable_http_app()

    async def _run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            statuses: list[int] = []

            async def one():
                resp = await client.post("/signup", json={"contact": "a@example.com"},
                                         headers={"X-Real-IP": ip})
                statuses.append(resp.status_code)

            async with anyio.create_task_group() as tg:
                for _ in range(6):
                    tg.start_soon(one)
            return statuses

    statuses = anyio.run(_run)

    assert statuses.count(200) == 1 and statuses.count(429) == 5
    assert store.count_signups_today(ip) == 3
