"""bt_ 工具计量装饰器 + api_key ContextVar
==========================================
接入点: server/tools_register.register_all_tools 在把每个 bt_ 工具注册到
FastMCP 之前，用 instrument_tool() 包一层（observe-only）。

每次调用往 call_log 记一行:
    ts               由 store.log_call 生成（UTC ISO-8601）
    api_key          HTTP 中间件经 ContextVar 传入的 X-API-Key，
                     取不到记 "anonymous"
    tool             工具名（原函数 __name__）
    duration_ms      装饰器计时（perf_counter 差值 × 1000）
    cache_hit        返回 dict 的 data_source=="cache" → 1；data_source
                     为其它值 → 0；返回中没有 data_source 字段 → NULL
    comtrade_calls   调用前后 tools.comtrade_client._daily_call_count 的
                     差值（复用其当日消耗计数器；该模块加载失败时记 0）
    ok / err         正常返回 ok=1；工具抛异常时记 ok=0 + err 后原样 re-raise

原则: 绝不拦截、绝不抛错影响工具本身——计量自身异常一律吞掉只打印日志；
工具本身的异常照常向上传播（FastMCP 会转成 isError 响应）。
额度拦截在外层 metering/limits.py（包装链 limit_tool → instrument_tool → 原函数），
本模块保持纯观测语义。
"""

import contextvars
import functools
import sys
import time

from metering import store

# HTTP 中间件 set → 工具装饰器 get；同一请求的异步任务链内传播。
# in-memory / 非 HTTP 调用路径取不到时，get_api_key() 回退 "anonymous"。
_api_key_ctx: contextvars.ContextVar[str] = contextvars.ContextVar(
    "bizdig_api_key", default="")


def set_api_key(key: str) -> None:
    """HTTP 中间件放行前调用，把请求头 X-API-Key 存入当前请求上下文。"""
    _api_key_ctx.set(key or "")


def get_api_key() -> str:
    """读取当前请求的 X-API-Key；无值（未认证/非 HTTP 调用）记 anonymous。"""
    return _api_key_ctx.get() or "anonymous"


def _comtrade_count() -> int:
    """读取 comtrade_client 当日消耗计数器（模块级 _daily_call_count）。"""
    try:
        from tools import comtrade_client
        return int(comtrade_client._daily_call_count)
    except Exception:
        return 0


def _record(tool: str, start: float, comtrade_before: int,
            result, ok: bool, err: str | None) -> None:
    """组装一行调用记录并落库；任何异常吞掉只打日志，不影响工具。"""
    try:
        duration_ms = (time.perf_counter() - start) * 1000
        # cache_hit 推导：只有返回 dict 带 data_source 字段才可判定
        if isinstance(result, dict) and "data_source" in result:
            cache_hit = 1 if result.get("data_source") == "cache" else 0
        else:
            cache_hit = None
        comtrade_calls = max(0, _comtrade_count() - comtrade_before)
        if ok and isinstance(result, dict):
            # 工具因拉取额度用完而降级：同一行记 ok=0 + err，供统计识别用完额度的用户
            fetch_quota = result.get("fetch_quota")
            if isinstance(fetch_quota, dict) and fetch_quota.get("error") == "fetch_quota_exceeded":
                ok = False
                err = (f"fetch_quota_exceeded ({fetch_quota.get('used_today')}/"
                       f"{fetch_quota.get('daily_limit')})")
        store.log_call(
            api_key=get_api_key(), tool=tool, duration_ms=duration_ms,
            cache_hit=cache_hit, comtrade_calls=comtrade_calls, ok=ok, err=err)
    except Exception as exc:  # noqa: BLE001 —— 观测层绝不向上抛
        print(f"[METERING] 调用记录失败（已吞掉，不影响工具）: {exc!r}",
              file=sys.stderr, flush=True)


def instrument_tool(fn):
    """包裹一个 bt_ 工具函数：计时 + 落一行 call_log，行为对调用方透明。"""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        start = time.perf_counter()
        before = _comtrade_count()
        try:
            result = fn(*args, **kwargs)
        except Exception as exc:
            _record(fn.__name__, start, before, None, ok=False,
                    err=str(exc)[:500])
            raise
        _record(fn.__name__, start, before, result, ok=True, err=None)
        return result
    return wrapper
