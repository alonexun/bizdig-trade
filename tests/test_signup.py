"""自助申请入口（/signup）测试
==============================
覆盖:
  1. 默认关闭：页面无表单、POST 403、不签发
  2. 开启后签发 bt_ Key（source=signup、记录联系方式并剔除控制字符），Key 可通过 X-API-Key 鉴权
  3. 防刷：单 IP 日限 429、全局日上限 429
  4. IP 解析：X-Real-IP → X-Forwarded-For 首项 → 连接对端地址
  5. 请求体校验：非法 JSON / 非对象 / contact 超长 / 请求体过大 / 嵌套过深 → 400
  6. 豁免范围：仅 /signup；/mcp 与 /signup/ 无 Key 仍 401
  7. 真实 HTTP 端到端：自助签发的 Key 经 /mcp 列出 6 个 bt_ 工具

前 6 组用 Starlette TestClient 直驱 ASGI 应用（不跑 lifespan）；
第 7 组以子进程真实起服务，用官方 SDK 客户端走完整链路。
"""
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import anyio
import pytest
import requests
from starlette.testclient import TestClient

from metering import limits, store
from server.main import mcp

PROJ_ROOT = Path(__file__).resolve().parent.parent
E2E_PORT = 8898
EXISTING_KEY = "bt_existing00000000000000000000000001aa"


@pytest.fixture
def client(monkeypatch):
    """不带 lifespan 的 TestClient；表内先放一个 key 使鉴权集合非空。"""
    store.insert_api_key(EXISTING_KEY, "已有客户")
    monkeypatch.delenv("BIZDIG_API_KEYS", raising=False)
    monkeypatch.delenv("BIZDIG_SIGNUP_URL", raising=False)
    return TestClient(mcp.streamable_http_app(), client=("198.51.100.9", 50000))


def _issued_keys() -> list[dict]:
    return [m for m in store.get_all_key_meta() if m["key"] != EXISTING_KEY]


# ── 1. 默认关闭 ──

def test_disabled_by_default(client):
    r = client.get("/signup")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "暂未开放" in r.text
    assert 'id="signup-form"' not in r.text
    assert "<link" not in r.text and 'src="http' not in r.text   # 自包含，无外部资源

    r = client.post("/signup", json={"contact": "a@example.com"})
    assert r.status_code == 403 and r.json()["error"] == "signup_disabled"
    assert _issued_keys() == []


def test_enabled_page_has_form_and_limit(client, monkeypatch):
    monkeypatch.setenv("BIZDIG_SIGNUP_ENABLED", "1")
    html = client.get("/signup").text
    assert 'id="signup-form"' in html
    assert "暂未开放" not in html
    assert "__DAILY_LIMIT__" not in html and "__FORM__" not in html


def test_signup_page_disables_button_while_submitting(client, monkeypatch):
    """申请页脚本：点击提交后先禁用按钮再发请求（双击会签发两个 Key），请求结束后恢复。"""
    monkeypatch.setenv("BIZDIG_SIGNUP_ENABLED", "1")
    script = client.get("/signup").text.split("<script>", 1)[1]
    assert "disabled = true" in script.split("fetch(", 1)[0]   # 发请求之前已禁用
    assert "disabled = false" in script                        # 请求成功或失败后恢复


# ── 2. 开启后签发 ──

def test_signup_issues_key_with_default_quota(client, monkeypatch):
    monkeypatch.setenv("BIZDIG_SIGNUP_ENABLED", "1")
    r = client.post("/signup", json={"contact": "a@example.com"})

    assert r.status_code == 200
    payload = r.json()
    assert set(payload) == {"api_key", "daily_limit"}
    assert payload["daily_limit"] == limits.get_daily_limit()

    meta = store.get_key_meta(payload["api_key"])
    assert meta["source"] == "signup" and meta["contact"] == "a@example.com"
    assert meta["daily_limit"] is None                 # 跟随全局默认
    assert store.count_signups_today() == 1


def test_contact_control_chars_stripped(client, monkeypatch):
    """联系方式里的控制字符（换行、回车、制表符等，Unicode 类别 Cc）入库前剔除。

    联系方式会原样出现在运营统计报告里，带换行的内容可以在报告里伪造一行。
    """
    monkeypatch.setenv("BIZDIG_SIGNUP_ENABLED", "1")
    contact = "a@example.com\n\r微信: wx\t123\x00\x7f\x9b"
    r = client.post("/signup", json={"contact": contact})

    assert r.status_code == 200
    meta = store.get_key_meta(r.json()["api_key"])
    assert meta["contact"] == "a@example.com微信: wx123"    # 普通空格保留


