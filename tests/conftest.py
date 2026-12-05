"""bizdig-trade 测试引导：把包根目录加入 sys.path，使 tools.* 可导入。"""
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

DATA_EXPORT_DIR = Path(__file__).resolve().parent.parent / "data" / "export"
# 依赖本地数据字典的测试模块。数据文件属于内部数据、不随公开仓库分发，
# 因此从公开仓库克隆后这些模块整体跳过；其余测试不依赖数据，照常运行。
DATA_DEPENDENT_MODULES = {
    "test_dict_builders", "test_export_compute", "test_market_recommend_fix",
    "test_mcp_tools", "test_e2e_http", "test_metering", "test_report",
}

# ── 每日额度护栏 ──
# UN Comtrade 接口每日只有 500 次调用额度（450 次软上限），测试不能无意中消耗。
# 默认（未设置 BIZDIG_REAL_API=1）时，任何发往外部主机的 requests 请求直接报错；
# 只有真实接口冒烟测试在显式开启后通过 real_api_budget 夹具临时放行。
_ORIG_SESSION_REQUEST = requests.Session.request
_REAL_MAX_CALLS = 20          # 单次测试运行允许的真实接口调用上限
_REAL_MIN_REMAINING = 50      # 当日剩余额度低于此值时不运行真实接口冒烟测试
_COMTRADE_HOST = "comtradeapi.un.org"


def pytest_collection_modifyitems(config, items):
    if (DATA_EXPORT_DIR / "hs_code_dict.json").exists():
        return
    skip = pytest.mark.skip(reason="本地数据字典未安装（数据文件不随公开仓库分发）")
    for item in items:
        if item.path.stem in DATA_DEPENDENT_MODULES:
            item.add_marker(skip)


def _is_loopback(host: str) -> bool:
    return host in ("127.0.0.1", "localhost", "::1")


def _utc_today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


@pytest.fixture(autouse=True)
def _no_real_external_calls(monkeypatch):
    """默认禁止真实外部 HTTP 请求（保护每日接口额度）。

    发往非回环地址的请求一律抛 RuntimeError 使测试失败；访问本机测试服务的
    请求（test_e2e_http / test_signup）不受影响。真实接口冒烟测试用
    ``real_api_budget`` 夹具放行。
    """
    def guarded(self, method, url, *args, **kwargs):
        host = (urlparse(str(url)).hostname or "").lower()
        if not _is_loopback(host):
            raise RuntimeError(
                f"测试试图发起真实外部请求（{host}），已拦截。"
                "默认测试不得消耗每日接口额度；确需真实调用请设置 "
                "BIZDIG_REAL_API=1 并使用 real_api_budget 夹具。")
        return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)

    monkeypatch.setattr(requests.Session, "request", guarded)


@pytest.fixture
def real_api_budget(monkeypatch):
    """真实接口冒烟测试专用：按剩余额度决定是否运行，并限制单次运行的调用次数。

    - 需要 BIZDIG_REAL_API=1，否则跳过；
    - 读取服务端当日已用额度（data/cache/comtrade_quota.json），剩余不足 50 次则跳过；
    - 本次测试运行期间真实接口调用超过 20 次时直接报错。
    返回计数器 dict（键 "n"），测试结束后可据此断言本次调用次数。
    """
    if os.environ.get("BIZDIG_REAL_API") != "1":
        pytest.skip("未设置 BIZDIG_REAL_API=1，跳过真实接口冒烟测试")
    if not os.environ.get("COMTRADE_API_KEY"):
        pytest.skip("未设置 COMTRADE_API_KEY，跳过真实接口冒烟测试")
    from tools import comtrade_client

    quota_path = (Path(comtrade_client.__file__).resolve().parent.parent
                  / "data" / "cache" / "comtrade_quota.json")
    state_date, state_count = comtrade_client._load_quota_state_from(quota_path)
    used = state_count if state_date == _utc_today() else 0
    remaining = comtrade_client.ComtradeFetcher.DAILY_QUOTA_HARD_LIMIT - used
    if remaining < _REAL_MIN_REMAINING:
        pytest.skip(
            f"UN Comtrade 当日剩余额度 {remaining} 次（不足 {_REAL_MIN_REMAINING} 次），"
            "跳过真实接口冒烟测试以保护每日额度")
    monkeypatch.setattr(comtrade_client, "_daily_call_count", used)
    monkeypatch.setattr(comtrade_client, "_daily_date", _utc_today())
    monkeypatch.setattr(comtrade_client, "QUOTA_STATE_PATH", quota_path)

    used_here = {"n": 0}

    def counted(self, method, url, *args, **kwargs):
        host = (urlparse(str(url)).hostname or "").lower()
        if not _is_loopback(host):
            used_here["n"] += 1
            if used_here["n"] > _REAL_MAX_CALLS:
                raise RuntimeError(
                    f"单次测试运行的真实接口调用已超过 {_REAL_MAX_CALLS} 次，已中止")
        return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)

    monkeypatch.setattr(requests.Session, "request", counted)
    return used_here


@pytest.fixture(autouse=True)
def _metering_db_isolation(tmp_path, monkeypatch):
    """所有测试与真实运行时状态隔离（指向各测试独立的临时目录）：

    1. metering DB：服务侧每次操作都重新读取 store._db_path，
       monkeypatch 模块属性即可全局生效，测试不读写 data/metering.sqlite；
    2. 贸易数据库 trade_cache.sqlite：重定向到临时目录并清空模块级缓存，
       测试不读写真实贸易数据库；
    3. Comtrade 运行时缓存与配额计数：重定向 comtrade_client.CACHE_DIR /
       CACHE_PATH / QUOTA_STATE_PATH 到临时目录，并重置模块级计数全局变量，
       测试不污染 data/cache/，也不会把计数带到下一个测试；
    4. 免费限额与拉取额度：默认放开（100000），限额专项测试自行 setenv 覆盖为小值。
    """
    from metering import store
    from tools import comtrade_client, trade_store

    monkeypatch.setattr(store, "_db_path", tmp_path / "metering_test.sqlite")
    trade_store.set_db_path(tmp_path / "trade_cache_test.sqlite")
    # market_profiles 的"已入库贸易数据叠加层"在首次加载时计算并缓存，逐测试清空
    from tools import export_compute
    export_compute._loaded.pop("market_profiles", None)

    cache_dir = tmp_path / "cache"
    monkeypatch.setattr(comtrade_client, "CACHE_DIR", cache_dir)
    monkeypatch.setattr(comtrade_client, "CACHE_PATH", cache_dir / "comtrade_cache.json")
    monkeypatch.setattr(comtrade_client, "QUOTA_STATE_PATH", cache_dir / "comtrade_quota.json")
    monkeypatch.setattr(comtrade_client, "_daily_call_count", 0)
    monkeypatch.setattr(comtrade_client, "_daily_date", "")

    monkeypatch.setenv("BIZDIG_DAILY_LIMIT_PER_KEY", "100000")
    monkeypatch.setenv("BIZDIG_FETCH_LIMIT_PER_KEY", "100000")
