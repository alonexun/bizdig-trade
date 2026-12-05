"""免费额度限额（metering.limits）与 Comtrade 配额/缓存持久化测试。"""
import json

import pytest

from metering import instrument, limits, store
from tools import comtrade_client


@pytest.fixture(autouse=True)
def _reset_api_key_ctx():
    """测试后清空 api_key ContextVar，防止泄漏到其他测试。"""
    yield
    instrument.set_api_key("")


# ── 每日额度护栏：默认禁止真实外部请求 ──

def test_default_run_blocks_real_comtrade_request():
    """未设置 BIZDIG_REAL_API=1 时，对 UN Comtrade 接口的真实请求直接报错（保护每日额度）。"""
    import os
    import requests

    assert os.environ.get("BIZDIG_REAL_API") != "1", "本测试仅在默认模式（未开启真实接口）下有意义"
    with pytest.raises(RuntimeError, match="已拦截"):
        requests.get(comtrade_client.ComtradeFetcher._api_url("A"), timeout=5)


# ── 限额拦截 ──

def _echo_tool(value="ok"):
    """被测工具桩：正常时返回固定 dict。"""
    return {"result": value, "data_source": "comtrade"}


def test_first_calls_pass_and_attach_quota(monkeypatch):
    monkeypatch.setenv("BIZDIG_DAILY_LIMIT_PER_KEY", "5")
    store.insert_api_key("bt_testkey_first", "quota-test")  # 先签发（生产为 gen_key）
    instrument.set_api_key("bt_testkey_first")
    tool = limits.limit_tool(instrument.instrument_tool(_echo_tool), "bt_echo")

    r1 = tool()
    assert r1["result"] == "ok"
    assert r1["quota"]["used_today"] == 1
    assert r1["quota"]["daily_limit"] == 5
    assert "notice" in r1["quota"]          # 当日首次 → 使用前提示

    r2 = tool()
    assert r2["quota"]["used_today"] == 2
    assert "notice" not in r2["quota"]      # 非首次不再附提示


def test_quota_exceeded_blocks_tool(monkeypatch):
    monkeypatch.setenv("BIZDIG_DAILY_LIMIT_PER_KEY", "2")
    store.insert_api_key("bt_testkey_block", "quota-test")  # 先签发（生产为 gen_key）
    instrument.set_api_key("bt_testkey_block")
    calls = {"n": 0}

    def counting_tool():
        calls["n"] += 1
        return _echo_tool()

    tool = limits.limit_tool(instrument.instrument_tool(counting_tool), "bt_echo")
    tool(); tool()                          # 1、2 次：正常执行
    assert calls["n"] == 2

    r3 = tool()                             # 第 3 次：拦截，不执行本体
    assert calls["n"] == 2
    assert r3["degraded"] is True
    assert r3["error"] == "quota_exceeded"
    assert r3["quota"]["used_today"] == 2
    # 超限尝试也落 call_log（ok=0），且不计入放行次数
    rows = store.fetch_calls()
    blocked = [r for r in rows if r["err"] and r["err"].startswith("quota_exceeded")]
    assert len(blocked) == 1


def test_limit_disabled_when_nonpositive(monkeypatch):
    monkeypatch.setenv("BIZDIG_DAILY_LIMIT_PER_KEY", "0")
    instrument.set_api_key("bt_testkey_free")
    tool = limits.limit_tool(instrument.instrument_tool(_echo_tool), "bt_echo")
    for _ in range(30):
        r = tool()
        assert "quota" not in r             # 不限额时不附 quota 块
    rows = store.fetch_calls()
    assert not [r for r in rows if r["err"] and "quota_exceeded" in r["err"]]


def test_anonymous_shared_bucket(monkeypatch):
    """全放行模式下伪造任意 key 头也无法绕过：统一落 anonymous 共享桶。"""
    monkeypatch.setenv("BIZDIG_DAILY_LIMIT_PER_KEY", "2")
    monkeypatch.delenv("BIZDIG_API_KEYS", raising=False)
    tool = limits.limit_tool(instrument.instrument_tool(_echo_tool), "bt_echo")

    instrument.set_api_key("")              # 中间件全放行 → 无 key 归因
    tool(); tool()
    r3 = tool()
    assert r3["degraded"] is True           # anonymous 桶已满

    # 伪造 key（不在 api_keys 表）→ 身份回落 anonymous，仍被拦；
    # 拦截返回的 used_today 为拦截时匿名桶已用次数（含此前全部尝试）
    instrument.set_api_key("bt_forged_key")
    r4 = tool()
    assert r4["degraded"] is True
    assert r4["quota"]["used_today"] == 3


def test_apply_quota_doc(monkeypatch):
    monkeypatch.setenv("BIZDIG_DAILY_LIMIT_PER_KEY", "7")

    def doc_tool():
        """原描述。"""
    limits.apply_quota_doc(doc_tool)
    assert "原描述" in doc_tool.__doc__
    assert "每日 7 次" in doc_tool.__doc__
    assert "默认额度" in doc_tool.__doc__      # 标明是默认值，可按 Key 调整