def test_signed_up_key_passes_api_key_middleware(client, monkeypatch):
    """自助签发的 Key 立即具备鉴权效力（表 ∪ env 的表侧）。"""
    monkeypatch.setenv("BIZDIG_SIGNUP_ENABLED", "1")
    key = client.post("/signup", json={}).json()["api_key"]

    assert client.post("/mcp", headers={"X-API-Key": "wrong"}).status_code == 401
    seen = _drive_middleware(key)
    assert seen["passed"] is True and seen["api_key"] == key


def _drive_middleware(key: str) -> dict:
    """最小 ASGI 驱动 ApiKeyMiddleware（不进 session manager）。"""
    from metering import instrument
    from server.main import ApiKeyMiddleware
    seen = {"passed": False, "status": None, "api_key": None}

    async def app(scope, receive, send):
        seen["passed"] = True
        seen["api_key"] = instrument.get_api_key()

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            seen["status"] = message["status"]

    async def run():
        await ApiKeyMiddleware(app)(
            {"type": "http", "path": "/mcp",
             "headers": [(b"x-api-key", key.encode("latin-1"))]},
            receive, send)

    anyio.run(run)
    return seen


# ── 3. 防刷 ──

def test_ip_daily_limit(client, monkeypatch):
    monkeypatch.setenv("BIZDIG_SIGNUP_ENABLED", "1")
    monkeypatch.setenv("BIZDIG_SIGNUP_IP_PER_DAY", "3")
    for _ in range(3):
        assert client.post("/signup", json={}).status_code == 200
    r = client.post("/signup", json={})
    assert r.status_code == 429 and r.json()["error"] == "ip_limit_reached"
    assert len(_issued_keys()) == 3                 # 第 4 次未签发


def test_global_daily_cap(client, monkeypatch):
    monkeypatch.setenv("BIZDIG_SIGNUP_ENABLED", "1")
    monkeypatch.setenv("BIZDIG_SIGNUP_DAILY_CAP", "2")
    for ip in ("203.0.113.1", "203.0.113.2"):
        r = client.post("/signup", json={}, headers={"X-Real-IP": ip})
        assert r.status_code == 200
    r = client.post("/signup", json={}, headers={"X-Real-IP": "203.0.113.3"})
    assert r.status_code == 429 and r.json()["error"] == "daily_cap_reached"


def test_ip_resolution_order(client, monkeypatch):
    """X-Real-IP 优先；其次 X-Forwarded-For 首项；都没有用连接对端地址。"""
    monkeypatch.setenv("BIZDIG_SIGNUP_ENABLED", "1")
    monkeypatch.setenv("BIZDIG_SIGNUP_IP_PER_DAY", "1")
    real = {"X-Real-IP": "203.0.113.7", "X-Forwarded-For": "10.0.0.1"}
    assert client.post("/signup", json={}, headers=real).status_code == 200
    assert client.post("/signup", json={}, headers=real).status_code == 429

    xff = {"X-Forwarded-For": "203.0.113.8, 10.0.0.1"}
    assert client.post("/signup", json={}, headers=xff).status_code == 200
    assert client.post("/signup", json={}, headers=xff).status_code == 429

    assert client.post("/signup", json={}).status_code == 200        # 对端 198.51.100.9
    assert client.post("/signup", json={}).status_code == 429


# ── 4. 请求体校验 ──

def test_invalid_request_body(client, monkeypatch):
    monkeypatch.setenv("BIZDIG_SIGNUP_ENABLED", "1")
    long_contact = client.post("/signup", json={"contact": "x" * 101})
    not_json = client.post("/signup", content=b"not json",
                           headers={"Content-Type": "application/json"})
    not_object = client.post("/signup", json=["a"])
    wrong_type = client.post("/signup", json={"contact": 123})
    too_large = client.post("/signup", content=b'{"contact":"' + b"x" * 5000,
                            headers={"Content-Type": "application/json"})
    for r in (long_contact, not_json, not_object, wrong_type, too_large):
        assert r.status_code == 400 and r.json()["error"] == "invalid_request"
    assert _issued_keys() == []


