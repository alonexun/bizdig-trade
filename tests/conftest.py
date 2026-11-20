"""bizdig-trade 测试引导：把包根目录加入 sys.path，使 tools.* 可导入。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def _metering_db_isolation(tmp_path, monkeypatch):
    """所有测试与真实运行时状态隔离（指向各测试独立的临时目录）：

    1. metering DB：服务侧每次操作都重新读取 store._db_path，
       monkeypatch 模块属性即可全局生效，测试不读写 data/metering.sqlite；
    2. Comtrade 运行时缓存与配额计数：重定向 comtrade_client.CACHE_DIR /
       CACHE_PATH / QUOTA_STATE_PATH 到临时目录，并重置模块级计数全局变量，
       测试不污染 data/cache/，也不会把计数带到下一个测试；
    3. 免费限额：默认放开（BIZDIG_DAILY_LIMIT_PER_KEY=100000），
       限额专项测试自行 setenv 覆盖为小值。
    """
    from metering import store
    from tools import comtrade_client

    monkeypatch.setattr(store, "_db_path", tmp_path / "metering_test.sqlite")

    cache_dir = tmp_path / "cache"
    monkeypatch.setattr(comtrade_client, "CACHE_DIR", cache_dir)
    monkeypatch.setattr(comtrade_client, "CACHE_PATH", cache_dir / "comtrade_cache.json")
    monkeypatch.setattr(comtrade_client, "QUOTA_STATE_PATH", cache_dir / "comtrade_quota.json")
    monkeypatch.setattr(comtrade_client, "_daily_call_count", 0)
    monkeypatch.setattr(comtrade_client, "_daily_date", "")

    monkeypatch.setenv("BIZDIG_DAILY_LIMIT_PER_KEY", "100000")
