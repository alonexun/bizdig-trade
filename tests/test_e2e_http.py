"""端到端 HTTP 联调测试（模拟 WorkBuddy 宿主行为）
================================================
以子进程真实启动 server.main（Streamable HTTP，BIZDIG_PORT=8899），用官方
SDK 的 streamable-http 客户端连 http://127.0.0.1:8899/mcp 走完整链路：

    "燃料电池" → bt_hs_match → bt_market_screen(东南亚)
              → bt_trade_curves(选一个市场) → bt_bilateral
              → bt_industry_map("氢能") → bt_validate

验证点:
  1. X-API-Key 鉴权链路：无效 key 401、有效 key 放行
  2. 每步返回结构含预期键（成功与降级两种形态都校验）
  3. 调用记录落真实 data/metering.sqlite 的 call_log（api_key 归因 + ok=1），
     且 `python -m metering.stats` 能看到这些调用
  4. 缓存命中路径（JP/854330）0 次 API 调用、不消耗 Comtrade 配额

网络策略（默认零真实外部调用，保护 UN Comtrade 每日额度）:
  - 仅当 BIZDIG_REAL_API=1、bizdig-trade/.env（或环境变量）有 COMTRADE_API_KEY、
    comtradeapi.un.org 可达且当日剩余额度不少于 50 次时，子进程才注入真实 key，
    bt_bilateral / bt_trade_curves 走真实 UN Comtrade
  - 其余情况 → 子进程以无 key 模式启动，网络步骤断言确定性降级
    （degraded=true + 中文说明）

注意: 本测试读写真实 data/metering.sqlite（*.sqlite 已 gitignore），
与 conftest 的临时库隔离 fixture 互不影响（本文件用裸 sqlite3 查询真实库）；
贸易数据库与配额计数则通过环境变量指向临时目录，不污染真实数据。
"""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

PROJ_ROOT = Path(__file__).resolve().parent.parent
PORT = 8899
API_KEY = "e2e-http-key-8899ab"          # 仅本测试使用的假 key（经 env 白名单生效）
URL = f"http://127.0.0.1:{PORT}/mcp"
REAL_DB = PROJ_ROOT / "data" / "metering.sqlite"
REAL_MIN_REMAINING = 50                  # 当日剩余额度低于此值时不走真实接口

SEA_WHITELIST = {"VN", "SG", "MY", "TH", "ID", "PH", "MM", "KH", "LA", "BN"}
BT_TOOLS = {"bt_hs_match", "bt_market_screen", "bt_trade_curves",
            "bt_bilateral", "bt_industry_map", "bt_validate"}


# ── 工具函数 ──

def _load_env_file(path: Path) -> dict:
    """极简 .env 解析（KEY=VALUE，忽略注释与空行）。"""
    env = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def _tcp_ok(host: str, port: int, timeout: float = 5.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _wait_port(port: int, timeout: float = 60.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _tcp_ok("127.0.0.1", port, timeout=1.0):
            return True
        time.sleep(0.3)
    return False


def _db_max_id() -> int:
    """读取真实 metering DB 的当前最大 call_log.id（库不存在则 0）。"""
    if not REAL_DB.exists():
        return 0
    try:
        with sqlite3.connect(str(REAL_DB), timeout=10) as conn:
            row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM call_log").fetchone()
            return int(row[0])
    except sqlite3.Error:
        return 0


def _log_tail(path: Path, n: int = 30) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-n:])
    except OSError:
        return "(日志不可读)"


# ── 服务端 fixture：子进程启动 / 端口就绪 / 结束回收 ──