def test_deeply_nested_json_rejected(client, monkeypatch):
    """请求体为 4000 个 "["（嵌套过深）→ 400 invalid_request，提示语与其他不合法请求体一致。"""
    monkeypatch.setenv("BIZDIG_SIGNUP_ENABLED", "1")
    headers = {"Content-Type": "application/json"}
    deep = client.post("/signup", content=b"[" * 4000, headers=headers)
    not_json = client.post("/signup", content=b"not json", headers=headers)

    assert deep.status_code == 400 and deep.json()["error"] == "invalid_request"
    assert deep.json()["message"] == not_json.json()["message"]
    assert _issued_keys() == []


# ── 5. 豁免范围 ──

def test_only_signup_path_is_public(client):
    assert client.get("/signup").status_code == 200
    assert client.post("/mcp", json={}).status_code == 401
    assert client.get("/signup/").status_code == 401     # 仅精确路径豁免


def test_terms_and_privacy_pages_public(client):
    """/terms 与 /privacy 为公开静态页：免鉴权可访问，含运营主体与联系邮箱。"""
    terms = client.get("/terms")
    privacy = client.get("/privacy")
    assert terms.status_code == 200 and privacy.status_code == 200
    assert "德斯氢能科技(苏州)有限公司" in terms.text
    assert "cz.xun@xinotec.com" in terms.text
    assert "UN Comtrade" in terms.text                      # 数据来源与上游条款
    assert "cz.xun@xinotec.com" in privacy.text
    assert "不记录对话内容" in privacy.text or "不记录" in privacy.text


# ── 6. 真实 HTTP 端到端 ──

def _tcp_ok(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def test_signed_up_key_lists_tools_over_http(tmp_path):
    """子进程起服务：无 Key 申请 → 用新 Key 连 /mcp 列出 6 个 bt_ 工具。"""
    if _tcp_ok("127.0.0.1", E2E_PORT):
        pytest.skip(f"端口 {E2E_PORT} 已被占用")

    db_path = tmp_path / "signup_e2e.sqlite"
    boot = (
        f"import sys; sys.path.insert(0, {str(PROJ_ROOT)!r}); "
        f"from metering import store; store.set_db_path({str(db_path)!r}); "
        "from server.main import mcp; mcp.run(transport='streamable-http')"
    )
    env = dict(os.environ)
    env.update(BIZDIG_PORT=str(E2E_PORT), BIZDIG_SIGNUP_ENABLED="1",
               BIZDIG_DAILY_LIMIT_PER_KEY="20")
    for name in ("BIZDIG_API_KEYS", "COMTRADE_API_KEY"):
        env.pop(name, None)

    base = f"http://127.0.0.1:{E2E_PORT}"
    log_path = Path(tempfile.gettempdir()) / "bizdig_signup_e2e.log"
    with open(log_path, "w", encoding="utf-8") as logf:
        proc = subprocess.Popen([sys.executable, "-c", boot], cwd=str(PROJ_ROOT),
                                env=env, stdout=logf, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not _tcp_ok("127.0.0.1", E2E_PORT):
            time.sleep(0.3)
        assert _tcp_ok("127.0.0.1", E2E_PORT), "服务 60s 内未就绪"

        assert requests.get(f"{base}/signup", timeout=15).status_code == 200
        r = requests.post(f"{base}/signup", json={"contact": "e2e@example.com"},
                          timeout=15)
        assert r.status_code == 200
        key = r.json()["api_key"]
        assert r.json()["daily_limit"] == 20

        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                           "clientInfo": {"name": "no-key", "version": "1.0"}}}
        deny = requests.post(f"{base}/mcp", json=init, timeout=15,
                             headers={"Accept": "application/json, text/event-stream"})
        assert deny.status_code == 401
        names = _tool_names(f"{base}/mcp", key)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

    assert names == {"bt_hs_match", "bt_hs_browse", "bt_market_screen", "bt_trade_curves",
                     "bt_bilateral", "bt_industry_map", "bt_validate", "bt_cbam", "bt_report"}


def _tool_names(url: str, api_key: str) -> set[str]:
    """官方 SDK 的 streamable-http 客户端列工具（服务须在途）。"""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def _run():
        async with streamablehttp_client(url, headers={"X-API-Key": api_key},
                                         timeout=60) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return {t.name for t in (await session.list_tools()).tools}

    return anyio.run(_run)
