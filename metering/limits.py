"""按 API Key 的每日调用限额（免费版配额）
==========================================
背景: 公共实例共享单个 UN Comtrade API key（每日 450 次软限）。免费用户
必须限额——少量高频用户即可耗光服务端配额，拖垮所有使用者。

规则:
    - 每个 API Key 每日默认 20 次工具调用，环境变量
      BIZDIG_DAILY_LIMIT_PER_KEY 覆盖（<=0 表示不限制，供私有部署/付费放开）；
      api_keys 表里某个 Key 自己的 daily_limit 非 NULL 时优先于全局默认
      （提额机制，见 resolve_daily_limit）；
    - 当日口径: UTC 日期（与 comtrade_client 配额跨天重置口径一致）；
    - 达到限额后工具不再执行，返回 degraded 降级结果（不抛异常，符合
      "工具永不抛异常"铁律），并向 call_log 记一条 ok=0/err=quota_exceeded；
    - 身份: 复用 instrument.get_api_key()。中间件校验模式下为请求头
      X-API-Key（已鉴权）；全放行模式下统一为 "anonymous" 共享桶——
      防止伪造任意 key 头绕过每 key 限额；
    - 使用前提示（两层）:
      ①注册时向每个工具 docstring 注入额度说明——Agent 装载工具列表即可
        见，会在对话中向用户转述（见 server/tools_register.py）；
      ②当日首次调用的返回附 quota.notice 字段，Agent 可据此告知用户。

拉取额度（未命中收费）:
    - 贸易数据按时期长期入库（tools/trade_store.py），读取已入库数据不消耗任何拉取额度；
    - 工具调用需要向 UN Comtrade 拉取尚未入库的数据时，消耗该身份 1 次拉取额度，
      记入 fetch_credit_log 表；默认 3 次/日，环境变量 BIZDIG_FETCH_LIMIT_PER_KEY 覆盖
      （<=0 不限制），api_keys.fetch_limit 非 NULL 时按 Key 生效（gen_key --fetch-limit）；
    - 拉取额度用完时不调用接口：已有入库数据则返回并标明 incomplete=true，
      没有数据则返回降级结果；两种情况都附说明与联系方式（BIZDIG_CONTACT_EMAIL），
      并在 call_log 记 ok=0 / err=fetch_quota_exceeded（销售线索，见 metering/stats.py）；
    - 拦截点在工具层（server/tools_register._fetch_credit_gate），因为只有工具本身
      知道这次调用是否真的触发了外部拉取。
"""

import functools
import os
import sys
import threading

from metering import instrument, store

# 降级返回的固定错误码（与 Comtrade 配额降级的 degraded 语义一致）
_ERR_QUOTA = "quota_exceeded"

# "检查今日已用次数 + 记录本次调用"的进程内锁：工具在工作线程里并发执行，
# 同一密钥的并发调用必须逐个完成这两步，否则都会看到"还有余额"而一起放行
_daily_quota_lock = threading.Lock()


def get_daily_limit() -> int:
    """读取每 Key 每日调用上限；<=0 表示不限制。"""
    try:
        return int(os.environ.get("BIZDIG_DAILY_LIMIT_PER_KEY", "20"))
    except ValueError:
        return 20


def _identity(api_key: str) -> str:
    """解析限额归因身份（防伪造 key 头绕过每 key 限额）。

    - 白名单模式（配置了 BIZDIG_API_KEYS）：能到达工具层的 key 均已通过
      中间件校验（env 白名单 ∪ api_keys 表），直接按 key 归桶；
    - 全放行模式（白名单为空）：仅当 key 真实存在于 api_keys 表
      （gen_key 签发）才按 key 归桶，否则统一落 "anonymous" 共享桶——
      伪造任意 key 头无法获得独立配额。
    """
    key = api_key or "anonymous"
    if os.environ.get("BIZDIG_API_KEYS", "").strip():
        return key
    try:
        return key if (api_key and store.key_exists(api_key)) else "anonymous"
    except Exception:  # noqa: BLE001 —— 表异常时从严归 anonymous
        return "anonymous"


def resolve_daily_limit(api_key: str) -> int:
    """解析某个身份实际生效的每日限额；<=0 表示不限额。

    顺序: Key 在 api_keys 表且 daily_limit 非 NULL → 用该值（含 0，即该 Key
    不限）；否则 → 全局默认。anonymous 共享桶、表外 Key 与查表异常均用全局
    默认——限额层故障绝不拦死业务。
    """
    default = get_daily_limit()
    if not api_key or api_key == "anonymous":
        return default
    try:
        meta = store.get_key_meta(api_key)
    except Exception:  # noqa: BLE001 —— 观测层故障不拦业务
        return default
    if meta and meta.get("daily_limit") is not None:
        return int(meta["daily_limit"])
    return default