def test_per_key_limit_overrides_default(monkeypatch):
    """Key 自己的 daily_limit 优先于全局默认，quota.daily_limit 返回实际值。"""
    monkeypatch.setenv("BIZDIG_DAILY_LIMIT_PER_KEY", "2")
    key = "bt_testkey_upgraded00000000000000000000"
    store.insert_api_key(key, "paid", daily_limit=4)
    instrument.set_api_key(key)
    tool = limits.limit_tool(instrument.instrument_tool(_echo_tool), "bt_echo")

    for _ in range(4):
        r = tool()
        assert "degraded" not in r and r["quota"]["daily_limit"] == 4
    r5 = tool()                               # 第 5 次按该 Key 的 4 次拦截
    assert r5["degraded"] is True and r5["quota"]["daily_limit"] == 4


def test_per_key_zero_means_unlimited_only_for_that_key(monkeypatch):
    """daily_limit=0 的 Key 不限；未设的 Key 仍按全局默认。"""
    monkeypatch.setenv("BIZDIG_DAILY_LIMIT_PER_KEY", "2")
    unlimited = "bt_testkey_unlimited000000000000000000"
    plain = "bt_testkey_plain00000000000000000000000"
    store.insert_api_key(unlimited, "vip", daily_limit=0)
    store.insert_api_key(plain, "free")
    tool = limits.limit_tool(instrument.instrument_tool(_echo_tool), "bt_echo")

    instrument.set_api_key(unlimited)
    for _ in range(5):
        assert "quota" not in tool()

    instrument.set_api_key(plain)
    tool(); tool()
    assert tool()["degraded"] is True


def test_signup_url_in_quota_messages(monkeypatch):
    """配置 BIZDIG_SIGNUP_URL → 首次提示与超限消息带地址；未配置 → 不带。"""
    monkeypatch.setenv("BIZDIG_DAILY_LIMIT_PER_KEY", "1")
    monkeypatch.setenv("BIZDIG_SIGNUP_URL", "https://des-hy.com/signup")
    key = "bt_testkey_signupurl000000000000000000"
    store.insert_api_key(key, "msg-test")
    instrument.set_api_key(key)
    tool = limits.limit_tool(instrument.instrument_tool(_echo_tool), "bt_echo")

    assert "https://des-hy.com/signup" in tool()["quota"]["notice"]
    assert "https://des-hy.com/signup" in tool()["message"]

    monkeypatch.delenv("BIZDIG_SIGNUP_URL")
    assert "des-hy.com" not in tool()["message"]


# ── Comtrade 配额持久化 ──

def test_quota_state_persisted_and_reloaded():
    comtrade_client._increment_daily_count()
    comtrade_client._increment_daily_count()
    assert comtrade_client._daily_call_count == 2

    state = json.loads(comtrade_client.QUOTA_STATE_PATH.read_text("utf-8"))
    assert state["count"] == 2
    assert state["date"]  # UTC 日期

    # 模拟重启：全局清零后从盘上恢复
    comtrade_client._daily_call_count = 0
    comtrade_client._daily_date = ""
    fetcher = comtrade_client.ComtradeFetcher(api_key="")
    fetcher._reset_daily_if_needed()
    assert comtrade_client._daily_call_count == 2


def test_quota_state_reset_next_day(monkeypatch):
    comtrade_client._increment_daily_count()
    # 把磁盘与内存日期都改成"昨天" → 重置后归零
    comtrade_client.QUOTA_STATE_PATH.write_text(
        json.dumps({"date": "2000-01-01", "count": 449}), "utf-8")
    comtrade_client._daily_date = "2000-01-01"
    comtrade_client._daily_call_count = 449

    fetcher = comtrade_client.ComtradeFetcher(api_key="")
    fetcher._reset_daily_if_needed()
    assert comtrade_client._daily_call_count == 0
    state = json.loads(comtrade_client.QUOTA_STATE_PATH.read_text("utf-8"))
    assert state["count"] == 0


# ── 运行时数据与静态数据隔离 ──

def test_trade_store_isolated_from_profiles(tmp_path):
    # 贸易数据库写入前后，静态基线文件 data/export/market_profiles.json 内容必须完全不变
    profiles_path = comtrade_client.BASE_DIR / "data" / "export" / "market_profiles.json"
    profiles_before = profiles_path.read_bytes() if profiles_path.exists() else None

    from tools import trade_store
    trade_store.put_period(trade_store.KIND_CN_EXPORT, "8507", "", "2024",
                           {"months": {"202401": 1.0, "202402": 1.0,
                                       "202403": 1.0, "202404": 1.0}})
    assert trade_store.get_db_path() != profiles_path
    assert trade_store.annual_value(trade_store.KIND_BILATERAL, "8507", "VN", "2024") == (False, 0.0)

    profiles_after = profiles_path.read_bytes() if profiles_path.exists() else None
    assert profiles_after == profiles_before


def test_soft_limit_reached_triggers_degradation(monkeypatch):
    """软限触顶：计数达到 450 后，fetch_lifecycle_batch 入口直接抛 QuotaExhausted。

    验证计数经 _increment_daily_count 持久化路径后软限判断依然成立。
    """
    monkeypatch.setenv("BIZDIG_DAILY_LIMIT_PER_KEY", "0")  # 不限额，纯测 comtrade
    for _ in range(comtrade_client.ComtradeFetcher.DAILY_QUOTA_SOFT_LIMIT):
        comtrade_client._increment_daily_count()
    fetcher = comtrade_client.ComtradeFetcher(api_key="fake-key-for-quota-test")
    with pytest.raises(comtrade_client.QuotaExhausted):
        fetcher.fetch_lifecycle_batch("8507", ["VN"])
