"""计量与观测层测试（v1：只记录、不拦截）
=========================================
覆盖:
  1. 工具调用 → call_log 落行、字段正确（ts/api_key/tool/duration/ok/err）
  2. cache_hit 推导：data_source=="cache"→1、comtrade→0、无字段→NULL
  3. comtrade_calls 复用 _daily_call_count 差值（含缓存路径 0）
  4. 工具异常：ok=0 + err 记录后原样上抛（MCP isError）
  5. metering DB 损坏 → 工具仍正常返回（观测层吞异常）
  6. gen_key：格式 bt_+32hex、落表、唯一、CLI
  7. 中间件：env ∪ api_keys 表，DB key 放行、无 key 401
  8. api_key ContextVar 归因（HTTP 侧同链路）
  9. stats 聚合与空库容错

所有测试经 conftest 的 autouse fixture 与真实 data/metering.sqlite 隔离。
"""
import json

import anyio
import pytest

from mcp.shared.memory import create_connected_server_and_client_session

from metering import gen_key, stats, store
from metering import instrument as instr
from server.main import mcp
from tools import comtrade_client
from tools.comtrade_client import ComtradeFetcher


def call_tool(name: str, args: dict) -> dict:
    """经 in-memory MCP 客户端调用工具并解析 JSON 返回。"""

    async def _run():
        async with create_connected_server_and_client_session(mcp) as session:
            await session.initialize()
            result = await session.call_tool(name, args)
            assert result.isError is False, \
                f"工具 {name} 返回错误: {result.content[0].text if result.content else result}"
            return json.loads(result.content[0].text)

    return anyio.run(_run)


# ── 1. 调用落库与字段 ──

def test_tool_calls_logged_and_fields():
    """两个工具各调一次 → call_log 恰好两行，字段逐项正确。"""
    assert store.fetch_calls() == []  # 起始为空（fixture 隔离）

    r1 = call_tool("bt_hs_match", {"keyword": "锂电池"})
    r2 = call_tool("bt_trade_curves", {"hs_code": "854330", "country": "JP"})

    assert r1["匹配数量"] > 0
    assert r2["data_source"] == "cache"  # JP/854330 本地缓存命中

    rows = store.fetch_calls()
    assert len(rows) == 2
    by_tool = {r["tool"]: r for r in rows}
    assert set(by_tool) == {"bt_hs_match", "bt_trade_curves"}

    for r in rows:
        assert r["api_key"] == "anonymous"      # in-memory 路径无 HTTP 头
        assert r["duration_ms"] >= 0.0
        assert r["ok"] == 1
        assert r["err"] is None
        assert r["ts"].startswith("20")        # UTC ISO-8601
        assert r["comtrade_calls"] == 0        # 缓存/本地路径 0 次配额消耗

    # cache_hit 推导：hs_match 返回无 data_source → NULL；curves 缓存命中 → 1
    assert by_tool["bt_hs_match"]["cache_hit"] is None
    assert by_tool["bt_trade_curves"]["cache_hit"] == 1


def test_cache_hit_zero_on_comtrade_path(monkeypatch):
    """实时拉取路径：data_source=="comtrade" → cache_hit=0，且配额差值正确。"""
    import server.tools_register as reg

    def fake_analyze(cc, hs):
        if fake_analyze.seen:
            return {"quarterly_data": [1] * 8}
        fake_analyze.seen = True
        return {"quarterly_data": []}

    fake_analyze.seen = False

    def fake_batch(self, hs, ccs):
        comtrade_client._daily_call_count += 3  # 模拟本次消耗 3 次 Comtrade 配额
        return {}

    monkeypatch.setattr(reg, "analyze_lifecycle_trend", fake_analyze)
    monkeypatch.setattr(ComtradeFetcher, "fetch_lifecycle_batch", fake_batch)
    monkeypatch.setattr(comtrade_client.get_fetcher(), "api_key", "test-key")

    r = call_tool("bt_trade_curves", {"hs_code": "850760", "country": "US"})

    assert r["data_source"] == "comtrade"
    row = store.fetch_calls()[-1]
    assert row["cache_hit"] == 0
    assert row["comtrade_calls"] == 3


def test_error_logged_ok0_and_reraised(monkeypatch):
    """工具抛异常 → 记 ok=0 + err 后原样上抛（MCP isError=True）。"""
    import server.tools_register as reg

    def boom(kw):
        raise RuntimeError("boom: 注入的工具层故障")

    monkeypatch.setattr(reg, "match_hs_code", boom)

    async def _run():
        async with create_connected_server_and_client_session(mcp) as session:
            await session.initialize()
            return await session.call_tool("bt_hs_match", {"keyword": "x"})

    result = anyio.run(_run)
    assert result.isError is True

    row = store.fetch_calls()[-1]
    assert row["tool"] == "bt_hs_match"
    assert row["ok"] == 0
    assert "boom: 注入的工具层故障" in row["err"]
    assert row["cache_hit"] is None


def test_corrupt_db_tools_still_work(monkeypatch, tmp_path):
    """metering DB 损坏（非 SQLite 字节流）→ 工具仍正常返回、不抛异常。"""
    corrupt = tmp_path / "corrupt.sqlite"
    corrupt.write_bytes(b"this is definitely NOT a sqlite database" * 32)
    monkeypatch.setattr(store, "_db_path", corrupt)

    r = call_tool("bt_hs_match", {"keyword": "锂电池"})  # 不应抛异常
    assert r["匹配数量"] > 0

    r2 = call_tool("bt_industry_map", {"keyword": "光伏"})
    assert r2["HS匹配数量"] > 0


# ── 2. gen_key ──

