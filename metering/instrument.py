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

每日调用上限要求"检查已用次数"与"记录本次调用"在同一把锁内完成（metering/limits.py），
因此限额层放行一次调用时先由 reserve_call_record() 写入一行占位记录（ok=0,
err=unfinished），工具返回后 _record() 按行号回填为上面的最终字段；每次调用始终只占一行。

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


# 限额层放行一次调用时先写入的占位记录行号；工具返回后 _record 按它回填。
_pending_row_ctx: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "bizdig_pending_call_row", default=None)


def reserve_call_record(tool: str) -> contextvars.Token:
    """为一次调用先写入 call_log 占位记录（工具尚未执行），返回供调用方结束恢复的 token。

    记录的 api_key 与工具返回后回填时取同一个值（当前请求的 X-API-Key）。限额层在检查
    每日额度的同一把锁内调用：并发的后续调用立即能看到这一行，不会因为都看到"还有余额"
    而一起放行。占位记录写入失败时 token 对应空行号，工具照常执行，结束后由 _record
    直接新写一行。
    """
    row_id = None
    try:
        row_id = store.log_call(api_key=get_api_key(), tool=tool, duration_ms=0.0,
                                cache_hit=None, comtrade_calls=0, ok=False,
                                err="unfinished")
    except Exception as exc:  # noqa: BLE001 —— 观测层绝不向上抛
        print(f"[METERING] 调用占位记录失败（已吞掉，不影响工具）: {exc!r}",
              file=sys.stderr, flush=True)
    return _pending_row_ctx.set(row_id)


def finish_call_record(token: contextvars.Token) -> None:
    """一次调用结束后恢复上下文：占位行号只对这一次调用有效。"""
    _pending_row_ctx.reset(token)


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
        values = dict(duration_ms=duration_ms, cache_hit=cache_hit,
                      comtrade_calls=comtrade_calls, ok=ok, err=err)
        # 限额层已为本次调用写入占位记录时按行号回填；没有占位记录（或该行已不存在）
        # 才新写一行
        row_id = _pending_row_ctx.get()
        if row_id is None or not store.update_call(row_id, **values):
            store.log_call(api_key=get_api_key(), tool=tool, **values)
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