@pytest.fixture(scope="module")
def server_ctx():
    env_file = _load_env_file(PROJ_ROOT / ".env")
    comtrade_key = env_file.get("COMTRADE_API_KEY") or \
        os.environ.get("COMTRADE_API_KEY", "")
    # 只有显式开启 BIZDIG_REAL_API=1、有 key、接口可达且当日剩余额度充足时才走真实接口；
    # 否则无 key 模式（降级路径确定性），默认运行 pytest 不产生任何真实外部调用
    network_ok = False
    if os.environ.get("BIZDIG_REAL_API") == "1" and comtrade_key \
            and _tcp_ok("comtradeapi.un.org", 443, timeout=8):
        from tools import comtrade_client
        quota = comtrade_client._load_quota_state_from(
            PROJ_ROOT / "data" / "cache" / "comtrade_quota.json")
        used = quota[1] if quota[0] == datetime.now(timezone.utc).strftime("%Y-%m-%d") else 0
        remaining = comtrade_client.ComtradeFetcher.DAILY_QUOTA_HARD_LIMIT - used
        network_ok = remaining >= REAL_MIN_REMAINING

    if _tcp_ok("127.0.0.1", PORT, timeout=1.0):
        pytest.skip(f"端口 {PORT} 已被占用，无法启动独立 E2E 服务")

    env = dict(os.environ)
    env["BIZDIG_PORT"] = str(PORT)
    env["BIZDIG_API_KEYS"] = API_KEY
    env["BIZDIG_DAILY_LIMIT_PER_KEY"] = "0"   # e2e 测链路不测限额（限额有专项测试）；
                                              # 子进程用真实 metering 库，历史累积计数
                                              # 不能影响链路断言
    env["BIZDIG_FETCH_LIMIT_PER_KEY"] = "0"   # 拉取额度同样不在链路测试里拦截
    # 贸易数据库与配额计数指向临时目录：子进程不读写真实贸易数据
    env["BIZDIG_CACHE_DIR"] = tempfile.mkdtemp(prefix="bizdig_e2e_cache_")
    env["BIZDIG_TRADE_DB"] = str(Path(env["BIZDIG_CACHE_DIR"]) / "trade_cache.sqlite")
    env.pop("COMTRADE_API_KEY", None)
    if network_ok:
        env["COMTRADE_API_KEY"] = comtrade_key

    baseline_id = _db_max_id()
    log_path = Path(tempfile.gettempdir()) / f"bizdig_e2e_server_{os.getpid()}.log"
    with open(log_path, "w", encoding="utf-8") as logf:
        proc = subprocess.Popen(
            [sys.executable, "-m", "server.main"],
            cwd=str(PROJ_ROOT), env=env,
            stdout=logf, stderr=subprocess.STDOUT)

    try:
        if not _wait_port(PORT, timeout=60):
            pytest.fail(
                f"服务 60s 内未在 127.0.0.1:{PORT} 就绪。服务日志尾:\n"
                f"{_log_tail(log_path)}")
        yield {"url": URL, "api_key": API_KEY, "network_ok": network_ok,
               "baseline_id": baseline_id, "log_path": log_path}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


# ── MCP 客户端调用（streamable-http，模拟 WorkBuddy 宿主） ──

def _call_chain(server_ctx, steps):
    """steps: [(tool_name, args), ...] → [返回 dict, ...]（单会话顺序执行）。"""
    import anyio
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    headers = {"X-API-Key": server_ctx["api_key"]}

    async def _run():
        out = []
        async with streamablehttp_client(server_ctx["url"], headers=headers,
                                         timeout=300) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                for name, args in steps:
                    result = await session.call_tool(name, args)
                    assert result.isError is False, (
                        f"工具 {name} 返回错误: "
                        f"{result.content[0].text if result.content else result}")
                    out.append(json.loads(result.content[0].text))
        return out

    return anyio.run(_run)


# ── 1. 鉴权：无效 key 被拒（401 + 中文说明） ──

def test_unauthorized_key_rejected_over_http(server_ctx):
    """无效 X-API-Key → HTTP 401 + JSON 错误说明（真实 TCP 链路，非 mock）。"""
    import requests
    init_body = {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                   "clientInfo": {"name": "e2e-test", "version": "1.0"}},
    }
    r = requests.post(
        server_ctx["url"], json=init_body, timeout=15,
        headers={"Accept": "application/json, text/event-stream",
                 "X-API-Key": "wrong-key-should-fail"})
    assert r.status_code == 401
    assert "X-API-Key" in r.json()["message"]