def _signup_hint() -> str:
    """配置了 BIZDIG_SIGNUP_URL 时返回自助申请/提额提示句，否则空串。"""
    url = os.environ.get("BIZDIG_SIGNUP_URL", "").strip()
    return f"可自助申请或申请提额：{url}。" if url else ""


# ── 拉取额度（未命中收费）──
# 已入库的贸易数据免费读；工具调用触发向 UN Comtrade 拉取新数据时，
# 消耗该密钥 1 次拉取额度。默认 3 次/日，可按 Key 单独调高。


def get_fetch_limit() -> int:
    """读取每 Key 每日拉取次数上限；<=0 表示不限制。"""
    try:
        return int(os.environ.get("BIZDIG_FETCH_LIMIT_PER_KEY", "3"))
    except ValueError:
        return 3


def resolve_fetch_limit(api_key: str) -> int:
    """解析某个身份实际生效的每日拉取次数；<=0 表示不限额。

    Key 在 api_keys 表且 fetch_limit 非 NULL → 用该值；否则用全局默认。
    """
    default = get_fetch_limit()
    if not api_key or api_key == "anonymous":
        return default
    try:
        meta = store.get_key_meta(api_key)
    except Exception:  # noqa: BLE001 —— 观测层故障不拦业务
        return default
    if meta and meta.get("fetch_limit") is not None:
        return int(meta["fetch_limit"])
    return default


def check_fetch_quota(api_key: str) -> tuple[bool, int, int]:
    """判断是否还能触发外部拉取。返回 (allowed, 已用拉取次数, 每日拉取上限)。"""
    limit = resolve_fetch_limit(api_key)
    if limit <= 0:
        return True, 0, limit
    try:
        used = store.count_fetch_credits_today(api_key)
    except Exception as exc:  # noqa: BLE001 —— 观测层故障不拦业务
        print(f"[LIMITS] 拉取额度查询失败（放行）: {exc!r}",
              file=sys.stderr, flush=True)
        return True, 0, limit
    return used < limit, used, limit


def consume_fetch_credit(api_key: str, tool: str) -> None:
    """记一次拉取消耗；记录失败不拦截本次调用。"""
    try:
        store.consume_fetch_credit(api_key, tool)
    except Exception as exc:  # noqa: BLE001 —— 记录失败不影响工具
        print(f"[LIMITS] 拉取消耗记录失败: {exc!r}", file=sys.stderr, flush=True)


def contact_hint() -> str:
    """额度用完时的联系方式：联系邮箱 → 自助申请地址 → 通用提示。"""
    email = os.environ.get("BIZDIG_CONTACT_EMAIL", "").strip()
    if email:
        return f"如需更多拉取额度请联系 {email}"
    hint = _signup_hint()
    if hint:
        return "如需更多拉取额度，" + hint
    return "如需更多拉取额度请联系服务方"


def fetch_exhausted_message(used: int, limit: int) -> str:
    return (f"该 API Key 今日的拉取额度已用完（{used}/{limit}）。"
            "平台尚未存有的贸易数据需要向 UN Comtrade 拉取，每次拉取消耗 1 次拉取额度；"
            "已入库的数据可继续免费查询，拉取到的数据会长期保存、之后查询不再消耗额度。"
            "UTC 0 点自动重置。" + contact_hint() + "。")


def fetch_quota_info(api_key: str) -> dict:
    """附在触发拉取的工具返回里的拉取额度块。"""
    _, used, limit = check_fetch_quota(api_key)
    info = {"used_today": used, "daily_limit": limit, "reset": "UTC 0 点重置"}
    if limit > 0 and used >= limit - 1:
        info["notice"] = (
            f"拉取额度提示：今日已用 {used}/{limit} 次；用完后未入库的数据需等到 "
            "UTC 0 点重置，或联系服务方提额。")
    return info


def check_quota(api_key: str) -> tuple[bool, int, int]:
    """判断是否放行。返回 (allowed, used_today, limit)。

    used_today 为本次调用之前已完成的次数；limit<=0 表示不限额。
    查询异常时放行（限额层故障绝不拦死业务）。
    """
    limit = resolve_daily_limit(api_key)
    if limit <= 0:
        return True, 0, limit
    try:
        used = store.count_calls_today(api_key)
    except Exception as exc:  # noqa: BLE001 —— 观测层故障不拦业务
        print(f"[LIMITS] 当日用量查询失败（放行）: {exc!r}",
              file=sys.stderr, flush=True)
        return True, 0, limit
    return used < limit, used, limit