def test_gen_key_format_persist_unique():
    """key 格式 bt_+32hex、落 api_keys 表、两次生成不重复、key_exists 生效。"""
    import re
    k1 = gen_key.generate_key("测试客户A")
    assert re.fullmatch(r"bt_[0-9a-f]{32}", k1)
    assert store.key_exists(k1)

    labels = {k[0]: k[1] for k in store.get_all_keys()}
    assert labels[k1] == "测试客户A"

    k2 = gen_key.generate_key("测试客户B")
    assert k2 != k1
    assert len(store.get_all_keys()) == 2


def test_gen_key_cli(capsys):
    """python -m metering.gen_key "标签" 的 main 入口：打印 key 与标签。"""
    rc = gen_key.main(["CLI", "标签"])  # 支持空格标签拼接
    out = capsys.readouterr().out
    assert rc == 0
    assert "bt_" in out and "CLI 标签" in out
    assert store.key_exists(out.splitlines()[0].split("key: ")[1])


# ── 3. 中间件 env ∪ 表 ──

def _http_call(headers: list[tuple[bytes, bytes]]) -> dict:
    """最小 ASGI 驱动 ApiKeyMiddleware（不经 FastMCP 的 session manager，
    规避 SDK 单例"run() 只能一次"的限制）。

    返回 {"passed": 是否到达业务 app, "status": 401 或 None,
          "api_key": 业务 app 里读到的 ContextVar 归因值}。
    """
    from server.main import ApiKeyMiddleware
    seen = {"passed": False, "status": None, "api_key": None}

    async def app(scope, receive, send):
        seen["passed"] = True
        seen["api_key"] = instr.get_api_key()  # 与 instrument 同一读取链路

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            seen["status"] = message["status"]

    async def run():
        await ApiKeyMiddleware(app)({"type": "http", "headers": headers},
                                    receive, send)

    anyio.run(run)
    return seen


def test_middleware_env_union_db_key(monkeypatch):
    """api_keys 表中的 key 也有效：表非空且 env 未配置 → 无 key 401、表 key 放行
    且 ContextVar 归因正确；env key 与表 key 同时有效（并集）。"""
    db_key = gen_key.generate_key("表内客户")
    monkeypatch.delenv("BIZDIG_API_KEYS", raising=False)

    # 1) env 未配置但表非空 → 无 key 请求 401
    r1 = _http_call([])
    assert not r1["passed"] and r1["status"] == 401

    # 2) 表内 key → 放行 + 归因（HTTP 中间件 → ContextVar → instrument）
    r2 = _http_call([(b"x-api-key", db_key.encode("latin-1"))])
    assert r2["passed"] and r2["status"] is None
    assert r2["api_key"] == db_key

    # 3) env key（并集的另一端）→ 放行
    monkeypatch.setenv("BIZDIG_API_KEYS", "env-only-key")
    r3 = _http_call([(b"x-api-key", b"env-only-key")])
    assert r3["passed"]


def test_api_key_contextvar_attribution():
    """set_api_key 后调用工具 → call_log 该行 api_key 归因正确。"""
    token = instr._api_key_ctx.set("bt_ctxattr0000000000000000000000ff")
    try:
        call_tool("bt_hs_match", {"keyword": "锂电池"})
    finally:
        instr._api_key_ctx.reset(token)
    row = store.fetch_calls()[-1]
    assert row["api_key"] == "bt_ctxattr0000000000000000000000ff"
    assert row["ok"] == 1


# ── 4. stats 聚合 ──

def _insert_sample_calls():
    store.insert_api_key("bt_aaaaaaaaaaaaaaaaaaaaaaaaaaaaa123456", "客户A")
    store.log_call("bt_aaaaaaaaaaaaaaaaaaaaaaaaaaaaa123456", "bt_hs_match",
                   12.5, None, 0, True, None)
    store.log_call("bt_aaaaaaaaaaaaaaaaaaaaaaaaaaaaa123456", "bt_trade_curves",
                   88.0, 1, 2, True, None)
    store.log_call("anonymous", "bt_bilateral", 5.0, 0, 1, False,
                   "QuotaExhausted: daily limit")


def test_stats_report_aggregation(capsys):
    """总量/日调用量/命中率/配额消耗/按 Key/按工具 逐项聚合正确。"""
    _insert_sample_calls()

    rc = stats.main([])
    out = capsys.readouterr().out
    assert rc == 0
    assert "总调用量: 3 次 | 成功 2 | 失败 1" in out
    assert "Comtrade 总消耗: 3 次" in out
    # 可判定 2 次（cache_hit 1/0），命中 1 次 → 50.0%
    assert "50.0%" in out and "2 次中 1 次命中" in out
    # 按 Key：key 后 6 位 + 标签
    assert "…123456  [客户A]" in out
    assert "…nymous  [未认证]" in out
    # 按工具
    assert "bt_hs_match" in out and "bt_bilateral" in out
    # 日调用量（ts 均为今天）出现一行今日日期
    assert str(store.fetch_calls()[0]["ts"])[:10] in out


def test_stats_date_filter_and_empty_db(capsys):
    """空库不崩；日期范围外 → 0 行；CLI --from/--to 透传。"""
    report = stats.build_report()
    assert "总调用量: 0 次" in report
    assert "（无）" in report

    _insert_sample_calls()
    empty = stats.build_report("2000-01-01", "2000-01-02")
    assert "总调用量: 0 次" in empty

    today = store.fetch_calls()[0]["ts"][:10]
    rc = stats.main(["--from", today, "--to", today])
    assert rc == 0
    assert "总调用量: 3 次" in capsys.readouterr().out


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