# ── 2. 完整链路：6 工具顺序调用 + 结构断言 + 计量断言 ──

def test_full_chain_over_http(server_ctx):
    """模拟宿主完整业务链路，并验证 metering 记录与 stats CLI 可见性。"""
    # 两段式执行：第一段拿 hs_match + screen 结果；
    # 第二段依据 screen 排名第一的市场（宿主行为）跑剩余工具。
    first = _call_chain(server_ctx, [
        ("bt_hs_match", {"keyword": "燃料电池"}),
        ("bt_hs_match", {"keyword": "850780"}),
        ("bt_market_screen", {"hs_code": "850780", "region": "东南亚"}),
    ])
    r_fuelcell, r_code, r_screen = first

    market = r_screen["市场列表"][0]["国家代码"]

    second = _call_chain(server_ctx, [
        ("bt_trade_curves", {"hs_code": "850780", "country": market}),
        ("bt_trade_curves", {"hs_code": "854330", "country": "JP"}),
        ("bt_bilateral", {"hs_code": "850780", "country": market}),
        ("bt_industry_map", {"keyword": "氢能"}),
        ("bt_validate", {
            "hs_code": "850780", "country": market,
            "metrics": {
                "industry_clusters": [{"city": "深圳"}, {"city": "宁德"}],
                "merchants": [{"name": "宁德时代"}],
            }}),
    ])
    r_curves, r_curves_jp, r_bilateral, r_industry, r_validate = second

    # ── 步骤 1 断言：燃料电池（当前词表无匹配 → 空列表 + 建议，不报错） ──
    for key in ("关键词", "匹配数量", "匹配结果", "建议"):
        assert key in r_fuelcell, f"bt_hs_match 缺少键 {key}"
    assert r_fuelcell["关键词"] == "燃料电池"
    if r_fuelcell["匹配数量"] == 0:
        assert len(r_fuelcell["建议"]) >= 3, "无匹配时应给出改写建议"

    # ── 步骤 1b 断言：显式编码 850780 字面通道命中 ──
    assert any(m["hs_code"] == "850780" for m in r_code["匹配结果"])
    assert r_code["匹配结果"][0]["匹配通道"] == "字面"

    # ── 步骤 2 断言：东南亚候选市场 ──
    for key in ("hs_code", "市场数量", "市场列表", "说明"):
        assert key in r_screen, f"bt_market_screen 缺少键 {key}"
    assert r_screen["市场数量"] >= 5
    assert all(m["国家代码"] in SEA_WHITELIST for m in r_screen["市场列表"])
    for m in r_screen["市场列表"]:
        for key in ("国家代码", "国家", "GDP_usd", "人均GDP_usd",
                    "GDP增长率_pct", "进口规模_usd", "生命周期阶段", "评分"):
            assert key in m, f"市场列表缺键 {key}"
        assert 0 <= m["评分"] <= 1

    # ── 步骤 3 断言：选定市场的贸易双曲线（结构 + 数据源口径） ──
    for key in ("hs_code", "国家代码", "进口季度数据", "进口季度标签",
                "中国出口季度数据", "中国出口季度标签", "全球进口季度数据",
                "yoy_growth_rate", "lifecycle_stage", "data_source", "degraded", "说明"):
        assert key in r_curves, f"bt_trade_curves 缺少键 {key}"
    assert r_curves["hs_code"] == "850780"
    assert r_curves["国家代码"] == market
    if server_ctx["network_ok"]:
        assert r_curves["data_source"] in ("cache", "comtrade", "unavailable")
        if r_curves["data_source"] in ("cache", "comtrade"):
            assert r_curves["degraded"] is False
            assert len(r_curves["进口季度数据"]) > 0
            assert r_curves["yoy_growth_rate"] is not None
    else:
        # 无 key 模式：该 (market, 850780) 无本地缓存 → 确定性降级
        assert r_curves["data_source"] == "unavailable"
        assert r_curves["degraded"] is True
        assert "COMTRADE_API_KEY" in r_curves["说明"]

    # ── 步骤 3b 断言：JP/854330 本地缓存命中（0 配额，网络无关确定性） ──
    assert r_curves_jp["data_source"] == "cache"
    assert r_curves_jp["degraded"] is False
    assert len(r_curves_jp["进口季度数据"]) > 0
    assert r_curves_jp["lifecycle_stage"] in ("growing", "stable", "declining")
    assert "不消耗" in r_curves_jp["说明"]

    # ── 步骤 4 断言：双边贸易额 ──
    for key in ("hs_code", "国家代码", "目标国自华进口额_usd", "年度",
                "数据口径", "data_source", "degraded", "说明"):
        assert key in r_bilateral, f"bt_bilateral 缺少键 {key}"
    assert "mirror" in r_bilateral["数据口径"]
    if server_ctx["network_ok"]:
        assert r_bilateral["data_source"] in ("cache", "comtrade", "unavailable")
        if r_bilateral["data_source"] in ("cache", "comtrade"):
            assert r_bilateral["degraded"] is False
            assert r_bilateral["目标国自华进口额_usd"] > 0
            assert r_bilateral["年度"]
    else:
        assert r_bilateral["degraded"] is True
        assert "COMTRADE_API_KEY" in r_bilateral["说明"]

    # ── 步骤 5 断言：氢能产业集群（结构键，不预设词表内容） ──
    for key in ("关键词", "HS匹配数量", "主要行业", "行业章节",
                "产业集群", "集聚统计", "建议"):
        assert key in r_industry, f"bt_industry_map 缺少键 {key}"
    assert r_industry["关键词"] == "氢能"
    assert isinstance(r_industry["产业集群"], list)
    assert isinstance(r_industry["集聚统计"], dict)
    assert "total_parks" in r_industry["集聚统计"]

    # ── 步骤 6 断言：交叉验证 + 综合置信度 ──
    for key in ("hs_code", "国家代码", "匹配行业", "交叉验证", "商家验证",
                "综合置信度", "本地集群统计", "目标国贸易缓存命中", "说明"):
        assert key in r_validate, f"bt_validate 缺少键 {key}"
    assert r_validate["交叉验证"]["total_ai"] == 2
    assert 0 <= r_validate["综合置信度"]["score"] <= 1
    assert r_validate["综合置信度"]["level"] in ("high", "medium", "low")
    assert isinstance(r_validate["目标国贸易缓存命中"], bool)

    # ── 计量断言 1：8 次调用全部落真实 call_log，api_key 归因正确 ──
    baseline = server_ctx["baseline_id"]
    with sqlite3.connect(str(REAL_DB), timeout=10) as conn:
        rows = conn.execute(
            "SELECT tool, api_key, ok, err FROM call_log WHERE id > ? "
            "ORDER BY id", (baseline,)).fetchall()
    assert len(rows) >= 8, f"预期至少 8 条新调用记录，实际 {len(rows)}: {rows}"
    tools_seen = {r[0] for r in rows}
    assert BT_TOOLS.issubset(tools_seen), (
        f"6 个 bt_ 工具应都有调用记录，实际: {sorted(tools_seen)}")
    for tool, api_key, ok, err in rows:
        assert api_key == API_KEY, f"{tool} 的 api_key 归因错误: {api_key}"
        assert ok == 1, f"{tool} 调用失败: {err}"

    # ── 计量断言 2：python -m metering.stats 能看到这些调用 ──
    stats = subprocess.run(
        [sys.executable, "-m", "metering.stats"],
        cwd=str(PROJ_ROOT), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120)
    assert stats.returncode == 0, (
        f"metering.stats 退出码 {stats.returncode}\n{stats.stderr}")
    for tool in BT_TOOLS:
        assert tool in stats.stdout, f"metering.stats 输出未见 {tool}"
    # 按 Key 分布应展示本测试 key 的后 6 位
    assert API_KEY[-6:] in stats.stdout


if __name__ == "__main__":
    pytest.main([__file__, "-v", "-s"])