def _quota_info(used_after: int, limit: int, first_today: bool) -> dict:
    """组装附在工具成功返回里的 quota 块；当日首次调用附使用前提示。"""
    info: dict = {
        "used_today": used_after,
        "daily_limit": limit,
        "reset": "UTC 0 点重置",
    }
    if first_today:
        info["notice"] = (
            f"免费额度提示：当前 API Key 每日 {limit} 次工具调用，"
            f"今日已用 {used_after}/{limit}；超出后当日返回降级结果、"
            "UTC 0 点自动重置。如需更多额度请联系服务方，或自行部署"
            f"（开源仓库 github.com/alonexun/bizdig-trade）。{_signup_hint()}"
        )
    return info


def _quota_exceeded_result(api_key: str, used: int, limit: int) -> dict:
    """超限降级返回（结构对齐 Comtrade 降级：degraded=true，不抛异常）。"""
    return {
        "degraded": True,
        "data_source": _ERR_QUOTA,
        "error": _ERR_QUOTA,
        "message": (
            f"今日免费额度已用完（{used}/{limit}）。该 API Key 当日暂停调用，"
            f"UTC 0 点自动重置；可联系服务方提升额度，或基于开源仓库自行部署。"
            f"{_signup_hint()}"
        ),
        "quota": {"used_today": used, "daily_limit": limit,
                  "reset": "UTC 0 点重置"},
        "api_key_suffix": api_key[-6:] if len(api_key) >= 6 else api_key,
    }


def limit_tool(instrumented_fn, tool_name: str):
    """包裹 instrument_tool(fn) 之后的工具：先查每日调用限额，再执行。

    超限时不执行工具本体，返回降级 dict 并补记一条
    call_log(ok=0, err="quota_exceeded")——超限尝试也是观测数据。
    拉取额度（未命中收费）不在这里拦截：由触发拉取的工具在确认需要外部拉取时
    调用 check_fetch_quota / consume_fetch_credit，只读已入库数据的调用不消耗。
    """
    @functools.wraps(instrumented_fn)
    def wrapper(*args, **kwargs):
        api_key = _identity(instrument.get_api_key())
        with _daily_quota_lock:
            allowed, used, limit = check_quota(api_key)
            if not allowed:
                try:
                    store.log_call(
                        api_key=api_key, tool=tool_name, duration_ms=0.0,
                        cache_hit=None, comtrade_calls=0, ok=False,
                        err=f"{_ERR_QUOTA} ({used}/{limit})")
                except Exception:  # noqa: BLE001 —— 记录失败不影响降级返回
                    pass
                return _quota_exceeded_result(api_key, used, limit)

            # 检查与记录在同一把锁内完成：放行的同时写入本次调用的占位记录，
            # 并发的下一次调用据此看到"额度已用完"
            token = instrument.reserve_call_record(tool_name) if limit > 0 else None
        try:
            result = instrumented_fn(*args, **kwargs)
        finally:
            if token is not None:
                instrument.finish_call_record(token)

        if isinstance(result, dict) and limit > 0:
            result["quota"] = _quota_info(used + 1, limit, first_today=(used == 0))
        return result
    return wrapper


def apply_quota_doc(fn) -> None:
    """向工具 docstring 注入额度说明（Agent 在工具列表中即可见——使用前提示）。"""
    limit = get_daily_limit()
    if limit <= 0:
        return
    fetch_limit = get_fetch_limit()
    fetch_note = (
        f"读取已入库数据不消耗拉取额度；需要向 UN Comtrade 拉取尚未入库的数据时，"
        f"每次消耗该 API Key 1 次拉取额度（每日 {fetch_limit} 次，可由服务方按 Key 调整）。"
        if fetch_limit > 0 else "")
    base = fn.__doc__ or ""
    fn.__doc__ = (
        base.rstrip()
        + f"\n\n【免费额度】每个 API Key 每日 {limit} 次工具调用（默认额度，"
          "可由服务方按 Key 调整）；超出后当日"
          "返回降级结果（degraded=true），UTC 0 点自动重置。首次调用会在"
          "返回的 quota.notice 中再次提示。"
        + (f"\n【拉取额度】{fetch_note}" if fetch_note else "")
    )
